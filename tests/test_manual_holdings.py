"""Last-known display marks must never change execution authority or inventory."""
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace as NS
import json
import socket

import pytest
from ib_insync.util import UNSET_DOUBLE

import execution_agent
import manual_order_worker as worker
import manual_orders as store
from tests.test_manual_orders import broker
from tests.test_standalone_manual_trading import cloud


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    def forbidden(*args, **kwargs):
        raise AssertionError("Manual holdings tests must never access the network")

    monkeypatch.setattr(socket.socket, "connect", forbidden)
    monkeypatch.setenv("IBKR_ACCOUNT", "TEST")
    monkeypatch.setattr(execution_agent, "get_ibkr_account", lambda ib: "TEST")


def mark(ib, price=110, pnl=100):
    position = ib.reqPositions.return_value[0]
    return NS(account=position.account, contract=position.contract, position=position.position,
              marketPrice=price, marketValue=price * position.position, unrealizedPNL=pnl)


def row():
    return store.status()["holdings"][0]


def publish(ib):
    worker.ManualOrderWorker(ib, cloud).holdings(cloud())
    return row()


def test_multi_account_holdings_use_existing_broker_pnl_path():
    ib = broker()
    ib.managedAccounts.return_value = ["TEST", "OTHER"]
    ib.reqPnLSingle.return_value = NS(position=10, value=1100, unrealizedPnL=99.25)
    result = publish(ib)
    assert result["current_price"] == 110
    assert result["market_value"] == 1100
    assert result["unrealized_pnl"] == 99.25
    assert result["price_status"] == "CURRENT"
    assert not result["valuation_estimated"]
    ib.reqPnLSingle.assert_called_once_with("TEST", "", 10)
    ib.cancelPnLSingle.assert_called_once_with("TEST", "", 10)
    ib.placeOrder.assert_not_called()
    ib.reqTickers.assert_not_called()


@pytest.mark.parametrize("missing", [float("nan"), UNSET_DOUBLE, -UNSET_DOUBLE])
def test_missing_broker_pnl_is_labelled_estimate_not_false_zero(missing):
    ib = broker()
    ib.reqPnLSingle.return_value = NS(position=10, value=1100, unrealizedPnL=missing)
    result = publish(ib)
    assert result["unrealized_pnl"] == 100
    assert result["valuation_estimated"]
    ib.reqPnLSingle.return_value.value = float("nan")
    result = publish(ib)
    assert result["price_status"] == "LAST_KNOWN"
    assert result["valuation_estimated"]
    assert result["unrealized_pnl"] == 100


def test_last_known_marks_survive_missing_updates_and_worker_restart():
    ib = broker()
    ib.portfolio.return_value = [mark(ib, pnl=99.25)]
    first = publish(ib)
    ib.portfolio.return_value = []
    store.initialize()
    for _ in range(2):
        result = publish(ib)
        for key in ("current_price", "market_value", "unrealized_pnl", "ibkr_synced_at"):
            assert result[key] == first[key]
        assert result["price_source"] == "IBKR"
        assert result["price_status"] == "LAST_KNOWN"
        assert not result["valuation_estimated"]
        assert result["available_to_sell"] == 10
    assert "account" not in result and "con_id" not in result
    ib.placeOrder.assert_not_called()
    ib.cancelOrder.assert_not_called()


def test_new_good_mark_replaces_saved_price_and_loss():
    ib = broker()
    ib.portfolio.return_value = [mark(ib, price=90, pnl=-100)]
    publish(ib)
    ib.portfolio.return_value = []
    assert publish(ib)["unrealized_pnl"] == -100
    ib.portfolio.return_value = [mark(ib, price=120, pnl=200)]
    result = publish(ib)
    assert result["current_price"] == 120
    assert result["unrealized_pnl"] == 200
    assert result["price_status"] == "CURRENT"


@pytest.mark.parametrize("change", ["shares", "basis"])
def test_last_price_revalues_current_inventory_without_reusing_old_lot_pnl(change):
    ib = broker()
    ib.portfolio.return_value = [mark(ib)]
    first = publish(ib)
    ib.portfolio.return_value = []
    position = ib.reqPositions.return_value[0]
    if change == "shares":
        position.position = 4
    else:
        position.avgCost = 105
    result = publish(ib)
    assert result["shares"] == position.position
    assert result["available_to_sell"] == position.position
    assert result["market_value"] == 110 * position.position
    assert result["unrealized_pnl"] == (110 - position.avgCost) * position.position
    assert result["ibkr_synced_at"] == first["ibkr_synced_at"]
    assert result["valuation_estimated"]


@pytest.mark.parametrize("change", ["account", "contract", "ticker"])
def test_last_known_values_do_not_cross_account_or_contract_identity(monkeypatch, change):
    ib = broker()
    ib.portfolio.return_value = [mark(ib)]
    publish(ib)
    ib.portfolio.return_value = []
    position = ib.reqPositions.return_value[0]
    if change == "account":
        monkeypatch.setenv("IBKR_ACCOUNT", "OTHER")
        monkeypatch.setattr(execution_agent, "get_ibkr_account", lambda ib: "OTHER")
        ib.managedAccounts.return_value = ["OTHER"]
        position.account = "OTHER"
    elif change == "contract":
        position.contract.conId = 11
    else:
        position.contract.symbol = "ABC"
    result = publish(ib)
    assert result["current_price"] is None
    assert result["market_value"] is None
    assert result["unrealized_pnl"] is None
    assert result["ibkr_synced_at"] is None


def test_observed_close_drops_old_lot_mark():
    ib = broker()
    ib.portfolio.return_value = [mark(ib)]
    publish(ib)
    ib.portfolio.return_value = []
    position = ib.reqPositions.return_value[0]
    position.position = 0
    worker.ManualOrderWorker(ib, cloud).holdings(cloud())
    assert store.status()["holdings"] == []
    with store.transaction(read_only=True) as conn:
        assert conn.execute("SELECT COUNT(*) FROM manual_position_marks").fetchone()[0] == 0
    position.position = 10
    assert publish(ib)["current_price"] is None


@pytest.mark.parametrize("invalid", [float("nan"), float("inf"), UNSET_DOUBLE, -1, 0])
def test_invalid_new_mark_does_not_erase_last_good_price(invalid):
    ib = broker()
    ib.portfolio.return_value = [mark(ib)]
    first = publish(ib)
    ib.portfolio.return_value = [mark(ib, price=invalid)]
    result = publish(ib)
    assert result["current_price"] == first["current_price"]
    assert result["price_status"] == "LAST_KNOWN"


@pytest.mark.parametrize("value,quantity", [(440, 4), (UNSET_DOUBLE, 10), (float("inf"), 10)])
def test_invalid_pnl_snapshot_does_not_persist_fabricated_price(value, quantity):
    ib = broker()
    ib.portfolio.return_value = [mark(ib)]
    first = publish(ib)
    ib.portfolio.return_value = []
    ib.reqPnLSingle.return_value = NS(position=quantity, value=value, unrealizedPnL=40)
    result = publish(ib)
    assert result["current_price"] == first["current_price"] == 110
    assert result["market_value"] == first["market_value"]
    assert result["price_status"] == "LAST_KNOWN"


def test_display_builder_bounds_requests_and_restores_timeout(monkeypatch):
    ib = broker()
    ib.RequestTimeout = 0
    real = worker.build_ibkr_price_map

    def inspect_timeout(connection, **kwargs):
        assert connection.RequestTimeout == 10
        assert kwargs == {"force": True}
        return real(connection, **kwargs)

    monkeypatch.setattr(worker, "build_ibkr_price_map", inspect_timeout)
    publish(ib)
    assert ib.RequestTimeout == 0

    def fail(connection, **kwargs):
        assert connection.RequestTimeout == 10
        raise TimeoutError("offline broker request")

    monkeypatch.setattr(worker, "build_ibkr_price_map", fail)
    with pytest.raises(TimeoutError):
        publish(ib)
    assert ib.RequestTimeout == 0


@pytest.mark.parametrize("timestamp", [
    None, "invalid", "2026-12-30T15:00:00", "2999-01-01T00:00:00+00:00",
])
def test_invalid_saved_timestamp_is_never_relabelled_current(timestamp):
    ib = broker()
    ib.portfolio.return_value = [mark(ib)]
    publish(ib)
    ib.portfolio.return_value = []
    with store.transaction() as conn:
        data = json.loads(conn.execute("SELECT snapshot FROM manual_position_marks").fetchone()[0])
        data["ibkr_synced_at"] = timestamp
        conn.execute("UPDATE manual_position_marks SET snapshot=?", (json.dumps(data),))
    assert publish(ib)["current_price"] is None


def test_display_cache_cannot_authorize_quotes_or_update_protection(monkeypatch):
    ib = broker()
    ib.portfolio.return_value = [mark(ib)]
    publish(ib)
    ib.portfolio.return_value = []
    with store.transaction() as conn:
        conn.execute("INSERT INTO ui_management(ticker,peak) VALUES('XYZ',50)")
    publish(ib)
    with store.transaction(read_only=True) as conn:
        assert conn.execute("SELECT peak FROM ui_management WHERE ticker='XYZ'").fetchone()[0] == 50
    ib.reqMktData.return_value = NS(time=datetime.now(timezone.utc) - timedelta(minutes=1),
                                   marketDataType=1, bid=100, ask=101)
    ib.qualifyContracts.return_value = [ib.reqPositions.return_value[0].contract]
    with pytest.raises(store.ManualOrderError, match="Fresh real-time bid/ask"):
        worker.executable_quote(ib, "XYZ")
    ib.placeOrder.assert_not_called()
