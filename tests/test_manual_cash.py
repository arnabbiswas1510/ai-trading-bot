"""Offline cash downloads use real SDK callbacks, not pre-populated caches."""
import asyncio
from datetime import datetime, timezone
import socket
from types import SimpleNamespace as NS
from unittest.mock import MagicMock

import pytest

import manual_order_worker as worker
import manual_orders as store
from tests.test_manual_orders import broker


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    def forbidden(*args, **kwargs):
        raise AssertionError("Manual cash tests must never access the network")

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime(2026, 12, 31, 1, tzinfo=timezone.utc).astimezone(tz)

    monkeypatch.setattr(socket.socket, "connect", forbidden)
    monkeypatch.setattr(worker, "datetime", Clock)
    monkeypatch.setenv("IBKR_ACCOUNT", "TEST")


def dated_broker():
    ib = broker(0)
    rows = ib.accountValues.return_value
    rows[0].tag, rows[0].value = "SettledCashByDate", "20261230:1234.56"
    rows[-1].tag = "$LEDGER-CashBalance"
    return ib


def emit(ib, req_id, rows):
    for row in rows:
        ib.wrapper.accountUpdateMulti(req_id, row.account, getattr(row, "modelCode", ""),
                                      row.tag, row.value, row.currency)


def test_repeated_dated_downloads_are_fresh_scoped_and_cancelled():
    ib = dated_broker()
    original = ib.wrapper.accountUpdateMulti
    original_handlers = len(ib.errorEvent)
    ib.reqAccountUpdates.side_effect = AssertionError("Legacy subscription must not be requested")
    ib.accountValues.side_effect = AssertionError("SDK cash cache must not authorize a purchase")
    for amount in ("1234.56", "876.54"):
        ib.accountValues.return_value[0].value = f"20261230:{amount}"
        assert worker.broker_snapshot(ib, "TEST")[1] == int(worker.number(amount) * 100)
        assert ib.wrapper.accountUpdateMulti == original
        assert not ib.wrapper._futures and not ib.wrapper._results
        assert len(ib.errorEvent) == original_handlers
    requests = [call.args[0] for call in ib.client.reqAccountUpdatesMulti.call_args_list]
    assert len(set(requests)) == 2
    assert [call.args[0] for call in ib.client.cancelAccountUpdatesMulti.call_args_list] == requests
    ib.reqAccountUpdates.assert_not_called()
    ib.placeOrder.assert_not_called()
    ib.cancelOrder.assert_not_called()


@pytest.mark.parametrize("value", [
    "", "20261229:100", "20261231:100", "20260230:100", "20261330:100",
    "2026123:100", "20261230", "20261230:100:200", "20261230:100;20261231:200",
    "20261230:nan", "20261230:inf", "20261230:1000000001", None,
])
def test_bad_stale_future_or_unsupported_settlement_never_authorizes(value):
    ib = dated_broker()
    ib.accountValues.return_value[0].value = value
    with pytest.raises(store.ManualOrderError):
        worker.broker_snapshot(ib, "TEST")


@pytest.mark.parametrize("value,expected", [("-1", 0), ("0", 0), ("123.456", 12345)])
def test_dated_cash_retains_nonpositive_floor_and_rounds_down(value, expected):
    ib = dated_broker()
    ib.accountValues.return_value[0].value = f"20261230:{value}"
    assert worker.broker_snapshot(ib, "TEST")[1] == expected


@pytest.mark.parametrize("scalar", ["1234.56", "9000"])
def test_scalar_and_dated_cash_must_agree(scalar):
    ib = dated_broker()
    ib.accountValues.return_value.append(NS(account="TEST", tag="SettledCash", currency="USD", value=scalar))
    if scalar == "1234.56":
        assert worker.broker_snapshot(ib, "TEST")[1] == 123456
    else:
        with pytest.raises(store.ManualOrderError, match="ambiguous USD settled"):
            worker.broker_snapshot(ib, "TEST")


@pytest.mark.parametrize("tag", ["CashBalance", "$LEDGER-CashBalance"])
@pytest.mark.parametrize("value", ["-1", "nan", "inf", "bad"])
def test_negative_or_invalid_currency_ledger_blocks_both_tag_formats(tag, value):
    ib = dated_broker()
    ib.accountValues.return_value.append(NS(account="TEST", tag=tag, currency="EUR", value=value))
    with pytest.raises(store.ManualOrderError):
        worker.broker_snapshot(ib, "TEST")


def test_currency_ledger_caps_usd_without_spending_positive_foreign_cash():
    ib = dated_broker()
    ib.accountValues.return_value[-1].value = "500.00"
    ib.accountValues.return_value.append(NS(account="TEST", tag="CashBalance", currency="EUR", value="9000"))
    assert worker.broker_snapshot(ib, "TEST")[1] == 50000


@pytest.mark.parametrize("mutation", ["missing", "base-only", "empty-currency", "conflicting"])
def test_missing_or_conflicting_currency_ledger_never_authorizes(mutation):
    ib = dated_broker()
    rows = ib.accountValues.return_value
    if mutation == "missing":
        rows.pop()
    elif mutation == "base-only":
        rows[-1].currency = "BASE"
    elif mutation == "empty-currency":
        rows[-1].currency = ""
    else:
        rows.append(NS(account="TEST", tag="CashBalance", currency="USD", value="50"))
    with pytest.raises(store.ManualOrderError, match="ledger"):
        worker.broker_snapshot(ib, "TEST")


@pytest.mark.parametrize("fault", ["foreign-account", "model", "base-only", "segment-only", "wrong-request"])
def test_unscoped_or_wrong_request_settlement_is_not_accepted(fault):
    ib = dated_broker()
    row = ib.accountValues.return_value[0]
    if fault == "foreign-account":
        row.account = "OTHER"
    elif fault == "model":
        row.modelCode = "MODEL"
    elif fault == "base-only":
        row.currency = "BASE"
    elif fault == "segment-only":
        row.tag += "-S"
    else:
        def download(req_id, *args):
            emit(ib, req_id + 99, [row])
            emit(ib, req_id, ib.accountValues.return_value[1:])
            ib.wrapper.accountUpdateMultiEnd(req_id)
        ib.client.reqAccountUpdatesMulti.side_effect = download
    with pytest.raises(store.ManualOrderError, match="settled cash"):
        worker.broker_snapshot(ib, "TEST")


@pytest.mark.parametrize("fault", ["no-end", "error-after-values", "disconnect", "empty", "send-error", "cancel-error"])
def test_incomplete_download_never_reuses_cache_and_cleans_up(monkeypatch, fault):
    ib = dated_broker()
    original = ib.wrapper.accountUpdateMulti
    original_handlers = len(ib.errorEvent)
    emit(ib, 99, ib.accountValues.return_value)
    wait_for = asyncio.wait_for
    monkeypatch.setattr(worker.asyncio, "wait_for", lambda future, timeout: wait_for(future, 0.01))

    def download(req_id, *args):
        if fault == "send-error":
            raise ConnectionError("offline transport")
        if fault != "empty":
            emit(ib, req_id, ib.accountValues.return_value)
        if fault == "error-after-values":
            # SDK default completes failed requests before emitting errorEvent.
            ib.wrapper._endReq(req_id)
            ib.errorEvent.emit(req_id, 321, "private broker error payload", None)
        elif fault == "disconnect":
            ib.isConnected.return_value = False
            ib.wrapper.accountUpdateMultiEnd(req_id)
        elif fault != "no-end":
            ib.wrapper.accountUpdateMultiEnd(req_id)

    ib.client.reqAccountUpdatesMulti.side_effect = download
    if fault == "cancel-error":
        ib.client.cancelAccountUpdatesMulti.side_effect = ConnectionError("offline cancellation")
    with pytest.raises((store.ManualOrderError, ConnectionError)) as failure:
        worker.broker_snapshot(ib, "TEST")
    assert "private broker error payload" not in str(failure.value)
    assert ib.wrapper.accountUpdateMulti == original
    assert not ib.wrapper._futures and not ib.wrapper._results
    assert len(ib.errorEvent) == original_handlers
    ib.client.cancelAccountUpdatesMulti.assert_called_once()


def test_cash_timeout_publishes_unavailable_with_reason_instead_of_old_balance(monkeypatch):
    ib = dated_broker()
    ib.portfolio.return_value = []
    instance = worker.ManualOrderWorker(ib, MagicMock())
    instance.holdings(MagicMock())
    assert store.status()["cash"]["available_cents"] == 123456
    ib.client.reqAccountUpdatesMulti.side_effect = lambda *args: None
    wait_for = asyncio.wait_for
    monkeypatch.setattr(worker.asyncio, "wait_for", lambda future, timeout: wait_for(future, 0.01))
    instance.holdings(MagicMock())
    status = store.status()
    assert status["ready"]
    assert status["cash"]["available_cents"] is None
    assert "cash snapshot timed out" in status["cash"]["error"]
    ib.placeOrder.assert_not_called()


@pytest.mark.parametrize("timeout_type", [TimeoutError, asyncio.TimeoutError])
def test_cash_snapshot_translates_both_timeout_types_and_cleans_up(timeout_type):
    ib = dated_broker()
    original = ib.wrapper.accountUpdateMulti
    handlers = len(ib.errorEvent)
    ib.client.reqAccountUpdatesMulti.side_effect = timeout_type("broker timeout")
    with pytest.raises(store.ManualOrderError, match="cash snapshot timed out") as error:
        worker.fresh_cash_values(ib, "TEST")
    assert isinstance(error.value.__cause__, timeout_type)
    assert ib.wrapper.accountUpdateMulti == original
    assert len(ib.errorEvent) == handlers
    assert not ib.wrapper._futures and not ib.wrapper._results
    ib.client.cancelAccountUpdatesMulti.assert_called_once()


def test_legacy_async_timeout_is_not_assumed_to_be_builtin_timeout(monkeypatch):
    class LegacyAsyncTimeout(Exception):
        pass

    monkeypatch.setattr(worker.asyncio, "TimeoutError", LegacyAsyncTimeout)
    ib = dated_broker()
    ib.client.reqAccountUpdatesMulti.side_effect = LegacyAsyncTimeout("broker timeout")
    with pytest.raises(store.ManualOrderError, match="cash snapshot timed out") as error:
        worker.fresh_cash_values(ib, "TEST")
    assert isinstance(error.value.__cause__, LegacyAsyncTimeout)
    assert not ib.wrapper._futures and not ib.wrapper._results
    ib.client.cancelAccountUpdatesMulti.assert_called_once()
