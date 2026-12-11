"""Broker-confirmed, operator-requested management of UI-origin holdings only."""
from datetime import datetime, timezone
import json
import time
from zoneinfo import ZoneInfo

import manual_orders as store
from broker_positions import require_no_short_positions, _active_sells


def snapshot(ib):
    from manual_order_worker import account, number
    selected = account(ib)
    positions = require_no_short_positions(ib, selected)
    orders = ib.reqAllOpenOrders()
    if not isinstance(orders, list) or not ib.isConnected():
        raise store.ManualOrderError("Incomplete open-order snapshot.")
    with store.transaction(read_only=True) as conn:
        claims = [dict(r) for r in conn.execute("SELECT * FROM manual_ownership ORDER BY ticker")]
        registry = {r["ref"]: dict(r) for r in conn.execute("SELECT * FROM ui_protection")}
    scope = []
    for claim in claims:
        if claim["account"] != selected:
            raise store.ManualOrderError("Ownership account differs from configured account.")
        matches = [p for p in positions if p.contract.symbol == claim["ticker"] and p.position]
        if any(p.contract.conId != claim["con_id"] for p in matches) or len(matches) > 1:
            raise store.ManualOrderError("Ticker/contract ambiguity; reconcile in IBKR.")
        quantity = matches[0].position if matches else 0
        if not float(quantity).is_integer():
            raise store.ManualOrderError("Fractional positions require operator reconciliation.")
        scoped_orders = []
        seen = set()
        for trade in list(orders) + list(ib.openTrades()):
            order = trade.order
            if trade.contract.symbol != claim["ticker"]:
                continue
            if not order.account:
                raise store.ManualOrderError("Order account is ambiguous.")
            if order.account != selected:
                continue
            key = (order.clientId, order.orderId)
            if key in seen:
                continue
            seen.add(key)
            known = registry.get(order.orderRef)
            owned = bool(known and known["ticker"] == claim["ticker"]
                         and known["account"] == selected and known["con_id"] == trade.contract.conId
                         and known["order_id"] == order.orderId and known["client_id"] == order.clientId
                         and known["order_type"] == order.orderType
                         and order.action == "SELL")
            scoped_orders.append({
                "id": order.orderId, "client": order.clientId, "ref": order.orderRef,
                "type": order.orderType, "action": order.action,
                "shares": float(number(order.totalQuantity)), "bot_owned": owned,
                "filled": float(number(trade.orderStatus.filled)),
                "protective": owned and order.tif == "GTC" and order.orderType in ("STP", "TRAIL", "LMT"),
            })
        scope.append({"ticker": claim["ticker"], "con_id": claim["con_id"],
                      "shares": int(quantity), "orders": sorted(scoped_orders, key=lambda o: (o["client"], o["id"]))})
    return scope


def _set(request_id, state, detail):
    with store.transaction() as conn:
        conn.execute("UPDATE mode_requests SET state=?,detail=? WHERE id=?", (state, detail, request_id))


def _assert_same_inventory(approved, current):
    shape = lambda rows: [(r["ticker"], r["con_id"], r["shares"]) for r in rows]
    if shape(approved) != shape(current):
        raise store.ManualOrderError("Holdings changed (possibly a fill). Review a fresh scope; mode is NOT complete.")


def reconcile_protection(ib):
    """Keep terminal identities beyond the broker's session-limited order history."""
    with store.transaction(read_only=True) as conn:
        unresolved = conn.execute("SELECT 1 FROM ui_protection p LEFT JOIN ui_order_outcomes o ON p.ref=o.ref "
                                  "WHERE o.ref IS NULL LIMIT 1").fetchone()
    if not unresolved:
        return
    trades = list(ib.trades()) + list(ib.reqCompletedOrders(apiOnly=False))
    for trade in trades:
        store.record_order_outcome(trade)


def cancel_scope(ib, approved):
    """Only explicit registry identities can authorize cancellation, never client ID alone."""
    from manual_order_worker import account
    selected = account(ib)
    current = snapshot(ib)
    _assert_same_inventory(approved, current)
    allowed = {(o["client"], o["id"], o["ref"]): o["filled"]
               for p in approved for o in p["orders"] if o["protective"]}
    original = {(o["client"], o["id"], o["ref"]) for p in approved for o in p["orders"]}
    for p in current:
        for order in p["orders"]:
            key = (order["client"], order["id"], order["ref"])
            if key not in original:
                raise store.ManualOrderError("New orders appeared after confirmation; review a fresh scope.")
            if order["bot_owned"] and not order["protective"]:
                raise store.ManualOrderError("A bot exit is in flight, not a resting protective order. Wait and review.")
    # Include completed orders so a restart never treats absence as cancellation.
    trades = list(ib.reqAllOpenOrders()) + list(ib.trades()) + list(ib.reqCompletedOrders(apiOnly=False))
    for (client_id, order_id, ref), approved_filled in allowed.items():
        matches = [t for t in trades if t.order.account == selected and t.order.clientId == client_id
                   and t.order.orderId == order_id and t.order.orderRef == ref]
        if not matches:
            raise store.ManualOrderError("Cancellation outcome unavailable after reconnect; verify in IBKR.")
        trade = matches[-1]
        if any(t.orderStatus.filled != approved_filled for t in matches) or any(t.orderStatus.status == "Filled" for t in matches):
            raise store.ManualOrderError("A protective order filled during transition; reconcile fills and review scope.")
        if trade.orderStatus.status not in ("Cancelled", "ApiCancelled"):
            if client_id != ib.client.clientId:
                raise store.ManualOrderError("Protective order belongs to a different API session; cancellation blocked.")
            ib.cancelOrder(trade.order)
            deadline = time.monotonic() + 10
            while trade.orderStatus.status not in ("Cancelled", "ApiCancelled", "Filled"):
                if not ib.isConnected() or time.monotonic() > deadline:
                    raise store.ManualOrderError("Cancellation not acknowledged. Mode remains pending; inspect IBKR.")
                ib.sleep(0.1)
            if trade.orderStatus.status == "Filled" or trade.orderStatus.filled != approved_filled:
                raise store.ManualOrderError("Order filled while cancellation was pending; review fresh holdings.")
    after = snapshot(ib)
    _assert_same_inventory(approved, after)
    if any(o["bot_owned"] for p in after for o in p["orders"]):
        raise store.ManualOrderError("Broker still reports bot orders; cancellation is not complete.")
    for trade in trades:
        if (trade.order.clientId, trade.order.orderId, trade.order.orderRef) in allowed:
            store.record_order_outcome(trade)


def adopt(ib, client, item):
    """Seed from actual executions; enable management only after both stops are echoed."""
    from manual_order_worker import account, executable_quote, number
    from orders import place_protective_stops
    from exit_rules import (hard_stop_price, prove_it_stop_level, prove_it_trail_pct,
                            _compute_dynamic_trail_pct, STOP_LOSS_PCT,
                            is_power_hold_active, POWER_HOLD_TRAIL_PCT, prove_it_is_proven)
    from market_calendar import trading_days_between
    ticker, shares = item["ticker"], item["shares"]
    if shares == 0:
        if item["orders"]:
            raise store.ManualOrderError(f"{ticker}: open orders on a flat holding require explicit reconciliation.")
        return
    selected = account(ib)
    with store.transaction(read_only=True) as conn:
        state = conn.execute("SELECT * FROM ui_management WHERE ticker=?", (ticker,)).fetchone()
        claim = conn.execute("SELECT * FROM manual_ownership WHERE ticker=?", (ticker,)).fetchone()
        request = conn.execute("SELECT * FROM manual_orders WHERE id=?", (claim["request_id"],)).fetchone()
    if not state or not state["first_fill"] or not state["basis"]:
        raise store.ManualOrderError(f"{ticker}: actual acquisition fills unavailable; takeover blocked.")
    if request and request["state"] not in ("filled", "cancelled"):
        raise store.ManualOrderError(f"{ticker}: buy outcome is unresolved; takeover blocked.")
    rows = client.table("portfolio_positions").select("*").eq("ticker", ticker).execute().data
    if not isinstance(rows, list) or len(rows) > 1:
        raise store.ManualOrderError("Ambiguous portfolio ledger.")
    if rows and rows[0].get("buy_reason") != f"UI purchase {claim['request_id']}":
        raise store.ManualOrderError(f"{ticker}: another lot owns the ledger; no silent merging.")
    if not rows and shares != state["acquired_shares"]:
        raise store.ManualOrderError(f"{ticker}: quantity differs from recorded buys; reconcile external sales first.")
    if rows and rows[0]["shares"] != shares:
        raise store.ManualOrderError(f"{ticker}: ledger/broker quantity mismatch; reconcile partial exits first.")
    contract, quote_cents = executable_quote(ib, ticker)
    if contract.conId != item["con_id"]:
        raise store.ManualOrderError("Qualified contract changed.")
    current = quote_cents / 100
    basis = float(number(state["basis"]))
    peak = max(basis, current, state["peak"], float(rows[0].get("hwm_price") or 0) if rows else 0)
    bought = datetime.fromisoformat(state["first_fill"])
    now = datetime.now(ZoneInfo("America/New_York"))
    days = trading_days_between(bought.astimezone(now.tzinfo).date(), now.date())
    position = rows[0] if rows else {
        "ticker": ticker, "shares": shares, "buy_price": basis, "buy_date": state["first_fill"],
        "buy_reason": f"UI purchase {claim['request_id']}", "buy_source": "manual",
        "hwm_date": now.date().isoformat(), "hwm_price": peak,
        "highest_unrealized_pct": (peak / basis - 1) * 100,
        # No invented historical closing evidence. The regular monitor can
        # establish a close above entry after adoption.
        "closed_above_entry": False, "scaled_out": False,
    }
    peak_pct = max(float(position.get("highest_unrealized_pct") or 0), (peak / basis - 1) * 100)
    calendar_days = (now.date() - bought.astimezone(now.tzinfo).date()).days
    power_held = is_power_hold_active(position, calendar_days)
    level, phase = prove_it_stop_level(position, basis, days, peak_pct)
    hard = hard_stop_price(position, basis, peak_pct, power_held, days)
    if not power_held and prove_it_is_proven(position, peak_pct):
        hard = max(hard, float(position.get("hard_stop_price") or 0))
    if hard >= current or (not power_held and level is not None and level >= current):
        raise store.ManualOrderError(f"{ticker}: price already below required exit level; resolve in IBKR before takeover.")
    trail = float(position.get("stop_loss_pct") or STOP_LOSS_PCT)
    if power_held:
        trail = max(trail, POWER_HOLD_TRAIL_PCT)
    else:
        trail = _compute_dynamic_trail_pct((current / basis - 1) * 100, calendar_days, trail,
                                          prove_it_trail_pct(level, current, phase)) or trail
    position.update(hwm_price=peak, highest_unrealized_pct=peak_pct,
                    stop_loss_pct=trail, hard_stop_price=hard)
    client.table("portfolio_positions").upsert(position).execute()
    sells = _active_sells(ib, selected, ticker)
    if not sells:
        # A persisted submission identity with no broker outcome is not permission
        # to retry. It may have filled while the daemon was disconnected.
        with store.transaction(read_only=True) as conn:
            previous = conn.execute("SELECT 1 FROM ui_protection WHERE ticker=?", (ticker,)).fetchone()
        if previous:
            reconcile_protection(ib)
            with store.transaction(read_only=True) as conn:
                refs = {r[0] for r in conn.execute("SELECT ref FROM ui_protection WHERE ticker=?", (ticker,))}
                terminal = {r[0] for r in conn.execute(
                    "SELECT ref FROM ui_order_outcomes WHERE status IN ('Cancelled','ApiCancelled','Filled')")}
            if not refs <= terminal:
                raise store.ManualOrderError(f"{ticker}: previous protective submission outcome unknown; never duplicate.")
        with store.takeover([ticker]):
            place_protective_stops(ib, contract, shares, trail, hard, selected)
        sells = _active_sells(ib, selected, ticker)
    if (len(sells) != 2 or {t.order.orderType for t in sells} != {"TRAIL", "STP"}
            or any(not store.registered_order(t) or t.order.totalQuantity != shares
                   or t.orderStatus.status not in ("Submitted", "PreSubmitted")
                   or t.orderStatus.filled for t in sells)
            or not sells[0].order.ocaGroup
            or any(t.order.ocaGroup != sells[0].order.ocaGroup or t.order.ocaType != 1 for t in sells)):
        raise store.ManualOrderError(f"{ticker}: complete protective bracket not broker-confirmed; mode remains pending.")
    after = snapshot(ib)
    found = next(p for p in after if p["ticker"] == ticker)
    if found["shares"] != shares:
        raise store.ManualOrderError("Inventory changed during stop placement; review fills.")


def process(ib, client):
    """Called only at an idle boundary in the execution agent, never from web."""
    with store.operation():
        with store.transaction(read_only=True) as conn:
            requests = [dict(r) for r in conn.execute(
                "SELECT * FROM mode_requests WHERE state IN ('quote_requested','preview','confirmed','applying') ORDER BY created")]
        for request in requests:
            rid = request["id"]
            if request["state"] == "preview":
                if request["expires"] < time.time():
                    _set(rid, "expired", "Scope expired without broker actions.")
                continue
            try:
                current = snapshot(ib)
                if request["state"] == "quote_requested":
                    with store.transaction() as conn:
                        conn.execute("UPDATE mode_requests SET state='preview',scope=?,expires=? WHERE id=?",
                                     (json.dumps(current), time.time() + 60, rid))
                    continue
                approved = json.loads(request["scope"])
                _assert_same_inventory(approved, current)
                if request["state"] == "confirmed" and approved != current:
                    raise store.ManualOrderError("Open orders changed since preview; review scope again.")
                _set(rid, "applying", "Awaiting broker confirmation; NOT complete.")
                if request["target"] == "CALIBRATING":
                    cancel_scope(ib, approved)
                    for item in approved:
                        client.table("exit_requests").update({
                            "status": "CANCELLED", "note": "UI ownership returned to operator"
                        }).eq("ticker", item["ticker"]).in_("status", ["PENDING", "PLACED"]).execute()
                else:
                    for item in current:
                        if any(not o["bot_owned"] for o in item["orders"]):
                            raise store.ManualOrderError("Unrelated orders exist on UI holdings; takeover blocked, nothing cancelled.")
                        adopt(ib, client, item)
                _assert_same_inventory(approved, snapshot(ib))
                with store.transaction() as conn:
                    conn.execute("UPDATE management_mode SET mode=?,revision=revision+1 WHERE id=1",
                                 (request["target"],))
                    conn.execute("UPDATE ui_management SET managed=?", (int(request["target"] == "LIVE"),))
                    conn.execute("UPDATE mode_requests SET state='applied',detail=? WHERE id=?",
                                 ("Broker checks completed. Automated buy permission unchanged.", rid))
            except Exception as exc:
                detail = str(exc) if isinstance(exc, store.ManualOrderError) else (
                    f"{type(exc).__name__}: check execution logs. Mode NOT complete.")
                _set(rid, "blocked" if request["state"] in ("confirmed", "applying") else "rejected", detail)
