"""Execution-agent-only adapter for explicitly confirmed, cash-funded limit buys."""
from datetime import datetime, timezone, timedelta
from decimal import Decimal, ROUND_CEILING
import json
import math
import os
import time
import fcntl
from pathlib import Path
from zoneinfo import ZoneInfo

from ib_insync import Stock, LimitOrder
from ib_insync.util import UNSET_DOUBLE

import manual_orders as store
import trading_control
from broker_positions import require_no_short_positions
from market_calendar import session_bounds


def number(value):
    try:
        result = Decimal(str(value))
    except Exception as exc:
        raise store.ManualOrderError("Broker returned invalid numeric data.") from exc
    if not result.is_finite() or abs(result) > Decimal("1000000000"):
        raise store.ManualOrderError("Broker returned missing or non-finite numeric data.")
    return result


def reported_fill_quantity(trade, completed=False):
    # completedOrder constructs a fresh OrderStatus whose filled=0 is only a
    # default. Its actual cumulative quantity is decoded onto Order instead.
    reported = getattr(trade.order, "filledQuantity", None)
    # Completed trades also enter ib.trades(), including on subsequent polls.
    # Unlike orderStatus callbacks, completedOrder does not populate status.permId.
    completed = completed or bool(trade.order.permId and not trade.orderStatus.permId)
    if not completed and reported in (None, UNSET_DOUBLE):
        reported = getattr(trade.orderStatus, "filled", None)
    if reported in (None, UNSET_DOUBLE):
        return None
    quantity = number(reported)
    if quantity < 0 or quantity != quantity.to_integral_value():
        raise store.ManualOrderError("Invalid broker fill quantity.")
    return quantity


def account(ib):
    selected = os.environ.get("IBKR_ACCOUNT", "")
    if not selected or selected not in ib.managedAccounts():
        raise store.ManualOrderError("Set and verify an explicit IBKR_ACCOUNT before manual orders.")
    # The legacy account selector must resolve the same account used for risk monitoring.
    return selected


def market_open(now=None):
    now = now or datetime.now(timezone.utc)
    day = now.astimezone(ZoneInfo("America/New_York")).date()
    bounds = session_bounds(day)
    if not bounds or not bounds[0] <= now < bounds[1] - timedelta(minutes=2):
        raise store.ManualOrderError("Manual orders require a regular NYSE session, at least two minutes before close.")


@store.guarded_sell
def restore_ownership(client):
    """Cloud backup is checked before imports/protection; never adopt a manual lot."""
    store.ownership_verified(False)
    store.service_status("Verifying ownership; broker writes temporarily fenced.")
    capability = client.table("manual_order_schema").select("version").eq("id", 1).execute().data
    if capability != [{"version": store.PROTOCOL}]:
        raise store.ManualOrderError("Manual schema/service-role capability unavailable; apply migration first.")
    rows = client.table("manual_position_ownership").select(
        "ticker,account_id,con_id,request_id"
    ).execute().data
    if not isinstance(rows, list):
        raise store.ManualOrderError("Manual ownership schema unavailable.")
    with store.transaction() as conn:
        for row in rows:
            old = conn.execute("SELECT * FROM manual_ownership WHERE ticker=?", (row["ticker"],)).fetchone()
            values = (row["account_id"], row["con_id"], row["request_id"])
            if old and (old["account"], old["con_id"], old["request_id"]) != values:
                raise store.ManualOrderError("Ownership conflict: operator reconciliation required.")
            conn.execute("INSERT OR IGNORE INTO manual_ownership VALUES(?,?,?,?)",
                         (row["ticker"], *values))
            conn.execute("INSERT OR IGNORE INTO ui_management(ticker) VALUES(?)", (row["ticker"],))
    store.ownership_verified(True)
    store.service_status("Ownership verified by compatible execution agent.", ready=True)
    return rows


def broker_snapshot(ib, selected):
    positions = require_no_short_positions(ib, selected)
    previous = ib.RequestTimeout
    try:
        ib.RequestTimeout = 10
        trades = ib.reqAllOpenOrders()
        ib.reqAccountUpdates(selected)
    finally:
        ib.RequestTimeout = previous
    if not isinstance(trades, list) or not ib.isConnected():
        raise store.ManualOrderError("Incomplete broker snapshot.")
    # Reject rather than guess reservations for orders submitted in TWS/other clients.
    pending = list(trades) + list(ib.openTrades())
    for trade in pending:
        order = trade.order
        if not order.account:
            raise store.ManualOrderError("An open broker order has no account; cash cannot be authorized.")
        if order.account == selected and not (
                order.action == "SELL" and store.registered_order(trade)
                and order.orderType in ("STP", "TRAIL", "LMT") and order.tif == "GTC"):
            raise store.ManualOrderError("Unreserved/open broker orders exist; finish them before another manual buy.")
    values = ib.accountValues(selected)
    def tag(name):
        matches = {number(v.value) for v in values
                   if v.account == selected and v.tag == name and v.currency == "USD"}
        if len(matches) != 1:
            raise store.ManualOrderError(f"Missing/ambiguous USD {name}; no borrowing is authorized.")
        return matches.pop()
    # SettledCash excludes sale proceeds not yet settled; AvailableFunds accounts
    # for broker holds but is NEVER used alone (it can include margin credit).
    gross = tag("GrossPositionValue")
    if gross < 0:
        raise store.ManualOrderError("Invalid gross exposure; cash authorization blocked.")
    # TotalCashValue can still include money committed to an unsettled purchase.
    # Equity less gross exposure caps that cash even for purchases made outside
    # this queue, whose debits are not in held_reservations().
    uninvested_equity = tag("NetLiquidation") - gross
    cash = min(tag("SettledCash"), tag("TotalCashValue"), tag("AvailableFunds"), uninvested_equity)
    if any(number(v.value) < 0 for v in values
           if v.account == selected and v.tag == "CashBalance" and v.currency != "BASE"):
        raise store.ManualOrderError("Negative currency cash balance: manual buying blocked.")
    if cash <= 0:
        raise store.ManualOrderError("No positive settled, nonborrowed USD cash available.")
    return positions, int(cash * 100)


def held_reservations(conn, now=None):
    """Keep debits through two completed trading sessions, even if cash tags lag."""
    now = now or datetime.now(timezone.utc)
    total = 0
    rows = conn.execute("SELECT * FROM manual_orders WHERE order_id IS NOT NULL").fetchall()
    for row in rows:
        if row["state"] == "cancelled" and row["filled"] == 0:
            continue
        release = False
        if row["terminal_at"] and row["state"] in ("filled", "cancelled"):
            day = datetime.fromtimestamp(row["terminal_at"], timezone.utc).astimezone(
                ZoneInfo("America/New_York")).date() + timedelta(days=1)
            completed = 0
            while day <= now.astimezone(ZoneInfo("America/New_York")).date():
                bounds = session_bounds(day)
                if bounds and now > bounds[1]:
                    completed += 1
                day += timedelta(days=1)
            release = completed >= 2
        if not release:
            total += json.loads(row["plan"])["reserved_cents"]
    return total


def executable_quote(ib, ticker):
    contracts = ib.qualifyContracts(Stock(ticker, "SMART", "USD"))
    if len(contracts) != 1:
        raise store.ManualOrderError("Symbol did not resolve to exactly one stock/ETF contract.")
    contract = contracts[0]
    if (contract.secType != "STK" or contract.currency != "USD"
            or contract.symbol != ticker or contract.conId <= 0):
        raise store.ManualOrderError("Only unambiguous USD stock/ETF contracts are supported.")
    ib.reqMarketDataType(1)
    quote = ib.reqMktData(contract, "", False, False)
    try:
        deadline = time.monotonic() + 8
        while time.monotonic() < deadline:
            ib.sleep(0.1)
            if quote.time and quote.marketDataType == 1 and quote.ask > 0 and quote.bid > 0:
                break
        now = datetime.now(timezone.utc)
        if (quote.time is None or quote.time.tzinfo is None
                or not 0 <= (now - quote.time).total_seconds() <= 5
                or quote.marketDataType != 1):
            raise store.ManualOrderError("Fresh real-time bid/ask unavailable; delayed/frozen quotes are not executable.")
        bid, ask = number(quote.bid), number(quote.ask)
        if bid < 1 or ask < bid or ask / bid > Decimal("1.02"):
            raise store.ManualOrderError("Invalid, sub-dollar, or wider-than-2% bid/ask spread.")
        limit = (ask * 100).to_integral_value(rounding=ROUND_CEILING)
        return contract, int(limit)
    finally:
        ib.cancelMktData(contract)


def make_plan(ib, client, row):
    market_open()
    selected = account(ib)
    positions, cash = broker_snapshot(ib, selected)
    from config import MAX_POSITIONS
    if len([p for p in positions if p.position > 0]) >= MAX_POSITIONS:
        raise store.ManualOrderError(f"Account already occupies all {MAX_POSITIONS} position slots.")
    if any(p.contract.symbol == row["ticker"] and p.position != 0 for p in positions):
        raise store.ManualOrderError("Ticker already exists at broker; mixing ownership is not supported.")
    bot_rows = client.table("portfolio_positions").select("ticker").eq("ticker", row["ticker"]).execute().data
    if bot_rows:
        raise store.ManualOrderError("Ticker belongs to the bot ledger; manual purchase blocked.")
    contract, limit_cents = executable_quote(ib, row["ticker"])
    with store.transaction() as conn:
        store.require_automation_off(conn)
        store.require_stable(conn)
        if row["ticker"] in store.owned_tickers(conn):
            raise store.ManualOrderError("Ticker already has manual ownership.")
        spendable = cash - held_reservations(conn)
        mode = store.mode_status(conn)["mode"]
    budget = spendable if row["allocation"] is None else row["allocation"]
    if budget <= 0 or budget > spendable:
        raise store.ManualOrderError("Allocation exceeds conservative settled cash after reserved purchases.")
    fee_buffer = max(500, (budget + 99) // 100)
    shares = (budget - fee_buffer) // limit_cents
    if shares < 1:
        raise store.ManualOrderError("Allocation cannot fund one whole share plus fees and cash buffer.")
    estimate = ib.whatIfOrder(contract, LimitOrder("BUY", shares, limit_cents / 100, account=selected))
    commission = number(estimate.maxCommission)
    if estimate.commissionCurrency != "USD" or commission < 0 or int(commission * 200) > fee_buffer:
        raise store.ManualOrderError("Broker fee estimate missing or exceeds the reserved commission allowance.")
    if getattr(estimate, "warningText", ""):
        raise store.ManualOrderError("Broker order preview returned a warning; review the account in IBKR.")
    return {
        "account": selected, "con_id": contract.conId, "ticker": row["ticker"],
        "shares": shares, "limit_cents": limit_cents, "budget_cents": budget,
        "fee_buffer_cents": fee_buffer, "reserved_cents": shares * limit_cents + fee_buffer,
        "available_cents": spendable, "expires": time.time() + 60,
        "account_hint": selected[-4:],
        "mode": mode,
    }, contract


class ManualOrderWorker:
    def __init__(self, ib, client_factory):
        self.ib = ib
        self.client_factory = client_factory
        self.busy = False
        store.initialize()

    def tick(self):
        if self.busy or not self.ib.isConnected():
            return
        self.busy = True
        lock = None
        try:
            path = Path(os.environ.get("TRADING_CONTROL_PATH", trading_control.DEFAULT_PATH))
            lock = path.with_suffix(".manual-worker.lock").open("a")
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return
            client = self.client_factory()
            restore_ownership(client)
            self.reconcile()
            import position_management
            position_management.reconcile_protection(self.ib)
            position_management.process(self.ib, client)
            with store.transaction() as conn:
                rows = [dict(r) for r in conn.execute(
                    "SELECT * FROM manual_orders WHERE state IN ('quote_requested','preview','confirmed') ORDER BY created")]
            for row in rows:
                self.process(client, row)
            detail = None
            try:
                self.manage_live(client)
            except Exception as exc:
                detail = ("LIVE protection NOT confirmed: " + str(exc) if isinstance(exc, store.ManualOrderError)
                          else f"LIVE protection NOT confirmed ({type(exc).__name__}); inspect IBKR and logs.")
            self.holdings(detail=detail)
        except Exception as exc:
            # Do not expose account values or broker exception payloads through HTTP.
            store.service_status(f"Manual worker blocked ({type(exc).__name__}); check execution-agent logs.")
            print(f"Manual-order worker blocked: {type(exc).__name__}: {exc}")
        finally:
            if lock:
                lock.close()
            self.busy = False

    @store.guarded_sell
    def process(self, client, row):
        if row["state"] == "preview":
            if time.time() > json.loads(row["plan"])["expires"]:
                store.update(row["id"], "expired", "Preview expired without submission.")
            return
        submitted = False
        try:
            if row["state"] == "quote_requested":
                plan, _ = make_plan(self.ib, client, row)
                with store.transaction() as conn:
                    conn.execute("UPDATE manual_orders SET state='preview',plan=?,updated=? "
                                 "WHERE id=? AND state='quote_requested'",
                                 (json.dumps(plan), time.time(), row["id"]))
                return
            approved = json.loads(row["plan"])
            if time.time() > approved["expires"]:
                raise store.ManualOrderError("Confirmation expired before execution; request a fresh preview.")
            fresh, contract = make_plan(self.ib, client, row)
            if (fresh["account"] != approved["account"] or fresh["con_id"] != approved["con_id"]
                    or fresh["mode"] != approved["mode"]
                    or fresh["limit_cents"] > approved["limit_cents"]
                    or fresh["available_cents"] < approved["reserved_cents"]):
                raise store.ManualOrderError("Price, account, contract or cash changed; request and confirm a new preview.")
            # Cloud ownership is durable BEFORE any broker write. A timeout is not
            # permission to retry the buy; recovery restores this claim.
            claim = {"ticker": row["ticker"], "account_id": approved["account"],
                     "con_id": approved["con_id"], "request_id": row["id"]}
            client.table("manual_position_ownership").insert(claim).execute()
            order_id = self.ib.client.getReqId()
            with store.transaction() as conn:
                store.require_automation_off(conn)
                current = conn.execute("SELECT state FROM manual_orders WHERE id=?", (row["id"],)).fetchone()
                if current["state"] != "confirmed":
                    raise store.ManualOrderError("Request discarded before submission.")
                conn.execute("INSERT INTO manual_ownership VALUES(?,?,?,?)",
                             (row["ticker"], approved["account"], approved["con_id"], row["id"]))
                conn.execute("INSERT OR IGNORE INTO ui_management(ticker) VALUES(?)", (row["ticker"],))
                conn.execute("UPDATE manual_orders SET state='submitting',account=?,order_id=?,updated=? WHERE id=?",
                             (approved["account"], order_id, time.time(), row["id"]))
            # Durable submitting fence survives a crash both before and after the
            # call. It is never replayed, even when broker history is unavailable.
            submitted = True
            order = LimitOrder("BUY", approved["shares"], approved["limit_cents"] / 100,
                               account=approved["account"], tif="IOC", outsideRth=False,
                               orderId=order_id, orderRef=f"manual:{row['id']}")
            self.ib.placeOrder(contract, order)
            store.update(row["id"], "working", "IOC limit submitted; awaiting broker acknowledgement/fills.")
        except Exception as exc:
            state = "unknown" if submitted else "rejected"
            detail = str(exc) if isinstance(exc, store.ManualOrderError) else (
                f"{type(exc).__name__}: check broker and execution-agent logs; no automatic retry.")
            store.update(row["id"], state, detail)

    def reconcile(self):
        with store.transaction() as conn:
            rows = [dict(r) for r in conn.execute(
                "SELECT * FROM manual_orders WHERE state IN ('submitting','working','partial','unknown')")]
        if not rows:
            return
        trades = [(t, False) for t in list(self.ib.reqAllOpenOrders()) + list(self.ib.trades())]
        trades += [(t, True) for t in self.ib.reqCompletedOrders(apiOnly=False)]
        executions = self.ib.reqExecutions()
        for row in rows:
            plan = json.loads(row["plan"])
            ref = f"manual:{row['id']}"
            matches = [(t, completed) for t, completed in trades
                       if t.order.orderRef == ref and t.order.account == row["account"]
                       and t.contract.conId == plan["con_id"]]
            fills = {}
            try:
                candidates = list(executions) + [f for t, _ in matches for f in t.fills]
                for fill in candidates:
                    execution = fill.execution
                    if (execution.orderRef != ref or execution.acctNumber != row["account"]
                            or fill.contract.conId != plan["con_id"] or execution.side != "BOT"):
                        continue
                    shares, price = number(execution.shares), number(execution.price)
                    if not execution.execId or shares <= 0 or shares != shares.to_integral_value() or price <= 0:
                        raise store.ManualOrderError("Invalid execution evidence.")
                    old = fills.get(execution.execId)
                    if old and (number(old.execution.shares), number(old.execution.price)) != (shares, price):
                        raise store.ManualOrderError("Conflicting execution ID.")
                    fills[execution.execId] = fill
                qty = sum((float(number(f.execution.shares)) for f in fills.values()), 0.0)
                avg = (sum(float(number(f.execution.price)) * float(number(f.execution.shares))
                           for f in fills.values()) / qty) if qty else None
                terminal_counts = [reported_fill_quantity(t, completed) for t, completed in matches
                                   if t.orderStatus.status in ("Filled", "Cancelled", "ApiCancelled")]
                if (qty > plan["shares"] or qty < row["filled"]
                        or any(count is not None and count != qty for count in terminal_counts)
                        or any(t.orderStatus.status == "Filled" and qty != plan["shares"] for t, _ in matches)):
                    raise store.ManualOrderError("Conflicting or incomplete fill evidence.")
            except store.ManualOrderError:
                store.update(row["id"], "unknown", "Conflicting or incomplete fill evidence; reconcile in IBKR.")
                continue
            statuses = {t.orderStatus.status for t, _ in matches}
            values = {"filled": max(qty, row["filled"]), "avg_price": avg or row["avg_price"]}
            if qty and avg and qty >= row["filled"]:
                first = min(f.execution.time for f in fills.values()).isoformat()
                with store.transaction() as conn:
                    conn.execute("UPDATE ui_management SET first_fill=COALESCE(first_fill,?),basis=?,"
                                 "acquired_shares=?,peak=MAX(peak,?) WHERE ticker=?",
                                 (first, avg, qty, avg, row["ticker"]))
            if qty == plan["shares"]:
                store.update(row["id"], "filled", "All shares confirmed by executions.",
                             terminal_at=time.time(), **values)
            elif statuses & {"Cancelled", "ApiCancelled"}:
                # Cancellation alone cannot prove missed fills across reconnects.
                if any(count is not None for count in terminal_counts):
                    store.update(row["id"], "cancelled", "Broker cancelled the unfilled remainder; filled shares follow their confirmed management authority.",
                                 terminal_at=time.time(), **values)
                else:
                    store.update(row["id"], "unknown", "Cancellation/fill evidence incomplete.", **values)
            elif statuses & {"Submitted", "PreSubmitted", "PendingSubmit", "PendingCancel"}:
                store.update(row["id"], "partial" if qty else "working",
                             "Partial fill; cancellation of IOC remainder not yet confirmed." if qty else "Awaiting IOC outcome.", **values)
            else:
                store.update(row["id"], "unknown", "No conclusive broker outcome. Never resubmit; inspect IBKR.", **values)

    def manage_live(self, client):
        import position_management
        with store.operation():
            with store.transaction(read_only=True) as conn:
                if store.pending_mode(conn) or store.mode_status(conn)["mode"] != "LIVE":
                    return
                waiting = {r[0] for r in conn.execute("SELECT ticker FROM ui_management WHERE managed=0")}
            if not waiting:
                return
            for item in position_management.snapshot(self.ib):
                if item["ticker"] not in waiting or not item["shares"]:
                    continue
                position_management.adopt(self.ib, client, item)
                with store.transaction() as conn:
                    conn.execute("UPDATE ui_management SET managed=1 WHERE ticker=?", (item["ticker"],))

    def holdings(self, detail=None):
        with store.transaction() as conn:
            claims = [dict(r) for r in conn.execute("SELECT * FROM manual_ownership")]
        if not claims:
            store.service_status("Ready. Manual buying requires automated entries OFF.", [], ready=True)
            return
        selected = account(self.ib)
        positions = require_no_short_positions(self.ib, selected)
        marks = {p.contract.conId: p for p in self.ib.portfolio(selected)}
        holdings = []
        for claim in claims:
            if claim["account"] != selected:
                raise store.ManualOrderError("Configured account differs from persistent manual ownership.")
            position = next((p for p in positions if p.contract.conId == claim["con_id"]), None)
            qty = position.position if position else 0
            mark = marks.get(claim["con_id"])
            valid = mark and mark.position == qty and math.isfinite(mark.marketPrice) and mark.marketPrice > 0
            holdings.append({
                "ticker": claim["ticker"], "shares": qty,
                "buy_price": position.avgCost if position else None,
                "current_price": mark.marketPrice if valid else None,
                "market_value": mark.marketValue if valid else None,
                "unrealized_pnl": mark.unrealizedPNL if valid else None,
                "price_source": "IBKR" if valid else "UNAVAILABLE",
                "ibkr_synced_at": datetime.now(timezone.utc).isoformat(),
                "management": "MANUAL / TRANSITION" if claim["ticker"] in store.blocked_tickers() else "AUTOMATIC",
            })
            if valid:
                with store.transaction() as conn:
                    conn.execute("UPDATE ui_management SET peak=MAX(peak,?) WHERE ticker=?",
                                 (mark.marketPrice, claim["ticker"]))
        store.service_status(detail or "UI holdings shown below. Pending mode changes are not completed transitions.",
                             holdings, ready=True)
