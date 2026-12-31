"""Offline deployment contract; Docker is a recording executable, never a daemon."""
import json
import hashlib
import fcntl
import os
from pathlib import Path
import re
import shutil
import sqlite3
import subprocess
import sys
import uuid

import pytest


ROOT = Path(__file__).resolve().parents[1]
HELPER = ROOT / "scripts/deploy_runtime.sh"
WORKFLOW = ROOT / ".github/workflows/deploy_to_server.yml"


@pytest.fixture
def deployment():
    work = ROOT / f".deploy-test-{uuid.uuid4().hex}"
    work.mkdir()
    log = work / "docker.jsonl"
    docker = work / "docker"
    docker.write_text(
        f"#!{sys.executable}\n"
        "import fcntl, json, os, sqlite3, subprocess, sys\n"
        "from pathlib import Path\n"
        "args = sys.argv[1:]\n"
        "with open('.gateway-lifecycle.lock', 'a') as lock:\n"
        "    try: fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)\n"
        "    except BlockingIOError: pass\n"
        "    else: raise AssertionError('Lifecycle lost its host lock between commands')\n"
        "with open(os.environ['DOCKER_LOG'], 'a') as out:\n"
        "    out.write(json.dumps(args) + '\\n')\n"
        "if os.environ.get('FAIL_DOCKER_ACTION') in args:\n"
        "    sys.exit(42)\n"
        "if args == ['compose', 'stop', 'execution-agent', 'intraday-observer', 'ib-gateway']:\n"
        "    with Path(os.environ['TEST_CONTROL_PATH']).with_suffix('.operations.lock').open('a') as lock:\n"
        "        try: fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)\n"
        "        except BlockingIOError: pass\n"
        "        else: raise AssertionError('Executor stop was not fenced against process registration')\n"
        "if args[:2] == ['container', 'ls']:\n"
        "    name = args[args.index('--filter') + 1].split('/')[1].removesuffix('$')\n"
        "    state = os.environ['EXISTING_GATEWAY'] if name == 'ib-gateway' else os.environ['EXISTING_AGENT']\n"
        "    if state != 'missing': print('container-id')\n"
        "if args[:2] == ['compose', 'config']:\n"
        "    assert os.environ.get('COMPOSE_PROFILES') == 'local-research'\n"
        "    print(os.environ.get('TEST_COMPOSE_CONFIG', '{}'))\n"
        "if args[:3] == ['compose', 'exec', '-T']:\n"
        "    print(os.environ.get('TEST_IMPORT_PROOF', '{}'))\n"
        "if args[:2] == ['image', 'inspect']:\n"
        "    print(os.environ['IMAGE_GATEWAY'] if 'gateway-control' in args[-1] else os.environ['IMAGE_GATE'])\n"
        "elif args[:1] == ['inspect'] and args[-1] == '{{json .}}':\n"
        "    state = os.environ['EXISTING_GATEWAY'] if args[1] == 'ib-gateway' else os.environ['EXISTING_AGENT']\n"
        "    print(json.dumps({'Config': {'Labels': {'com.docker.compose.project': os.environ['CONTAINER_PROJECT'],\n"
        "        'com.docker.compose.service': args[1]}}, 'State': {'Running': state not in ('missing', 'stopped')}}))\n"
        "elif args[:2] == ['inspect', 'execution-agent'] and 'live-entry-gate' in args[-1]:\n"
        "    print('1' if os.environ['EXISTING_AGENT'] == 'guarded' else '<no value>')\n"
        "if args[0] == 'run':\n"
        "    if args[-1] == 'stop-fence' and os.environ.get('STALE_AT_STOP_FENCE') == '1':\n"
        "        with sqlite3.connect(os.environ['TEST_CONTROL_PATH']) as conn:\n"
        "            conn.execute(\"UPDATE gateway_control SET agent_instance='replacement-agent'\")\n"
        "    env = {**os.environ, 'TRADING_CONTROL_PATH': os.environ['TEST_CONTROL_PATH']}\n"
        "    image = 'ghcr.io/arnabbiswas1510/ai-trading-bot-execution-agent:latest'\n"
        "    command = [os.getcwd() + value[len('/control-tools'):] if value.startswith('/control-tools') else value\n"
        "        for value in args[args.index(image) + 1:]]\n"
        "    result = subprocess.run([sys.executable, *command], env=env)\n"
        "    sys.exit(result.returncode)\n"
    )
    docker.chmod(0o755)
    # Neither this file nor arbitrary shell embedded in it may be executed.
    (work / ".env").write_text("touch secret-env-was-executed\nTRADING_RUNTIME_MODE=live\n")

    (work / "sleep").write_text(
        f"#!{sys.executable}\nimport sys\nfrom pathlib import Path\n"
        "clock=Path('.clock'); now=int(clock.read_text()) if clock.exists() else 0\n"
        "clock.write_text(str(now+int(sys.argv[1])))\n")
    (work / "sleep").chmod(0o755)
    (work / "date").write_text(
        f"#!{sys.executable}\nfrom pathlib import Path\n"
        "clock=Path('.clock'); print(clock.read_text() if clock.exists() else '0')\n")
    (work / "date").chmod(0o755)
    (work / "scripts").mkdir()
    shutil.copy(HELPER, work / "scripts/deploy_runtime.sh")
    for module in ("gateway_control.py", "manual_orders.py", "trading_control.py"):
        shutil.copy(ROOT / module, work / module)

    def run(mode=None, fail=None, args=(), existing="guarded", image_gate="1", morning=False,
            research=None, receipt=False, local_config=None, dotenv_backend=None,
            desired=True, gateway="running", image_gateway="1", project="ai-trading-bot",
            locked=False, quiesced=True, stale_ack=False, stale_at_stop=False):
        env = os.environ.copy()
        env.pop("TRADING_RUNTIME_MODE", None)
        env.pop("FAIL_DOCKER_ACTION", None)
        env.pop("RESEARCH_STORAGE_BACKEND", None)
        env.update(PATH=f"{work}{os.pathsep}{env['PATH']}", DOCKER_LOG=str(log),
                   EXISTING_AGENT=existing, IMAGE_GATE=image_gate, PROJECT_DIR=str(work),
                   EXISTING_GATEWAY=gateway, IMAGE_GATEWAY=image_gateway,
                   CONTAINER_PROJECT=project, TEST_CONTROL_PATH=str(work / "control.sqlite3"),
                   STALE_AT_STOP_FENCE="1" if stale_at_stop else "0")
        if desired is not None:
            subprocess.run([sys.executable, "gateway_control.py", "desired"], cwd=work,
                           env={**env, "TRADING_CONTROL_PATH": env["TEST_CONTROL_PATH"]},
                           check=True, capture_output=True)
            with sqlite3.connect(env["TEST_CONTROL_PATH"]) as conn:
                conn.execute("UPDATE gateway_control SET desired_connected=?,revision=1,observed_revision=1",
                             (int(desired),))
                if desired is False and quiesced:
                    conn.execute("UPDATE gateway_control SET agent_quiesced_revision=revision,"
                                 "agent_instance='current-agent',agent_quiesced_instance=?",
                                 ("old-agent" if stale_ack else "current-agent",))
                conn.execute("UPDATE entry_control SET live_entries_enabled=1,revision=7")
        if mode is not None:
            env["TRADING_RUNTIME_MODE"] = mode
        if fail:
            env["FAIL_DOCKER_ACTION"] = fail
        if research is not None:
            env["RESEARCH_STORAGE_BACKEND"] = research
        if receipt:
            identity = ["123456", "16384", "research"]
            target = hashlib.sha256(json.dumps(identity, separators=(",", ":")).encode()).hexdigest()
            env["TEST_IMPORT_PROOF"] = json.dumps({
                "identity": identity,
                "proof": {"verified": True, "target_identity": target,
                          "source_identity": "source", "manifest_sha256": "f" * 64},
            })
        config = local_config if local_config is not None else {
            "services": {name: {"environment": {}} for name in [*SERVICES, "research-reporting"]},
        }
        config.update(name="ai-trading-bot", volumes={"trading-control": {"name": "ai-trading-bot_trading-control"}})
        config["services"]["gateway-controller"] = {
            "environment": {"GATEWAY_COMPOSE_PROJECT": "ai-trading-bot"}}
        env["TEST_COMPOSE_CONFIG"] = json.dumps(config)
        if dotenv_backend is not None:
            with (work / ".env").open("a") as out:
                out.write(f"RESEARCH_STORAGE_BACKEND={dotenv_backend}\n")
        with (work / ".gateway-lifecycle.lock").open("a") as lock:
            if locked:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            result = subprocess.run(
                ["sh", str(ROOT / "scripts/restart_6am.sh" if morning else HELPER), *args], cwd=work, env=env,
                text=True, capture_output=True, check=False,
            )
        calls = [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []
        assert not (work / "secret-env-was-executed").exists()
        if (work / "control.sqlite3").exists():
            with sqlite3.connect(work / "control.sqlite3") as conn:
                row = conn.execute("SELECT desired_connected,maintenance FROM gateway_control").fetchone()
                if desired is not None:
                    expected = True if (morning or "--restart" in args) and any(
                        call[-1] == "morning-reconnect" for call in calls) and fail != "morning-reconnect" else desired
                    assert row[0] == int(expected), "Lifecycle changed connection intent outside the scheduled reconnect"
                    assert conn.execute("SELECT * FROM entry_control").fetchone() == (1, 1, 7)
                if fail != "maintenance-off":
                    assert row[1] == 0, "Lifecycle leaked its maintenance fence"
        return result, calls

    try:
        yield run
    finally:
        shutil.rmtree(work)


SERVICES = ["execution-agent", "intraday-observer", "shadow-worker", "calibration-worker", "trading-bot"]
RUNTIME_SERVICES = [*SERVICES, "gateway-controller"]
GATEWAY = ["compose", "up", "-d", "--no-deps", "--no-recreate", "ib-gateway"]
CONFIG = ["compose", "config", "--format", "json"]


def lifecycle(calls):
    return [call for call in calls if call[0] != "run"]


def control_actions(calls):
    return [call[-1] for call in calls if call[0] == "run"]

def starts_broker(call):
    return (call[:2] == ["compose", "up"] and "--no-start" not in call
            and bool(set(call) & {"ib-gateway", "execution-agent", "intraday-observer"}))


@pytest.mark.parametrize("mode", [None, "", "observe", "live"])
def test_all_modes_keep_protection_and_research_running(deployment, mode):
    result, calls = deployment(mode)
    assert result.returncode == 0, result.stderr
    assert [call for call in calls if call[0] == "compose"] == [
        CONFIG,
        ["compose", "pull", *RUNTIME_SERVICES],
        GATEWAY,
        ["compose", "up", "-d", "--no-deps", "--pull", "never", *RUNTIME_SERVICES],
    ]
    assert "dashboard controls new live entries" in result.stdout


@pytest.mark.parametrize("mode", ["paper", "LIVE", " observe", "live; touch injected"])
def test_invalid_mode_does_not_touch_docker(deployment, mode):
    result, calls = deployment(mode)
    assert result.returncode == 2
    assert "no containers changed" in result.stderr
    assert calls == []


def test_unexpected_argument_does_not_silently_select_a_mode(deployment):
    result, calls = deployment(args=("live",))
    assert result.returncode == 2
    assert calls == []


def test_failed_image_pull_preserves_existing_protective_agent(deployment):
    result, calls = deployment(fail="pull")
    assert result.returncode == 42
    assert lifecycle(calls)[-1] == ["compose", "pull", *RUNTIME_SERVICES]
    assert control_actions(calls)[-1] == "maintenance-off"
    assert not any("stop" in call or "up" in call for call in calls)
    assert not any(call[0] == "update" for call in calls)


@pytest.mark.parametrize("mode", ["observe", "live"])
def test_first_transition_stops_ungated_agent_before_pull(deployment, mode):
    result, calls = deployment(mode, existing="legacy", fail="pull")
    assert result.returncode == 42
    assert lifecycle(calls)[-2:] == [["compose", "stop", "execution-agent"], ["compose", "pull", *RUNTIME_SERVICES]]


def test_legacy_stop_failure_prevents_pulling_or_starting_anything(deployment):
    result, calls = deployment(fail="stop", existing="legacy")
    assert result.returncode == 42
    assert lifecycle(calls)[-1] == ["compose", "stop", "execution-agent"]
    assert not any("pull" in call or "up" in call for call in calls)


def test_gateway_failure_does_not_start_execution_agent(deployment):
    result, calls = deployment(fail="up")
    assert result.returncode == 42
    assert lifecycle(calls)[-1] == GATEWAY
    assert not any("up" in call and "execution-agent" in call for call in calls)


def test_fresh_install_does_not_need_existing_agent(deployment):
    result, calls = deployment(existing="missing")
    assert result.returncode == 0
    assert not any("stop" in call for call in calls)
    assert ["compose", "up", "-d", "--no-deps", "--pull", "never", *RUNTIME_SERVICES] in calls


@pytest.mark.parametrize("args", [(), ("--restart",)])
def test_legacy_image_cannot_be_started_even_on_restart(deployment, args):
    result, calls = deployment(args=args, image_gate="")
    assert result.returncode == 1
    assert "lacks the live-entry gate" in result.stderr
    assert not any("up" in call or "restart" in call for call in calls)


def test_daemon_inspection_failure_never_assumes_agent_absent(deployment):
    result, calls = deployment(fail="ls")
    assert result.returncode == 42
    assert calls[0] == CONFIG and calls[-1][:2] == ["container", "ls"]
    assert not any("up" in call or "run" in call for call in calls)


@pytest.mark.parametrize("mode", ["observe", "live"])
def test_morning_restart_uses_shared_gate_and_local_images_without_control_writes(deployment, mode):
    result, calls = deployment(mode, morning=True)
    assert result.returncode == 0
    assert ["compose", "restart", "ib-gateway"] in calls
    assert ["compose", "up", "-d", "--no-deps", "--pull", "never", "--force-recreate", *RUNTIME_SERVICES] in calls
    assert not any(call[:2] == ["compose", "pull"] or call[0] == "cp" for call in calls)
    health = ["exec", "execution-agent", "python3", "/app/restart_and_health_check.py"]
    assert health in calls
    assert calls.index(health) < len(calls) - 1
    assert control_actions(calls)[-1] == "maintenance-off"


@pytest.mark.parametrize("failure", ["up", "exec"])
def test_morning_restart_propagates_lifecycle_and_health_failures(deployment, failure):
    result, calls = deployment(morning=True, fail=failure)
    assert result.returncode == 42
    if failure == "up":
        assert not any(call[0] == "exec" for call in calls)


@pytest.mark.parametrize("mode", ["observe", "live"])
def test_runtime_deploy_cannot_execute_order_operations_or_restart_gateway(deployment, mode):
    result, calls = deployment(mode)
    assert result.returncode == 0
    for call in calls:
        if call[0] in {"inspect", "container", "image", "run", "update"}:
            continue
        assert call[0] == "compose"
        operation = call[1]
        assert operation in {"config", "stop", "pull", "up"}
        if operation == "up":
            assert "--no-deps" in call
        if "ib-gateway" in call:
            assert call == GATEWAY


def test_disconnected_intent_is_preserved_by_ordinary_deployment(deployment):
    result, calls = deployment(desired=False, gateway="stopped")
    assert result.returncode == 0, result.stderr
    assert ["compose", "stop", "execution-agent", "intraday-observer", "ib-gateway"] in calls
    assert ["compose", "create", "--no-recreate", "--pull", "never", "ib-gateway"] in calls
    assert ["compose", "up", "--no-start", "--no-deps", "--pull", "never",
            "execution-agent", "intraday-observer"] in calls
    for call in calls:
        assert not starts_broker(call)
        assert call[:2] != ["compose", "restart"]
        assert call[0] != "exec"
    assert control_actions(calls) == [
        "maintenance-on", "bootstrap-disconnected", "desired", "quiesced",
        "stop-fence", "desired", "maintenance-off"]


def test_morning_restart_reconnects_after_operator_disconnect(deployment):
    result, calls = deployment(desired=False, gateway="stopped", morning=True)
    assert result.returncode == 0, result.stderr
    actions = control_actions(calls)
    assert actions.index("maintenance-on") < actions.index("morning-reconnect") < actions.index("desired")
    assert ["compose", "restart", "ib-gateway"] in calls
    assert ["compose", "up", "-d", "--no-deps", "--pull", "never", "--force-recreate", *RUNTIME_SERVICES] in calls
    assert ["exec", "execution-agent", "python3", "/app/restart_and_health_check.py"] in calls
    assert actions[-1] == "maintenance-off"
    assert "quiesced" not in actions


@pytest.mark.parametrize("gateway", ["stopped", "missing"])
def test_new_state_adopts_stopped_gateway_instead_of_legacy_default_on(deployment, gateway):
    result, calls = deployment(desired=None, gateway=gateway, existing="missing")
    assert result.returncode == 0, result.stderr
    assert "bootstrap-disconnected" in control_actions(calls)
    assert not any(starts_broker(call) for call in calls)
    assert ["compose", "create", "--no-recreate", "--pull", "never", "ib-gateway"] in calls
    assert ["compose", "up", "--no-start", "--no-deps", "--pull", "never",
            "execution-agent", "intraday-observer"] in calls


def test_new_state_preserves_running_gateway_without_recreation(deployment):
    result, calls = deployment(desired=None)
    assert result.returncode == 0, result.stderr
    assert GATEWAY in calls
    assert "bootstrap-connected" in control_actions(calls)
    assert ["update", "--restart=no", "ib-gateway"] in calls


def test_saved_off_wins_over_incumbent_running_gateway(deployment):
    result, calls = deployment(desired=False, gateway="running")
    assert result.returncode == 0, result.stderr
    assert GATEWAY not in calls
    assert "bootstrap-connected" in control_actions(calls)
    assert ["compose", "stop", "execution-agent", "intraday-observer", "ib-gateway"] in calls


def test_off_waits_for_safe_boundary_before_stopping_broker_writer(deployment):
    result, calls = deployment(desired=False)
    assert result.returncode == 0, result.stderr
    acknowledged = next(i for i, call in enumerate(calls) if call[-1] == "quiesced")
    stopped = calls.index(["compose", "stop", "execution-agent", "intraday-observer", "ib-gateway"])
    assert acknowledged < stopped


@pytest.mark.parametrize("stale_ack", [False, True])
def test_off_quiescence_timeout_never_kills_pending_writer(deployment, stale_ack):
    result, calls = deployment(desired=False, quiesced=stale_ack, stale_ack=stale_ack)
    assert result.returncode == 1
    assert "did not acknowledge disconnect" in result.stderr
    assert control_actions(calls).count("quiesced") == 60
    assert not any(call[:2] == ["compose", "stop"] for call in calls)
    assert not any(call[:2] in (["compose", "create"], ["compose", "up"]) for call in calls)
    assert control_actions(calls)[-1] == "maintenance-off"


def test_off_stopped_executor_needs_no_quiescence_ack(deployment):
    result, calls = deployment(desired=False, existing="stopped", quiesced=False)
    assert result.returncode == 0, result.stderr
    assert "quiesced" not in control_actions(calls)
    assert not any(starts_broker(call) for call in calls)


def test_external_restart_between_wait_and_stop_requires_new_process_ack(deployment):
    result, calls = deployment(desired=False, stale_at_stop=True)
    assert result.returncode == 1
    assert "acknowledgment changed before disconnect" in result.stderr
    assert not any(call[:2] == ["compose", "stop"] for call in calls)
    assert control_actions(calls)[-1] == "maintenance-off"


@pytest.mark.parametrize("fail", [
    "pull", "create", "up", "desired", "quiesced", "stop-fence", "bootstrap-disconnected",
])
def test_disconnected_failure_clears_maintenance_without_reconnecting(deployment, fail):
    result, calls = deployment(desired=False, gateway="stopped", fail=fail)
    assert result.returncode == 42
    assert control_actions(calls)[-1] == "maintenance-off"
    assert not any(starts_broker(call) for call in calls)


def test_failed_maintenance_clear_reports_error_not_success(deployment):
    result, calls = deployment(desired=False, fail="maintenance-off")
    assert result.returncode == 1
    assert control_actions(calls)[-1] == "maintenance-off"


def test_missing_gateway_capability_never_starts_services(deployment):
    result, calls = deployment(image_gateway="")
    assert result.returncode == 1
    assert "lacks gateway control" in result.stderr
    assert not any(call[:2] == ["compose", "up"] for call in calls)
    assert control_actions(calls)[-1] == "maintenance-off"


def test_foreign_project_container_is_not_modified(deployment):
    result, calls = deployment(project="unrelated-project")
    assert result.returncode != 0
    assert "another Compose project/service" in result.stderr
    assert not any(call[0] in {"run", "update"} or call[:2] == ["compose", "up"] for call in calls)


def test_overlapping_deploy_and_cron_do_not_touch_docker(deployment):
    result, calls = deployment(locked=True)
    assert result.returncode == 1
    assert "another gateway lifecycle operation" in result.stderr
    assert calls == []


def test_helpers_are_isolated_and_maintenance_brackets_all_lifecycle_writes(deployment):
    result, calls = deployment()
    assert result.returncode == 0, result.stderr
    helpers = [call for call in calls if call[0] == "run"]
    for call in helpers:
        assert call[call.index("--entrypoint") + 1] == "python"
        assert call[call.index("--network") + 1] == "none"
        assert "--read-only" in call and "--cap-drop" in call
        assert "no-new-privileges:true" in call
        assert "--env-file" not in call
        assert not any("docker.sock" in item or item.endswith("/.env") for item in call)
        mounts = [call[i + 1] for i, item in enumerate(call) if item == "-v"]
        assert len(mounts) == 4
        assert all(mount.endswith(":ro") for mount in mounts[1:])
    begin = next(i for i, call in enumerate(calls) if call[-1] == "maintenance-on")
    end = next(i for i, call in enumerate(calls) if call[-1] == "maintenance-off")
    for index, call in enumerate(calls):
        if call[0] == "update" or (call[0] == "compose" and call[1] in {"stop", "create", "up", "restart"}):
            assert begin < index < end
    assert control_actions(calls).count("desired") == 2


def test_workflow_ships_helper_and_passes_operator_mode_as_environment():
    text = WORKFLOW.read_text()
    source = re.search(r'^\s+source: "([^"]+)"', text, re.MULTILINE).group(1).split(",")
    assert "scripts/deploy_runtime.sh" in source
    assert "scripts/restart_6am.sh" in source
    assert {"gateway_control.py", "manual_orders.py", "trading_control.py"} <= set(source)
    assert "docker-compose.yml" in source
    assert "TRADING_RUNTIME_MODE: ${{ vars.TRADING_RUNTIME_MODE || 'observe' }}" in text
    assert "envs: TRADING_RUNTIME_MODE,EXPECTED" in text
    script = text.split("script: |", 1)[1]
    assert script.lstrip().startswith("set -eu\n")
    assert "sh scripts/deploy_runtime.sh" in script
    assert "${{" not in script
    assert "exit 0" not in script
    assert "/api/version" in script
    assert '[ "$SERVED" != "$EXPECTED" ]' in script
    commands = "\n".join(line for line in script.splitlines() if not line.lstrip().startswith("#"))
    assert not re.search(r"^\s*(?:sh\s+)?scripts/render_env", commands, re.MULTILINE)
    assert not re.search(r"^\s*(?:source|\.)\s+.*\.env", commands, re.MULTILINE)
    assert "docker compose" not in script


def test_images_cannot_ship_when_the_complete_screener_test_gate_fails():
    import yaml
    build = yaml.safe_load((ROOT / ".github/workflows/docker_build_push.yml").read_text())
    daily = yaml.safe_load((ROOT / ".github/workflows/daily_screener.yml").read_text())
    assert build["jobs"]["build-and-push"]["needs"] == "test"
    gate = build["jobs"]["test"]
    assert not gate.get("continue-on-error", False)
    assert gate["permissions"] == {"contents": "read"}
    test = next(step for step in gate["steps"] if "pytest" in step.get("run", ""))
    scheduled = next(step for step in daily["jobs"]["run-screeners"]["steps"]
                     if step["name"] == "Run Unit Tests")
    assert test["run"].strip() == scheduled["run"].strip()
    assert test["env"] == scheduled["env"]
    assert not test.get("continue-on-error", False)
    runtime = next(step for step in gate["steps"] if step.get("uses", "").startswith("actions/setup-python"))
    assert runtime["with"]["python-version"] == "3.10.22"
    scheduled_runtime = next(step for step in daily["jobs"]["run-screeners"]["steps"]
                             if step.get("uses", "").startswith("actions/setup-python"))
    assert scheduled_runtime["with"]["python-version"] == runtime["with"]["python-version"]
    assert "pytest==9.2.0" in (ROOT / "requirements-test.txt").read_text().splitlines()


def service_block(name):
    text = (ROOT / "docker-compose.yml").read_text()
    return re.search(
        rf"^  {name}:\n(.*?)(?=^  [a-z][\w-]*:|^networks:|\Z)", text, re.MULTILINE | re.DOTALL,
    ).group(1)


def test_compose_runs_protection_and_research_independent_of_runtime_label():
    for name in SERVICES:
        assert "profiles:" not in service_block(name)
    dashboard = service_block("trading-bot")
    assert "depends_on:" not in dashboard


def test_controller_is_the_only_socket_owner_and_broker_restarts_are_opt_in():
    controller = service_block("gateway-controller")
    assert 'command: ["python", "gateway_supervisor.py"]' in controller
    assert "network_mode: none" in controller
    assert "read_only: true" in controller
    assert "no-new-privileges:true" in controller
    assert "cap_drop:\n      - ALL" in controller
    assert "/var/run/docker.sock:/var/run/docker.sock" in controller
    assert "ports:" not in controller and "env_file:" not in controller
    assert "restart: unless-stopped" in controller
    assert "stop_grace_period: 200s" in controller
    assert "GATEWAY_COMPOSE_PROJECT=${COMPOSE_PROJECT_NAME:-ai-trading-bot}" in controller
    for name in ["ib-gateway", *SERVICES, "research-reporting"]:
        assert "docker.sock" not in service_block(name)
    for name in ("ib-gateway", "execution-agent", "intraday-observer", "gateway-controller"):
        block = service_block(name)
        assert 'com.centurylinklabs.watchtower.enable: "false"' in block
        assert 'autoheal: "false"' in block
        if name != "gateway-controller":
            assert 'restart: "no"' in block


def test_private_supabase_override_is_required_and_executor_only():
    binding = "SUPABASE_KEY=${INTRADAY_SUPABASE_KEY:?"
    assert binding in service_block("execution-agent")
    text = (ROOT / "docker-compose.yml").read_text()
    assert text.count(binding) == 1
    for name in ("trading-bot", "intraday-observer", "shadow-worker",
                 "calibration-worker", "research-reporting"):
        assert not re.search(r"^\s+- SUPABASE_KEY=", service_block(name), re.MULTILINE)


@pytest.fixture
def compose_config(tmp_path, monkeypatch):
    docker = shutil.which("docker")
    if not docker or subprocess.run([docker, "compose", "version"], capture_output=True).returncode:
        pytest.skip("Docker Compose CLI is not installed")
    shutil.copy(ROOT / "docker-compose.yml", tmp_path / "docker-compose.yml")
    for key in ("SUPABASE_KEY", "INTRADAY_SUPABASE_KEY", "COMPOSE_FILE",
                "COMPOSE_ENV_FILES", "COMPOSE_PROFILES", "COMPOSE_DISABLE_ENV_FILE"):
        monkeypatch.delenv(key, raising=False)

    def render(private_key, overlay_key=None):
        dotenv = "SUPABASE_KEY=ordinary-test-key\n"
        if private_key is not None:
            dotenv += f"INTRADAY_SUPABASE_KEY={private_key}\n"
        (tmp_path / ".env").write_text(dotenv)
        (tmp_path / "approved_strategy.env").write_text(
            "" if overlay_key is None else f"SUPABASE_KEY={overlay_key}\n")
        return subprocess.run(
            [docker, "compose", "--profile", "local-research", "config", "--format", "json"],
            cwd=tmp_path, text=True, capture_output=True, timeout=30,
        )

    return render


@pytest.mark.parametrize("overlay_key", [None, "overlay-test-key"])
def test_real_compose_maps_private_key_without_changing_other_clients(
        compose_config, monkeypatch, overlay_key):
    monkeypatch.setenv("SUPABASE_KEY", "unrelated-shell-test-key")
    result = compose_config("private-test-key", overlay_key)
    assert result.returncode == 0, result.stderr
    services = json.loads(result.stdout)["services"]
    assert services["execution-agent"]["environment"]["SUPABASE_KEY"] == "private-test-key"
    for name in ("trading-bot", "intraday-observer", "shadow-worker",
                 "calibration-worker", "research-reporting"):
        assert services[name]["environment"]["SUPABASE_KEY"] == (overlay_key or "ordinary-test-key")


@pytest.mark.parametrize("private_key", [None, ""])
def test_real_compose_rejects_missing_private_key_without_ordinary_key_fallback(
        compose_config, private_key):
    result = compose_config(private_key)
    assert result.returncode != 0
    assert "Set INTRADAY_SUPABASE_KEY in the host .env" in result.stderr
    assert "ordinary-test-key" not in result.stderr


def test_gateway_browser_port_targets_pinned_image_listener():
    gateway = service_block("ib-gateway")
    assert '"15800:5800"' in gateway
    assert '"15800:15800"' not in gateway
    assert '"4002:4000"' in gateway


def test_only_dashboard_execution_and_controller_share_persistent_fixed_control_path():
    for name in ("execution-agent", "trading-bot", "gateway-controller"):
        block = service_block(name)
        assert "trading-control:/app/control" in block
        assert "TRADING_CONTROL_PATH=/app/control/trading-control.sqlite3" in block
    for name in ("ib-gateway", "intraday-observer", "shadow-worker"):
        block = service_block(name)
        assert "trading-control:" not in block
        assert "TRADING_CONTROL_PATH" not in block
    assert "  trading-control:\n    driver: local" in (ROOT / "docker-compose.yml").read_text()


def test_capture_uses_host_settings_with_distinct_default_spools_and_client_ids():
    assert "INTRADAY_CAPTURE_ENABLED" not in service_block("execution-agent")
    observer = service_block("intraday-observer")
    assert "INTRADAY_CAPTURE_ENABLED" not in observer
    assert 'command: ["python", "research_entrypoint.py", "intraday-observer"]' in observer
    source = (ROOT / "intraday_observer.py").read_text()
    assert 'result.add_argument("--client-id", type=int, default=71)' in source
    assert 'DEFAULT_SPOOL = "/app/logs/intraday_observer.sqlite3"' in source
    config = (ROOT / "config.py").read_text()
    assert '"INTRADAY_CAPTURE_SPOOL", "/app/logs/intraday_capture.sqlite3"' in config
    assert "Path(args.spool).resolve() == Path(INTRADAY_CAPTURE_SPOOL).resolve()" in source


def test_execution_image_contains_control_and_healthcheck_dependencies():
    image = (ROOT / "Dockerfile.agent").read_text()
    assert 'LABEL io.ai-trading-bot.live-entry-gate="1"' in image
    assert "COPY trading_control.py restart_and_health_check.py ./" in image
    assert "ib-insync==" in image and "requests==" in image
    assert "python:3.12" in image


def test_shadow_worker_has_no_gateway_network_or_dependency():
    text = (ROOT / "docker-compose.yml").read_text()
    block = text.split("  shadow-worker:", 1)[1].split("  trading-bot:", 1)[0]
    assert "research_bridge" in block
    assert "trading_bridge" not in block
    assert "depends_on:" not in block
    assert "IB_GATEWAY" not in block
    assert "shadow-data:/app/shadow" in block


def local_configuration():
    env = {
        "RESEARCH_STORAGE_BACKEND": "local",
        "RESEARCH_DATABASE_URL": "http://research-api:3000",
        "RESEARCH_DATABASE_KEY": "test-jwt",
        "GITHUB_TOKEN": "test-token", "GITHUB_REPOSITORY": "owner/repo",
        "TELEGRAM_BOT_TOKEN": "test-token", "TELEGRAM_CHAT_IDS": "123",
    }
    services = {name: {"environment": dict(env)} for name in [*SERVICES, "research-reporting"]}
    services["research-db"] = {"environment": {"POSTGRES_PASSWORD": "p" * 32}}
    services["research-api"] = {"environment": {
        "PGRST_JWT_SECRET": "s" * 32,
        "PGRST_DB_URI": "postgres://authenticator:" + "a" * 32 + "@research-db:5432/research",
    }}
    return {"services": services}


def test_local_backend_requires_verified_import_before_replacing_consumers(deployment):
    result, calls = deployment(research="local", local_config=local_configuration())
    assert result.returncode == 1
    assert "verified import proof missing" in result.stderr
    assert not any("up" in call and "execution-agent" in call for call in calls)
    assert not any("up" in call and "research-reporting" in call for call in calls)


def test_local_backend_validates_credentials_before_changing_runtime(deployment):
    config = local_configuration()
    config["services"]["trading-bot"]["environment"]["RESEARCH_DATABASE_KEY"] = ""
    result, calls = deployment(research="local", receipt=True, local_config=config)
    assert result.returncode != 0
    assert "credentials are incomplete" in result.stderr
    assert calls == [["compose", "config", "--format", "json"]]


def test_local_backend_starts_database_checks_restore_then_starts_consumers(deployment):
    result, calls = deployment(research="local", receipt=True, local_config=local_configuration())
    assert result.returncode == 0, result.stderr
    start = ["compose", "up", "-d", "--no-deps", "--pull", "never", *RUNTIME_SERVICES, "research-reporting"]
    db = ["compose", "up", "-d", "--no-deps", "--pull", "never", "--wait",
          "--wait-timeout", "120", "research-db"]
    assert calls.index(db) < calls.index(start)
    probe = next(call for call in calls if call[:2] == ["compose", "run"])
    assert calls.index(probe) < calls.index(start)
    assert "intraday_calibration_settings" in probe[-1]
    assert not any("stop" in call for call in calls)


def test_local_restore_probe_failure_does_not_replace_consumers(deployment):
    result, calls = deployment(research="local", receipt=True,
                               local_config=local_configuration(), fail="run")
    assert result.returncode == 42
    assert not any("up" in call and "execution-agent" in call for call in calls)


@pytest.mark.parametrize("kind", ["transport", "api", "configuration", "unexpected"])
def test_readiness_retries_only_expected_errors(monkeypatch, kind):
    import httpx
    import research_storage
    import time
    from postgrest.exceptions import APIError
    from unittest.mock import Mock

    errors = {
        "transport": httpx.ConnectError("private transport detail"),
        "api": APIError({"code": "PGRST205", "message": "private response",
                         "details": "", "hint": ""}),
        "configuration": ValueError("private configuration"),
        "unexpected": RuntimeError("unexpected programming failure"),
    }
    factory = Mock(side_effect=errors[kind])
    sleep = Mock()
    monkeypatch.setattr(research_storage, "research_client", factory)
    monkeypatch.setattr(time, "sleep", sleep)
    code = re.search(
        r"docker compose run --rm --no-deps --entrypoint python research-reporting -c '\n(.*?)\n'",
        HELPER.read_text(), re.DOTALL,
    ).group(1)
    if kind == "unexpected":
        with pytest.raises(RuntimeError, match="unexpected programming failure"):
            exec(code, {})
        assert factory.call_count == 1
        sleep.assert_not_called()
    else:
        with pytest.raises(SystemExit, match="restored research settings are unavailable"):
            exec(code, {})
        assert factory.call_count == 6
        assert sleep.call_count == 5


def test_local_storage_and_reporter_are_opt_in_without_exposed_database_ports():
    for name in ("research-db", "research-api", "research-reporting"):
        block = service_block(name)
        assert 'profiles: ["local-research"]' in block
        assert "ports:" not in block
    assert "research_database" in service_block("research-db")
    assert "research_bridge" not in service_block("research-db")
    assert "postgres://authenticator:" in service_block("research-api")
    assert "PGRST_DB_ANON_ROLE: anon" in service_block("research-api")
    assert "RESEARCH_API_PASSWORD" in service_block("research-api")
    assert "${RESEARCH_DATA_DIR:-/home/pom/docker/ai-trading-bot/research-data}/postgres" in service_block("research-db")
    for name in ("execution-agent", "intraday-observer", "trading-bot"):
        assert "research_bridge" in service_block(name)


@pytest.mark.parametrize(("shell", "effective"), [("supabase", "local"), ("local", "supabase")])
def test_shell_cannot_bypass_effective_backend_readiness(deployment, shell, effective):
    config = local_configuration()
    for name in [*SERVICES, "research-reporting"]:
        config["services"][name]["environment"]["RESEARCH_STORAGE_BACKEND"] = effective
    result, calls = deployment(research=shell, local_config=config)
    assert result.returncode != 0
    assert "shell and effective Compose" in result.stderr
    assert calls == [CONFIG]


@pytest.mark.parametrize("invalid", ["", "LOCAL", "other"])
def test_invalid_effective_backend_never_changes_containers(deployment, invalid):
    config = local_configuration()
    for name in [*SERVICES, "research-reporting"]:
        config["services"][name]["environment"]["RESEARCH_STORAGE_BACKEND"] = invalid
    result, calls = deployment(local_config=config)
    assert result.returncode != 0
    assert "effective research consumer backends disagree or are invalid" in result.stderr
    assert calls == [CONFIG]


@pytest.mark.parametrize("service", [*SERVICES, "research-reporting"])
def test_one_consumer_cannot_choose_a_different_backend(deployment, service):
    config = local_configuration()
    config["services"][service]["environment"]["RESEARCH_STORAGE_BACKEND"] = "supabase"
    result, calls = deployment(local_config=config)
    assert result.returncode != 0
    assert "effective research consumer backends disagree" in result.stderr
    assert calls == [CONFIG]


@pytest.mark.parametrize(("declared", "effective"), [("supabase", "local"), ("local", "supabase")])
def test_strategy_overlay_cannot_silently_override_operator_backend(deployment, declared, effective):
    config = local_configuration()
    for name in [*SERVICES, "research-reporting"]:
        config["services"][name]["environment"]["RESEARCH_STORAGE_BACKEND"] = effective
    result, calls = deployment(local_config=config, dotenv_backend=declared)
    assert result.returncode != 0
    assert ".env and effective Compose" in result.stderr
    assert calls == [CONFIG]


@pytest.mark.parametrize(("dotenv", "shell", "overlay"), [
    ("local", "supabase", None),
    ("supabase", "local", None),
    ("local", None, "supabase"),
    ("supabase", None, "local"),
    ("local", "local", "supabase"),
    ("supabase", "supabase", "local"),
])
def test_real_compose_precedence_is_checked_before_lifecycle_commands(
        tmp_path, dotenv, shell, overlay):
    real_docker = shutil.which("docker")
    if not real_docker:
        pytest.skip("Docker Compose CLI is not installed")
    version = subprocess.run([real_docker, "compose", "version"], capture_output=True)
    if version.returncode:
        pytest.skip("Docker Compose plugin is not installed")
    shutil.copy(ROOT / "docker-compose.yml", tmp_path / "docker-compose.yml")
    (tmp_path / ".env").write_text(
        f"RESEARCH_STORAGE_BACKEND={dotenv}\nINTRADAY_SUPABASE_KEY=private-test-key\n")
    (tmp_path / "approved_strategy.env").write_text(
        "" if overlay is None else f"RESEARCH_STORAGE_BACKEND={overlay}\n")
    shim = tmp_path / "docker"
    log = tmp_path / "calls.jsonl"
    shim.write_text(
        f"#!{sys.executable}\n"
        "import json, os, sys\n"
        f"with open({str(log)!r}, 'a') as stream: stream.write(json.dumps(sys.argv[1:]) + '\\n')\n"
        "if sys.argv[1:3] != ['compose', 'config']: raise SystemExit(73)\n"
        f"os.execv({real_docker!r}, [{real_docker!r}, *sys.argv[1:]])\n")
    shim.chmod(0o755)
    env = dict(os.environ, PATH=f"{tmp_path}{os.pathsep}{os.environ['PATH']}")
    for key in ("RESEARCH_STORAGE_BACKEND", "INTRADAY_SUPABASE_KEY",
                "COMPOSE_FILE", "COMPOSE_ENV_FILES", "COMPOSE_PROFILES"):
        env.pop(key, None)
    if shell is not None:
        env["RESEARCH_STORAGE_BACKEND"] = shell
    result = subprocess.run(["sh", str(HELPER)], cwd=tmp_path, env=env,
                            text=True, capture_output=True, timeout=30)
    assert result.returncode not in (0, 73), result.stderr
    assert "research backend disagree" in result.stderr
    assert [json.loads(line) for line in log.read_text().splitlines()] == [CONFIG]
