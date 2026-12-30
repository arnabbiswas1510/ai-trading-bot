"""Offline tests only: all broker and cloud dependencies are fakes."""
from datetime import datetime, timezone
from types import SimpleNamespace as NS
from unittest.mock import MagicMock
from uuid import uuid4
import json
import time

from fastapi import FastAPI
from fastapi.testclient import TestClient
from ib_insync import IB, Stock, Order, LimitOrder, OrderState, OrderStatus, Trade, Execution
from ib_insync.util import UNSET_DOUBLE
import pytest

import manual_orders as store
import manual_order_worker as worker
import position_management as management
import trading_control
from backend.manual_orders_api import router
from broker_positions import BrokerPositionError, cancel_confirmed_sells, submit_sell_orders


@pytest.fixture
def ready(monkeypatch):
    trading_control.set_entries_enabled(False)
    store.service_status("ready", [], ready=True)
    monkeypatch.setenv("IBKR_ACCOUNT", "TEST")


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    import socket

    def forbidden(*args, **kwargs):
        raise AssertionError("Network access is forbidden in manual order tests")

    monkeypatch.setattr(socket.socket, "connect", forbidden)


def claim(ticker="XYZ", managed=False):
    request_id = str(uuid4())
    with store.transaction() as conn:
        conn.execute("INSERT INTO manual_ownership VALUES(?,?,?,?)", (ticker, "TEST", 10, request_id))
        conn.execute("INSERT INTO ui_management(ticker,managed,peak,first_fill,basis,acquired_shares) "
                     "VALUES(?,?,100,'2026-12-10T15:00:00+00:00',100,10)", (ticker, int(managed)))
        conn.execute("INSERT INTO position_policy VALUES(?,?,'MANUAL')",
                     (ticker, "BOT" if managed else "MANUAL"))
    return request_id


def broker(shares=10):
    ib = MagicMock()
    ib.isConnected.return_value = True
    ib.managedAccounts.return_value = ["TEST"]
    ib.client.clientId = 1
    ib.client.getReqId.side_effect = iter(range(100, 1000))
    contract = Stock("XYZ", "SMART", "USD", conId=10)
    ib.reqPositions.return_value = [NS(account="TEST", contract=contract, position=shares, avgCost=100)]
    ib.positions.side_effect = lambda: ib.reqPositions.return_value
    ib.portfolio.return_value = []
    ib.reqPnLSingle.return_value = NS(value=float("nan"), unrealizedPnL=float("nan"))
    ib.reqAllOpenOrders.return_value = []
    ib.openTrades.return_value = []
    ib.trades.return_value = []
    ib.reqCompletedOrders.return_value = []
    ib.reqExecutions.return_value = []
    ib.accountValues.return_value = [NS(account="TEST", tag=tag, currency="USD", value="10000")
                                     for tag in ("SettledCash", "TotalCashValue", "AvailableFunds", "NetLiquidation")]
    ib.accountValues.return_value.append(NS(account="TEST", tag="GrossPositionValue", currency="USD", value="0"))
    ib.accountValues.return_value.append(NS(account="TEST", tag="CashBalance", currency="USD", value="10000"))
    adapter = IB()
    ib.wrapper = adapter.wrapper
    ib.errorEvent = adapter.errorEvent
    ib._run.side_effect = adapter._run

    def download(req_id, selected, model, ledger):
        for value in ib.accountValues.return_value:
            ib.wrapper.accountUpdateMulti(req_id, value.account, getattr(value, "modelCode", ""),
                                          value.tag, value.value, value.currency)
        ib.wrapper.accountUpdateMultiEnd(req_id)

    ib.client.reqAccountUpdatesMulti.side_effect = download
    ib.whatIfOrder.return_value = NS(maxCommission="1", commissionCurrency="USD", warningText="")
    return ib


def protective(ib, *, ref="ui-protect:test", quantity=10, status="Submitted", order_type="STP"):
    order = Order(action="SELL", totalQuantity=quantity, orderType=order_type, account="TEST",
                  orderId=15, clientId=1, orderRef=ref, tif="GTC")
    trade = NS(order=order, contract=Stock("XYZ", "SMART", "USD", conId=10),
               orderStatus=NS(status=status, filled=0), fills=[])
    ib.reqAllOpenOrders.return_value = [trade]
    ib.openTrades.return_value = [trade]
    ib.trades.return_value = [trade]
    return trade


def register(trade):
    o = trade.order
    with store.transaction() as conn:
        conn.execute("INSERT INTO ui_protection VALUES(?,?,?,?,?,?,?)",
                     (o.orderRef, "XYZ", o.account, 10, o.orderId, o.clientId, o.orderType))


def mode_live():
    with store.transaction() as conn:
        conn.execute("UPDATE management_mode SET mode='LIVE'")


def quote_preview(ticker="XYZ", mode="CALIBRATING"):
    rid = str(uuid4())
    store.request_quote(rid, ticker, "1000", False)
    plan = {"account": "TEST", "account_hint": "TEST", "con_id": 10, "ticker": ticker,
            "shares": 9, "limit_cents": 10000, "reserved_cents": 91000,
            "budget_cents": 100000, "fee_buffer_cents": 1000,
            "available_cents": 1000000, "expires": time.time() + 60, "mode": mode,
            "management_policy": "BOT" if mode == "LIVE" else "MANUAL", "entry_origin": "MANUAL"}
    store.update(rid, "preview", plan=json.dumps(plan))
    return rid, plan


@pytest.mark.parametrize("value", ["nan", "inf", "-1", "0", "1.001", "1e9", "9999999999", 1, None, " 5"])
def test_invalid_money_is_rejected(value):
    with pytest.raises(store.ManualOrderError):
        store.money(value)


def test_uuid_is_idempotent_and_payload_binding_is_enforced(ready):
    rid = str(uuid4())
    first = store.request_quote(rid, "spy", "100", False)
    assert store.request_quote(rid, "SPY", "100.00", False) == first
    with pytest.raises(store.ManualOrderError, match="different"):
        store.request_quote(rid, "SPY", "101", False)
    with pytest.raises(store.ManualOrderError, match="current request"):
        store.request_quote(str(uuid4()), "QQQ", None, True)


def test_missing_capability_blocks_commands_even_with_automated_entries_enabled():
    assert trading_control.get_status()["live_entries_enabled"]
    store.service_status("Offline agent", ready=False)
    with pytest.raises(store.ManualOrderError, match="not ready"):
        store.request_quote(str(uuid4()), "SPY", "100", False)
    assert trading_control.get_status()["live_entries_enabled"]


def test_expired_preview_and_changed_mode_are_rejected(ready):
    rid, plan = quote_preview()
    mode_live()
    with pytest.raises(store.ManualOrderError, match="Mode changed"):
        store.confirm(rid, "BUY WITH AUTOMATIC EXITS")
    plan.update(mode="LIVE", expires=0)
    store.update(rid, "preview", plan=json.dumps(plan))
    with pytest.raises(store.ManualOrderError, match="expired"):
        store.confirm(rid, "BUY WITH AUTOMATIC EXITS")


def test_confirmation_is_mode_specific_idempotent_and_never_toggles_buy_permission(ready):
    rid, _ = quote_preview()
    with pytest.raises(store.ManualOrderError, match="acknowledgement"):
        store.confirm(rid, "BUY WITH AUTOMATIC EXITS")
    assert store.confirm(rid, "BUY WITHOUT AUTOMATIC EXITS")["state"] == "confirmed"
    assert store.confirm(rid, "BUY WITHOUT AUTOMATIC EXITS")["state"] == "confirmed"
    assert not trading_control.get_status()["live_entries_enabled"]
    with pytest.raises(trading_control.ControlUnavailable):
        trading_control.set_entries_enabled(True)


def test_manual_claim_guards_all_low_level_sell_writes(ready):
    claim()
    ib = broker()
    with pytest.raises(BrokerPositionError, match="operator-owned"):
        cancel_confirmed_sells(ib, "TEST", "XYZ")
    with pytest.raises(BrokerPositionError, match="operator-owned"):
        submit_sell_orders(ib, ib.reqPositions.return_value[0].contract,
                           [Order(action="SELL", totalQuantity=10, account="TEST")], "TEST")
    ib.placeOrder.assert_not_called()
    ib.cancelOrder.assert_not_called()


def test_live_managed_ui_can_sell_but_unrelated_sell_never_cancelled(ready):
    claim(managed=True)
    mode_live()
    ib = broker()
    protective(ib, ref="operator")
    with pytest.raises(BrokerPositionError, match="non-bot"):
        cancel_confirmed_sells(ib, "TEST", "XYZ")
    ib.cancelOrder.assert_not_called()
    store.require_bot_owned("LEGACY")


@pytest.mark.parametrize("manual_purchase", [True, False])
def test_bot_order_identity_is_durable_before_broker_submission(ready, manual_purchase):
    if manual_purchase:
        claim(managed=True)
    ib = broker()
    def placed(contract, order):
        with store.transaction(read_only=True) as conn:
            row = conn.execute("SELECT * FROM ui_protection WHERE ref=?", (order.orderRef,)).fetchone()
            assert row["order_id"] == order.orderId
        return NS(order=order)
    ib.placeOrder.side_effect = placed
    order = Order(action="SELL", totalQuantity=10, account="TEST", orderType="STP")
    submit_sell_orders(ib, ib.reqPositions.return_value[0].contract, [order], "TEST")
    assert order.orderRef.startswith("ui-protect:")
    assert type(order.orderId) is int
    assert order.orderId > 0


def test_missing_cloud_marker_is_not_an_empty_ownership_table(ready):
    client = MagicMock()
    client.table.return_value.select.return_value.eq.return_value.execute.return_value.data = []
    with pytest.raises(store.ManualOrderError, match="capability"):
        worker.restore_ownership(client)


def test_budget_uses_smallest_cash_tag_and_rejects_unreserved_open_orders(ready):
    ib = broker(0)
    ib.accountValues.return_value[0].value = "1200"
    _, cash = worker.broker_snapshot(ib, "TEST")
    assert cash == 120000
    protective(ib, ref="unrelated")
    with pytest.raises(store.ManualOrderError, match="Open|open"):
        worker.broker_snapshot(ib, "TEST")


@pytest.mark.parametrize("value", ["nan", "inf", "-1", "0"])
def test_bad_or_nonpositive_cash_cannot_authorize_buy(ready, monkeypatch, value):
    ib = broker(0)
    ib.accountValues.return_value[0].value = value
    client = MagicMock()
    client.table.return_value.select.return_value.eq.return_value.execute.return_value.data = []
    monkeypatch.setattr(worker, "market_open", lambda: None)
    monkeypatch.setattr(worker, "executable_quote", lambda *a: (
        Stock("XYZ", "SMART", "USD", conId=10), 10000))
    if value in ("-1", "0"):
        assert worker.broker_snapshot(ib, "TEST")[1] == 0
    with pytest.raises(store.ManualOrderError):
        worker.make_plan(ib, client, {"ticker": "XYZ", "allocation": 10000})
    ib.placeOrder.assert_not_called()


def test_whole_share_remaining_cash_and_commission_buffer(ready, monkeypatch):
    ib = broker(0)
    client = MagicMock()
    client.table.return_value.select.return_value.eq.return_value.execute.return_value.data = []
    monkeypatch.setattr(worker, "market_open", lambda: None)
    monkeypatch.setattr(worker, "executable_quote", lambda *a: (Stock("XYZ", "SMART", "USD", conId=10), 12345))
    plan, _ = worker.make_plan(ib, client, {"ticker": "XYZ", "allocation": None})
    assert plan["shares"] == 80
    assert plan["reserved_cents"] <= 1000000
    assert plan["reserved_cents"] + 12345 > 1000000
    assert plan["fee_buffer_cents"] == 10000
    ib.placeOrder.assert_not_called()


def test_submission_fence_survives_unknown_broker_response_and_is_not_replayed(ready, monkeypatch):
    rid, plan = quote_preview()
    store.confirm(rid, "BUY WITHOUT AUTOMATIC EXITS")
    ib = broker(0)
    ib.placeOrder.side_effect = TimeoutError("lost response")
    client = MagicMock()
    monkeypatch.setattr(worker, "make_plan", lambda *a: (plan, Stock("XYZ", "SMART", "USD", conId=10)))
    instance = worker.ManualOrderWorker(ib, lambda: client)
    with store.transaction(read_only=True) as conn:
        row = dict(conn.execute("SELECT * FROM manual_orders WHERE id=?", (rid,)).fetchone())
    instance.process(client, row)
    assert store.status()["orders"][0]["state"] == "unknown"
    assert store.owned_tickers() == {"XYZ"}
    instance.reconcile()
    assert store.status()["orders"][0]["state"] == "unknown"
    assert ib.placeOrder.call_count == 1
    assert ib.placeOrder.call_args.args[1].tif == "IOC"


def test_changed_price_rejects_before_claim_or_broker_write(ready, monkeypatch):
    rid, plan = quote_preview()
    store.confirm(rid, "BUY WITHOUT AUTOMATIC EXITS")
    ib, client = broker(0), MagicMock()
    monkeypatch.setattr(worker, "make_plan", lambda *a: (dict(plan, limit_cents=10001), None))
    instance = worker.ManualOrderWorker(ib, lambda: client)
    with store.transaction(read_only=True) as conn:
        row = dict(conn.execute("SELECT * FROM manual_orders WHERE id=?", (rid,)).fetchone())
    instance.process(client, row)
    assert store.status()["orders"][0]["state"] == "rejected"
    assert not store.owned_tickers()
    ib.placeOrder.assert_not_called()


def test_mode_preview_and_confirmation_leave_existing_bot_policy_unchanged(ready):
    claim(managed=True)
    mode_live()
    ib = broker()
    rid = str(uuid4())
    store.request_mode(rid, "CALIBRATING")
    management.process(ib, MagicMock())
    assert store.status()["transitions"][0]["state"] == "preview"
    assert not store.blocked_tickers()
    store.confirm_mode(rid, "NEW PURCHASES CALIBRATING")
    assert not store.blocked_tickers()
    store.require_bot_owned("XYZ")
    store.require_bot_owned("LEGACY")
    ib.placeOrder.assert_not_called()
    ib.cancelOrder.assert_not_called()
    assert store.status()["mode"]["mode"] == "CALIBRATING"
    with store.transaction(read_only=True) as conn:
        assert conn.execute("SELECT management_policy FROM position_policy").fetchone()[0] == "BOT"


def test_calibrating_default_never_cancels_existing_bot_or_external_protection(ready):
    claim(managed=True)
    mode_live()
    ib = broker()
    bot = protective(ib)
    register(bot)
    unrelated = NS(order=Order(action="SELL", totalQuantity=1, orderType="LMT", account="TEST",
                              clientId=9, orderId=99, orderRef="human", tif="GTC"),
                   contract=bot.contract, orderStatus=NS(status="Submitted", filled=0), fills=[])
    ib.reqAllOpenOrders.return_value.append(unrelated)
    ib.openTrades.return_value = list(ib.reqAllOpenOrders.return_value)
    rid = str(uuid4())
    store.request_mode(rid, "CALIBRATING")
    management.process(ib, MagicMock())
    store.confirm_mode(rid, "NEW PURCHASES CALIBRATING")
    management.process(ib, MagicMock())
    assert store.status()["transitions"][0]["state"] == "applied"
    assert store.status()["mode"]["mode"] == "CALIBRATING"
    ib.cancelOrder.assert_not_called()
    ib.placeOrder.assert_not_called()
    assert bot.orderStatus.status == "Submitted"
    store.require_bot_owned("XYZ")
    assert not trading_control.get_status()["live_entries_enabled"]


@pytest.mark.parametrize("state", ["applying", "blocked"])
def test_legacy_handover_is_blocked_without_resuming_broker_writes(ready, state):
    claim(managed=True)
    mode_live()
    ib = broker()
    trade = protective(ib)
    register(trade)
    rid = str(uuid4())
    with store.transaction() as conn:
        conn.execute("INSERT INTO mode_requests(id,target,revision,state,scope,created,expires,protocol) "
                     "VALUES(?,'CALIBRATING',0,?,'[]',?,?,1)",
                     (rid, state, time.time(), time.time() + 60))
    store.initialize()
    with pytest.raises(store.ManualOrderError, match="Legacy handover"):
        management.process(ib, MagicMock())
    with pytest.raises(store.ManualOrderError, match="legacy transition"):
        store.request_mode(str(uuid4()), "CALIBRATING")
    with pytest.raises(store.ManualOrderError, match="transition pending"):
        store.request_quote(str(uuid4()), "SPY", "100", False)
    assert store.status()["transitions"][0]["state"] == state
    assert store.status()["mode"]["mode"] == "LIVE"
    ib.cancelOrder.assert_not_called()
    ib.placeOrder.assert_not_called()


def test_startup_never_cancels_and_missing_snapshot_cannot_complete(ready):
    claim()
    ib = broker()
    protective(ib)
    management.process(ib, MagicMock())
    ib.cancelOrder.assert_not_called()
    ib.reqAllOpenOrders.return_value = None
    with pytest.raises(store.ManualOrderError, match="Incomplete"):
        management.snapshot(ib)


def test_live_default_never_adopts_existing_manual_positions_or_enables_entries(ready, monkeypatch):
    claim()
    ib = broker()
    rid = str(uuid4())
    store.request_mode(rid, "LIVE")
    management.process(ib, MagicMock())
    store.confirm_mode(rid, "NEW PURCHASES LIVE")
    adopt = MagicMock(side_effect=AssertionError("Existing manual policy must never change"))
    monkeypatch.setattr(management, "adopt", adopt)
    management.process(ib, MagicMock())
    worker.ManualOrderWorker(ib, MagicMock()).manage_live(MagicMock())
    assert store.status()["mode"]["mode"] == "LIVE"
    assert store.status()["transitions"][0]["state"] == "applied"
    assert store.blocked_tickers() == {"XYZ"}
    assert not trading_control.get_status()["live_entries_enabled"]
    adopt.assert_not_called()
    ib.placeOrder.assert_not_called()
    ib.cancelOrder.assert_not_called()


def test_empty_live_transition_is_durable_but_still_no_auto_buys(ready):
    ib = broker(0)
    rid = str(uuid4())
    store.request_mode(rid, "LIVE")
    management.process(ib, MagicMock())
    store.confirm_mode(rid, "NEW PURCHASES LIVE")
    management.process(ib, MagicMock())
    store.initialize()
    assert store.status()["mode"]["mode"] == "LIVE"
    assert not trading_control.get_status()["live_entries_enabled"]
    ib.placeOrder.assert_not_called()


def test_both_modes_need_no_extra_password_but_require_protocol_and_strict_types(ready, monkeypatch):
    app = FastAPI()
    app.include_router(router)
    api = TestClient(app)
    monkeypatch.delenv("MANUAL_ORDER_PASSWORD", raising=False)
    assert api.get("/api/manual-orders").status_code == 409
    assert api.get("/api/manual-orders", headers={"X-Manual-Orders": "1"}).status_code == 409
    headers = {"X-Manual-Orders": "2"}
    response = api.get("/api/manual-orders", headers=headers)
    assert response.status_code == 200
    assert response.headers["Cache-Control"] == "no-store"
    assert api.post("/api/manual-orders", headers=headers, json={
        "request_id": str(uuid4()), "ticker": "SPY", "remaining": "false", "allocation": "100",
    }).status_code == 422
    mode_live()
    assert api.get("/api/manual-orders", headers=headers).status_code == 200
    response = api.post("/api/manual-orders", headers=headers, json={
        "request_id": str(uuid4()), "ticker": "SPY", "allocation": "100",
    })
    assert response.status_code == 200
    assert response.json()["state"] == "quote_requested"


def test_stale_command_heartbeat_does_not_expire_protective_authority(ready):
    with store.transaction() as conn:
        conn.execute("UPDATE manual_service SET updated=0")
    store.require_bot_owned("LEGACY")
    with pytest.raises(store.ManualOrderError, match="not ready"):
        store.request_quote(str(uuid4()), "SPY", "100", False)
    trading_control.set_entries_enabled(True)
    with trading_control.entry_submission():
        pass
    store.ownership_verified(False)
    with pytest.raises(store.ManualOrderError, match="unverified"):
        store.require_bot_owned("LEGACY")
    with pytest.raises(trading_control.EntryDisabled, match="unverified"):
        with trading_control.entry_submission():
            pytest.fail("unverified ownership must also prevent new automatic risk")


def test_equity_minus_gross_caps_cash_inflated_by_unsettled_external_purchase(ready):
    ib = broker(0)
    next(v for v in ib.accountValues.return_value if v.tag == "GrossPositionValue").value = "9000"
    assert worker.broker_snapshot(ib, "TEST")[1] == 100000


def test_live_default_does_not_touch_orphan_protection_on_existing_manual_position(ready):
    claim()
    ib = broker(0)
    trade = protective(ib)
    register(trade)
    rid = str(uuid4())
    store.request_mode(rid, "LIVE")
    management.process(ib, MagicMock())
    store.confirm_mode(rid, "NEW PURCHASES LIVE")
    management.process(ib, MagicMock())
    assert store.status()["transitions"][0]["state"] == "applied"
    assert store.status()["mode"]["mode"] == "LIVE"
    assert store.blocked_tickers() == {"XYZ"}
    ib.cancelOrder.assert_not_called()
    ib.placeOrder.assert_not_called()


def test_real_adoption_primitives_use_fill_cost_age_and_registered_oca(ready, monkeypatch):
    request_id = claim(managed=True)
    with store.transaction() as conn:
        conn.execute("UPDATE ui_management SET managed=0 WHERE ticker='XYZ'")
    ib, client = broker(), MagicMock()
    # Broker averageCost is deliberately wrong: acquisition fills are the basis.
    ib.reqPositions.return_value[0].avgCost = 180
    client.table.return_value.select.return_value.eq.return_value.execute.return_value.data = []
    monkeypatch.setattr(worker, "executable_quote", lambda *a: (
        Stock("XYZ", "SMART", "USD", conId=10), 10100))
    import orders
    monkeypatch.setattr(orders.ea, "get_ibkr_account", lambda *a: "TEST")
    active = []
    ib.reqAllOpenOrders.side_effect = lambda: list(active)
    ib.openTrades.side_effect = lambda: list(active)
    def place(contract, order):
        order.clientId = ib.client.clientId
        trade = NS(contract=contract, order=order,
                   orderStatus=NS(status="Submitted", filled=0), fills=[])
        active.append(trade)
        return trade
    ib.placeOrder.side_effect = place
    management.adopt(ib, client, {"ticker": "XYZ", "shares": 10, "con_id": 10, "orders": []})
    row = client.table.return_value.upsert.call_args.args[0]
    assert row["buy_price"] == 100
    assert row["buy_date"] == "2026-12-10T15:00:00+00:00"
    assert row["buy_reason"] == f"UI purchase {request_id}"
    assert row["closed_above_entry"] is False
    assert row["hwm_price"] == 101
    assert ib.placeOrder.call_count == 2
    assert {t.order.orderType for t in active} == {"STP", "TRAIL"}
    assert all(t.order.orderRef.startswith("ui-protect:") for t in active)
    assert active[0].order.ocaGroup == active[1].order.ocaGroup
    assert active[0].order.transmit is False
    assert active[1].order.transmit is True
    # Preparing protection does not itself activate management before confirmation.
    assert "XYZ" in store.blocked_tickers()


def test_partial_fill_already_in_explicit_scope_can_cancel_remaining_protection(ready):
    claim(managed=True)
    mode_live()
    ib = broker(8)
    trade = protective(ib)
    trade.orderStatus.filled = 2
    register(trade)
    def cancel(order):
        trade.orderStatus.status = "Cancelled"
        ib.reqAllOpenOrders.return_value = []
        ib.openTrades.return_value = []
    ib.cancelOrder.side_effect = cancel
    scope = management.snapshot(ib)
    assert scope[0]["orders"][0]["filled"] == 2
    management.cancel_scope(ib, scope)
    assert store.status()["mode"]["mode"] == "LIVE"
    ib.cancelOrder.assert_called_once()


def test_missing_cancel_acknowledgement_never_completes_explicit_cancellation(ready, monkeypatch):
    claim(managed=True)
    mode_live()
    ib = broker()
    trade = protective(ib)
    register(trade)
    scope = management.snapshot(ib)
    ticks = iter([0, 11])
    monkeypatch.setattr(management.time, "monotonic", lambda: next(ticks))
    with pytest.raises(store.ManualOrderError, match="not acknowledged"):
        management.cancel_scope(ib, scope)
    assert store.status()["mode"]["mode"] == "LIVE"
    ib.placeOrder.assert_not_called()
    with store.transaction(read_only=True) as conn:
        assert conn.execute("SELECT * FROM ui_order_outcomes").fetchall() == []


def test_ui_monitor_never_scales_sells_rotates_or_repairs_in_calibrating(ready):
    claim()
    from tests.test_prove_it_stop import _make_pos, _make_ib, _make_sb, _run, BD_DAY0
    from unittest.mock import patch
    import execution_agent as ea
    pos = _make_pos(buy_date=BD_DAY0, closed_above_entry=False)
    pos["ticker"] = "XYZ"
    with patch.object(ea, "place_protective_stops") as stops, \
         patch.object(ea, "execute_scale_out") as scale, \
         patch.object(ea, "run_market_open_buys") as rotation:
        sell, arm = _run(_make_ib([pos]), _make_sb([pos]), 90)
    sell.assert_not_called()
    arm.assert_not_called()
    stops.assert_not_called()
    scale.assert_not_called()
    rotation.assert_not_called()


def test_order_reference_alone_cannot_authorize_cancel(ready):
    claim(managed=True)
    mode_live()
    ib = broker()
    trade = protective(ib)
    register(trade)
    trade.order.orderId += 1
    with pytest.raises(BrokerPositionError, match="non-bot"):
        cancel_confirmed_sells(ib, "TEST", "XYZ")
    ib.cancelOrder.assert_not_called()


def test_confirmed_cancellation_is_durable_beyond_broker_session_history(ready):
    claim(managed=True)
    mode_live()
    ib = broker()
    trade = protective(ib)
    register(trade)
    def cancel(order):
        trade.orderStatus.status = "Cancelled"
        ib.reqAllOpenOrders.return_value = []
        ib.openTrades.return_value = []
    ib.cancelOrder.side_effect = cancel
    cancel_confirmed_sells(ib, "TEST", "XYZ")
    ib.trades.return_value = []
    ib.reqCompletedOrders.return_value = []
    store.initialize()
    management.reconcile_protection(ib)
    with store.transaction(read_only=True) as conn:
        outcome = conn.execute("SELECT * FROM ui_order_outcomes WHERE ref=?", (trade.order.orderRef,)).fetchone()
    assert outcome["status"] == "Cancelled"
    assert outcome["filled"] == 0


def test_reservations_release_only_after_two_completed_subsequent_sessions(ready):
    rid, plan = quote_preview()
    terminal = datetime(2026, 12, 10, 15, tzinfo=timezone.utc).timestamp()
    store.update(rid, "filled", order_id=100, filled=9, terminal_at=terminal)
    with store.transaction(read_only=True) as conn:
        assert worker.held_reservations(conn, datetime(2026, 12, 11, 22, tzinfo=timezone.utc)) == plan["reserved_cents"]
        assert worker.held_reservations(conn, datetime(2026, 12, 14, 22, tzinfo=timezone.utc)) == 0
    store.update(rid, "unknown")
    with store.transaction(read_only=True) as conn:
        assert worker.held_reservations(conn, datetime(2027, 1, 1, tzinfo=timezone.utc)) == plan["reserved_cents"]


@pytest.fixture
def submitted_manual_order(ready):
    rid, plan = quote_preview()
    store.update(rid, "working", account="TEST", order_id=100)
    with store.transaction() as conn:
        conn.execute("INSERT INTO manual_ownership VALUES('XYZ','TEST',10,?)", (rid,))
        conn.execute("INSERT INTO ui_management(ticker) VALUES('XYZ')")
        conn.execute("INSERT INTO position_policy VALUES('XYZ','MANUAL','MANUAL')")
    return rid, plan


def completed_buy(rid, reported, executions, status="Cancelled"):
    """Exercise the real offline callbacks used by reqCompletedOrders/reqExecutions."""
    adapter = IB()
    wrapper = adapter.wrapper
    contract = Stock("XYZ", "SMART", "USD", conId=10)
    order = LimitOrder("BUY", 9, 100, account="TEST", orderId=100, clientId=1,
                       permId=900, orderRef=f"manual:{rid}", tif="IOC")
    order.filledQuantity = reported
    wrapper._results["completedOrders"] = []
    wrapper.completedOrder(contract, order, OrderState(status=status))
    wrapper._futures[7] = object()
    wrapper._results[7] = []
    for index, shares in enumerate(executions):
        wrapper.execDetails(7, contract, Execution(
            execId=f"exec-{index}", acctNumber="TEST", orderId=100, clientId=1, permId=900,
            orderRef=order.orderRef, side="BOT", shares=shares, price=100 + index,
            time=datetime(2026, 12, 10, 15, index, tzinfo=timezone.utc)))
    trade = wrapper._results["completedOrders"][0]
    assert trade.orderStatus.filled == 0  # Adapter default, NOT cumulative fills.
    ib = broker(sum(executions))
    ib.reqCompletedOrders.return_value = [trade]
    ib.reqExecutions.return_value = list(wrapper._results[7])
    ib.trades.return_value = adapter.trades()
    return ib, trade


@pytest.mark.parametrize("reported,executions,status,expected", [
    (9, [4, 5], "Filled", "filled"),
    (3, [1, 2], "Cancelled", "cancelled"),
    (3, [1, 2], "ApiCancelled", "cancelled"),
    (0, [], "Cancelled", "cancelled"),
    (UNSET_DOUBLE, [], "Cancelled", "unknown"),
    (None, [], "Cancelled", "unknown"),
    (UNSET_DOUBLE, [1, 2], "Cancelled", "unknown"),
    (3, [], "Cancelled", "unknown"),
    (3, [1], "Cancelled", "unknown"),
    (0, [1, 2], "Cancelled", "unknown"),
    (2, [1, 2], "Cancelled", "unknown"),
    (10, [4, 5], "Filled", "unknown"),
    (3, [4, 5], "Cancelled", "unknown"),
    (3, [1, 2], "Filled", "unknown"),
    (-1, [], "Cancelled", "unknown"),
    (0.5, [], "Cancelled", "unknown"),
    (float("nan"), [], "Cancelled", "unknown"),
    (float("inf"), [], "Cancelled", "unknown"),
    (UNSET_DOUBLE, [4, 5], "Filled", "filled"),
])
def test_completed_buy_uses_adapter_quantity_and_execution_ids(
        submitted_manual_order, reported, executions, status, expected):
    rid, plan = submitted_manual_order
    ib, trade = completed_buy(rid, reported, executions, status)
    instance = worker.ManualOrderWorker(ib, MagicMock())
    instance.reconcile()
    result = store.status()["orders"][0]
    assert result["state"] == expected
    if expected in ("cancelled", "filled"):
        assert result["filled"] == sum(executions)
        with store.transaction(read_only=True) as conn:
            row = conn.execute("SELECT * FROM ui_management WHERE ticker='XYZ'").fetchone()
            if executions:
                assert row["acquired_shares"] == sum(executions)
                assert row["basis"] == pytest.approx(
                    sum(shares * (100 + i) for i, shares in enumerate(executions)) / sum(executions))
            else:
                assert row["first_fill"] is None
                assert worker.held_reservations(conn) == 0
    # Both queries and trade.fills contain the same execution IDs; never double count.
    assert len(trade.fills) == len(executions)
    ib.placeOrder.assert_not_called()
    ib.cancelOrder.assert_not_called()


@pytest.mark.parametrize("live_filled,expected", [(3, "cancelled"), (0, "unknown"), (4, "unknown")])
def test_completed_and_live_terminal_quantities_must_agree(submitted_manual_order, live_filled, expected):
    rid, _ = submitted_manual_order
    ib, completed = completed_buy(rid, 3, [1, 2])
    live = Trade(completed.contract, LimitOrder(
        "BUY", 9, 100, account="TEST", permId=900, orderId=100, orderRef=f"manual:{rid}"),
        OrderStatus(status="Cancelled", filled=live_filled, permId=900),
        list(completed.fills))
    ib.trades.return_value = [live]
    worker.ManualOrderWorker(ib, MagicMock()).reconcile()
    assert store.status()["orders"][0]["state"] == expected


@pytest.mark.parametrize("filled,executions,expected", [
    (0, [], "cancelled"), (3, [1, 2], "cancelled"), (0, [1, 2], "unknown"),
])
def test_live_cancel_ack_is_quantity_evidence_even_without_completed_history(
        submitted_manual_order, filled, executions, expected):
    rid, _ = submitted_manual_order
    ib, completed = completed_buy(rid, UNSET_DOUBLE, executions)
    live = Trade(completed.contract, LimitOrder(
        "BUY", 9, 100, account="TEST", orderId=100, clientId=1, permId=900,
        orderRef=f"manual:{rid}"), OrderStatus(), list(completed.fills))
    adapter = IB()
    adapter.wrapper.trades[(1, 100)] = live
    adapter.wrapper.orderStatus(100, "Cancelled", filled, 9 - filled, 100,
                                900, 0, 100, 1, "")
    ib.trades.return_value = adapter.trades()
    ib.reqCompletedOrders.return_value = []
    worker.ManualOrderWorker(ib, MagicMock()).reconcile()
    assert store.status()["orders"][0]["state"] == expected


def test_cached_completed_default_zero_is_not_a_live_zero_ack(submitted_manual_order):
    rid, _ = submitted_manual_order
    ib, _ = completed_buy(rid, UNSET_DOUBLE, [])
    ib.reqCompletedOrders.return_value = []
    worker.ManualOrderWorker(ib, MagicMock()).reconcile()
    assert store.status()["orders"][0]["state"] == "unknown"


@pytest.mark.parametrize("mutation", ["duplicate", "missing-id", "negative", "fractional", "bad-price"])
def test_invalid_execution_evidence_cannot_finalize_buy(submitted_manual_order, mutation):
    from copy import deepcopy
    rid, _ = submitted_manual_order
    ib, trade = completed_buy(rid, 3, [1, 2])
    if mutation == "duplicate":
        conflicting = deepcopy(trade.fills[0])
        conflicting.execution.shares = 2
        ib.reqExecutions.return_value.append(conflicting)
    elif mutation == "missing-id":
        trade.fills[0].execution.execId = ""
    elif mutation == "negative":
        trade.fills[0].execution.shares = -1
    elif mutation == "fractional":
        trade.fills[0].execution.shares = 0.5
    else:
        trade.fills[0].execution.price = 0
    worker.ManualOrderWorker(ib, MagicMock()).reconcile()
    assert store.status()["orders"][0]["state"] == "unknown"
    with store.transaction(read_only=True) as conn:
        assert conn.execute("SELECT first_fill FROM ui_management").fetchone()[0] is None


def test_unknown_partial_buy_recovers_after_restart_without_resubmitting(submitted_manual_order):
    rid, _ = submitted_manual_order
    ib, _ = completed_buy(rid, 3, [1])
    worker.ManualOrderWorker(ib, MagicMock()).reconcile()
    assert store.status()["orders"][0]["state"] == "unknown"
    recovered, _ = completed_buy(rid, 3, [1, 2])
    recovered.trades.return_value = []  # No previous session's live Trade.
    worker.ManualOrderWorker(recovered, MagicMock()).reconcile()
    assert store.status()["orders"][0]["state"] == "cancelled"
    assert store.status()["orders"][0]["filled"] == 3
    recovered.reqCompletedOrders.return_value = []
    recovered.reqExecutions.return_value = []
    worker.ManualOrderWorker(recovered, MagicMock()).reconcile()
    assert store.status()["orders"][0]["state"] == "cancelled"
    ib.placeOrder.assert_not_called()
    recovered.placeOrder.assert_not_called()


def test_cancelled_buy_cannot_erase_previously_confirmed_fills(submitted_manual_order):
    rid, _ = submitted_manual_order
    store.update(rid, "partial", filled=3, avg_price=100)
    ib, _ = completed_buy(rid, 0, [])
    worker.ManualOrderWorker(ib, MagicMock()).reconcile()
    result = store.status()["orders"][0]
    assert result["state"] == "unknown"
    assert result["filled"] == 3


def test_bot_policy_partial_ioc_is_protected_even_in_calibrating_mode(submitted_manual_order, monkeypatch):
    rid, plan = submitted_manual_order
    plan.update(mode="LIVE", management_policy="BOT")
    store.update(rid, "working", plan=json.dumps(plan))
    with store.transaction() as conn:
        conn.execute("UPDATE position_policy SET management_policy='BOT' WHERE ticker='XYZ'")
    ib, _ = completed_buy(rid, 3, [1, 2])
    client = MagicMock()
    client.rpc.return_value.execute.return_value.data = True
    client.table.return_value.select.return_value.eq.return_value.execute.return_value.data = []
    monkeypatch.setattr(worker, "executable_quote", lambda *a: (
        Stock("XYZ", "SMART", "USD", conId=10), 10100))
    import orders
    monkeypatch.setattr(orders.ea, "get_ibkr_account", lambda *a: "TEST")
    active = []
    ib.reqAllOpenOrders.side_effect = lambda: list(active)
    ib.openTrades.side_effect = lambda: list(active)
    def place(contract, order):
        order.clientId = 1
        trade = Trade(contract, order, OrderStatus(status="Submitted"))
        active.append(trade)
        return trade
    ib.placeOrder.side_effect = place
    instance = worker.ManualOrderWorker(ib, lambda: client)
    instance.reconcile()
    instance.book_terminal(client)
    instance.manage_live(client)
    assert store.status()["orders"][0]["state"] == "cancelled"
    assert not store.blocked_tickers()
    assert len(active) == 2
    assert all(t.order.action == "SELL" and t.order.totalQuantity == 3 for t in active)
    assert {t.order.orderType for t in active} == {"STP", "TRAIL"}
    assert store.status()["mode"]["mode"] == "CALIBRATING"
    assert store.status()["orders"][0]["booked"] == 1
    with store.transaction(read_only=True) as conn:
        store.require_stable(conn)  # Terminal outcome also releases the command queue.
