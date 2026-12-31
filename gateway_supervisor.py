"""Local Docker lifecycle controller, with no network or brokerage client.

The raw Docker socket is host-root-equivalent authority. The fixed application
allowlist prevents accidental operations; it is NOT a privilege sandbox.
"""
import argparse
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime
import fcntl
import http.client
import json
import logging
import os
from pathlib import Path
import re
import signal
import socket
import threading
import time

import gateway_control as control
import manual_orders as orders


SERVICES = {
    "ib-gateway": "ib-gateway",
    "execution-agent": "execution-agent",
    "intraday-observer": "intraday-observer",
}
STOP_SECONDS = {"ib-gateway": 30, "execution-agent": 30, "intraday-observer": 90}
POLL_SECONDS = 2
HEARTBEAT_SECONDS = 3
QUIESCE_SECONDS = 120
LOGIN_SECONDS = 300
log = logging.getLogger(__name__)


class DockerError(RuntimeError):
    """Contains only a locally constructed, operator-safe diagnostic."""


class StateChanged(RuntimeError):
    pass


@dataclass(frozen=True)
class Container:
    name: str
    id: str
    running: bool
    state: str
    restart_policy: str
    health: str | None = None
    started_at: float = 0
    watchtower_excluded: bool = False

    @property
    def stopped(self):
        return not self.running and self.state in {"created", "exited", "dead"}

    def public(self):
        return {"running": self.running, "state": self.state, "health": self.health,
                "watchtower_excluded": self.watchtower_excluded}


class _UnixHTTP(http.client.HTTPConnection):
    def __init__(self, path, timeout):
        super().__init__("localhost", timeout=timeout)
        self.path = path

    def connect(self):
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.settimeout(self.timeout)
        self.sock.connect(self.path)


class Docker:
    """Only inspect/start/stop and the fixed restart-policy update are exposed."""

    def __init__(self, project=None, socket_path="/var/run/docker.sock"):
        self.project = project or os.environ.get("GATEWAY_COMPOSE_PROJECT", "ai-trading-bot")
        if not re.fullmatch(r"[a-z0-9][a-z0-9_-]*", self.project):
            raise DockerError("Invalid configured Compose project; operator deployment required.")
        self.socket_path = socket_path

    @staticmethod
    def _name(name):
        if name not in SERVICES:
            raise DockerError("Container is not in the controller allowlist.")
        return name

    def _request(self, method, path, *, expected, timeout=5, body=None):
        client = _UnixHTTP(self.socket_path, timeout)

        def abort():
            sock = client.sock
            if sock is not None:
                try:
                    sock.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass

        deadline = threading.Timer(timeout, abort)
        deadline.daemon = True
        deadline.start()
        try:
            client.request(method, path, body=None if body is None else json.dumps(body),
                           headers={"Content-Type": "application/json"})
            response = client.getresponse()
            if response.status == 404:
                raise DockerError("Required container is missing; operator deployment required.")
            if response.status not in expected:
                raise DockerError(f"Docker lifecycle request failed (HTTP {response.status}); "
                                  "check the local daemon and deployment.")
            data = response.read(2_000_001)
            if len(data) > 2_000_000:
                raise DockerError("Docker response exceeded the controller limit.")
            return json.loads(data) if data else None
        except DockerError:
            raise
        except (OSError, http.client.HTTPException, ValueError):
            raise DockerError("Docker socket unavailable, timed out, or returned an invalid response.") from None
        finally:
            deadline.cancel()
            client.close()

    def inspect(self, name):
        name = self._name(name)
        data = self._request("GET", f"/containers/{name}/json", expected={200})
        try:
            labels = data["Config"]["Labels"]
            identifier = data["Id"]
            if (data["Name"] != "/" + name
                    or labels["com.docker.compose.service"] != SERVICES[name]
                    or labels["com.docker.compose.project"] != self.project
                    or not isinstance(identifier, str)
                    or not re.fullmatch(r"[0-9a-f]{64}", identifier)):
                raise DockerError("Container identity or Compose labels do not match; operator deployment required.")
            state = data["State"]
            running = state["Running"]
            status = state["Status"]
            policy = data["HostConfig"]["RestartPolicy"]["Name"]
            health = state.get("Health", {}).get("Status")
            started = state["StartedAt"]
            started_at = 0 if started == "0001-01-01T00:00:00Z" else datetime.fromisoformat(
                started.replace("Z", "+00:00")).timestamp()
            if (type(running) is not bool
                    or status not in {"created", "running", "paused", "restarting", "removing", "exited", "dead"}
                    or policy not in {"no", "always", "unless-stopped", "on-failure"}
                    or health not in {None, "starting", "healthy", "unhealthy"}
                    or (status == "running" and not running)):
                raise DockerError("Docker returned an invalid container status.")
            return Container(name, identifier, running, status, policy, health, started_at,
                             labels.get("com.centurylinklabs.watchtower.enable") == "false")
        except (KeyError, TypeError, AttributeError, ValueError, OverflowError):
            raise DockerError("Docker returned incomplete container identity or status.") from None

    def _checked(self, container):
        current = self.inspect(container.name)
        if current.id != container.id:
            raise DockerError("A controlled container was replaced; operator deployment required.")
        return current

    def _change(self, container, action):
        current = self._checked(container)
        if current.started_at != container.started_at:
            raise DockerError("A controlled process restarted; lifecycle state must be rechecked before acting.")
        if action == "update":
            self._request("POST", f"/containers/{current.id}/update", expected={200},
                          body={"RestartPolicy": {"Name": "no", "MaximumRetryCount": 0}})
        elif action == "start":
            self._request("POST", f"/containers/{current.id}/start", expected={204, 304})
        elif action == "stop":
            seconds = STOP_SECONDS[current.name]
            self._request("POST", f"/containers/{current.id}/stop?t={seconds}",
                          expected={204, 304}, timeout=seconds + 10)
        else:
            raise DockerError("Unsupported lifecycle operation.")
        result = self._checked(container)
        if action == "update" and result.restart_policy != "no":
            raise DockerError("Docker did not disable container restart; operator deployment required.")
        if action == "stop" and not result.stopped:
            raise DockerError("Docker did not confirm the container stopped.")
        if action == "start" and not result.running:
            raise DockerError("Docker did not confirm the container started.")
        return result

    def disable_restart(self, container):
        return self._change(container, "update")

    def start(self, container):
        return self._change(container, "start")

    def stop(self, container):
        return self._change(container, "stop")


@contextmanager
def singleton(path):
    """Keep the inode in place: unlinking a live flock permits two controllers."""
    with Path(path).with_suffix(".gateway-supervisor.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise RuntimeError("Another gateway controller owns this control directory.") from None
        try:
            yield
        finally:
            fcntl.flock(lock, fcntl.LOCK_UN)


class Supervisor:
    def __init__(self, docker, *, monotonic=time.monotonic):
        self.docker = docker
        self.monotonic = monotonic
        self.wait_key = None
        self.wait_since = None
        self.containers = {}
        self.bootstrap_adopted = False
        self.warned_watchtower = set()

    @staticmethod
    def _current(expected):
        row = control.read()
        if (row["maintenance"] or row["revision"] != expected["revision"]
                or row["desired_connected"] != expected["desired_connected"]):
            raise StateChanged()
        return row

    def _observe(self, row):
        row.update(self._current(row))
        gateway = self.docker.inspect("ib-gateway")
        if row["revision"] == 0 and row["observed_revision"] == -1:
            with orders.operation():
                row.update(self._current(row))
                if row["observed_revision"] == -1:
                    control.adopt_initial_state(gateway.running)
                    self.bootstrap_adopted = True
                    row.update(control.read())
        observed = {"ib-gateway": gateway}
        for name in ("execution-agent", "intraday-observer"):
            observed[name] = self.docker.inspect(name)
        with orders.operation():
            row.update(self._current(row))
            self.containers = observed
            missing = {name for name, item in self.containers.items() if not item.watchtower_excluded}
            if missing - self.warned_watchtower:
                log.warning("%s", self._watchtower_warning())
            self.warned_watchtower = missing
        return row

    def _watchtower_warning(self):
        missing = [name for name, item in self.containers.items() if not item.watchtower_excluded]
        if not missing:
            return ""
        return ("Watchtower exclusion label is missing on " + ", ".join(missing)
                + "; arrange operator-controlled recreation during maintenance. "
                "The controller cannot change labels or prevent external container replacement.")

    def _publish(self, row, phase, detail, **kwargs):
        with orders.operation():
            self._current(row)
            warning = self._watchtower_warning()
            if warning:
                detail += " " + warning
            return control.report(row["revision"], phase, detail,
                                  {name: value.public() for name, value in self.containers.items()},
                                  **kwargs)

    @staticmethod
    def _quiesced(row):
        instance = row.get("agent_instance")
        return (bool(instance) and instance == row.get("agent_quiesced_instance")
                and row["agent_quiesced_revision"] >= 0)

    def _action(self, row, name, action):
        with orders.operation():
            current = self._current(row)
            container = self.containers[name]
            if action == "stop" and name == "execution-agent":
                acknowledged = current["agent_quiesced_revision"]
                if (not self._quiesced(current)
                        or (not current["desired_connected"] and acknowledged != current["revision"])):
                    raise StateChanged()
            if action == "start" and name in {"ib-gateway", "execution-agent"}:
                # Fence stale readiness BEFORE starting a process, not after its
                # first valid heartbeat. This also invalidates an old IB session.
                control.report(row["revision"], "CONNECTING", "Waiting for fresh broker and executor readiness.",
                               executor_started_at=time.time())
            self.containers[name] = getattr(self.docker, action)(container)

    def _expired(self, row, kind, timeout):
        key = (row["revision"], kind)
        if self.wait_key != key:
            self.wait_key, self.wait_since = key, self.monotonic()
            # First adoption has no operator request timestamp. An existing
            # executor's old start time must not consume its new readiness wait.
            if row["requested_at"] > 0 and row["phase"] in {"CONNECTING", "DISCONNECTING", "ERROR"}:
                since = row["requested_at"]
                if kind == "login":
                    since = max(since, row["executor_started_at"])
                if since:
                    self.wait_since -= max(0, time.time() - since)
        return self.monotonic() - self.wait_since >= timeout

    def _disconnect(self, row):
        executor = self.containers["execution-agent"]
        if not executor.stopped and (not self._quiesced(row)
                                     or row["agent_quiesced_revision"] != row["revision"]):
            expired = self._expired(row, "quiesce", QUIESCE_SECONDS)
            self._publish(row, "ERROR" if expired else "DISCONNECTING",
                          "Executor has not acknowledged a safe boundary; nothing will be killed. "
                          "Connection intent remains OFF; resolve the in-flight operation and retry."
                          if expired else
                          "Waiting for the executor to finish writes and acknowledge disconnection; no orders are cancelled.")
            return
        if any(not item.stopped for item in self.containers.values()):
            self._publish(row, "DISCONNECTING",
                          "Stopping local broker clients and gateway; broker-held orders are untouched.")
        for name in ("execution-agent", "intraday-observer", "ib-gateway"):
            if not self.containers[name].stopped:
                self._action(row, name, "stop")
        row = self._observe(row)
        if any(not item.stopped for item in self.containers.values()):
            raise DockerError("Shutdown is incomplete; connection intent remains OFF.")
        self._publish(row, "DISCONNECTED",
                      "IBKR disconnected. Local monitoring is paused; broker-held orders are "
                      "not cancelled by this control; review IBKR order status.")
        self.wait_key = None

    def _connect(self, row):
        # An OFF-acknowledging process parks forever. ON retries must create a
        # fresh process rather than trust Docker's 'running' bit.
        executor = self.containers["execution-agent"]
        if self._quiesced(row) and executor.running:
            self._action(row, "execution-agent", "stop")
        executor = self.containers["execution-agent"]
        if executor.running and executor.started_at > row["executor_started_at"]:
            self._publish(row, "CONNECTING", "A new executor process was observed; waiting for fresh readiness.",
                          executor_started_at=executor.started_at)
        for name in ("ib-gateway", "execution-agent", "intraday-observer"):
            if not self.containers[name].running:
                self._action(row, name, "start")
        row = self._observe(row)
        with control.connection() as conn:
            latest = control.read(conn)
            ready = control.broker_ready(conn, latest, time.time())
        if any(item.state != "running" or item.health == "unhealthy" for item in self.containers.values()):
            raise DockerError("A controlled container is not healthy and running; check deployment or IBKR login.")
        if ready and all(item.health in {None, "healthy"} for item in self.containers.values()):
            self._publish(row, "CONNECTED", "IBKR connected; fresh executor and manual-worker readiness confirmed.")
            self.wait_key = None
        else:
            expired = self._expired(row, "login", LOGIN_SECONDS)
            self._publish(row, "ERROR" if expired else "CONNECTING",
                          "IBKR login or executor readiness timed out; check login approval and retry. No readiness was assumed."
                          if expired else
                          "Waiting for fresh IBKR and executor readiness; login approval may be required.")

    def _error(self, row, detail):
        try:
            with orders.operation():
                current = self._current(row)
                if (current["revision"] == 0 and current["observed_revision"] == -1
                        and not self.bootstrap_adopted):
                    # Preserve first-use adoption when Docker itself is absent.
                    # Consuming observed_revision here could later auto-login a
                    # stopped gateway using the schema's default ON intent.
                    with control.connection(writable=True) as conn:
                        conn.execute("UPDATE gateway_control SET phase='ERROR',detail=?,controller_seen=? "
                                     "WHERE id=1 AND revision=0 AND observed_revision=-1",
                                     (detail, time.time()))
                else:
                    control.report(row["revision"], "ERROR", detail,
                                   {name: value.public() for name, value in self.containers.items()})
        except StateChanged:
            pass
        except Exception:
            log.error("Gateway error could not be persisted; control storage or operation lock unavailable.")

    def tick(self):
        row = None
        try:
            row = control.read()
            if row["maintenance"]:
                control.heartbeat()
                self.wait_key = None
                return
            row = self._observe(row)
            for name, item in self.containers.copy().items():
                if item.restart_policy != "no":
                    self._action(row, name, "disable_restart")
            if row["desired_connected"]:
                self._connect(row)
            else:
                self._disconnect(row)
        except StateChanged:
            return
        except Exception as exc:
            detail = str(exc) if isinstance(exc, DockerError) else (
                "Gateway controller could not complete its cycle; control storage or operation lock unavailable.")
            log.error("%s", detail)
            if row is not None:
                self._error(row, detail)

    @staticmethod
    def heartbeat(stop):
        while not stop.is_set():
            try:
                control.heartbeat()
            except Exception:
                log.error("Gateway controller heartbeat could not be persisted.")
            stop.wait(HEARTBEAT_SECONDS)

    def run(self, stop, *, once=False):
        heartbeat_stop = threading.Event()
        heart = threading.Thread(target=self.heartbeat, args=(heartbeat_stop,), daemon=True)
        heart.start()
        try:
            while not stop.is_set():
                self.tick()
                if once:
                    break
                stop.wait(POLL_SECONDS)
        finally:
            heartbeat_stop.set()
            heart.join(timeout=HEARTBEAT_SECONDS + 3)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--once", action="store_true", help="Perform one reconciliation cycle, then exit.")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    stop = threading.Event()
    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, lambda *_: stop.set())
    path = Path(os.environ.get("TRADING_CONTROL_PATH", "/app/control/trading-control.sqlite3"))
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with singleton(path):
            orders.initialize()
            Supervisor(Docker()).run(stop, once=args.once)
    except Exception:
        log.error("Gateway controller startup failed; check control storage, singleton ownership, and deployment.")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
