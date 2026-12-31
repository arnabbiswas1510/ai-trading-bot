#!/bin/sh
# Run from the directory containing docker-compose.yml and the operator's .env.
set -eu

action=deploy
if [ "$#" -eq 1 ] && [ "$1" = "--restart" ]; then
    action=restart
elif [ "$#" -ne 0 ]; then
    echo "Usage: TRADING_RUNTIME_MODE=observe|live sh scripts/deploy_runtime.sh [--restart]" >&2
    exit 2
fi

mode=${TRADING_RUNTIME_MODE:-observe}
case "$mode" in
    observe|live) ;;
    *)
        echo "ERROR: TRADING_RUNTIME_MODE must be observe or live; no containers changed." >&2
        exit 2
        ;;
esac
export TRADING_RUNTIME_MODE="$mode"

# Cron and deployments share this host lock; the persistent maintenance flag
# separately fences browser requests and the controller across container updates.
exec 9>.gateway-lifecycle.lock
python3 -c 'import fcntl; fcntl.flock(9, fcntl.LOCK_EX | fcntl.LOCK_NB)' || {
    echo "ERROR: another gateway lifecycle operation is running; no containers changed." >&2
    exit 1
}

# Compose env_file values are not overridden by similarly named shell variables.
# Inspect the actual consumer configuration in BOTH modes before lifecycle calls.
runtime_config=$(COMPOSE_PROFILES=local-research docker compose config --format json | python3 -c '
import json, os, re, sys
from pathlib import Path
config = json.load(sys.stdin)
services = config["services"]
consumers = ("execution-agent", "intraday-observer", "shadow-worker", "calibration-worker",
             "trading-bot", "research-reporting")
values = {services[name].get("environment", {}).get("RESEARCH_STORAGE_BACKEND", "supabase")
          for name in consumers}
if len(values) != 1 or not values <= {"supabase", "local"}:
    raise SystemExit("ERROR: effective research consumer backends disagree or are invalid; no containers changed.")
backend = values.pop()
shell = os.environ.get("RESEARCH_STORAGE_BACKEND")
if shell is not None and shell != backend:
    raise SystemExit("ERROR: shell and effective Compose research backend disagree; no containers changed.")
declared = []
path = Path(".env")
for line in path.read_text().splitlines() if path.exists() else ():
    key, separator, value = line.partition("=")
    if separator and key.strip().removeprefix("export ") == "RESEARCH_STORAGE_BACKEND":
        declared.append(value.split(" #", 1)[0].strip().strip(chr(39) + chr(34)))
if declared and (len(declared) != 1 or declared[0] != backend):
    raise SystemExit("ERROR: .env and effective Compose research backend disagree; no containers changed.")
project = config["name"]
volume = config["volumes"]["trading-control"]["name"]
if not all(re.fullmatch(r"[a-z0-9][a-z0-9_-]*", name) for name in (project, volume)):
    raise SystemExit("ERROR: invalid Compose project or control volume.")
if services["gateway-controller"]["environment"]["GATEWAY_COMPOSE_PROJECT"] != project:
    raise SystemExit("ERROR: controller and effective Compose project disagree; no containers changed.")
if backend == "supabase":
    print("|".join((backend, project, volume)))
    raise SystemExit(0)
for name in consumers:
    env = services[name].get("environment", {})
    for key in ("RESEARCH_DATABASE_KEY", "RESEARCH_DATABASE_URL"):
        value = env.get(key, "")
        if not value or value.strip() == "@bws" or any(c in value for c in "\r\n\0"):
            raise SystemExit("ERROR: local research runtime credentials are incomplete.")
    if env["RESEARCH_DATABASE_URL"].rstrip("/") != "http://research-api:3000":
        raise SystemExit("ERROR: local research endpoint must be the private research-api service.")
api = services["research-api"]["environment"]
if len(api.get("PGRST_JWT_SECRET", "")) < 32:
    raise SystemExit("ERROR: local research JWT signing secret must have at least 32 characters.")
password = services["research-db"]["environment"].get("POSTGRES_PASSWORD", "")
if not re.fullmatch(r"[A-Za-z0-9_-]{32,}", password):
    raise SystemExit("ERROR: local PostgreSQL password must be URL-safe and at least 32 characters.")
if not re.fullmatch(r"postgres://authenticator:[A-Za-z0-9_-]{32,}@research-db:5432/research",
                    api.get("PGRST_DB_URI", "")):
    raise SystemExit("ERROR: local PostgREST requires its dedicated URL-safe authenticator password.")
env = services["research-reporting"]["environment"]
for key in ("GITHUB_TOKEN", "GITHUB_REPOSITORY", "TELEGRAM_BOT_TOKEN", "TELEGRAM_CHAT_IDS"):
    if not env.get(key) or env[key].strip() == "@bws":
        raise SystemExit("ERROR: local research reporter notification credentials are incomplete.")
print("|".join((backend, project, volume)))
'
)
research_backend=${runtime_config%%|*}
runtime_config=${runtime_config#*|}
compose_project=${runtime_config%%|*}
control_volume=${runtime_config#*|}
export RESEARCH_STORAGE_BACKEND="$research_backend"

# Check before stopping even a legacy agent. An unavailable/stale approval must
# not interrupt protective execution. Old installations without either artifact
# remain compatible; a partial installation is an error, not an inactive state.
if [ -e approved_strategy.json ] || [ -e approved_strategy.env ] || [ -e .approved_strategy_activated.json ]; then
    python3 scripts/validate_calibration_deployment.py
fi

agent_image=ghcr.io/arnabbiswas1510/ai-trading-bot-execution-agent:latest
# The old image already has Python. Bind only these shipped stdlib modules, not
# the checkout/.env, so maintenance works before the upgraded image is pulled.
for module in gateway_control.py manual_orders.py trading_control.py; do
    test -f "$module" || {
        echo "ERROR: missing versioned gateway helper $module; no containers changed." >&2
        exit 1
    }
done
if ! docker image inspect "$agent_image" >/dev/null 2>&1; then
    if [ "$action" = restart ]; then
        echo "ERROR: installed control-helper image is unavailable; no services started." >&2
        exit 1
    fi
    docker compose pull execution-agent
fi
gateway_control() {
    control_action=$1
    case "$1" in
        bootstrap-connected|bootstrap-disconnected|quiesced|stop-fence)
            set -- -u -c '
import sys
sys.path.insert(0, sys.argv[1])
import gateway_control, manual_orders
manual_orders.initialize()
def acknowledged():
    row = gateway_control.read()
    if row["desired_connected"] or not row["maintenance"]:
        raise SystemExit("ERROR: disconnect maintenance fence changed; refusing to stop broker services.")
    current_instance = row.get("agent_instance")
    return bool(row["agent_quiesced_revision"] == row["revision"] and current_instance
                and row.get("agent_quiesced_instance") == current_instance)
if sys.argv[2] == "quiesced":
    print("quiesced" if acknowledged() else "waiting")
elif sys.argv[2] == "stop-fence":
    import json, select
    with manual_orders.operation():
        print(json.dumps({"acknowledged": acknowledged()}), flush=True)
        # Host Docker commands run while registration/toggles are locked out.
        # EOF, or a bounded watchdog, also releases the lock if the host dies.
        if not select.select([sys.stdin], [], [], 240)[0]:
            raise SystemExit("ERROR: disconnect stop fence expired.")
        if sys.stdin.readline().strip() != "release":
            raise SystemExit("ERROR: disconnect stop fence was interrupted.")
else:
    with manual_orders.operation():
        gateway_control.adopt_initial_state(sys.argv[2] == "bootstrap-connected")
' /control-tools "$1"
            ;;
        *) set -- /control-tools/gateway_control.py "$@" ;;
    esac
    set -- docker run --rm -i --pull never --network none --read-only --cap-drop ALL \
        --security-opt no-new-privileges:true --entrypoint python \
        -e TRADING_CONTROL_PATH=/app/control/trading-control.sqlite3 \
        -v "$control_volume:/app/control" \
        -v "$PWD/gateway_control.py:/control-tools/gateway_control.py:ro" \
        -v "$PWD/manual_orders.py:/control-tools/manual_orders.py:ro" \
        -v "$PWD/trading_control.py:/control-tools/trading_control.py:ro" \
        "$agent_image" "$@"
    if [ "$control_action" != stop-fence ]; then
        "$@"
        return
    fi
    # The helper owns only the control volume, never the Docker socket. The host
    # holds its stdin open while executing fixed Docker operations under its lock.
    python3 - "$compose_project" "$@" <<'PY'
import json
import selectors
import subprocess
import sys

project = sys.argv[1]
helper = subprocess.Popen(sys.argv[2:], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
result = 1
try:
    with selectors.DefaultSelector() as ready:
        ready.register(helper.stdout, selectors.EVENT_READ)
        if not ready.select(20):
            raise RuntimeError("Could not acquire the disconnect stop fence.")
    line = helper.stdout.readline()
    if not line:
        result = helper.wait(timeout=10) or 1
        raise RuntimeError("Disconnect stop fence did not acknowledge readiness.")
    acknowledgment = json.loads(line)
    if type(acknowledgment.get("acknowledged")) is not bool:
        raise RuntimeError("Invalid disconnect stop acknowledgment.")
    present = subprocess.run(
        ["docker", "container", "ls", "-a", "--filter", "name=^/execution-agent$", "--format", "{{.ID}}"],
        check=True, capture_output=True, text=True, timeout=15).stdout.strip()
    if present:
        inspected = subprocess.run(
            ["docker", "inspect", "execution-agent", "--format", "{{json .}}"],
            check=True, capture_output=True, text=True, timeout=15)
        container = json.loads(inspected.stdout)
        labels = container["Config"].get("Labels") or {}
        if (labels.get("com.docker.compose.project") != project
                or labels.get("com.docker.compose.service") != "execution-agent"):
            raise RuntimeError("Executor identity changed before disconnect.")
        running = container["State"]["Running"]
        if type(running) is not bool or (running and not acknowledgment["acknowledged"]):
            raise RuntimeError("Executor acknowledgment changed before disconnect; broker services were not stopped.")
    subprocess.run(
        ["docker", "compose", "stop", "execution-agent", "intraday-observer", "ib-gateway"],
        check=True, timeout=180)
    result = 0
except subprocess.CalledProcessError as exc:
    result = exc.returncode or 1
    print("ERROR: disconnect Docker operation failed.", file=sys.stderr)
except (RuntimeError, ValueError, KeyError, TypeError, OSError, subprocess.TimeoutExpired) as exc:
    print("ERROR: " + str(exc), file=sys.stderr)
finally:
    try:
        helper.stdin.write("release\n")
        helper.stdin.close()
        if helper.wait(timeout=15):
            result = result or 1
    except (BrokenPipeError, OSError, subprocess.TimeoutExpired):
        result = result or 1
        helper.terminate()
        try:
            helper.wait(timeout=5)
        except subprocess.TimeoutExpired:
            helper.kill()
            helper.wait()
    helper.stdout.close()
raise SystemExit(result)
PY
}
container_state() {
    present=$(docker container ls -a --filter "name=^/$1$" --format '{{.ID}}')
    if [ -z "$present" ]; then
        echo missing
        return
    fi
    docker inspect "$1" --format '{{json .}}' | python3 -c '
import json, sys
container = json.load(sys.stdin)
labels = container["Config"].get("Labels") or {}
if (labels.get("com.docker.compose.project") != sys.argv[1]
        or labels.get("com.docker.compose.service") != sys.argv[2]):
    raise SystemExit("ERROR: refusing to control a container from another Compose project/service.")
running = container["State"]["Running"]
if type(running) is not bool:
    raise SystemExit("ERROR: Docker did not report a valid running state.")
print("running" if running else "stopped")
' "$compose_project" "$1"
}
gateway_state=$(container_state ib-gateway)
agent_state=$(container_state execution-agent)
observer_state=$(container_state intraday-observer)

maintenance_active=0
cleanup() {
    result=$?
    trap - EXIT HUP INT TERM
    if [ "$maintenance_active" = 1 ]; then
        # Clearing maintenance never modifies saved connection or entry intent.
        # If SQLite/Docker is unavailable the durable marker remains fail-closed.
        gateway_control maintenance-off || result=1
    fi
    exit "$result"
}
trap cleanup EXIT
trap 'exit 129' HUP
trap 'exit 130' INT
trap 'exit 143' TERM
initial=disconnected
[ "$gateway_state" != running ] || initial=connected
gateway_control maintenance-on
maintenance_active=1
gateway_control bootstrap-"$initial"
if [ "$action" = restart ]; then
    # The operator's disconnect lasts until Connect or the scheduled morning restart.
    gateway_control morning-reconnect
fi
desired=$(gateway_control desired)
case "$desired" in
    connected|disconnected) ;;
    *) echo "ERROR: invalid gateway intent; no broker services started." >&2; exit 1 ;;
esac

pin_restart_policies() {
    # Update policy without recreating the incumbent gateway or losing its login.
    for service in ib-gateway execution-agent intraday-observer; do
        case "$service" in
            ib-gateway) state=$gateway_state ;;
            execution-agent) state=$agent_state ;;
            intraday-observer) state=$observer_state ;;
        esac
        [ "$state" = missing ] || docker update --restart=no "$service"
    done
}
wait_for_executor_quiescence() {
    deadline=$(($(date +%s) + 120))
    while [ "$(date +%s)" -lt "$deadline" ]; do
        state=$(container_state execution-agent)
        [ "$state" = running ] || return 0
        acknowledged=$(gateway_control quiesced)
        case "$acknowledged" in
            quiesced) return 0 ;;
            waiting) ;;
            *) echo "ERROR: invalid executor quiescence state; broker services were not stopped." >&2; return 1 ;;
        esac
        sleep 2
    done
    echo "ERROR: executor did not acknowledge disconnect within 120s; broker services were not stopped." >&2
    return 1
}
if [ "$desired" = disconnected ]; then
    # Honor OFF even if a later pull/probe fails or an older controller is absent.
    pin_restart_policies
    # Maintenance pauses the controller, not an in-flight broker operation.
    # Never terminate the writer until it reports its matching safe boundary.
    wait_for_executor_quiescence
    gateway_control stop-fence
fi

# Only the first transition from an ungated image needs stop-before-pull.
# A failed pull must preserve an already gated agent's protective execution.
# Listing first distinguishes a missing container from a Docker daemon failure.
if [ "$agent_state" != missing ]; then
    guarded=$(docker inspect execution-agent --format '{{index .Config.Labels "io.ai-trading-bot.live-entry-gate"}}')
    if [ "$guarded" != "1" ]; then
        echo "=== Stopping legacy ungated execution agent before transition ==="
        docker compose stop execution-agent
    fi
fi

set -- execution-agent intraday-observer shadow-worker calibration-worker trading-bot gateway-controller
if [ "$research_backend" = local ]; then
    set -- "$@" research-reporting
fi
echo "=== Compatibility runtime label: $mode; dashboard controls new live entries ==="
if [ "$action" = deploy ]; then
    docker compose pull "$@"
    if [ "$gateway_state" = missing ]; then
        docker compose pull ib-gateway
    fi
    if [ "$research_backend" = local ]; then
        docker compose pull research-db research-api
    fi
    # A newer image can change effective defaults even when the host .env did
    # not change. Check its isolated configuration before replacing services.
    if [ -e approved_strategy.json ] || [ -e approved_strategy.env ] || [ -e .approved_strategy_activated.json ]; then
        python3 scripts/validate_calibration_deployment.py
    fi
fi

# Refuse rollback to an image that predates the persistent entry-permission gate.
# Restart uses installed images only; it cannot accidentally launch a legacy agent.
guarded=$(docker image inspect "$agent_image" --format '{{index .Config.Labels "io.ai-trading-bot.live-entry-gate"}}')
if [ "$guarded" != "1" ]; then
    echo "ERROR: execution image lacks the live-entry gate; no services started." >&2
    exit 1
fi
gateway_capable=$(docker image inspect "$agent_image" --format '{{index .Config.Labels "io.ai-trading-bot.gateway-control"}}')
if [ "$gateway_capable" != "1" ]; then
    echo "ERROR: execution image lacks gateway control; no services started." >&2
    exit 1
fi

if [ "$research_backend" = local ]; then
    docker compose up -d --no-deps --pull never --wait --wait-timeout 120 research-db
    # Only the importer can write this private schema; a loose file on the host
    # cannot authorize switching consumers to an empty or different database.
    docker compose exec -T research-db psql -X -U postgres -d research -At \
        -v ON_ERROR_STOP=1 -c \
        "SELECT json_build_object('proof', row_to_json(p), 'identity',
          json_build_array(c.system_identifier::text, d.oid::text, current_database()))
         FROM research_migration_admin.import_proof p, pg_control_system() c, pg_database d
         WHERE p.singleton AND d.datname=current_database()" | python3 -c '
import hashlib, json, re, sys
try:
    data = json.load(sys.stdin)
    proof = data["proof"]
    identity = hashlib.sha256(json.dumps(data["identity"], sort_keys=True,
        separators=(",", ":"), ensure_ascii=False).encode()).hexdigest()
    valid = (proof.get("verified") is True and proof.get("target_identity") == identity
             and proof.get("source_identity") != identity
             and re.fullmatch("[a-f0-9]{64}", proof.get("manifest_sha256", "")))
except (ValueError, KeyError, TypeError):
    valid = False
if not valid:
    raise SystemExit("ERROR: verified import proof missing or belongs to another database; runtime not switched.")
'
    docker compose up -d --no-deps --pull never research-api
    # Query the restored settings through the real JWT/PostgREST route before
    # replacing any consumer. A running API container alone proves nothing.
    docker compose run --rm --no-deps --entrypoint python research-reporting -c '
import time
import httpx
from postgrest.exceptions import APIError
from research_storage import research_client
for attempt in range(6):
    try:
        client = research_client(timeout=10)
        rows = client.table("intraday_calibration_settings").select("id").eq("id", "default").execute().data
        if rows:
            break
    except (httpx.HTTPError, APIError, ValueError):
        pass
    if attempt == 5:
        raise SystemExit("ERROR: restored research settings are unavailable; runtime not switched.")
    time.sleep(5)
'
fi

# Re-read inside the maintenance fence before ANY broker startup. Ordinary deploy
# preserves OFF; --restart has explicitly requested the morning reconnect above.
desired=$(gateway_control desired)
if [ "$desired" = disconnected ]; then
    echo "=== IBKR disconnected by operator; staging broker clients STOPPED ==="
    # Preserve even a stopped incumbent gateway; adding immutable labels alone
    # must not recreate it. A first installation still needs a stopped gateway.
    docker compose create --no-recreate --pull never ib-gateway
    # create has no --no-deps option. up --no-start is its stopped equivalent,
    # with --no-deps preventing the executor dependency from recreating gateway.
    docker compose up --no-start --no-deps --pull never execution-agent intraday-observer
    set -- shadow-worker calibration-worker trading-bot gateway-controller
    if [ "$research_backend" = local ]; then
        set -- "$@" research-reporting
    fi
    docker compose up -d --no-deps --pull never "$@"
elif [ "$desired" = connected ]; then
    echo "=== Keeping the existing gateway (--no-recreate preserves its session) ==="
    docker compose up -d --no-deps --no-recreate ib-gateway
    if [ "$action" = restart ]; then
        docker compose restart ib-gateway
        docker compose up -d --no-deps --pull never --force-recreate "$@"
        pin_restart_policies
        sleep 45
        docker exec execution-agent python3 /app/restart_and_health_check.py
    else
        docker compose up -d --no-deps --pull never "$@"
        # Do not remove legacy crash/reboot recovery on a failed image pull or
        # preflight before the controller has been successfully installed.
        pin_restart_policies
    fi
else
    echo "ERROR: invalid gateway intent; no broker services started." >&2
    exit 1
fi

echo "=== Protection, independent research, gateway and dashboard status ==="
for container in execution-agent intraday-observer shadow-worker calibration-worker ib-gateway can-slim-trading-bot gateway-controller; do
    docker inspect "$container" --format '{{.Name}}: {{.State.Status}} (restarts: {{.RestartCount}})'
done
if [ "$research_backend" = local ]; then
    for container in research-db research-api research-reporting; do
        docker inspect "$container" --format '{{.Name}}: {{.State.Status}} (restarts: {{.RestartCount}})'
    done
fi
