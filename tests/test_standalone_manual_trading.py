"""Offline protocol-2 purchase, sale, recovery and fixed-policy regressions."""
from datetime import datetime, timedelta, timezone
from itertools import count
import json
import socket
from types import SimpleNamespace as NS
from unittest.mock import MagicMock
from uuid import uuid4

from ib_insync import IB, Execution, LimitOrder, OrderState, OrderStatus, Stock, Trade
import pytest

import manual_order_worker as worker
from manual_order_worker import executable_quote as real_executable_quote
import manual_orders as store
import manual_sales as sales
import trading_control
from tests.test_manual_orders import broker, claim, completed_buy, protective, quote_preview, register


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    def forbidden(*args, **kwargs):
        raise AssertionError("Standalone trading tests must never access the network")

    monkeypatch.setattr(socket.socket, "connect", forbidden)
    monkeypatch.setenv("IBKR_ACCOUNT", "TEST")
    monkeypatch.delenv("MANUAL_ORDER_PASSWORD", raising=False)
    monkeypatch.setattr(worker, "market_open", lambda: None)
    monkeypatch.setattr(worker, "executable_quote", lambda *args, **kwargs: (
        Stock("XYZ", "SMART", "USD", conId=10), 10000))
    store.service_status("Offline protocol-2 executor", [], ready=True)


def cloud(*, ownership=None, position=None, version=2, acknowledged=True):
    client = MagicMock()
    tables = {}

    def table(name):
        if name not in tables:
            tables[name] = MagicMock()
        return tables[name]

    client.table.side_effect = table
    table("manual_order_schema").select.return_value.eq.return_value.execute.return_value.data = [
        {"version": version}]
    table("manual_position_ownership").select.return_value.execute.return_value.data = ownership or []
    table("portfolio_positions").select.return_value.eq.return_value.execute.return_value.data = (
        [position] if position else [])
    client.rpc.return_value.execute.return_value.data = acknowledged
    return client


def order_row(request_id):
    with store.transaction(read_only=True) as conn:
        return dict(conn.execute("SELECT * FROM manual_orders WHERE id=?", (request_id,)).fetchone())


def live_broker(shares=10):
    ib = broker(shares)
    history = []
    ib.portfolio.return_value = []
    ib.reqAllOpenOrders.side_effect = lambda: [
        t for t in history if t.orderStatus.status not in ("Cancelled", "ApiCancelled", "Filled")]
    ib.openTrades.side_effect = ib.reqAllOpenOrders.side_effect
    ib.trades.side_effect = lambda: list(history)

    def place(contract, order):
        order.clientId = ib.client.clientId
        trade = Trade(contract, order, OrderStatus(status="Submitted", remaining=order.totalQuantity))
        history.append(trade)
        return trade

    def cancel(order):
        next(t for t in history if t.order is order).orderStatus.status = "Cancelled"

    ib.placeOrder.side_effect = place
    ib.cancelOrder.side_effect = cancel
    return ib, history


def sale_preview(ib, client, quantity=4):
    request_id = str(uuid4())
    store.request_quote(request_id, "XYZ", None, False, action="SELL", quantity=quantity)
    instance = worker.ManualOrderWorker(ib, lambda: client)
    instance.process(client, order_row(request_id))
    assert order_row(request_id)["state"] == "preview"
    store.confirm(request_id, "SELL AND REPLACE LISTED BOT PROTECTION")
    return instance, request_id, json.loads(order_row(request_id)["plan"])


def completed_sale(ib, request_id, reported, executions, *, initial=10, status="Cancelled"):
    """Use real ib_insync callbacks, including completedOrder's default filled=0."""
    row = order_row(request_id)
    plan = json.loads(row["plan"])
    adapter = IB()
    wrapper = adapter.wrapper
    contract = Stock("XYZ", "SMART", "USD", conId=10)
    order = LimitOrder("SELL", plan["shares"], plan["limit_cents"] / 100, account="TEST",
                       orderId=row["order_id"], clientId=1, permId=900,
                       orderRef=f"manual:{request_id}", tif="IOC")
    order.filledQuantity = reported
    wrapper._results["completedOrders"] = []
    wrapper.completedOrder(contract, order, OrderState(status=status))
    wrapper._futures[7] = object()
    wrapper._results[7] = []
    for index, shares in enumerate(executions):
        wrapper.execDetails(7, contract, Execution(
            execId=f"{request_id}-{index}", acctNumber="TEST", orderId=row["order_id"],
            clientId=1, permId=900, orderRef=order.orderRef, side="SLD",
            shares=shares, price=100 + index,
            time=datetime(2026, 12, 11, 15, index, tzinfo=timezone.utc)))
    ib.reqCompletedOrders.return_value = wrapper._results["completedOrders"]
    ib.reqExecutions.return_value = wrapper._results[7]
    ib.reqPositions.return_value[0].position = initial - sum(executions)
    return wrapper._results["completedOrders"][0]


def confirmed_buy_with_fills():
    request_id, plan = quote_preview()
    store.update(request_id, "working", account="TEST", order_id=100)
    with store.transaction() as conn:
        conn.execute("INSERT INTO manual_ownership VALUES('XYZ','TEST',10,?)", (request_id,))
        conn.execute("INSERT INTO ui_management(ticker) VALUES('XYZ')")
        conn.execute("INSERT INTO position_policy VALUES('XYZ','MANUAL','MANUAL')")
    ib, _ = completed_buy(request_id, 3, [1, 2])
    instance = worker.ManualOrderWorker(ib, MagicMock())
    instance.reconcile()
    assert order_row(request_id)["state"] == "cancelled"
    return instance, request_id, plan


def test_manual_buy_is_accepted_with_automated_entries_on_without_toggling_permission():
    assert trading_control.get_status()["live_entries_enabled"]
    request_id, _ = quote_preview()
    store.confirm(request_id, "BUY WITHOUT AUTOMATIC EXITS")
    assert trading_control.get_status()["live_entries_enabled"]
    with pytest.raises(trading_control.EntryDisabled, match="Manual order"):
        with trading_control.entry_submission():
            pytest.fail("Automated and manual purchases must not submit concurrently")
    with pytest.raises(store.ManualOrderError, match="current request"):
        store.request_quote(str(uuid4()), "ABC", "100", False)
    store.discard(request_id)
    assert trading_control.get_status()["live_entries_enabled"]
    with trading_control.entry_submission():
        pass


@pytest.mark.parametrize("mode,policy", [("LIVE", "BOT"), ("CALIBRATING", "MANUAL")])
def test_confirmed_buy_submits_with_automation_on_and_durably_records_fixed_policy(mode, policy):
    with store.transaction() as conn:
        conn.execute("UPDATE management_mode SET mode=?", (mode,))
    client, ib = cloud(), broker(0)
    request_id = str(uuid4())
    store.request_quote(request_id, "XYZ", "1000", False)
    instance = worker.ManualOrderWorker(ib, lambda: client)
    instance.process(client, order_row(request_id))
    plan = json.loads(order_row(request_id)["plan"])
    assert plan["management_policy"] == policy
    assert plan["entry_origin"] == "MANUAL"
    store.confirm(request_id, "BUY WITH AUTOMATIC EXITS" if mode == "LIVE" else "BUY WITHOUT AUTOMATIC EXITS")

    def submit(contract, order):
        ownership = client.table("manual_position_ownership").insert.call_args.args[0]
        assert ownership["management_policy"] == policy
        assert ownership["entry_origin"] == "MANUAL"
        assert client.table("manual_order_audit").insert.called
        assert order_row(request_id)["state"] == "submitting"
        assert order_row(request_id)["order_id"] == order.orderId
        with store.transaction(read_only=True) as conn:
            assert conn.execute("SELECT management_policy FROM position_policy").fetchone()[0] == policy
        return Trade(contract, order, OrderStatus(status="Submitted"))

    ib.placeOrder.side_effect = submit
    instance.process(client, order_row(request_id))
    assert order_row(request_id)["state"] == "working"
    ib.placeOrder.assert_called_once()
    assert trading_control.get_status()["live_entries_enabled"]
    with pytest.raises(trading_control.EntryDisabled, match="Manual order"):
        with trading_control.entry_submission():
            pytest.fail("The submitted manual buy must fence automatic entries")


@pytest.mark.parametrize("quantity", [True, False, 0, -1, 1.5, "1", None, 1000000001])
def test_sale_requires_bounded_positive_integer_quantity(quantity):
    with pytest.raises(store.ManualOrderError, match="whole-share"):
        store.request_quote(str(uuid4()), "XYZ", None, False, action="SELL", quantity=quantity)


def test_sale_uuid_binds_action_and_quantity():
    request_id = str(uuid4())
    first = store.request_quote(request_id, "XYZ", None, False, action="SELL", quantity=4)
    assert store.request_quote(request_id, "XYZ", None, False, action="SELL", quantity=4) == first
    with pytest.raises(store.ManualOrderError, match="different"):
        store.request_quote(request_id, "XYZ", None, False, action="SELL", quantity=5)
    with pytest.raises(store.ManualOrderError, match="different"):
        store.request_quote(request_id, "XYZ", "100", False)


def test_sale_oversize_is_rejected_against_broker_not_ledger():
    ib, client = broker(3), cloud()
    with pytest.raises(store.ManualOrderError, match="exceed.*broker"):
        sales.make_sale_plan(ib, client, {"ticker": "XYZ", "quantity": 4})
    ib.placeOrder.assert_not_called()
    ib.cancelOrder.assert_not_called()


def test_sale_cannot_use_another_accounts_inventory():
    ib, client = broker(), cloud()
    ib.reqPositions.return_value[0].account = "OTHER"
    with pytest.raises(store.ManualOrderError, match="long holding"):
        sales.make_sale_plan(ib, client, {"ticker": "XYZ", "quantity": 1})
    ib.placeOrder.assert_not_called()
    ib.cancelOrder.assert_not_called()


def test_sale_requires_explicit_account_visible_at_broker(monkeypatch):
    ib = broker()
    monkeypatch.setenv("IBKR_ACCOUNT", "OTHER")
    with pytest.raises(store.ManualOrderError, match="IBKR_ACCOUNT"):
        sales.make_sale_plan(ib, cloud(), {"ticker": "XYZ", "quantity": 1})
    ib.placeOrder.assert_not_called()
    ib.cancelOrder.assert_not_called()


@pytest.mark.parametrize("mutation", ["unregistered", "forged-ref", "foreign-client", "contract", "filled"])
def test_sale_never_cancels_external_or_unverified_protection(mutation):
    ib = broker()
    trade = protective(ib)
    if mutation != "unregistered":
        register(trade)
    if mutation == "forged-ref":
        trade.order.orderId += 1
    elif mutation == "foreign-client":
        trade.order.clientId = 2
    elif mutation == "contract":
        trade.contract.conId = 11
    elif mutation == "filled":
        trade.orderStatus.filled = 1
    with pytest.raises(store.ManualOrderError, match="external|in-flight"):
        sales.make_sale_plan(ib, cloud(), {"ticker": "XYZ", "quantity": 4})
    ib.placeOrder.assert_not_called()
    ib.cancelOrder.assert_not_called()


def test_sale_preview_is_read_only_and_requires_sale_specific_confirmation():
    ib, history = live_broker()
    client = cloud()
    request_id = str(uuid4())
    store.request_quote(request_id, "XYZ", None, False, action="SELL", quantity=4)
    instance = worker.ManualOrderWorker(ib, lambda: client)
    instance.process(client, order_row(request_id))
    plan = json.loads(order_row(request_id)["plan"])
    assert plan["shares"] == 4
    assert plan["initial_shares"] == 10
    assert plan["position"] is None
    assert plan["entry_origin"] is None
    assert plan["management_policy"] == "MANUAL"
    with pytest.raises(store.ManualOrderError, match="acknowledgement"):
        store.confirm(request_id, "BUY WITHOUT AUTOMATIC EXITS")
    ib.placeOrder.assert_not_called()
    ib.cancelOrder.assert_not_called()
    assert history == []


def test_manual_sale_audit_preserves_automated_acquisition_origin():
    ib, _ = live_broker()
    position = {"ticker": "XYZ", "shares": 10, "buy_price": 90,
                "buy_date": "2026-12-10T15:00:00+00:00",
                "entry_origin": "AUTOMATED", "management_policy": "BOT"}
    client = cloud(position=position)
    instance, request_id, _ = sale_preview(ib, client)
    instance.process(client, order_row(request_id))
    assert order_row(request_id)["state"] == "working"
    audit = client.table("manual_order_audit").insert.call_args.args[0]
    assert audit["action"] == "SELL"
    assert audit["order_origin"] == "MANUAL"
    assert audit["entry_origin"] == "AUTOMATED"
    assert audit["plan"]["position"] == position
    assert not store.owned_tickers()
    order = ib.placeOrder.call_args.args[1]
    assert order.tif == "IOC"
    assert order.action == "SELL"
    assert order.account == "TEST"
    assert order.totalQuantity == 4
    assert order.outsideRth is False
    assert not ib.cancelOrder.called


@pytest.mark.parametrize("race_fill", [2, 10])
def test_protection_fill_during_cancel_aborts_sale_without_retry(race_fill):
    claim(managed=True)
    ib, history = live_broker()
    protection = protective(ib)
    register(protection)
    history.append(protection)
    client = cloud()
    instance, request_id, _ = sale_preview(ib, client)

    def cancel(order):
        protection.orderStatus.status = "Filled" if race_fill == 10 else "Cancelled"
        protection.orderStatus.filled = race_fill
        ib.reqPositions.return_value[0].position -= race_fill

    ib.cancelOrder.side_effect = cancel
    instance.process(client, order_row(request_id))
    assert order_row(request_id)["state"] == "unknown"
    assert "filled" in order_row(request_id)["detail"]
    assert store.blocked_tickers() == {"XYZ"}
    store.initialize()
    restarted = worker.ManualOrderWorker(ib, lambda: client)
    restarted.reconcile()
    assert order_row(request_id)["state"] == "unknown"
    with pytest.raises(store.ManualOrderError, match="current request"):
        store.request_quote(str(uuid4()), "XYZ", None, False, action="SELL", quantity=1)
    ib.cancelOrder.assert_called_once()
    ib.placeOrder.assert_not_called()


def test_missing_protection_cancel_ack_prevents_sale(monkeypatch):
    claim(managed=True)
    ib, history = live_broker()
    protection = protective(ib)
    register(protection)
    history.append(protection)
    client = cloud()
    instance, request_id, _ = sale_preview(ib, client)
    ib.cancelOrder.side_effect = lambda order: None
    ticks = count(0, 11)
    monkeypatch.setattr(sales.time, "monotonic", lambda: next(ticks))
    instance.process(client, order_row(request_id))
    assert order_row(request_id)["state"] == "unknown"
    assert "not acknowledged" in order_row(request_id)["detail"]
    ib.placeOrder.assert_not_called()


@pytest.mark.parametrize("order_types", [("STP",), ("STP", "TRAIL")])
def test_partial_sale_recovers_after_restart_from_durable_executions_and_restores_only_remainder(order_types):
    claim(managed=True)
    ib, history = live_broker()
    protections = []
    for index, order_type in enumerate(order_types):
        protection = protective(ib, ref=f"ui-protect:old-{index}", order_type=order_type)
        protection.order.orderId += index
        protection.order.ocaGroup = "existing-oca" if len(order_types) > 1 else ""
        protection.order.ocaType = 1 if len(order_types) > 1 else 0
        register(protection)
        protections.append(protection)
        history.append(protection)
    client = cloud()
    instance, request_id, _ = sale_preview(ib, client, quantity=6)
    instance.process(client, order_row(request_id))
    assert order_row(request_id)["state"] == "working"
    history.clear()
    completed_sale(ib, request_id, 2, [1])
    instance.reconcile()
    assert order_row(request_id)["state"] == "unknown"
    store.initialize()
    restarted = worker.ManualOrderWorker(ib, lambda: client)
    completed_sale(ib, request_id, 2, [1, 1])
    # The first execution disappeared from broker history, but survived locally.
    ib.reqExecutions.return_value = ib.reqExecutions.return_value[1:]
    ib.reqCompletedOrders.return_value[0].fills.clear()
    restarted.reconcile()
    assert order_row(request_id)["state"] == "cancelled"
    assert order_row(request_id)["filled"] == 2
    assert ib.placeOrder.call_count == 1
    restarted.book_terminal(client)
    assert order_row(request_id)["booked"] == 1
    assert ib.placeOrder.call_count == 1 + len(order_types)
    assert {t.order.orderType for t in history} == set(order_types)
    assert all(t.order.totalQuantity == 8 and store.registered_order(t) for t in history)
    old_ids = {t.order.orderId for t in protections}
    old_refs = {t.order.orderRef for t in protections}
    assert all(t.order.orderId not in old_ids and t.order.orderRef not in old_refs for t in history)
    if len(order_types) > 1:
        assert history[0].order.ocaGroup == history[1].order.ocaGroup
        assert history[0].order.ocaGroup != "existing-oca"
        assert history[0].order.transmit is False
        assert history[1].order.transmit is True
        assert all(t.order.ocaType == 1 for t in history)
    assert store.blocked_tickers() == set()
    payload = client.rpc.call_args.args[1]["p"]
    assert payload["filled"] == 2
    assert len(payload["executions"]) == 2
    assert payload["average_price"] == 100.5
    restarted.book_terminal(client)
    client.rpc.assert_called_once()
    assert ib.placeOrder.call_count == 1 + len(order_types)


def test_unknown_replacement_protection_is_never_retried_or_released_after_restart():
    claim(managed=True)
    ib, history = live_broker()
    protection = protective(ib)
    register(protection)
    history.append(protection)
    client = cloud()
    instance, request_id, _ = sale_preview(ib, client)
    instance.process(client, order_row(request_id))
    history.clear()
    completed_sale(ib, request_id, 2, [2])
    instance.reconcile()
    ib.placeOrder.side_effect = TimeoutError("Lost replacement-stop response")
    with pytest.raises(TimeoutError):
        instance.book_terminal(client)
    assert order_row(request_id)["booked"] == 0
    assert ib.placeOrder.call_count == 2
    restarted = worker.ManualOrderWorker(ib, lambda: client)
    with pytest.raises(store.ManualOrderError, match="Never duplicate"):
        restarted.book_terminal(client)
    assert ib.placeOrder.call_count == 2
    assert order_row(request_id)["booked"] == 0
    assert store.blocked_tickers() == {"XYZ"}


def test_unknown_sale_response_is_never_resubmitted_after_restart():
    ib, _ = live_broker()
    client = cloud()
    instance, request_id, _ = sale_preview(ib, client)
    ib.placeOrder.side_effect = TimeoutError("Lost broker response")
    instance.process(client, order_row(request_id))
    assert order_row(request_id)["state"] == "unknown"
    saved_id = order_row(request_id)["order_id"]
    restarted = worker.ManualOrderWorker(ib, lambda: client)
    restarted.tick()
    restarted.tick()
    assert order_row(request_id)["state"] == "unknown"
    assert order_row(request_id)["order_id"] == saved_id
    ib.placeOrder.assert_called_once()
    client.rpc.assert_not_called()


@pytest.mark.parametrize("acknowledged", [False, None, 1, {}, [True]])
def test_accounting_requires_explicit_rpc_true_and_keeps_automation_fenced(acknowledged):
    instance, request_id, _ = confirmed_buy_with_fills()
    client = cloud(acknowledged=acknowledged)
    with pytest.raises(store.ManualOrderError, match="not acknowledged"):
        instance.book_terminal(client)
    assert order_row(request_id)["booked"] == 0
    with pytest.raises(trading_control.EntryDisabled, match="Manual order"):
        with trading_control.entry_submission():
            pytest.fail("Unacknowledged accounting must retain the submission fence")
    with pytest.raises(store.ManualOrderError, match="current request"):
        store.request_quote(str(uuid4()), "ABC", "100", False)
    instance.ib.placeOrder.assert_not_called()


def test_missing_durable_fill_evidence_cannot_be_booked():
    instance, request_id, _ = confirmed_buy_with_fills()
    with store.transaction() as conn:
        conn.execute("DELETE FROM manual_fills WHERE request_id=?", (request_id,))
    client = cloud()
    with pytest.raises(store.ManualOrderError, match="Durable fill evidence incomplete"):
        instance.book_terminal(client)
    assert order_row(request_id)["booked"] == 0
    client.rpc.assert_not_called()


def test_accounting_retry_uses_identical_durable_evidence_without_resubmitting():
    instance, request_id, _ = confirmed_buy_with_fills()
    client = cloud()
    client.rpc.return_value.execute.side_effect = [TimeoutError("Lost commit response"), NS(data=True)]
    with pytest.raises(TimeoutError):
        instance.book_terminal(client)
    assert order_row(request_id)["booked"] == 0
    instance.ib.reqExecutions.return_value = []
    instance.ib.reqCompletedOrders.return_value = []
    restarted = worker.ManualOrderWorker(instance.ib, lambda: client)
    restarted.book_terminal(client)
    assert order_row(request_id)["booked"] == 1
    assert client.rpc.call_args_list[0] == client.rpc.call_args_list[1]
    restarted.book_terminal(client)
    assert client.rpc.call_count == 2
    instance.ib.placeOrder.assert_not_called()


@pytest.mark.parametrize("filled", [0, 2])
def test_sale_remainder_protection_is_restored_before_cloud_accounting(filled):
    claim(managed=True)
    ib, history = live_broker()
    protection = protective(ib)
    register(protection)
    history.append(protection)
    client = cloud()
    instance, request_id, _ = sale_preview(ib, client)
    instance.process(client, order_row(request_id))
    history.clear()
    completed_sale(ib, request_id, filled, [filled] if filled else [])
    instance.reconcile()
    client.rpc.return_value.execute.side_effect = TimeoutError("Cloud unavailable")
    store.ownership_verified(False)
    with pytest.raises(TimeoutError):
        instance.book_terminal(client)
    assert len(history) == 1
    assert history[0].order.totalQuantity == 10 - filled
    assert order_row(request_id)["booked"] == 0
    with pytest.raises(store.ManualOrderError, match="unverified"):
        store.require_bot_owned("OTHER")


def test_executor_restores_terminal_sale_before_attempting_cloud_connection():
    claim(managed=True)
    ib, history = live_broker()
    protection = protective(ib)
    register(protection)
    history.append(protection)
    client = cloud()
    instance, request_id, _ = sale_preview(ib, client)
    instance.process(client, order_row(request_id))
    history.clear()
    completed_sale(ib, request_id, 2, [2])
    instance.reconcile()
    store.ownership_verified(False)
    restarted = worker.ManualOrderWorker(ib, MagicMock(side_effect=TimeoutError("Cloud unavailable")))
    restarted.tick()
    assert len(history) == 1
    assert history[0].order.totalQuantity == 8
    assert not order_row(request_id)["booked"]


def protected_sale_waiting_for_accounting():
    claim(managed=True)
    ib, history = live_broker()
    protection = protective(ib)
    register(protection)
    history.append(protection)
    client = cloud()
    instance, request_id, _ = sale_preview(ib, client)
    instance.process(client, order_row(request_id))
    history.clear()
    completed_sale(ib, request_id, 2, [2])
    instance.reconcile()
    client.rpc.return_value.execute.side_effect = TimeoutError("Cloud accounting unavailable")
    with pytest.raises(TimeoutError):
        instance.book_terminal(client)
    with store.transaction(read_only=True) as conn:
        assert conn.execute("SELECT confirmed FROM manual_recovery").fetchone()[0] == 1
    return instance, request_id, client, history[0], history


def fill_replacement(ib, trade, shares, *, exec_id="replacement-fill"):
    from ib_insync import Fill, CommissionReport
    fill = Fill(trade.contract, Execution(
        execId=exec_id, acctNumber=trade.order.account, orderId=trade.order.orderId,
        clientId=trade.order.clientId, orderRef=trade.order.orderRef, side="SLD",
        shares=shares, price=95, time=datetime(2026, 12, 11, 16, tzinfo=timezone.utc)),
        CommissionReport(), datetime(2026, 12, 11, 16, tzinfo=timezone.utc))
    trade.fills.append(fill)
    trade.orderStatus.filled += shares
    trade.orderStatus.remaining = trade.order.totalQuantity - trade.orderStatus.filled
    trade.orderStatus.status = "Filled" if not trade.orderStatus.remaining else "Submitted"
    ib.reqPositions.return_value[0].position -= shares
    ib.reqExecutions.return_value.append(fill)
    return fill


@pytest.mark.parametrize("protected_fill", [2, 8])
def test_accounting_retry_after_verified_replacement_fills_never_resubmits_protection(protected_fill):
    instance, request_id, client, replacement, history = protected_sale_waiting_for_accounting()
    original_payload = client.rpc.call_args.args[1]
    fill_replacement(instance.ib, replacement, protected_fill)
    # Capture replacement evidence without any cloud access.
    restarted = worker.ManualOrderWorker(instance.ib, MagicMock(side_effect=TimeoutError("Cloud down")))
    restarted.tick()
    assert not order_row(request_id)["booked"]
    instance.ib.reqExecutions.return_value = []
    if protected_fill == 8:
        history.clear()  # Broker session history gone; verified execution survives locally.
        instance.ib.reqCompletedOrders.return_value = []
    client.rpc.return_value.execute.side_effect = None
    restarted.book_terminal(client)
    assert order_row(request_id)["booked"]
    assert client.rpc.call_args.args[1] == original_payload
    assert original_payload["p"]["filled"] == 2  # NOT 2 + the protective fill.
    persisted = client.table("ibkr_fills").upsert.call_args.args[0]
    assert persisted["exec_id"] == "replacement-fill"
    assert persisted["shares"] == protected_fill
    assert persisted["order_origin"] == "AUTOMATED"
    assert "commission" not in persisted  # Missing fee must not overwrite a later callback.
    restarted.book_terminal(client)
    assert client.rpc.call_count == 2
    assert instance.ib.placeOrder.call_count == 2
    assert store.blocked_tickers() == set()


@pytest.mark.parametrize("mutation", ["external", "wrong-account", "wrong-order", "wrong-contract", "missing-fill"])
def test_changed_inventory_without_verified_replacement_fills_keeps_accounting_fenced(mutation):
    instance, request_id, client, replacement, _ = protected_sale_waiting_for_accounting()
    fill = fill_replacement(instance.ib, replacement, 8)
    if mutation == "external":
        fill.execution.orderRef = "external-sale"
    elif mutation == "wrong-account":
        fill.execution.acctNumber = "OTHER"
    elif mutation == "wrong-order":
        fill.execution.orderId += 1
    elif mutation == "wrong-contract":
        fill = fill._replace(contract=Stock("XYZ", "SMART", "USD", conId=11))
        replacement.fills[:] = [fill]
        instance.ib.reqExecutions.return_value = [fill]
    else:
        replacement.fills.clear()
        instance.ib.reqExecutions.return_value = []
    calls = client.rpc.call_count
    client.rpc.return_value.execute.side_effect = None
    with pytest.raises(store.ManualOrderError):
        instance.book_terminal(client)
    assert client.rpc.call_count == calls
    assert not order_row(request_id)["booked"]
    assert instance.ib.placeOrder.call_count == 2


def test_pending_replace_ack_never_marks_recovery_confirmed():
    instance, request_id, client, replacement, _ = protected_sale_waiting_for_accounting()
    with store.transaction() as conn:
        conn.execute("UPDATE manual_recovery SET confirmed=0")
    replacement.orderStatus.status = "PendingSubmit"
    client.rpc.return_value.execute.side_effect = None
    with pytest.raises(store.ManualOrderError, match="Never duplicate"):
        instance.book_terminal(client)
    with store.transaction(read_only=True) as conn:
        assert conn.execute("SELECT confirmed FROM manual_recovery").fetchone()[0] == 0
    assert not order_row(request_id)["booked"]
    assert instance.ib.placeOrder.call_count == 2


def test_recovery_upgrade_preserves_old_pending_identity_and_is_idempotent():
    instance, request_id, client, replacement, _ = protected_sale_waiting_for_accounting()
    with store.transaction() as conn:
        conn.execute("ALTER TABLE manual_recovery DROP COLUMN confirmed")
        conn.execute("ALTER TABLE manual_recovery DROP COLUMN executions")
    store.initialize()
    store.initialize()
    with store.transaction(read_only=True) as conn:
        row = dict(conn.execute("SELECT * FROM manual_recovery").fetchone())
    assert row["request_id"] == request_id
    assert json.loads(row["refs"]) == [replacement.order.orderRef]
    assert row["confirmed"] == 0
    assert row["executions"] == "[]"
    client.rpc.return_value.execute.side_effect = None
    instance.book_terminal(client)
    assert order_row(request_id)["booked"]
    assert instance.ib.placeOrder.call_count == 2


def test_replacement_execution_before_first_ack_is_proven_not_optimistically_assumed():
    instance, request_id, client, replacement, history = protected_sale_waiting_for_accounting()
    with store.transaction() as conn:
        conn.execute("UPDATE manual_recovery SET confirmed=0")
    fill_replacement(instance.ib, replacement, 8)
    instance.ib.reqCompletedOrders.return_value = []
    history.clear()  # No Submitted/Filled orderStatus; exact execution identities prove completion.
    client.rpc.return_value.execute.side_effect = None
    instance.book_terminal(client)
    assert order_row(request_id)["booked"]
    with store.transaction(read_only=True) as conn:
        assert conn.execute("SELECT confirmed FROM manual_recovery").fetchone()[0] == 1
    assert instance.ib.placeOrder.call_count == 2


def test_partial_replacement_fill_and_acknowledged_oca_sibling_cancel_survive_restart():
    claim(managed=True)
    ib, history = live_broker()
    for index, kind in enumerate(("STP", "TRAIL")):
        trade = protective(ib, ref=f"ui-protect:old-{index}", order_type=kind)
        trade.order.orderId += index
        trade.order.ocaGroup, trade.order.ocaType = "old-oca", 1
        register(trade)
        history.append(trade)
    client = cloud()
    instance, request_id, _ = sale_preview(ib, client)
    instance.process(client, order_row(request_id))
    history.clear()
    completed_sale(ib, request_id, 2, [2])
    instance.reconcile()
    instance.recover_terminal_sales()
    fill_replacement(ib, history[0], 2)
    history[1].orderStatus.status = "Cancelled"
    instance.recover_terminal_sales()
    history.pop()
    ib.reqExecutions.return_value = []
    restarted = worker.ManualOrderWorker(ib, lambda: client)
    restarted.book_terminal(client)
    assert order_row(request_id)["booked"]
    assert ib.placeOrder.call_count == 3


def test_replacement_callback_survives_cloud_failure_and_crash_before_next_worker_poll():
    from fills import persist_fill
    instance, request_id, client, replacement, history = protected_sale_waiting_for_accounting()
    fill = fill_replacement(instance.ib, replacement, 8)
    client.table("ibkr_fills").upsert.return_value.execute.side_effect = TimeoutError("Cloud down")
    with pytest.raises(TimeoutError):
        persist_fill(client, fill)
    instance.ib.reqExecutions.return_value = []
    instance.ib.reqCompletedOrders.return_value = []
    history.clear()
    restarted = worker.ManualOrderWorker(instance.ib, lambda: client)
    client.table("ibkr_fills").upsert.return_value.execute.side_effect = None
    client.rpc.return_value.execute.side_effect = None
    restarted.book_terminal(client)
    assert order_row(request_id)["booked"]
    assert instance.ib.placeOrder.call_count == 2
    assert client.table("ibkr_fills").upsert.call_args.args[0]["shares"] == 8


def test_booked_purchase_cash_reservation_still_fences_automatic_entries_until_release():
    instance, request_id, _ = confirmed_buy_with_fills()
    instance.book_terminal(cloud())
    with pytest.raises(trading_control.EntryDisabled, match="cash is reserved"):
        with trading_control.entry_submission():
            pytest.fail("Booked does not mean settled cash is available again.")
    with store.transaction() as conn:
        worker.held_reservations(conn, now=datetime.now(timezone.utc) + timedelta(days=8))
    with trading_control.entry_submission():
        pass


def test_local_policy_not_present_in_cloud_never_grants_broker_authority():
    claim(managed=True)
    with pytest.raises(store.ManualOrderError, match="missing from Supabase"):
        worker.restore_ownership(cloud())
    with pytest.raises(store.ManualOrderError, match="unverified"):
        store.require_bot_owned("XYZ")


@pytest.mark.parametrize("reference,expected", [
    ("manual:request", "MANUAL"), ("operator-entry:request", "MANUAL"),
    ("operator-exit:request", "MANUAL"), ("bot-entry:request", "AUTOMATED"),
    ("ui-protect:request", "AUTOMATED"), ("", None), ("external", None),
])
def test_execution_origin_is_explicit_and_never_guessed(reference, expected):
    from fills import persist_fill
    client = cloud()
    fill = NS(contract=Stock("XYZ", "SMART", "USD"),
              execution=Execution(execId="origin-fill", time=datetime.now(timezone.utc),
                                  side="BOT", shares=1, price=100, orderRef=reference),
              commissionReport=None)
    persist_fill(client, fill)
    written = client.table("ibkr_fills").upsert.call_args.args[0]
    assert written.get("order_origin") == expected


def test_late_fee_callback_updates_manual_accounting_by_execution_id():
    from fills import update_fill_commission
    client = cloud()
    assert update_fill_commission(client, "specific-fill", 1.25)
    client.rpc.assert_called_once_with("sync_manual_commission", {
        "p_exec_id": "specific-fill", "p_commission": 1.25})


def test_registered_operator_exit_can_cancel_its_own_remainder_but_is_not_bot_protection():
    from broker_positions import cancel_confirmed_sells, submit_sell_orders
    claim(managed=True)
    ib, history = live_broker()
    contract = ib.reqPositions.return_value[0].contract
    order = LimitOrder("SELL", 5, 100, account="TEST", tif="GTC")
    trade = submit_sell_orders(ib, contract, [order], "TEST", origin="MANUAL")[0]
    assert store.registered_order(trade)
    assert order.orderRef.startswith("operator-exit:")
    with pytest.raises(store.ManualOrderError):
        sales.sale_inventory(ib, "TEST", "XYZ")
    cancel_confirmed_sells(ib, "TEST", "XYZ")
    ib.cancelOrder.assert_called_once_with(order)
    assert trade.orderStatus.status == "Cancelled"


@pytest.mark.parametrize("version", [None, 0, 1, 3])
def test_cloud_protocol_mismatch_keeps_all_broker_authority_unverified(version):
    with pytest.raises(store.ManualOrderError, match="capability"):
        worker.restore_ownership(cloud(version=version))
    with pytest.raises(store.ManualOrderError, match="unverified"):
        store.require_bot_owned("LEGACY")
    assert not store.status()["ready"]


@pytest.mark.parametrize("policy", ["BOT", "MANUAL"])
def test_cloud_restores_explicit_purchase_policy_independent_of_global_mode(policy):
    claim_row = {"ticker": "XYZ", "account_id": "TEST", "con_id": 10,
                 "request_id": str(uuid4()), "management_policy": policy, "entry_origin": "MANUAL"}
    with store.transaction() as conn:
        conn.execute("UPDATE management_mode SET mode=?", ("CALIBRATING" if policy == "BOT" else "LIVE",))
    worker.restore_ownership(cloud(ownership=[claim_row]))
    with store.transaction(read_only=True) as conn:
        stored = conn.execute("SELECT * FROM position_policy").fetchone()
        assert stored["management_policy"] == policy
        assert stored["order_origin"] == "MANUAL"
        assert conn.execute("SELECT managed FROM ui_management").fetchone()[0] == 0
    assert store.owned_tickers() == {"XYZ"}
    assert store.blocked_tickers() == {"XYZ"}


@pytest.mark.parametrize("policy,origin", [("UNKNOWN", "MANUAL"), ("BOT", None), ("MANUAL", "AUTOMATED")])
def test_invalid_cloud_claim_cannot_grant_automatic_management(policy, origin):
    claim_row = {"ticker": "XYZ", "account_id": "TEST", "con_id": 10,
                 "request_id": str(uuid4()), "management_policy": policy, "entry_origin": origin}
    with pytest.raises(store.ManualOrderError, match="Invalid cloud ownership policy"):
        worker.restore_ownership(cloud(ownership=[claim_row]))
    assert not store.owned_tickers()
    assert not store.status()["ready"]


def test_existing_fixed_policy_cannot_be_overwritten_by_cloud():
    request_id = claim()
    claim_row = {"ticker": "XYZ", "account_id": "TEST", "con_id": 10,
                 "request_id": request_id, "management_policy": "BOT", "entry_origin": "MANUAL"}
    with pytest.raises(store.ManualOrderError, match="Fixed management policy conflict"):
        worker.restore_ownership(cloud(ownership=[claim_row]))
    with store.transaction(read_only=True) as conn:
        assert conn.execute("SELECT management_policy FROM position_policy").fetchone()[0] == "MANUAL"
    assert not store.status()["ready"]


def test_empty_holdings_still_publish_cash_without_password_or_positions():
    ib = broker(0)
    ib.portfolio.return_value = []
    instance = worker.ManualOrderWorker(ib, MagicMock())
    instance.holdings(cloud())
    status = store.status()
    assert status["holdings"] == []
    assert status["cash"]["available_cents"] == 1000000
    assert status["cash"]["source"] == "IBKR"
    assert status["cash"]["error"] is None
    assert status["ready"]
    ib.placeOrder.assert_not_called()


def test_displayed_cash_subtracts_durable_pending_purchase_reservation():
    ib = broker(0)
    ib.portfolio.return_value = []
    request_id, plan = quote_preview()
    store.update(request_id, "unknown", order_id=100)
    worker.ManualOrderWorker(ib, MagicMock()).holdings(cloud())
    assert store.status()["cash"]["available_cents"] == 1000000 - plan["reserved_cents"]


def test_unknown_external_order_displays_cash_as_unavailable_not_zero():
    ib = broker(0)
    ib.portfolio.return_value = []
    protective(ib, ref="external-order")
    worker.ManualOrderWorker(ib, MagicMock()).holdings(cloud())
    status = store.status()
    assert status["cash"]["available_cents"] is None
    assert "open broker orders" in status["cash"]["error"]
    ib.cancelOrder.assert_not_called()


@pytest.mark.parametrize("mutation", ["delayed", "stale", "wide", "inverted", "nonfinite"])
def test_executable_quote_rejects_non_executable_broker_marks(monkeypatch, mutation):
    ib = broker(0)
    ib.qualifyContracts.return_value = [Stock("XYZ", "SMART", "USD", conId=10)]
    quote = NS(time=datetime.now(timezone.utc), marketDataType=1, bid=100, ask=100.25)
    if mutation == "delayed":
        quote.marketDataType = 3
    elif mutation == "stale":
        quote.time -= timedelta(seconds=10)
    elif mutation == "wide":
        quote.ask = 103
    elif mutation == "inverted":
        quote.ask = 99
    else:
        quote.ask = float("inf")
    ib.reqMktData.return_value = quote
    ticks = count(0, 4)
    monkeypatch.setattr(worker.time, "monotonic", lambda: next(ticks))
    with pytest.raises(store.ManualOrderError):
        real_executable_quote(ib, "XYZ")
    ib.cancelMktData.assert_called_once()
    ib.placeOrder.assert_not_called()


@pytest.mark.parametrize("side,expected", [("BUY", 10002), ("SELL", 10000)])
def test_executable_limits_round_ask_up_and_bid_down(side, expected):
    ib = broker(0)
    ib.qualifyContracts.return_value = [Stock("XYZ", "SMART", "USD", conId=10)]
    ib.reqMktData.return_value = NS(
        time=datetime.now(timezone.utc), marketDataType=1, bid=100.009, ask=100.011)
    assert real_executable_quote(ib, "XYZ", side=side)[1] == expected
    ib.cancelMktData.assert_called_once()
