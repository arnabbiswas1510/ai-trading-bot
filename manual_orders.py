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
PROTOCOL = 1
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
        """)


def automation_clear(conn):
    unmanaged = owned_tickers(conn) - {
        r[0] for r in conn.execute("SELECT ticker FROM ui_management WHERE managed=1")
    }
    if unmanaged or pending_mode(conn) or conn.execute(
        "SELECT 1 FROM manual_orders WHERE state IN "
        "('quote_requested','preview','confirmed','submitting','working','partial','unknown')"
    ).fetchone():
        raise ValueError("Manual order or mode transition pending: automated entries are blocked.")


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
        if pending_mode(conn) or mode_status(conn)["mode"] != "LIVE":
            return owned
        managed = {r[0] for r in conn.execute("SELECT ticker FROM ui_management WHERE managed=1")}
        return owned - managed


def require_bot_owned(ticker):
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
    if not isinstance(order.orderRef, str) or not order.orderRef.startswith("ui-protect:"):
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
    if not isinstance(trade.order.orderRef, str) or not trade.order.orderRef.startswith("ui-protect:"):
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
def takeover(tickers):
    """Executor-local permission for protection during an already confirmed takeover."""
    previous = getattr(_lock_state, "takeover", set())
    _lock_state.takeover = set(tickers)
    try:
        yield
    finally:
        _lock_state.takeover = previous


def require_ready(conn):
    service = conn.execute("SELECT * FROM manual_service WHERE id=1").fetchone()
    if (not service or service["protocol"] != PROTOCOL or not service["ready"]
            or not 0 <= time.time() - service["updated"] <= 90):
        raise ManualOrderError("Compatible execution agent not ready; no command accepted.")


def require_stable(conn):
    if pending_mode(conn):
        raise ManualOrderError("Management transition pending; finish it before new manual orders.")


def require_automation_off(conn):
    if trading_control._permission(conn)["live_entries_enabled"]:
        raise ManualOrderError("Turn automated entries OFF first. Manual orders do not change that switch.")


def public_order(row):
    result = dict(row)
    result.pop("account", None)
    plan = json.loads(result["plan"]) if result["plan"] else None
    if plan:
        plan = {k: v for k, v in plan.items() if k != "account"}
    result["plan"] = plan
    return result


def request_quote(request_id, ticker, allocation, remaining):
    try:
        request_id = str(UUID(request_id))
    except (ValueError, TypeError) as exc:
        raise ManualOrderError("A valid request UUID is required.") from exc
    ticker = ticker.strip().upper()
    if not re.fullmatch(r"[A-Z][A-Z0-9. -]{0,14}", ticker):
        raise ManualOrderError("Enter a supported US stock or ETF symbol.")
    if type(remaining) is not bool or (remaining and allocation is not None):
        raise ManualOrderError("Choose either dollars or remaining available cash, not both.")
    cents = None if remaining else money(allocation)
    with transaction() as conn:
        previous = conn.execute("SELECT * FROM manual_orders WHERE id=?", (request_id,)).fetchone()
        if previous:
            if (previous["ticker"], previous["allocation"]) != (ticker, cents):
                raise ManualOrderError("Request ID already belongs to different instructions.")
            return public_order(previous)
        require_automation_off(conn)
        require_ready(conn)
        require_stable(conn)
        conn.execute("UPDATE manual_orders SET state='expired', detail='Preview expired' "
                     "WHERE state='preview' AND updated < ?", (time.time() - 60,))
        if conn.execute("SELECT 1 FROM manual_orders WHERE state IN "
                        "('quote_requested','preview','confirmed','submitting','working','partial','unknown')").fetchone():
            raise ManualOrderError("Finish the current request first; unknown orders require broker reconciliation.")
        if ticker in owned_tickers(conn):
            raise ManualOrderError("This ticker is already reserved for manual ownership; duplicate purchases are blocked.")
        now = time.time()
        conn.execute("INSERT INTO manual_orders(id,ticker,allocation,state,created,updated) "
                     "VALUES(?,?,?,'quote_requested',?,?)", (request_id, ticker, cents, now, now))
        return public_order(conn.execute("SELECT * FROM manual_orders WHERE id=?", (request_id,)).fetchone())


def confirm(request_id, acknowledgement):
    with transaction() as conn:
        require_automation_off(conn)
        row = conn.execute("SELECT * FROM manual_orders WHERE id=?", (request_id,)).fetchone()
        if not row:
            raise ManualOrderError("Unknown request.")
        if row["state"] in ("confirmed", "submitting", "working", "partial", "filled", "unknown", "cancelled"):
            return public_order(row)
        require_ready(conn)
        require_stable(conn)
        expected = "BUY WITH AUTOMATIC EXITS" if mode_status(conn)["mode"] == "LIVE" else "BUY WITHOUT AUTOMATIC EXITS"
        if acknowledgement != expected:
            raise ManualOrderError("Explicit acknowledgement of the current management mode is required.")
        if row["state"] != "preview" or time.time() > json.loads(row["plan"])["expires"]:
            raise ManualOrderError("Preview expired or unavailable. Request a new quote.")
        if json.loads(row["plan"])["mode"] != mode_status(conn)["mode"]:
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
    with transaction(read_only=True) as conn:
        service = conn.execute("SELECT * FROM manual_service WHERE id=1").fetchone()
        mode = mode_status(conn)
        managed = {r[0] for r in conn.execute("SELECT ticker FROM ui_management WHERE managed=1")}
        holdings = json.loads(service["holdings"]) if service else []
        for holding in holdings:
            holding["management"] = ("AUTOMATIC" if mode["mode"] == "LIVE"
                                     and not pending_mode(conn) and holding["ticker"] in managed
                                     else "MANUAL / TRANSITION")
        return {
            "orders": [public_order(r) for r in conn.execute(
                "SELECT * FROM manual_orders ORDER BY created DESC LIMIT 100")],
            "holdings": holdings,
            "agent_seen": service["updated"] if service else None,
            "agent_detail": service["detail"] if service else "Waiting for execution agent",
            "automation_locked": bool(pending_mode(conn)),
            "automated_entries_enabled": trading_control._permission(conn)["live_entries_enabled"],
            "mode": mode,
            "transitions": [dict(r) | {"scope": json.loads(r["scope"])} for r in conn.execute(
                "SELECT * FROM mode_requests ORDER BY created DESC LIMIT 20")],
            "ready": bool(service and service["ready"] and service["protocol"] == PROTOCOL
                          and 0 <= time.time() - service["updated"] <= 90),
        }


def update(request_id, state, detail="", **values):
    allowed = {"plan", "account", "order_id", "filled", "avg_price", "terminal_at"}
    if set(values) - allowed:
        raise ValueError("Invalid order update")
    with transaction() as conn:
        columns = ["state=?", "detail=?", "updated=?"] + [f"{key}=?" for key in values]
        conn.execute(f"UPDATE manual_orders SET {','.join(columns)} WHERE id=?",
                     [state, detail, time.time(), *values.values(), request_id])


def service_status(detail, holdings=None, *, ready=False):
    with transaction() as conn:
        conn.execute("INSERT INTO manual_service(id,updated,detail) VALUES(1,?,?) "
                     "ON CONFLICT(id) DO UPDATE SET updated=excluded.updated,detail=excluded.detail",
                     (time.time(), detail))
        if holdings is not None:
            conn.execute("UPDATE manual_service SET holdings=? WHERE id=1", (json.dumps(holdings),))
        conn.execute("UPDATE manual_service SET protocol=?,ready=? WHERE id=1", (PROTOCOL, int(ready)))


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
        if pending and pending["state"] != "blocked":
            raise ManualOrderError("A transition is already being applied.")
        if conn.execute("SELECT 1 FROM manual_orders WHERE state IN "
                        "('quote_requested','preview','confirmed','submitting','working','partial','unknown')").fetchone():
            raise ManualOrderError("Finish or reconcile all outstanding manual requests first.")
        mode = mode_status(conn)
        # Reconfirming LIVE is permitted to recover a restored/manual-owned lot.
        now = time.time()
        conn.execute("INSERT INTO mode_requests VALUES(?,?,?,'quote_requested','[]',?,?, '')",
                     (request_id, target, mode["revision"], now, now + 60))
        return {"id": request_id, "state": "quote_requested"}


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
        expected = "ENABLE AUTOMATIC EXITS" if row["target"] == "LIVE" else "CANCEL BOT PROTECTION"
        if acknowledgement != expected:
            raise ManualOrderError("Explicit takeover/cancellation acknowledgement required.")
        if row["state"] != "preview" or time.time() > row["expires"]:
            raise ManualOrderError("Mode preview expired; request a fresh scope.")
        if mode_status(conn)["revision"] != row["revision"]:
            raise ManualOrderError("Mode revision changed.")
        if conn.execute("SELECT 1 FROM manual_orders WHERE state IN "
                        "('quote_requested','preview','confirmed','submitting','working','partial','unknown')").fetchone():
            raise ManualOrderError("Manual request appeared; finish it first.")
        conn.execute("UPDATE mode_requests SET state='superseded' WHERE state='blocked' AND id<>?",
                     (request_id,))
        conn.execute("UPDATE mode_requests SET state='confirmed' WHERE id=?", (request_id,))
        return {"id": request_id, "state": "confirmed"}
