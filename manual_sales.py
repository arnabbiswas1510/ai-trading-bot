"""Explicit, inventory-bounded manual sales and protection restoration.

Nothing here connects to a broker at import time. All writes require a confirmed
durable request and run under manual_orders.operation().
"""
import json
import time
from uuid import uuid4

from ib_insync import Order

import manual_orders as store
from broker_positions import _active_sells, require_no_short_positions, submit_sell_orders


def ledger_position(client, ticker):
    rows = client.table("portfolio_positions").select("*").eq("ticker", ticker).execute().data
    if not isinstance(rows, list) or len(rows) > 1:
        raise store.ManualOrderError("Position ledger unavailable or ambiguous.")
    return rows[0] if rows else None


def protection_shape(trade):
    from manual_order_worker import number
    order = trade.order
    return {
        "ref": order.orderRef, "order_id": order.orderId, "client_id": order.clientId,
        "type": order.orderType, "shares": int(number(order.totalQuantity)),
        "filled": float(number(trade.orderStatus.filled)), "oca": order.ocaGroup,
        "oca_type": order.ocaType, "limit": order.lmtPrice, "stop": order.auxPrice,
        "trail_percent": order.trailingPercent, "trail_stop": order.trailStopPrice,
    }


def sale_inventory(ib, selected, ticker):
    positions = [p for p in require_no_short_positions(ib, selected)
                 if p.contract.symbol == ticker and p.position > 0]
    if len(positions) != 1 or not float(positions[0].position).is_integer():
        raise store.ManualOrderError("No unambiguous whole-share long holding; fractional holdings need IBKR.")
    position = positions[0]
    if position.contract.currency != "USD":
        raise store.ManualOrderError("Only USD stock and ETF holdings can be sold here.")
    trades = _active_sells(ib, selected, ticker)
    trades = list({(t.order.clientId, t.order.orderId): t for t in trades}.values())
    if any(t.contract.conId != position.contract.conId or not store.registered_order(t)
           or not t.order.orderRef.startswith("ui-protect:")
           or t.order.clientId != ib.client.clientId
           or t.order.orderType not in ("STP", "TRAIL", "LMT") or t.order.tif != "GTC"
           or t.orderStatus.status not in ("Submitted", "PreSubmitted")
           or t.orderStatus.filled for t in trades):
        raise store.ManualOrderError(
            "An unregistered/external or in-flight sell exists. Resolve it in IBKR; this site never cancels it.")
    # A same-ticker buy can change inventory even while sell cancellation is awaited.
    for trade in list(ib.reqAllOpenOrders()) + list(ib.openTrades()):
        if trade.contract.symbol == ticker and (
                not trade.order.account or
                (trade.order.account == selected and trade.order.action != "SELL")):
            raise store.ManualOrderError("A conflicting order is still pending for this holding.")
    if len(trades) > 1 and (not trades[0].order.ocaGroup or any(
            t.order.ocaGroup != trades[0].order.ocaGroup or t.order.ocaType != 1
            or t.order.totalQuantity != position.position for t in trades)):
        raise store.ManualOrderError("Protection is not a single blocking OCA group; review in IBKR.")
    unique = {(t.order.clientId, t.order.orderId): t for t in trades}
    return position, list(unique.values())


def make_sale_plan(ib, client, row):
    from manual_order_worker import account, executable_quote, market_open, number
    market_open()
    selected = account(ib)
    position, protective = sale_inventory(ib, selected, row["ticker"])
    shares = row["quantity"]
    if shares > position.position:
        raise store.ManualOrderError("Requested shares exceed the fresh broker holding; short sales are forbidden.")
    recorded = ledger_position(client, row["ticker"])
    if recorded and (recorded["shares"] != position.position or not recorded.get("buy_date")
                     or number(recorded.get("buy_price")) <= 0):
        raise store.ManualOrderError("Broker and acquisition ledger disagree; reconcile before selling here.")
    with store.transaction(read_only=True) as conn:
        policy = conn.execute("SELECT * FROM position_policy WHERE ticker=?", (row["ticker"],)).fetchone()
    management = policy["management_policy"] if policy else (
        recorded.get("management_policy") or "BOT" if recorded else "MANUAL")
    origin = policy["order_origin"] if policy else (recorded.get("entry_origin") if recorded else None)
    contract, limit_cents = executable_quote(ib, row["ticker"], side="SELL")
    if contract.conId != position.contract.conId:
        raise store.ManualOrderError("Qualified sale contract differs from the holding.")
    from ib_insync import LimitOrder
    estimate = ib.whatIfOrder(contract, LimitOrder("SELL", shares, limit_cents / 100, account=selected))
    fee = number(estimate.maxCommission)
    if fee < 0 or estimate.commissionCurrency != "USD" or getattr(estimate, "warningText", ""):
        raise store.ManualOrderError("Broker sale preview returned missing fees or a warning; review in IBKR.")
    return {
        "account": selected, "account_hint": selected[-4:], "ticker": row["ticker"],
        "con_id": contract.conId, "shares": shares, "initial_shares": int(position.position),
        "limit_cents": limit_cents, "estimated_proceeds_cents": shares * limit_cents,
        "fee_buffer_cents": int(fee * 100), "expires": time.time() + 60,
        "management_policy": management, "entry_origin": origin,
        "position": recorded, "protection": sorted([protection_shape(t) for t in protective], key=lambda p: p["ref"]),
    }, contract


def cancel_sale_protection(ib, plan):
    position, trades = sale_inventory(ib, plan["account"], plan["ticker"])
    current = sorted([protection_shape(t) for t in trades], key=lambda p: p["ref"])
    if position.position != plan["initial_shares"] or current != plan["protection"]:
        raise store.ManualOrderError("Inventory/protection changed after preview; no sale submitted.")
    for trade in trades:
        ib.cancelOrder(trade.order)
    deadline = time.monotonic() + 10
    while any(t.orderStatus.status not in ("Cancelled", "ApiCancelled", "Filled") for t in trades):
        if not ib.isConnected() or time.monotonic() > deadline:
            raise store.ManualOrderError("Protection cancellation not acknowledged; inspect IBKR before further actions.")
        ib.sleep(0.1)
    if any(t.orderStatus.status == "Filled" or t.orderStatus.filled for t in trades):
        raise store.ManualOrderError("Protection filled during cancellation. Sale aborted; reconcile broker fills.")
    after, remaining_orders = sale_inventory(ib, plan["account"], plan["ticker"])
    if after.position != plan["initial_shares"] or remaining_orders:
        raise store.ManualOrderError("Holdings changed or orders remain after cancellation. No sale submitted.")
    for trade in trades:
        store.record_order_outcome(trade)


def restore_sale_protection(ib, row, plan):
    """Recreate only the previewed protection for the broker-confirmed remainder."""
    from manual_order_worker import account
    with store.transaction(read_only=True) as conn:
        approved = conn.execute("SELECT * FROM manual_orders WHERE id=?", (row["id"],)).fetchone()
    if (not approved or approved["action"] != "SELL" or approved["protocol"] != store.PROTOCOL
            or approved["state"] not in ("filled", "cancelled") or approved["order_id"] is None
            or approved["filled"] != row["filled"] or json.loads(approved["plan"]) != plan
            or account(ib) != plan["account"]):
        raise store.ManualOrderError("Recovery requires a durable, terminal sale in the selected account.")
    remaining = plan["initial_shares"] - row["filled"]
    positions = [p for p in require_no_short_positions(ib, plan["account"])
                 if p.contract.conId == plan["con_id"]]
    quantity = sum(p.position for p in positions)
    if quantity != remaining:
        raise store.ManualOrderError("Sale outcome and broker inventory disagree; protection recovery blocked.")
    if remaining <= 0 or plan["management_policy"] != "BOT" or not plan["protection"]:
        return
    active = _active_sells(ib, plan["account"], plan["ticker"])
    with store.transaction(read_only=True) as conn:
        recovery = conn.execute("SELECT refs FROM manual_recovery WHERE request_id=?", (row["id"],)).fetchone()
    if recovery:
        expected = set(json.loads(recovery[0]))
        if ({t.order.orderRef for t in active} == expected
                and len(active) == len(expected) and all(
                    store.registered_order(t) and t.order.totalQuantity == remaining
                    and t.orderStatus.status in ("Submitted", "PreSubmitted")
                    and not t.orderStatus.filled for t in active)):
            return
        raise store.ManualOrderError("Replacement protection not confirmed; inspect IBKR. Never duplicate uncertain stops.")
    if active:
        raise store.ManualOrderError("Unexpected orders block protection restoration.")
    orders = []
    group = f"PROT_{plan['ticker']}_{uuid4().hex}" if len(plan["protection"]) > 1 else ""
    for saved in plan["protection"]:
        order = Order(action="SELL", totalQuantity=remaining, account=plan["account"],
                      orderType=saved["type"], tif="GTC", ocaGroup=group, ocaType=1 if group else 0,
                      lmtPrice=saved["limit"], auxPrice=saved["stop"],
                      trailingPercent=saved["trail_percent"], trailStopPrice=saved["trail_stop"],
                      orderRef=f"ui-protect:{uuid4().hex}", orderId=ib.client.getReqId())
        orders.append(order)
    with store.transaction() as conn:
        conn.execute("INSERT INTO manual_recovery VALUES(?,?)",
                     (row["id"], json.dumps([o.orderRef for o in orders])))
        for order in orders:
            conn.execute("INSERT INTO ui_protection VALUES(?,?,?,?,?,?,?)",
                         (order.orderRef, plan["ticker"], plan["account"], plan["con_id"],
                          order.orderId, ib.client.clientId, order.orderType))
    with store.takeover([plan["ticker"]], recovery=True):
        submit_sell_orders(ib, positions[0].contract, orders, plan["account"])
    ib.sleep(1)
    restore_sale_protection(ib, row, plan)
