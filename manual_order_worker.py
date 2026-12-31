"""Execution-agent-only adapter for confirmed real purchases and sales."""
from datetime import datetime, timezone, timedelta
from decimal import Decimal, ROUND_CEILING, ROUND_FLOOR
import asyncio
import json
import math
import os
import time
import fcntl
from pathlib import Path
from zoneinfo import ZoneInfo

from ib_insync import AccountValue, Stock, LimitOrder
from ib_insync.util import UNSET_DOUBLE

import manual_orders as store
import trading_control
from broker_positions import require_no_short_positions
from ibkr_data import build_ibkr_price_map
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
        "ticker,account_id,con_id,request_id,management_policy,entry_origin"
    ).execute().data
    if not isinstance(rows, list):
        raise store.ManualOrderError("Manual ownership schema unavailable.")
    with store.transaction(read_only=True) as conn:
        if store.owned_tickers(conn) - {r["ticker"] for r in rows}:
            raise store.ManualOrderError("A local ownership claim is missing from Supabase; reconcile instead of assuming authority.")
        if store.pending_mode(conn):
            raise store.ManualOrderError("Legacy handover unresolved. Reconcile ownership before enabling the new site.")
        if conn.execute("SELECT 1 FROM manual_orders WHERE protocol<2 AND state IN "
                        "('submitting','working','partial','unknown')").fetchone():
            raise store.ManualOrderError("Legacy order outcome unresolved. Reconcile it before upgrading ownership.")
    for row in rows:
        policy = row.get("management_policy")
        if policy is None:
            with store.transaction(read_only=True) as conn:
                old = conn.execute("SELECT * FROM manual_ownership WHERE ticker=?", (row["ticker"],)).fetchone()
                state = conn.execute("SELECT managed FROM ui_management WHERE ticker=?", (row["ticker"],)).fetchone()
            if not old or not state or (old["account"], old["con_id"], old["request_id"]) != (
                    row["account_id"], row["con_id"], row["request_id"]):
                raise store.ManualOrderError("Legacy policy needs the original ownership volume; never infer it from current mode.")
            policy = "BOT" if state["managed"] else "MANUAL"
            client.table("manual_position_ownership").update({"management_policy": policy}).eq(
                "ticker", row["ticker"]).is_("management_policy", "null").execute()
            verified = client.table("manual_position_ownership").select("management_policy").eq(
                "ticker", row["ticker"]).execute().data
            if verified != [{"management_policy": policy}]:
                raise store.ManualOrderError("Legacy ownership upgrade could not be verified.")
        if policy not in ("BOT", "MANUAL") or row.get("entry_origin") != "MANUAL":
            raise store.ManualOrderError("Invalid cloud ownership policy.")
        with store.transaction() as conn:
            old = conn.execute("SELECT * FROM manual_ownership WHERE ticker=?", (row["ticker"],)).fetchone()
            values = (row["account_id"], row["con_id"], row["request_id"])
            if old and (old["account"], old["con_id"], old["request_id"]) != values:
                raise store.ManualOrderError("Ownership conflict: operator reconciliation required.")
            conn.execute("INSERT OR IGNORE INTO manual_ownership VALUES(?,?,?,?)",
                         (row["ticker"], *values))
            conn.execute("INSERT OR IGNORE INTO ui_management(ticker) VALUES(?)", (row["ticker"],))
            existing = conn.execute("SELECT * FROM position_policy WHERE ticker=?", (row["ticker"],)).fetchone()
            if existing and existing["management_policy"] != policy:
                raise store.ManualOrderError("Fixed management policy conflict.")
            conn.execute("INSERT OR IGNORE INTO position_policy VALUES(?,?,'MANUAL')", (row["ticker"], policy))
    store.ownership_verified(True)
    store.service_status("Ownership verified by compatible execution agent.", ready=True)
    return rows


def fresh_cash_values(ib, selected):
    """Download only this request's account-wide values, never the SDK cache."""
    req_id = ib.client.getReqId()
    future = ib.wrapper.startReq(req_id)
    values = []
    errors = []
    original = ib.wrapper.accountUpdateMulti

    def collect(request_id, owner, model, tag, value, currency):
        if request_id == req_id and owner == selected and model == "" and not future.done():
            values.append(AccountValue(owner, tag, value, currency, model))
        original(request_id, owner, model, tag, value, currency)

    def request_error(request_id, code, message, contract):
        if request_id == req_id:
            error = store.ManualOrderError(
                f"Broker cash snapshot rejected (IBKR error {code}); purchases remain blocked.")
            errors.append(error)
            if not future.done():
                future.set_exception(error)

    ib.wrapper.accountUpdateMulti = collect
    ib.errorEvent += request_error
    try:
        # Like the observer's download, a unique multi-account request avoids
        # taking over or re-waiting on the executor's legacy subscription.
        ib.client.reqAccountUpdatesMulti(req_id, selected, "", False)
        ib._run(asyncio.wait_for(future, 10))
        if errors:
            raise errors[0]
        if not ib.isConnected():
            raise store.ManualOrderError("Broker disconnected during cash snapshot; purchases remain blocked.")
        return values
    except (TimeoutError, asyncio.TimeoutError) as exc:
        raise store.ManualOrderError("Broker cash snapshot timed out; purchases remain blocked.") from exc
    except ConnectionError as exc:
        raise store.ManualOrderError("Broker disconnected during cash snapshot; purchases remain blocked.") from exc
    finally:
        ib.wrapper.accountUpdateMulti = original
        ib.errorEvent -= request_error
        try:
            ib.client.cancelAccountUpdatesMulti(req_id)
        finally:
            future.cancel()
            ib.wrapper._endReq(req_id)
            ib.wrapper._results.pop(req_id, None)


def settled_cash(values, today):
    amounts = set()
    for value in values:
        if value.currency != "USD":
            continue
        if value.tag == "SettledCash":
            amounts.add(number(value.value))
        elif value.tag == "SettledCashByDate":
            parts = value.value.split(":") if isinstance(value.value, str) else []
            if len(parts) != 2 or len(parts[0]) != 8 or not parts[0].isascii() or not parts[0].isdigit():
                raise store.ManualOrderError("Unsupported USD settlement schedule; purchases remain blocked.")
            try:
                settlement_date = datetime.strptime(parts[0], "%Y%m%d").date()
            except ValueError as exc:
                raise store.ManualOrderError("Invalid USD settlement date; purchases remain blocked.") from exc
            if settlement_date != today:
                raise store.ManualOrderError("USD settlement date is not today; purchases remain blocked.")
            amounts.add(number(parts[1]))
    if len(amounts) != 1:
        raise store.ManualOrderError("Missing/ambiguous USD settled cash; no borrowing is authorized.")
    return amounts.pop()


def currency_cash(values):
    balances = {}
    for value in values:
        if value.tag not in ("CashBalance", "$LEDGER-CashBalance") or value.currency == "BASE":
            continue
        if not value.currency:
            raise store.ManualOrderError("Missing cash ledger currency; purchases remain blocked.")
        amount = number(value.value)
        if amount < 0:
            raise store.ManualOrderError("Negative currency cash balance: manual buying blocked.")
        balances.setdefault(value.currency, set()).add(amount)
    if "USD" not in balances or any(len(amounts) != 1 for amounts in balances.values()):
        raise store.ManualOrderError("Missing/ambiguous currency cash ledger; no borrowing is authorized.")
    return next(iter(balances["USD"]))


def holding_valuation(position, mark, previous, now):
    """Display-only marks; never supply these to order or protection decisions."""
    def finite(value):
        return (isinstance(value, (int, float)) and not isinstance(value, bool)
                and math.isfinite(value) and abs(value) < UNSET_DOUBLE)

    empty = {"current_price": None, "market_value": None, "unrealized_pnl": None,
             "price_source": "UNAVAILABLE", "price_status": "UNAVAILABLE",
             "ibkr_synced_at": None, "valuation_estimated": False}
    if (mark is not None and mark.account == position.account
            and mark.contract.conId == position.contract.conId
            and mark.contract.symbol == position.contract.symbol
            and mark.position == position.position
            and finite(mark.marketPrice) and mark.marketPrice > 0
            and finite(mark.marketValue) and mark.marketValue > 0
            and finite(mark.unrealizedPNL)):
        pnl = mark.unrealizedPNL
        estimated = not getattr(mark, "unrealizedPNLReported", True)
        if estimated:
            if not finite(position.avgCost) or position.avgCost <= 0:
                return empty
            pnl = mark.marketValue - position.avgCost * position.position
            if not finite(pnl):
                return empty
        return {"current_price": mark.marketPrice, "market_value": mark.marketValue,
                "unrealized_pnl": pnl, "price_source": "IBKR",
                "price_status": "CURRENT", "ibkr_synced_at": now.isoformat(),
                "valuation_estimated": estimated}
    if not previous or previous.get("ticker") != position.contract.symbol:
        return empty
    try:
        observed = datetime.fromisoformat(previous["ibkr_synced_at"])
    except (KeyError, TypeError, ValueError):
        return empty
    price = previous.get("current_price")
    if (observed.tzinfo is None or observed > now or not finite(price) or price <= 0
            or previous.get("price_source") != "IBKR"):
        return empty
    unchanged = (previous.get("shares") == position.position
                 and previous.get("buy_price") == position.avgCost)
    value, pnl = previous.get("market_value"), previous.get("unrealized_pnl")
    if not unchanged or not finite(value) or value <= 0 or not finite(pnl):
        if not finite(position.position) or position.position <= 0 or not finite(position.avgCost) or position.avgCost <= 0:
            return empty
        value = price * position.position
        pnl = value - position.avgCost * position.position
        if not finite(value) or not finite(pnl):
            return empty
        unchanged = False
    return {"current_price": price, "market_value": value, "unrealized_pnl": pnl,
            "price_source": "IBKR", "price_status": "LAST_KNOWN",
            "ibkr_synced_at": previous["ibkr_synced_at"],
            "valuation_estimated": not unchanged or bool(previous.get("valuation_estimated"))}


def broker_snapshot(ib, selected):
    positions = require_no_short_positions(ib, selected)
    previous = ib.RequestTimeout
    try:
        ib.RequestTimeout = 10
        trades = ib.reqAllOpenOrders()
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
    values = fresh_cash_values(ib, selected)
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
    today = datetime.now(ZoneInfo("America/New_York")).date()
    cash = min(settled_cash(values, today), currency_cash(values),
               tag("TotalCashValue"), tag("AvailableFunds"), uninvested_equity)
    return positions, max(0, int(cash * 100))


def held_reservations(conn, now=None):
    """Keep debits through two completed trading sessions, even if cash tags lag."""
    now = now or datetime.now(timezone.utc)
    total = 0
    rows = conn.execute("SELECT * FROM manual_orders WHERE action='BUY' AND order_id IS NOT NULL").fetchall()
    for row in rows:
        if row["state"] == "cancelled" and row["filled"] == 0:
            conn.execute("UPDATE manual_orders SET cash_reserved=0 WHERE id=?", (row["id"],))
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
        conn.execute("UPDATE manual_orders SET cash_reserved=? WHERE id=?", (int(not release), row["id"]))
    return total


def executable_quote(ib, ticker, side="BUY"):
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
        limit = ((ask if side == "BUY" else bid) * 100).to_integral_value(
            rounding=ROUND_CEILING if side == "BUY" else ROUND_FLOOR)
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
        "management_policy": "BOT" if mode == "LIVE" else "MANUAL",
        "entry_origin": "MANUAL",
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
            self.reconcile()
            self.recover_terminal_sales()
            client = self.client_factory()
            restore_ownership(client)
            import position_management
            position_management.reconcile_protection(self.ib)
            position_management.process(self.ib, client)
            with store.transaction() as conn:
                rows = [dict(r) for r in conn.execute(
                    "SELECT * FROM manual_orders WHERE state IN ('quote_requested','preview','confirmed') ORDER BY created")]
            for row in rows:
                self.process(client, row)
            self.book_terminal(client)
            detail = None
            try:
                self.manage_live(client)
            except Exception as exc:
                detail = ("LIVE protection NOT confirmed: " + str(exc) if isinstance(exc, store.ManualOrderError)
                          else f"LIVE protection NOT confirmed ({type(exc).__name__}); inspect IBKR and logs.")
            self.holdings(client, detail=detail)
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
            from manual_sales import make_sale_plan, cancel_sale_protection
            planner = make_sale_plan if row["action"] == "SELL" else make_plan
            if row["state"] == "quote_requested":
                plan, _ = planner(self.ib, client, row)
                with store.transaction() as conn:
                    conn.execute("UPDATE manual_orders SET state='preview',plan=?,updated=? "
                                 "WHERE id=? AND state='quote_requested'",
                                 (json.dumps(plan), time.time(), row["id"]))
                return
            approved = json.loads(row["plan"])
            if time.time() > approved["expires"]:
                raise store.ManualOrderError("Confirmation expired before execution; request a fresh preview.")
            fresh, contract = planner(self.ib, client, row)
            if (fresh["account"] != approved["account"] or fresh["con_id"] != approved["con_id"]
                    or (row["action"] == "BUY" and (
                        fresh["mode"] != approved["mode"]
                        or fresh["limit_cents"] > approved["limit_cents"]
                        or fresh["available_cents"] < approved["reserved_cents"]
                        or fresh["shares"] < approved["shares"]
                        or fresh["fee_buffer_cents"] > approved["fee_buffer_cents"]))
                    or (row["action"] == "SELL" and (
                        fresh["limit_cents"] < approved["limit_cents"]
                        or fresh["protection"] != approved["protection"]
                        or fresh["position"] != approved["position"]
                        or fresh["initial_shares"] != approved["initial_shares"]
                        or fresh["management_policy"] != approved["management_policy"]))):
                raise store.ManualOrderError("Price, account, contract or cash changed; request and confirm a new preview.")
            # Cloud ownership is durable BEFORE any broker write. A timeout is not
            # permission to retry the buy; recovery restores this claim.
            claim = {"ticker": row["ticker"], "account_id": approved["account"],
                     "con_id": approved["con_id"], "request_id": row["id"],
                     "management_policy": approved["management_policy"], "entry_origin": "MANUAL"}
            if row["action"] == "BUY":
                client.table("manual_position_ownership").insert(claim).execute()
            client.table("manual_order_audit").insert({
                "request_id": row["id"], "ticker": row["ticker"], "account_id": approved["account"],
                "action": row["action"], "order_origin": "MANUAL", "plan": approved,
                "management_policy": approved["management_policy"], "entry_origin": approved["entry_origin"],
            }).execute()
            order_id = self.ib.client.getReqId()
            with store.transaction() as conn:
                current = conn.execute("SELECT state FROM manual_orders WHERE id=?", (row["id"],)).fetchone()
                if current["state"] != "confirmed":
                    raise store.ManualOrderError("Request discarded before submission.")
                if row["action"] == "BUY":
                    conn.execute("INSERT INTO manual_ownership VALUES(?,?,?,?)",
                                 (row["ticker"], approved["account"], approved["con_id"], row["id"]))
                    conn.execute("INSERT OR IGNORE INTO ui_management(ticker) VALUES(?)", (row["ticker"],))
                    conn.execute("INSERT INTO position_policy VALUES(?,?,'MANUAL')",
                                 (row["ticker"], approved["management_policy"]))
                conn.execute("UPDATE manual_orders SET state='submitting',account=?,order_id=?,updated=? WHERE id=?",
                             (approved["account"], order_id, time.time(), row["id"]))
            # Durable submitting fence survives a crash both before and after the
            # call. It is never replayed, even when broker history is unavailable.
            submitted = True
            if row["action"] == "SELL":
                cancel_sale_protection(self.ib, approved)
            order = LimitOrder(row["action"], approved["shares"], approved["limit_cents"] / 100,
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
            with store.transaction(read_only=True) as conn:
                fills = {r["exec_id"]: json.loads(r["evidence"]) for r in conn.execute(
                    "SELECT * FROM manual_fills WHERE request_id=?", (row["id"],))}
            try:
                candidates = list(executions) + [f for t, _ in matches for f in t.fills]
                for fill in candidates:
                    execution = fill.execution
                    if (execution.orderRef != ref or execution.acctNumber != row["account"]
                            or fill.contract.conId != plan["con_id"]
                            or execution.side != ("BOT" if row["action"] == "BUY" else "SLD")):
                        continue
                    shares, price = number(execution.shares), number(execution.price)
                    if not execution.execId or shares <= 0 or shares != shares.to_integral_value() or price <= 0:
                        raise store.ManualOrderError("Invalid execution evidence.")
                    evidence = {"exec_id": execution.execId, "shares": float(shares),
                                "price": float(price), "time": execution.time.isoformat(),
                                "commission": None}
                    report = getattr(fill, "commissionReport", None)
                    if report and report.execId == execution.execId and report.currency == "USD":
                        try:
                            evidence["commission"] = float(number(report.commission))
                        except store.ManualOrderError:
                            pass
                    old = fills.get(execution.execId)
                    if old and any(old[k] != evidence[k] for k in ("shares", "price", "time")):
                        raise store.ManualOrderError("Conflicting execution ID.")
                    if old and evidence["commission"] is None:
                        evidence["commission"] = old["commission"]
                    fills[execution.execId] = evidence
                    with store.transaction() as conn:
                        other = conn.execute("SELECT request_id FROM manual_fills WHERE exec_id=?", (execution.execId,)).fetchone()
                        if other and other[0] != row["id"]:
                            raise store.ManualOrderError("Execution already attributed to another request.")
                        conn.execute("INSERT INTO manual_fills VALUES(?,?,?) ON CONFLICT(exec_id) "
                                     "DO UPDATE SET evidence=excluded.evidence",
                                     (execution.execId, row["id"], json.dumps(evidence)))
                qty = sum((f["shares"] for f in fills.values()), 0.0)
                avg = (sum(f["price"] * f["shares"]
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
            if row["action"] == "BUY" and qty and avg and qty >= row["filled"]:
                first = min(f["time"] for f in fills.values())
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
                if store.pending_mode(conn):
                    return
                waiting = {r[0] for r in conn.execute(
                    "SELECT m.ticker FROM ui_management m JOIN position_policy p USING(ticker) "
                    "WHERE m.managed=0 AND p.management_policy='BOT'")}
            if not waiting:
                return
            for item in position_management.snapshot(self.ib):
                if item["ticker"] not in waiting or not item["shares"]:
                    continue
                position_management.adopt(self.ib, client, item)
                with store.transaction() as conn:
                    conn.execute("UPDATE ui_management SET managed=1 WHERE ticker=?", (item["ticker"],))

    @store.guarded_sell
    def recover_terminal_sales(self):
        """Restore explicitly replaced protection even while Supabase is down."""
        from manual_sales import restore_sale_protection
        with store.transaction(read_only=True) as conn:
            rows = [dict(r) for r in conn.execute(
                "SELECT * FROM manual_orders WHERE action='SELL' AND protocol=2 AND order_id IS NOT NULL "
                "AND state IN ('filled','cancelled') AND booked=0")]
        for row in rows:
            restore_sale_protection(self.ib, row, json.loads(row["plan"]))

    @store.guarded_sell
    def book_terminal(self, client):
        from manual_sales import restore_sale_protection
        with store.transaction(read_only=True) as conn:
            rows = [dict(r) for r in conn.execute(
                "SELECT * FROM manual_orders WHERE protocol=2 AND order_id IS NOT NULL "
                "AND state IN ('filled','cancelled') AND booked=0")]
        for row in rows:
            plan = json.loads(row["plan"])
            # Protection must not wait for a cloud accounting response.
            if row["action"] == "SELL":
                restore_sale_protection(self.ib, row, plan)
                with store.transaction(read_only=True) as conn:
                    recovery = conn.execute("SELECT executions FROM manual_recovery WHERE request_id=?",
                                            (row["id"],)).fetchone()
                # Preserve later protective executions for ordinary reconciliation,
                # but never include their proceeds in the original manual sale.
                for fill in json.loads(recovery["executions"]) if recovery else []:
                    client.table("ibkr_fills").upsert(
                        {k: v for k, v in fill.items() if v is not None}, on_conflict="exec_id").execute()
            with store.transaction(read_only=True) as conn:
                evidence = [json.loads(r[0]) for r in conn.execute(
                    "SELECT evidence FROM manual_fills WHERE request_id=?", (row["id"],))]
            if sum(f["shares"] for f in evidence) != row["filled"]:
                raise store.ManualOrderError("Durable fill evidence incomplete; accounting remains fenced.")
            result = client.rpc("apply_manual_order", {"p": {
                "request_id": row["id"], "state": row["state"], "filled": row["filled"],
                "average_price": row["avg_price"], "executions": evidence,
                "first_fill": min((f["time"] for f in evidence), default=None),
                "last_fill": max((f["time"] for f in evidence), default=None),
                "commission": sum(f["commission"] for f in evidence) if evidence and all(
                    f["commission"] is not None for f in evidence) else None,
            }}).execute()
            if result.data is not True:
                raise store.ManualOrderError("Accounting commit not acknowledged; safe idempotent retry required.")
            if row["action"] == "SELL":
                if row["filled"]:
                    client.table("exit_requests").update({
                        "status": "CANCELLED", "note": "Explicit manual sale; review remaining inventory"
                    }).eq("ticker", row["ticker"]).in_("status", ["PENDING", "PLACED"]).execute()
            store.update(row["id"], row["state"], row["detail"], booked=1)

    def holdings(self, client, detail=None):
        from manual_sales import ledger_position, sale_inventory
        selected = account(self.ib)
        with store.transaction(read_only=True) as conn:
            claims = [dict(r) for r in conn.execute("SELECT * FROM manual_ownership")]
            previous = {r["con_id"]: json.loads(r["snapshot"]) for r in conn.execute(
                "SELECT con_id,snapshot FROM manual_position_marks WHERE account=?", (selected,))}
        positions = require_no_short_positions(self.ib, selected)
        previous_timeout = self.ib.RequestTimeout
        try:
            self.ib.RequestTimeout = 10
            marks = build_ibkr_price_map(self.ib, force=True)
        finally:
            self.ib.RequestTimeout = previous_timeout
        holdings = []
        new_marks = []
        if any(claim["account"] != selected for claim in claims):
            raise store.ManualOrderError("Configured account differs from persistent manual ownership.")
        for position in positions:
            if position.position <= 0:
                continue
            ticker = position.contract.symbol
            qty = position.position
            recorded = ledger_position(client, ticker)
            with store.transaction(read_only=True) as conn:
                policy = conn.execute("SELECT * FROM position_policy WHERE ticker=?", (ticker,)).fetchone()
            management = policy["management_policy"] if policy else (
                recorded.get("management_policy") or "BOT" if recorded else "MANUAL")
            valuation = holding_valuation(position, marks.get(ticker), previous.get(position.contract.conId),
                                          datetime.now(timezone.utc))
            available_to_sell, sell_error = 0, None
            try:
                available_position, _ = sale_inventory(self.ib, selected, ticker)
                available_to_sell = int(available_position.position)
            except store.ManualOrderError as exc:
                sell_error = str(exc)
            holding = {
                "ticker": ticker, "shares": qty,
                "available_to_sell": available_to_sell, "sell_blocked_reason": sell_error,
                "entry_origin": policy["order_origin"] if policy else (recorded.get("entry_origin") or "LEGACY UNKNOWN" if recorded else "EXTERNAL UNKNOWN"),
                "buy_price": position.avgCost if position else None,
                **valuation,
                "management": management,
            }
            holdings.append(holding)
            if valuation["price_status"] == "CURRENT":
                new_marks.append((selected, position.contract.conId, json.dumps(holding)))
                with store.transaction() as conn:
                    conn.execute("UPDATE ui_management SET peak=MAX(peak,?) WHERE ticker=?",
                                 (valuation["current_price"], ticker))
        with store.transaction() as conn:
            active = {p.contract.conId for p in positions if p.position > 0}
            for con_id in previous.keys() - active:
                conn.execute("DELETE FROM manual_position_marks WHERE account=? AND con_id=?", (selected, con_id))
            conn.executemany("INSERT INTO manual_position_marks VALUES(?,?,?) "
                             "ON CONFLICT(account,con_id) DO UPDATE SET snapshot=excluded.snapshot", new_marks)
        cash = {"available_cents": None, "as_of": time.time(), "source": "IBKR",
                "account_hint": selected[-4:], "error": None}
        try:
            _, available = broker_snapshot(self.ib, selected)
            with store.transaction(read_only=True) as conn:
                cash["available_cents"] = max(0, available - held_reservations(conn))
        except store.ManualOrderError as exc:
            cash["error"] = str(exc)
        store.service_status(detail or "Ready. Management is fixed at purchase; mode changes affect new purchases only.",
                             holdings, ready=True, cash=cash)
