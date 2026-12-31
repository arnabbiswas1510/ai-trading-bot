"""Durable IBKR login intent. No Docker access or broker order operations."""
from contextlib import contextmanager
from datetime import datetime, timezone
import argparse
import json
import logging
import time
from uuid import UUID, uuid4

CONTROLLER_MAX_AGE = 30
AGENT_MAX_AGE = 90
PHASES = {"CONNECTING", "CONNECTED", "DISCONNECTING", "DISCONNECTED", "ERROR", "UNAVAILABLE"}
AGENT_INSTANCE = str(uuid4())
log = logging.getLogger(__name__)


class GatewayControlError(RuntimeError):
    pass


def create_schema(conn):
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS gateway_control (
            id INTEGER PRIMARY KEY CHECK(id=1),
            desired_connected INTEGER NOT NULL CHECK(desired_connected IN (0,1)),
            revision INTEGER NOT NULL DEFAULT 0,
            requested_at REAL NOT NULL DEFAULT 0,
            request_id TEXT,
            observed_revision INTEGER NOT NULL DEFAULT -1,
            phase TEXT NOT NULL DEFAULT 'UNAVAILABLE',
            detail TEXT NOT NULL DEFAULT 'Gateway controller has not reported.',
            controller_seen REAL,
            observed_at REAL,
            agent_instance TEXT,
            agent_quiesced_instance TEXT,
            agent_quiesced_revision INTEGER NOT NULL DEFAULT -1,
            maintenance INTEGER NOT NULL DEFAULT 0 CHECK(maintenance IN (0,1)),
            containers TEXT NOT NULL DEFAULT '{}',
            executor_started_at REAL NOT NULL DEFAULT 0
        );
        INSERT OR IGNORE INTO gateway_control(id,desired_connected) VALUES(1,1);
        CREATE TABLE IF NOT EXISTS gateway_requests (
            id TEXT PRIMARY KEY, connected INTEGER NOT NULL CHECK(connected IN (0,1)),
            revision INTEGER NOT NULL, created REAL NOT NULL
        );
    """)


@contextmanager
def connection(*, writable=False):
    import trading_control
    conn = trading_control._connect(writable=writable)
    try:
        conn.execute("BEGIN IMMEDIATE" if writable else "BEGIN")
        yield conn
        conn.commit()
    finally:
        conn.close()


def read(conn=None):
    if conn is None:
        with connection() as db:
            return read(db)
    rows = conn.execute("SELECT * FROM gateway_control").fetchall()
    if (len(rows) != 1 or rows[0]["desired_connected"] not in (0, 1)
            or type(rows[0]["revision"]) is not int or rows[0]["revision"] < 0
            or rows[0]["phase"] not in PHASES or rows[0]["maintenance"] not in (0, 1)):
        raise GatewayControlError("Gateway intent is missing or invalid; broker startup is blocked.")
    return dict(rows[0])


def requested_connected(conn=None):
    return read(conn)["desired_connected"] == 1


def status(conn=None, now=None):
    if conn is None:
        with connection() as db:
            return status(db, now)
    row = read(conn)
    now = time.time() if now is None else now
    seen = row["controller_seen"]
    fresh = seen is not None and 0 <= now - seen <= CONTROLLER_MAX_AGE
    phase = row["phase"]
    detail = row["detail"]
    if not fresh:
        phase, detail = "UNAVAILABLE", "Gateway controller unavailable or stale; connection state is unconfirmed."
    elif row["maintenance"]:
        phase, detail = "UNAVAILABLE", "Deployment or scheduled maintenance is in progress."
    elif phase in ("CONNECTED", "DISCONNECTED") and (
            row["observed_at"] is None or not 0 <= now - row["observed_at"] <= CONTROLLER_MAX_AGE):
        phase, detail = "UNAVAILABLE", "Gateway lifecycle observation is stale; connection state is unconfirmed."
    elif row["observed_revision"] != row["revision"] and phase != "ERROR":
        phase = "CONNECTING" if row["desired_connected"] else "DISCONNECTING"
    elif phase == "CONNECTED" and not broker_ready(conn, row, now):
        phase, detail = "CONNECTING", "Waiting for a fresh IBKR connection and executor readiness; login approval may be required."
    try:
        containers = json.loads(row["containers"])
    except (TypeError, json.JSONDecodeError) as exc:
        raise GatewayControlError("Gateway observations are invalid; controller state is unconfirmed.") from exc
    if not isinstance(containers, dict):
        raise GatewayControlError("Gateway observations are invalid; controller state is unconfirmed.")
    missing_exclusion = any(isinstance(item, dict) and item.get("watchtower_excluded") is False
                            for item in containers.values())
    return {
        "desired_connected": bool(row["desired_connected"]), "revision": row["revision"],
        "phase": phase, "detail": detail, "controller_seen": seen,
        "observed_at": row["observed_at"],
        "write_available": fresh and not bool(row["maintenance"]),
        "warning": ("A broker service lacks its automatic-update exclusion. "
                    "Arrange the planned deployment migration; see controller logs.")
                   if missing_exclusion else None,
    }


def broker_ready(conn, row, now=None):
    now = time.time() if now is None else now
    agent = conn.execute("SELECT * FROM agent_status WHERE id=1").fetchone()
    service = conn.execute("SELECT * FROM manual_service WHERE id=1").fetchone()
    if not agent or not service or not agent["broker_connected"] or not service["ready"]:
        return False
    try:
        timestamp = datetime.fromisoformat(agent["last_seen"])
        if timestamp.tzinfo is None:
            return False
        seen = timestamp.timestamp()
    except (ValueError, TypeError):
        return False
    floor = max(row["requested_at"], row["executor_started_at"])
    return (floor <= seen <= now and now - seen <= AGENT_MAX_AGE
            and floor <= service["updated"] <= now and now - service["updated"] <= AGENT_MAX_AGE
            and service["protocol"] == 2 and row["agent_quiesced_revision"] < 0)


def _require_no_pending_orders(conn):
    if conn.execute("SELECT 1 FROM manual_orders WHERE state IN "
                    "('quote_requested','preview','confirmed','submitting','working','partial','unknown') "
                    "OR (order_id IS NOT NULL AND protocol=2 AND booked=0)").fetchone():
        raise GatewayControlError("Finish or discard the current manual request and its recovery before disconnecting.")
    if conn.execute("SELECT 1 FROM mode_requests WHERE state IN ('confirmed','applying','blocked')").fetchone():
        raise GatewayControlError("Resolve the pending management request before disconnecting.")


def request(connected, revision, request_id, acknowledgement):
    import manual_orders as store
    if type(connected) is not bool or type(revision) is not int or revision < 0:
        raise GatewayControlError("A boolean connection target and current revision are required.")
    try:
        request_id = str(UUID(request_id))
    except (ValueError, TypeError, AttributeError) as exc:
        raise GatewayControlError("A valid gateway request UUID is required.") from exc
    expected = "CONNECT IBKR" if connected else "DISCONNECT IBKR AND PAUSE MONITORING"
    if acknowledgement != expected:
        raise GatewayControlError("Explicit acknowledgement of the connection change is required.")
    with store.operation(), connection(writable=True) as conn:
        row = read(conn)
        previous = conn.execute("SELECT connected FROM gateway_requests WHERE id=?", (request_id,)).fetchone()
        if previous:
            if bool(previous["connected"]) != connected:
                raise GatewayControlError("This request ID belongs to different instructions.")
            return status(conn)
        if row["revision"] != revision:
            raise GatewayControlError("Connection state changed. Refresh and confirm the current state.")
        current = status(conn)
        if not current["write_available"]:
            raise GatewayControlError(current["detail"])
        if current["phase"] == "DISCONNECTING" or (current["phase"] == "CONNECTING" and connected):
            raise GatewayControlError("A connection change is still in progress; wait for its outcome.")
        if not connected:
            _require_no_pending_orders(conn)
        if bool(row["desired_connected"]) == connected and current["phase"] != "ERROR":
            return current
        phase = "CONNECTING" if connected else "DISCONNECTING"
        conn.execute("UPDATE gateway_control SET desired_connected=?,revision=revision+1,"
                     "requested_at=?,request_id=?,phase=?,detail=? WHERE id=1",
                     (int(connected), time.time(), request_id, phase, "Connection change requested."))
        conn.execute("INSERT INTO gateway_requests VALUES(?,?,?,?)",
                     (request_id, int(connected), revision + 1, time.time()))
        conn.execute("UPDATE manual_service SET ready=0 WHERE id=1")
        conn.execute("UPDATE agent_status SET broker_connected=0 WHERE id=1")
        return status(conn)


def report(revision, phase, detail, containers=None, *, executor_started_at=None):
    if phase not in PHASES:
        raise ValueError("Invalid gateway phase")
    with connection(writable=True) as conn:
        row = read(conn)
        if row["revision"] != revision:
            return False
        if ((phase == "CONNECTED" and not row["desired_connected"])
                or (phase == "DISCONNECTED" and row["desired_connected"])):
            raise GatewayControlError("Observed phase contradicts connection intent.")
        observed = time.time()
        conn.execute("UPDATE gateway_control SET observed_revision=?,phase=?,detail=?,"
                     "controller_seen=?,observed_at=?,containers=? WHERE id=1",
                     (revision, phase, detail, observed, observed, json.dumps(containers or {})))
        if executor_started_at is not None:
            conn.execute("UPDATE gateway_control SET executor_started_at=?,agent_quiesced_revision=-1,"
                         "agent_quiesced_instance=NULL WHERE id=1",
                         (executor_started_at,))
            conn.execute("UPDATE manual_service SET ready=0 WHERE id=1")
            conn.execute("UPDATE agent_status SET broker_connected=0 WHERE id=1")
        return True


def heartbeat():
    with connection(writable=True) as conn:
        conn.execute("UPDATE gateway_control SET controller_seen=? WHERE id=1", (time.time(),))


def adopt_initial_state(connected):
    """Only the controller can adopt an already-running installation on first use."""
    with connection(writable=True) as conn:
        row = read(conn)
        if row["revision"] == 0 and row["observed_revision"] == -1:
            conn.execute("UPDATE gateway_control SET desired_connected=?,observed_revision=0,phase=?,detail=? WHERE id=1",
                         (int(connected), "CONNECTING" if connected else "DISCONNECTING",
                          "Initial gateway state adopted; awaiting controller confirmation."))


def maintenance(enabled):
    import manual_orders as store
    with store.operation(), connection(writable=True) as conn:
        conn.execute("UPDATE gateway_control SET maintenance=? WHERE id=1", (int(enabled),))


def morning_reconnect():
    """The scheduled restart ends a temporary disconnect, not entry permission."""
    import manual_orders as store
    with store.operation(), connection(writable=True) as conn:
        row = read(conn)
        if not row["maintenance"]:
            raise GatewayControlError("Scheduled reconnect requires the maintenance fence.")
        if not row["desired_connected"]:
            now, request_id = time.time(), str(uuid4())
            conn.execute("UPDATE gateway_control SET desired_connected=1,revision=revision+1,"
                         "requested_at=?,request_id=?,phase='CONNECTING',detail=? WHERE id=1",
                         (now, request_id, "Morning restart is reconnecting IBKR."))
            conn.execute("INSERT INTO gateway_requests VALUES(?,1,?,?)",
                         (request_id, row["revision"] + 1, now))
            conn.execute("UPDATE manual_service SET ready=0 WHERE id=1")
            conn.execute("UPDATE agent_status SET broker_connected=0 WHERE id=1")


def register_agent():
    """Fence an older process's acknowledgment before this process can connect."""
    import manual_orders as store
    with store.operation(), connection(writable=True) as conn:
        conn.execute("UPDATE gateway_control SET agent_instance=?,agent_quiesced_instance=NULL,"
                     "agent_quiesced_revision=-1,executor_started_at=? WHERE id=1",
                     (AGENT_INSTANCE, time.time()))
        conn.execute("UPDATE manual_service SET ready=0 WHERE id=1")
        conn.execute("UPDATE agent_status SET broker_connected=0 WHERE id=1")


def park_if_requested(ib):
    """Only call between complete execution operations, never from ib.sleep()."""
    import manual_orders as store
    import trading_control
    if requested_connected():
        return
    with store.operation():
        with connection() as conn:
            row = read(conn)
        if row["desired_connected"]:
            return
        ib.disconnect()
        trading_control.report_agent_status(False)
        store.service_status("IBKR intentionally disconnected; monitoring paused.")
        store.ownership_verified(False)
        with connection(writable=True) as conn:
            conn.execute("UPDATE gateway_control SET agent_quiesced_revision=?,agent_quiesced_instance=? "
                         "WHERE id=1 AND revision=? AND agent_instance=?",
                         (row["revision"], AGENT_INSTANCE, row["revision"], AGENT_INSTANCE))
    # A new explicit connection is started by the controller in a fresh process;
    # this process can never race the controller by reconnecting itself.
    while True:
        time.sleep(1)
        with connection(writable=True) as conn:
            conn.execute("UPDATE gateway_control SET agent_quiesced_revision=revision,agent_quiesced_instance=? "
                         "WHERE id=1 AND desired_connected=0 AND agent_instance=?",
                         (AGENT_INSTANCE, AGENT_INSTANCE))


def connection_backoff(ib, heartbeat, seconds):
    """Connection-retry waits are safe boundaries, unlike sleeps inside an order."""
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        park_if_requested(ib)
        heartbeat.sleep(min(5, max(0, deadline - time.monotonic())), use_ib=False)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("status", "desired", "maintenance-on", "maintenance-off", "morning-reconnect"))
    args = parser.parse_args()
    import manual_orders as store
    store.initialize()
    if args.action == "morning-reconnect":
        morning_reconnect()
    elif args.action.startswith("maintenance-"):
        maintenance(args.action == "maintenance-on")
    elif args.action == "desired":
        print("connected" if requested_connected() else "disconnected")
    else:
        print(json.dumps(status()))


if __name__ == "__main__":
    main()
