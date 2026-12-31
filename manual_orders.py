"""Durable operator commands and ownership. No broker dependency in the web image."""
from contextlib import contextmanager
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
import json
import re
import sqlite3
import time
from uuid import UUID
import fcntl
import os
from pathlib import Path
import threading

import trading_control


class ManualOrderError(RuntimeError):
    pass


ACTIVE = ("quote_requested", "preview", "confirmed", "submitting", "working", "partial", "unknown")
PROTOCOL = 2
_lock_state = threading.local()
_thread_lock = threading.RLock()


@contextmanager
def operation():
    """Cross-process fence for mode changes, manual submissions and sell writes."""
    acquired = _thread_lock.acquire(timeout=trading_control.LOCK_TIMEOUT_SECONDS)
    if not acquired:
        raise ManualOrderError("Broker operation in progress; refresh and retry.")
    try:
        if getattr(_lock_state, "depth", 0):
            _lock_state.depth += 1
            try:
                yield
            finally:
                _lock_state.depth -= 1
            return
        path = Path(os.environ.get("TRADING_CONTROL_PATH", trading_control.DEFAULT_PATH))
        with path.with_suffix(".operations.lock").open("a") as lock:
            deadline = None
            while True:
                try:
                    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except BlockingIOError:
                    if deadline is None:
                        deadline = time.monotonic() + trading_control.LOCK_TIMEOUT_SECONDS
                    if time.monotonic() >= deadline:
                        raise ManualOrderError("Broker operation in progress; refresh and retry.")
                    time.sleep(0.02)
            _lock_state.depth = 1
            try:
                yield
            finally:
                _lock_state.depth = 0
    finally:
        _thread_lock.release()


def guarded_sell(function):
    """Fence the whole inventory-check / submit or cancellation sequence."""
    from functools import wraps
    @wraps(function)
    def wrapped(*args, **kwargs):
        with operation():
            return function(*args, **kwargs)
    return wrapped


def money(value):
    if not isinstance(value, str) or not re.fullmatch(r"[0-9]{1,9}(?:\.[0-9]{1,2})?", value):
        raise ManualOrderError("Enter a positive dollar amount with at most two decimal places.")
    try:
        amount = Decimal(value)
    except InvalidOperation as exc:
        raise ManualOrderError("Invalid allocation.") from exc
    if not amount.is_finite() or amount <= 0:
        raise ManualOrderError("Allocation must be positive and finite.")
    return int(amount * 100)


def initialize():
    conn = trading_control._connect(initialize=True)
    try:
        create_schema(conn)
    finally:
        conn.close()


def create_schema(conn):
    conn.executescript("""
            CREATE TABLE IF NOT EXISTS manual_orders (
                id TEXT PRIMARY KEY, ticker TEXT NOT NULL, allocation INTEGER,
                state TEXT NOT NULL, created REAL NOT NULL, updated REAL NOT NULL,
                detail TEXT NOT NULL DEFAULT '', plan TEXT,
                account TEXT, order_id INTEGER, filled REAL NOT NULL DEFAULT 0,
                avg_price REAL, terminal_at REAL
            );
            CREATE TABLE IF NOT EXISTS manual_ownership (
                ticker TEXT PRIMARY KEY, account TEXT NOT NULL, con_id INTEGER NOT NULL,
                request_id TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS manual_service (
                id INTEGER PRIMARY KEY CHECK(id=1), updated REAL NOT NULL,
                detail TEXT NOT NULL, holdings TEXT NOT NULL DEFAULT '[]',
                protocol INTEGER NOT NULL DEFAULT 0, ready INTEGER NOT NULL DEFAULT 0
            );
            CREATE TABLE IF NOT EXISTS management_mode (
                id INTEGER PRIMARY KEY CHECK(id=1),
                mode TEXT NOT NULL CHECK(mode IN ('CALIBRATING','LIVE')),
                revision INTEGER NOT NULL DEFAULT 0
            );
            INSERT OR IGNORE INTO management_mode VALUES(1,'CALIBRATING',0);
            CREATE TABLE IF NOT EXISTS mode_requests (
                id TEXT PRIMARY KEY, target TEXT NOT NULL, revision INTEGER NOT NULL,
                state TEXT NOT NULL, scope TEXT NOT NULL, created REAL NOT NULL,
                expires REAL NOT NULL, detail TEXT NOT NULL DEFAULT ''
            );
            CREATE TABLE IF NOT EXISTS ui_management (
                ticker TEXT PRIMARY KEY, managed INTEGER NOT NULL DEFAULT 0,
                peak REAL NOT NULL DEFAULT 0, first_fill TEXT, basis REAL,
                acquired_shares REAL NOT NULL DEFAULT 0
            );
            CREATE TABLE IF NOT EXISTS ui_protection (
                ref TEXT PRIMARY KEY, ticker TEXT NOT NULL, account TEXT NOT NULL,
                con_id INTEGER NOT NULL, order_id INTEGER NOT NULL,
                client_id INTEGER NOT NULL, order_type TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS ownership_authority (
                id INTEGER PRIMARY KEY CHECK(id=1), verified INTEGER NOT NULL CHECK(verified IN (0,1))
            );
            INSERT OR IGNORE INTO ownership_authority VALUES(1,0);
            CREATE TABLE IF NOT EXISTS ui_order_outcomes (
                ref TEXT PRIMARY KEY, status TEXT NOT NULL, filled REAL NOT NULL
            );
            CREATE TABLE IF NOT EXISTS position_policy (
                ticker TEXT PRIMARY KEY, management_policy TEXT NOT NULL,
                order_origin TEXT NOT NULL DEFAULT 'MANUAL'
            );
            CREATE TABLE IF NOT EXISTS manual_cash (
                id INTEGER PRIMARY KEY CHECK(id=1), snapshot TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS manual_position_marks (
                account TEXT NOT NULL, con_id INTEGER NOT NULL,
                snapshot TEXT NOT NULL, PRIMARY KEY(account, con_id)
            );
            CREATE TABLE IF NOT EXISTS manual_fills (
                exec_id TEXT PRIMARY KEY, request_id TEXT NOT NULL, evidence TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS manual_recovery (
                request_id TEXT PRIMARY KEY, refs TEXT NOT NULL
            );
        """)
    import gateway_control
    gateway_control.create_schema(conn)
    # Keep old claims, fills and unknown submissions. Never reinterpret an old
    # confirmation after an upgrade to a different management contract.
    for table, columns in {
        "manual_orders": {"action": "TEXT NOT NULL DEFAULT 'BUY'", "quantity": "INTEGER",
                          "protocol": "INTEGER NOT NULL DEFAULT 1", "booked": "INTEGER NOT NULL DEFAULT 0",
                          "cash_reserved": "INTEGER NOT NULL DEFAULT 1"},
        "mode_requests": {"protocol": "INTEGER NOT NULL DEFAULT 1"},
        "manual_recovery": {"confirmed": "INTEGER NOT NULL DEFAULT 0",
                            "executions": "TEXT NOT NULL DEFAULT '[]'"},
    }.items():
        existing = {r[1] for r in conn.execute(f"PRAGMA table_info({table})")}
        for column, definition in columns.items():
            if column not in existing:
                conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {definition}")
    conn.execute("UPDATE manual_orders SET state='rejected',detail='Upgrade: request a new preview' "
                 "WHERE protocol<2 AND state IN ('quote_requested','preview','confirmed')")
    conn.execute("UPDATE mode_requests SET state='rejected',detail='Upgrade: old global handover not executed' "
                 "WHERE protocol<2 AND state IN ('quote_requested','preview','confirmed')")


def automation_clear(conn):
    require_gateway_enabled(conn)
    if pending_mode(conn) or conn.execute(
        "SELECT 1 FROM manual_orders WHERE state IN "
        "('quote_requested','preview','confirmed','submitting','working','partial','unknown') "
        "OR (protocol=2 AND order_id IS NOT NULL AND booked=0)"
    ).fetchone():
        raise ValueError("Manual order or mode transition pending: automated entries are blocked.")
    if conn.execute("SELECT 1 FROM manual_orders WHERE action='BUY' AND order_id IS NOT NULL "
                    "AND cash_reserved=1 AND NOT(state='cancelled' AND filled=0)").fetchone():
        raise ValueError("Manual purchase cash is reserved through settlement; automated entries wait for executor release.")


@contextmanager
def transaction(*, read_only=False):
    conn = trading_control._connect(writable=True)
    try:
        conn.execute("BEGIN" if read_only else "BEGIN IMMEDIATE")
        # A missing ownership table must never mean "no manual positions".
        conn.execute("SELECT ticker,account,con_id,request_id FROM manual_ownership LIMIT 0")
        yield conn
        conn.commit()
    finally:
        conn.close()


def owned_tickers(conn=None):
    if conn is not None:
        return {r[0] for r in conn.execute("SELECT ticker FROM manual_ownership")}
    try:
        with transaction(read_only=True) as db:
            return owned_tickers(db)
    except (sqlite3.Error, OSError) as exc:
        raise ManualOrderError("Manual ownership unavailable; broker writes blocked.") from exc


def mode_status(conn):
    row = conn.execute("SELECT * FROM management_mode WHERE id=1").fetchone()
    if not row or row["mode"] not in ("CALIBRATING", "LIVE"):
        raise ManualOrderError("Management mode missing or invalid; broker writes blocked.")
    return dict(row)


def pending_mode(conn):
    return conn.execute("SELECT * FROM mode_requests WHERE state IN ('confirmed','applying','blocked')").fetchone()


def blocked_tickers():
    with transaction(read_only=True) as conn:
        owned = owned_tickers(conn)
        managed = {r[0] for r in conn.execute("SELECT ticker FROM ui_management WHERE managed=1")}
        policies = {r["ticker"]: r["management_policy"] for r in conn.execute("SELECT * FROM position_policy")}
        blocked = {t for t in owned if policies.get(t) != "BOT" or t not in managed}
        blocked.update(r[0] for r in conn.execute(
            "SELECT ticker FROM manual_orders WHERE action='SELL' AND "
            "(state IN ('confirmed','submitting','working','partial','unknown') "
            "OR (order_id IS NOT NULL AND booked=0))"))
        return blocked


def require_bot_owned(ticker):
    if ticker not in getattr(_lock_state, "recovery", set()):
        with transaction(read_only=True) as conn:
            require_authority(conn)
    if ticker in blocked_tickers() and ticker not in getattr(_lock_state, "takeover", set()):
        raise ManualOrderError(f"{ticker} is operator-owned: automatic sales and stops are forbidden.")


def ownership_verified(verified):
    with transaction() as conn:
        conn.execute("UPDATE ownership_authority SET verified=? WHERE id=1", (int(verified),))


def require_authority(conn):
    row = conn.execute("SELECT verified FROM ownership_authority WHERE id=1").fetchone()
    if not row or row["verified"] != 1:
        raise ManualOrderError("Ownership authority unverified; broker writes blocked.")


def record_order_outcome(trade):
    status = trade.orderStatus
    if status.status not in ("Cancelled", "ApiCancelled", "Filled"):
        return
    order = trade.order
    if not isinstance(order.orderRef, str) or not order.orderRef.startswith(("ui-protect:", "operator-exit:")):
        return
    with transaction() as conn:
        known = conn.execute("SELECT * FROM ui_protection WHERE ref=?", (order.orderRef,)).fetchone()
        if not known:
            return
        if (known["account"], known["con_id"], known["client_id"], known["order_id"]) != (
                order.account, trade.contract.conId, order.clientId, order.orderId):
            raise ManualOrderError("Protective order identity changed; terminal evidence rejected.")
        conn.execute("INSERT INTO ui_order_outcomes VALUES(?,?,?) ON CONFLICT(ref) DO UPDATE "
                     "SET status=excluded.status,filled=excluded.filled",
                     (order.orderRef, status.status, float(status.filled)))


def registered_order(trade):
    if not isinstance(trade.order.orderRef, str) or not trade.order.orderRef.startswith(("ui-protect:", "operator-exit:")):
        return False
    with transaction(read_only=True) as conn:
        known = conn.execute("SELECT * FROM ui_protection WHERE ref=?", (trade.order.orderRef,)).fetchone()
    order, contract = trade.order, trade.contract
    return bool(known and order.action == "SELL" and
                (known["ticker"], known["account"], known["con_id"], known["client_id"],
                 known["order_id"], known["order_type"]) ==
                (contract.symbol, order.account, contract.conId, order.clientId,
                 order.orderId, order.orderType))


@contextmanager
def takeover(tickers, *, recovery=False):
    """Narrow executor-local permission for confirmed adoption/recovery protection."""
    previous = getattr(_lock_state, "takeover", set())
    old_recovery = getattr(_lock_state, "recovery", set())
    _lock_state.takeover = set(tickers)
    if recovery:
        _lock_state.recovery = set(tickers)
    try:
        yield
    finally:
        _lock_state.takeover = previous
        _lock_state.recovery = old_recovery


def require_ready(conn):
    require_gateway_enabled(conn)
    service = conn.execute("SELECT * FROM manual_service WHERE id=1").fetchone()
    if (not service or service["protocol"] != PROTOCOL or not service["ready"]
            or not 0 <= time.time() - service["updated"] <= 90):
        raise ManualOrderError("Compatible execution agent not ready; no command accepted.")


def require_gateway_enabled(conn):
    import gateway_control
    if not gateway_control.requested_connected(conn):
        raise ManualOrderError("IBKR is intentionally disconnected; reconnect before placing orders.")


def require_stable(conn):
    if pending_mode(conn):
        raise ManualOrderError("Management transition pending; finish it before new manual orders.")


def public_order(row):
    result = dict(row)
    result.pop("account", None)
    plan = json.loads(result["plan"]) if result["plan"] else None
    if plan:
        plan = {k: v for k, v in plan.items() if k != "account"}
    result["plan"] = plan
    return result


def request_quote(request_id, ticker, allocation, remaining, action="BUY", quantity=None):
    try:
        request_id = str(UUID(request_id))
    except (ValueError, TypeError) as exc:
        raise ManualOrderError("A valid request UUID is required.") from exc
    ticker = ticker.strip().upper()
    if not re.fullmatch(r"[A-Z][A-Z0-9. -]{0,14}", ticker):
        raise ManualOrderError("Enter a supported US stock or ETF symbol.")
    if type(remaining) is not bool or (remaining and allocation is not None):
        raise ManualOrderError("Choose either dollars or remaining available cash, not both.")
    if action not in ("BUY", "SELL"):
        raise ManualOrderError("Order action must be BUY or SELL.")
    if action == "SELL":
        if type(quantity) is not int or not 1 <= quantity <= 1000000000 or allocation is not None or remaining:
            raise ManualOrderError("Sales require a positive whole-share quantity, not a dollar allocation.")
        cents = None
    else:
        if quantity is not None:
            raise ManualOrderError("Purchases use a dollar allocation, not a share quantity.")
        cents = None if remaining else money(allocation)
    with transaction() as conn:
        previous = conn.execute("SELECT * FROM manual_orders WHERE id=?", (request_id,)).fetchone()
        if previous:
            if (previous["ticker"], previous["allocation"], previous["action"], previous["quantity"]) != (
                    ticker, cents, action, quantity):
                raise ManualOrderError("Request ID already belongs to different instructions.")
            return public_order(previous)
        require_ready(conn)
        require_stable(conn)
        conn.execute("UPDATE manual_orders SET state='expired', detail='Preview expired' "
                     "WHERE state='preview' AND updated < ?", (time.time() - 60,))
        if conn.execute("SELECT 1 FROM manual_orders WHERE state IN "
                        "('quote_requested','preview','confirmed','submitting','working','partial','unknown') "
                        "OR (protocol=2 AND order_id IS NOT NULL AND booked=0)").fetchone():
            raise ManualOrderError("Finish the current request first; unknown orders require broker reconciliation.")
        if action == "BUY" and ticker in owned_tickers(conn):
            raise ManualOrderError("This ticker is already reserved for manual ownership; duplicate purchases are blocked.")
        now = time.time()
        conn.execute("INSERT INTO manual_orders(id,ticker,allocation,state,created,updated,action,quantity,protocol) "
                     "VALUES(?,?,?,'quote_requested',?,?,?,?,?)",
                     (request_id, ticker, cents, now, now, action, quantity, PROTOCOL))
        return public_order(conn.execute("SELECT * FROM manual_orders WHERE id=?", (request_id,)).fetchone())


def confirm(request_id, acknowledgement):
    with transaction() as conn:
        row = conn.execute("SELECT * FROM manual_orders WHERE id=?", (request_id,)).fetchone()
        if not row:
            raise ManualOrderError("Unknown request.")
        if row["state"] in ("confirmed", "submitting", "working", "partial", "filled", "unknown", "cancelled"):
            return public_order(row)
        require_ready(conn)
        require_stable(conn)
        expected = ("SELL AND REPLACE LISTED BOT PROTECTION" if row["action"] == "SELL" else
                    "BUY WITH AUTOMATIC EXITS" if mode_status(conn)["mode"] == "LIVE" else "BUY WITHOUT AUTOMATIC EXITS")
        if acknowledgement != expected:
            raise ManualOrderError("Explicit acknowledgement of the current management mode is required.")
        if row["state"] != "preview" or time.time() > json.loads(row["plan"])["expires"]:
            raise ManualOrderError("Preview expired or unavailable. Request a new quote.")
        if row["protocol"] != PROTOCOL:
            raise ManualOrderError("Old command protocol; request a new preview.")
        if row["action"] == "BUY" and json.loads(row["plan"])["mode"] != mode_status(conn)["mode"]:
            raise ManualOrderError("Mode changed since preview; request another quote.")
        conn.execute("UPDATE manual_orders SET state='confirmed', updated=? WHERE id=?",
                     (time.time(), request_id))
        return public_order(conn.execute("SELECT * FROM manual_orders WHERE id=?", (request_id,)).fetchone())


def discard(request_id):
    with transaction() as conn:
        conn.execute("UPDATE manual_orders SET state='discarded', updated=?, detail='Discarded before submission' "
                     "WHERE id=? AND state IN ('quote_requested','preview','confirmed')",
                     (time.time(), request_id))
        row = conn.execute("SELECT * FROM manual_orders WHERE id=?", (request_id,)).fetchone()
        if not row:
            raise ManualOrderError("Unknown request.")
        return public_order(row)


def status():
    import gateway_control
    with transaction(read_only=True) as conn:
        service = conn.execute("SELECT * FROM manual_service WHERE id=1").fetchone()
        mode = mode_status(conn)
        holdings = json.loads(service["holdings"]) if service else []
        cash = conn.execute("SELECT snapshot FROM manual_cash WHERE id=1").fetchone()
        return {
            "orders": [public_order(r) for r in conn.execute(
                "SELECT * FROM manual_orders ORDER BY created DESC LIMIT 100")],
            "holdings": holdings,
            "cash": json.loads(cash[0]) if cash else None,
            "protocol": PROTOCOL,
            "agent_seen": service["updated"] if service else None,
            "agent_detail": service["detail"] if service else "Waiting for execution agent",
            "automation_locked": bool(pending_mode(conn)),
            "automated_entries_enabled": trading_control._permission(conn)["live_entries_enabled"],
            "mode": mode,
            "transitions": [dict(r) | {"scope": json.loads(r["scope"])} for r in conn.execute(
                "SELECT * FROM mode_requests ORDER BY created DESC LIMIT 20")],
            "gateway": gateway_control.status(conn),
            "ready": bool(service and service["ready"] and service["protocol"] == PROTOCOL
                          and 0 <= time.time() - service["updated"] <= 90
                          and gateway_control.requested_connected(conn)),
        }


def update(request_id, state, detail="", **values):
    allowed = {"plan", "account", "order_id", "filled", "avg_price", "terminal_at", "booked"}
    if set(values) - allowed:
        raise ValueError("Invalid order update")
    with transaction() as conn:
        columns = ["state=?", "detail=?", "updated=?"] + [f"{key}=?" for key in values]
        conn.execute(f"UPDATE manual_orders SET {','.join(columns)} WHERE id=?",
                     [state, detail, time.time(), *values.values(), request_id])


def service_status(detail, holdings=None, *, ready=False, cash=None):
    with transaction() as conn:
        conn.execute("INSERT INTO manual_service(id,updated,detail) VALUES(1,?,?) "
                     "ON CONFLICT(id) DO UPDATE SET updated=excluded.updated,detail=excluded.detail",
                     (time.time(), detail))
        if holdings is not None:
            conn.execute("UPDATE manual_service SET holdings=? WHERE id=1", (json.dumps(holdings),))
        conn.execute("UPDATE manual_service SET protocol=?,ready=? WHERE id=1", (PROTOCOL, int(ready)))
        if cash is not None:
            conn.execute("INSERT INTO manual_cash VALUES(1,?) ON CONFLICT(id) DO UPDATE SET snapshot=excluded.snapshot",
                         (json.dumps(cash),))


def request_mode(request_id, target):
    try:
        request_id = str(UUID(request_id))
    except (ValueError, TypeError) as exc:
        raise ManualOrderError("A valid request UUID is required.") from exc
    if target not in ("CALIBRATING", "LIVE"):
        raise ManualOrderError("Mode must be CALIBRATING or LIVE.")
    with operation(), transaction() as conn:
        old = conn.execute("SELECT * FROM mode_requests WHERE id=?", (request_id,)).fetchone()
        if old:
            if old["target"] != target:
                raise ManualOrderError("Request UUID already used for another mode.")
            return dict(old)
        require_ready(conn)
        pending = pending_mode(conn)
        if pending:
            raise ManualOrderError("A legacy transition needs reconciliation before changing the purchase default.")
        if conn.execute("SELECT 1 FROM manual_orders WHERE state IN "
                        "('quote_requested','preview','confirmed','submitting','working','partial','unknown') "
                        "OR (protocol=2 AND order_id IS NOT NULL AND booked=0)").fetchone():
            raise ManualOrderError("Finish or reconcile all outstanding manual requests first.")
        mode = mode_status(conn)
        now = time.time()
        conn.execute("INSERT INTO mode_requests(id,target,revision,state,scope,created,expires,detail,protocol) "
                     "VALUES(?,?,?,'preview','[]',?,?,'New purchases only; existing holdings unchanged',?)",
                     (request_id, target, mode["revision"], now, now + 60, PROTOCOL))
        return {"id": request_id, "state": "preview"}


def confirm_mode(request_id, acknowledgement):
    with operation(), transaction() as conn:
        row = conn.execute("SELECT * FROM mode_requests WHERE id=?", (request_id,)).fetchone()
        if not row:
            raise ManualOrderError("Unknown transition.")
        if row["state"] in ("confirmed", "applying", "blocked", "applied"):
            return dict(row)
        require_ready(conn)
        pending = pending_mode(conn)
        if pending and pending["id"] != request_id and pending["state"] != "blocked":
            raise ManualOrderError("Another transition is being applied.")
        expected = f"NEW PURCHASES {row['target']}"
        if acknowledgement != expected:
            raise ManualOrderError("Confirm the new-purchases-only management default.")
        if row["protocol"] != PROTOCOL:
            raise ManualOrderError("Legacy handover cannot be executed. Request a new purchase-default preview.")
        if row["state"] != "preview" or time.time() > row["expires"]:
            raise ManualOrderError("Mode preview expired; request a fresh scope.")
        if mode_status(conn)["revision"] != row["revision"]:
            raise ManualOrderError("Mode revision changed.")
        if conn.execute("SELECT 1 FROM manual_orders WHERE state IN "
                        "('quote_requested','preview','confirmed','submitting','working','partial','unknown')").fetchone():
            raise ManualOrderError("Manual request appeared; finish it first.")
        conn.execute("UPDATE management_mode SET mode=?,revision=revision+1 WHERE id=1", (row["target"],))
        conn.execute("UPDATE mode_requests SET state='applied' WHERE id=?", (request_id,))
        return {"id": request_id, "state": "applied"}
