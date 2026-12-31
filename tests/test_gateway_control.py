"""Offline persistent gateway intent, authorization and cooperative parking."""
from datetime import datetime, timezone
import time
from unittest.mock import MagicMock
from uuid import uuid4

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

from backend.manual_orders_api import router
import gateway_control as control
import manual_orders as store
import trading_control


@pytest.fixture
def ready():
    control.register_agent()
    trading_control.report_agent_status(True)
    store.service_status("Ready", ready=True)
    control.report(0, "CONNECTED", "Broker connected", {"ib-gateway": True})


def command(connected, revision=0, request_id=None):
    return control.request(connected, revision, request_id or str(uuid4()),
                           "CONNECT IBKR" if connected else "DISCONNECT IBKR AND PAUSE MONITORING")


def test_disconnect_persists_intent_without_changing_permission_or_mode(ready):
    old_permission = trading_control.get_status()["live_entries_enabled"]
    before = store.status()["mode"]
    result = command(False)
    assert result["desired_connected"] is False
    assert result["phase"] == "DISCONNECTING"
    assert result["revision"] == 1
    assert not store.status()["ready"]
    store.initialize()
    assert not control.requested_connected()
    assert trading_control.get_status()["live_entries_enabled"] == old_permission
    assert store.status()["mode"] == before
    with pytest.raises(store.ManualOrderError, match="intentionally disconnected"):
        store.request_quote(str(uuid4()), "SPY", "100", False)
    with pytest.raises(trading_control.EntryDisabled):
        with trading_control.entry_submission():
            pytest.fail("Disconnected gateway must fence new automatic buys")


def test_disconnected_state_can_request_connection_without_executor(ready):
    command(False)
    control.report(1, "DISCONNECTED", "Gateway stopped", {})
    assert not store.status()["ready"]
    result = command(True, 1)
    assert result["desired_connected"] is True
    assert result["phase"] == "CONNECTING"
    assert not store.status()["ready"]


def test_pending_login_can_be_cancelled_to_release_session(ready):
    control.report(0, "CONNECTING", "Waiting for login")
    assert command(False)["phase"] == "DISCONNECTING"


def test_lost_response_retry_is_idempotent_and_old_revisions_rejected(ready):
    request_id = str(uuid4())
    result = command(False, request_id=request_id)
    assert command(False, request_id=request_id)["revision"] == result["revision"]
    with pytest.raises(control.GatewayControlError, match="different instructions"):
        command(True, request_id=request_id)
    with pytest.raises(control.GatewayControlError, match="state changed"):
        command(True, 0)
    with pytest.raises(control.GatewayControlError, match="still in progress"):
        command(True, 1)


def test_old_request_retry_cannot_reverse_a_later_operator_choice(ready):
    request_id = str(uuid4())
    command(False, request_id=request_id)
    control.report(1, "DISCONNECTED", "Stopped")
    command(True, 1)
    assert command(False, request_id=request_id)["desired_connected"]
    assert control.read()["revision"] == 2


def test_missing_controller_does_not_accept_a_request():
    with pytest.raises(control.GatewayControlError, match="unavailable"):
        command(False)
    assert control.requested_connected()


def test_morning_restart_reconnects_without_changing_trading_permission_or_policy(ready):
    request_id = str(uuid4())
    command(False, request_id=request_id)
    old_permission = trading_control.get_status()["live_entries_enabled"]
    old_mode = store.status()["mode"]
    with pytest.raises(control.GatewayControlError, match="maintenance fence"):
        control.morning_reconnect()
    control.maintenance(True)
    control.morning_reconnect()
    assert control.requested_connected()
    assert control.read()["revision"] == 2
    control.morning_reconnect()
    assert control.read()["revision"] == 2
    control.maintenance(False)
    assert control.status()["phase"] == "CONNECTING"
    assert command(False, request_id=request_id)["desired_connected"]
    assert trading_control.get_status()["live_entries_enabled"] == old_permission
    assert store.status()["mode"] == old_mode
    assert not store.status()["ready"]


@pytest.mark.parametrize("state,booked,order_id", [
    ("quote_requested", 0, None), ("preview", 0, None), ("confirmed", 0, None),
    ("working", 0, 1), ("unknown", 0, 1), ("filled", 0, 1),
])
def test_disconnect_refuses_in_flight_or_unreconciled_manual_work(ready, state, booked, order_id):
    with store.transaction() as conn:
        conn.execute("INSERT INTO manual_orders(id,ticker,state,created,updated,protocol,booked,order_id)"
                     " VALUES('test','SPY',?,?,?,2,?,?)", (state, time.time(), time.time(), booked, order_id))
    with pytest.raises(control.GatewayControlError, match="current manual request"):
        command(False)
    assert control.requested_connected()


def test_controller_staleness_and_maintenance_block_toggle(ready):
    control.maintenance(True)
    assert not control.status()["write_available"]
    with pytest.raises(control.GatewayControlError, match="maintenance"):
        command(False)
    control.maintenance(False)
    with control.connection(writable=True) as conn:
        conn.execute("UPDATE gateway_control SET controller_seen=?", (time.time() - 31,))
    assert control.status()["phase"] == "UNAVAILABLE"
    with pytest.raises(control.GatewayControlError, match="stale"):
        command(False)


def test_external_restart_warning_is_visible_even_when_connected(ready):
    control.report(0, "CONNECTED", "Connected", {"ib-gateway": {"running": True, "watchtower_excluded": False}})
    assert control.status()["phase"] == "CONNECTED"
    assert "automatic-update exclusion" in control.status()["warning"]


def test_liveness_heartbeat_does_not_revive_old_lifecycle_observations(ready):
    with control.connection(writable=True) as conn:
        conn.execute("UPDATE gateway_control SET controller_seen=?,observed_at=?",
                     (time.time() - 60, time.time() - 60))
    control.heartbeat()
    assert control.status()["phase"] == "UNAVAILABLE"
    assert "observation is stale" in control.status()["detail"]


def test_new_executor_registration_invalidates_an_old_process_ack(ready, monkeypatch):
    with control.connection(writable=True) as conn:
        conn.execute("UPDATE gateway_control SET agent_quiesced_revision=1,agent_quiesced_instance=agent_instance")
    previous = control.read()["agent_instance"]
    monkeypatch.setattr(control, "AGENT_INSTANCE", str(uuid4()))
    control.register_agent()
    row = control.read()
    assert row["agent_instance"] != previous
    assert row["agent_quiesced_instance"] is None
    assert row["agent_quiesced_revision"] == -1
    assert not store.status()["ready"]


def test_connected_requires_fresh_post_start_worker_and_broker_evidence(ready):
    now = time.time()
    control.report(0, "CONNECTED", "Processes running", executor_started_at=now)
    assert control.status()["phase"] == "CONNECTING"
    trading_control.report_agent_status(True)
    assert control.status()["phase"] == "CONNECTING"
    store.service_status("Ready", ready=True)
    assert control.status()["phase"] == "CONNECTED"
    with store.transaction() as conn:
        conn.execute("UPDATE agent_status SET last_seen=?", (
            datetime.fromtimestamp(now - 100, timezone.utc).isoformat(),))
    assert control.status()["phase"] == "CONNECTING"


def test_old_controller_revision_cannot_report_new_request_as_complete(ready):
    command(False)
    assert control.report(0, "CONNECTED", "Old result") is False
    assert control.status()["phase"] == "DISCONNECTING"
    with pytest.raises(control.GatewayControlError, match="contradicts"):
        control.report(1, "CONNECTED", "Invalid observation")


def test_quiescent_executor_disconnects_without_broker_order_calls(ready, monkeypatch):
    command(False)
    ib = MagicMock()
    class Parked(Exception):
        pass
    monkeypatch.setattr(control.time, "sleep", lambda seconds: (_ for _ in ()).throw(Parked()))
    with pytest.raises(Parked):
        control.park_if_requested(ib)
    ib.disconnect.assert_called_once()
    ib.placeOrder.assert_not_called()
    ib.cancelOrder.assert_not_called()
    ib.reqGlobalCancel.assert_not_called()
    assert control.read()["agent_quiesced_revision"] == 1
    assert control.read()["agent_quiesced_instance"] == control.read()["agent_instance"]
    assert not store.status()["ready"]
    assert not trading_control.get_status()["agent"]["broker_connected"]


def test_connected_executor_does_not_park_or_touch_broker(ready):
    ib = MagicMock()
    control.park_if_requested(ib)
    ib.disconnect.assert_not_called()


def test_parked_executor_acknowledges_a_retry_without_reconnecting(ready, monkeypatch):
    command(False)
    sleeps = []
    class Parked(Exception):
        pass

    def retry(seconds):
        sleeps.append(seconds)
        if len(sleeps) == 1:
            control.report(1, "ERROR", "Docker stop failed")
            command(False, 1)
        else:
            raise Parked()

    monkeypatch.setattr(control.time, "sleep", retry)
    ib = MagicMock()
    with pytest.raises(Parked):
        control.park_if_requested(ib)
    assert control.read()["revision"] == control.read()["agent_quiesced_revision"] == 2
    ib.connect.assert_not_called()
    ib.disconnect.assert_called_once()


def test_bootstrap_adopts_actual_stopped_gateway_once():
    control.adopt_initial_state(False)
    assert not control.requested_connected()
    assert control.read()["observed_revision"] == 0
    control.adopt_initial_state(True)
    assert not control.requested_connected()


def test_connection_backoff_checks_disconnect_without_waiting_for_long_retry(monkeypatch):
    ib, heartbeat = MagicMock(), MagicMock()
    parked = []
    class Parked(Exception):
        pass
    def park(connection):
        parked.append(connection)
        if len(parked) == 2:
            raise Parked()
    monkeypatch.setattr(control, "park_if_requested", park)
    with pytest.raises(Parked):
        control.connection_backoff(ib, heartbeat, 300)
    assert parked == [ib, ib]
    assert heartbeat.sleep.call_args.args[0] <= 5
    assert heartbeat.sleep.call_args.kwargs == {"use_ib": False}


@pytest.mark.parametrize("mutation", ["absent", "invalid"])
def test_missing_or_corrupt_intent_cannot_default_to_connect(mutation):
    with control.connection(writable=True) as conn:
        if mutation == "absent":
            conn.execute("DELETE FROM gateway_control")
        else:
            conn.execute("UPDATE gateway_control SET revision=-1")
    with pytest.raises(control.GatewayControlError):
        control.requested_connected()


def test_gateway_route_uses_manual_site_boundary_and_strict_input(ready):
    app = FastAPI()
    app.include_router(router)
    with TestClient(app, headers={"X-Manual-Orders": "2"}) as api:
        body = {"connected": False, "revision": 0, "request_id": str(uuid4()),
                "acknowledgement": "DISCONNECT IBKR AND PAUSE MONITORING"}
        assert api.post("/api/manual-orders/gateway", json=body,
                        headers={"Origin": "https://untrusted.invalid"}).status_code == 403
        assert api.post("/api/manual-orders/gateway", json=body,
                        headers={"X-Manual-Orders": "1"}).status_code == 409
        assert api.post("/api/manual-orders/gateway", json={**body, "connected": "false"}).status_code == 422
        assert api.post("/api/manual-orders/gateway", json={**body, "revision": True}).status_code == 422
        assert api.post("/api/manual-orders/gateway", json={**body, "acknowledgement": ""}).status_code == 409
        response = api.post("/api/manual-orders/gateway", json=body)
        assert response.status_code == 200
        assert response.headers["Cache-Control"] == "no-store"
        assert response.json()["phase"] == "DISCONNECTING"
        assert api.get("/api/manual-orders").json()["gateway"]["desired_connected"] is False
