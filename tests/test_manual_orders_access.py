"""Offline protocol-2 browser/API tests: isolated SQLite, no broker or secrets."""
import ast
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import sqlite3
import threading
import time
from uuid import uuid4

from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.testclient import TestClient
import pytest

from backend import manual_orders_api as api_module
import manual_orders as store
import trading_control


ROOT = Path(__file__).resolve().parents[1]
PREFIX = "/api/manual-orders"
ROUTES = [
    ("", None),
    ("", {"request_id": str(uuid4()), "ticker": "TEST", "allocation": "100"}),
    ("/missing/confirm", {"acknowledgement": "BUY WITH AUTOMATIC EXITS"}),
    ("/missing/discard", {}),
    ("/mode/preview", {"request_id": str(uuid4()), "target": "LIVE"}),
    ("/mode/missing/confirm", {"acknowledgement": "NEW PURCHASES LIVE"}),
]


@pytest.fixture
def api(monkeypatch):
    monkeypatch.delenv("MANUAL_ORDER_PASSWORD", raising=False)
    trading_control.set_entries_enabled(False)
    store.service_status(
        "Offline account snapshot",
        [
            {"ticker": "MANUAL", "shares": 12, "available_to_sell": 10,
             "entry_origin": "MANUAL", "management": "MANUAL"},
            {"ticker": "BOT", "shares": 8, "available_to_sell": 8,
             "entry_origin": "BOT", "management": "BOT"},
            {"ticker": "EXTERNAL", "shares": 5, "available_to_sell": 0,
             "entry_origin": "EXTERNAL", "management": "MANUAL",
             "sell_blocked_reason": "Unidentified broker order"},
        ],
        ready=True,
        cash={"available_cents": 123456, "as_of": time.time(),
              "account_hint": "1234", "source": "IBKR settled cash", "error": ""},
    )
    app = FastAPI()
    app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_credentials=True,
                       allow_methods=["*"], allow_headers=["*"])
    app.include_router(api_module.router)
    with TestClient(app, headers={"X-Manual-Orders": "2"}) as client:
        yield client


def set_mode(mode):
    with store.operation(), store.transaction() as conn:
        conn.execute("UPDATE management_mode SET mode=?,revision=revision+1", (mode,))


def send(api, path, body, headers=None):
    return (api.get(PREFIX + path, headers=headers) if body is None else
            api.post(PREFIX + path, headers=headers, json=body))


def order_body(action="BUY", ticker="TEST", **changes):
    body = {"request_id": str(uuid4()), "ticker": ticker, "action": action}
    body.update({"allocation": "100.50"} if action == "BUY" else {"quantity": 3})
    return body | changes


def make_preview(api, mode="CALIBRATING", action="BUY", **plan_changes):
    body = order_body(action)
    response = api.post(PREFIX, json=body)
    assert response.status_code == 200, response.text
    plan = {"mode": mode, "expires": time.time() + 60,
            "management_policy": "BOT" if mode == "LIVE" else "MANUAL",
            "account": "U_TEST_PRIVATE", "account_hint": "1234"} | plan_changes
    store.update(body["request_id"], "preview", plan=json.dumps(plan), account="U_TEST_PRIVATE")
    return body["request_id"]


@pytest.mark.parametrize("mode", ["CALIBRATING", "LIVE"])
@pytest.mark.parametrize("configured", [None, "obsolete-value"])
def test_status_is_site_authorized_in_both_modes_with_cash_before_any_symbol(api, monkeypatch, mode, configured):
    if configured is not None:
        monkeypatch.setenv("MANUAL_ORDER_PASSWORD", configured)
    set_mode(mode)
    response = api.get(PREFIX)
    assert response.status_code == 200
    assert response.headers["Cache-Control"] == "no-store"
    body = response.json()
    assert body["protocol"] == 2
    assert body["mode"]["mode"] == mode
    assert body["cash"]["available_cents"] == 123456
    assert body["cash"]["as_of"] > time.time() - 10
    assert body["cash"]["account_hint"] == "1234"
    assert [h["available_to_sell"] for h in body["holdings"]] == [10, 8, 0]
    assert [h["entry_origin"] for h in body["holdings"]] == ["MANUAL", "BOT", "EXTERNAL"]
    assert body["orders"] == []
    assert body["ready"] is True
    assert body["automated_entries_enabled"] is False
    assert "password" not in response.text.lower()
    assert "WWW-Authenticate" not in response.headers
    assert not api.cookies


@pytest.mark.parametrize("mode", ["CALIBRATING", "LIVE"])
@pytest.mark.parametrize("action", ["BUY", "SELL"])
def test_preview_is_durable_but_only_explicit_action_consent_confirms(api, mode, action):
    set_mode(mode)
    body = order_body(action)
    response = api.post(PREFIX, json=body)
    assert response.status_code == 200
    queued = response.json()
    assert queued["state"] == "quote_requested"
    assert queued["action"] == action
    assert queued["protocol"] == 2
    assert not queued["booked"]
    assert queued["order_id"] is None
    assert queued["quantity"] == (3 if action == "SELL" else None)
    assert queued["allocation"] == (10050 if action == "BUY" else None)
    rid = body["request_id"]
    acknowledgement = ("SELL AND REPLACE LISTED BOT PROTECTION" if action == "SELL" else
                       "BUY WITH AUTOMATIC EXITS" if mode == "LIVE" else "BUY WITHOUT AUTOMATIC EXITS")
    assert api.post(f"{PREFIX}/{rid}/confirm", json={"acknowledgement": acknowledgement}).status_code == 409
    store.update(rid, "preview", account="U_TEST_PRIVATE", plan=json.dumps({
        "mode": mode, "expires": time.time() + 60, "account": "U_TEST_PRIVATE",
        "account_hint": "1234", "management_policy": "BOT" if mode == "LIVE" else "MANUAL",
    }))
    assert api.get(PREFIX).json()["orders"][0]["state"] == "preview"
    rejected = api.post(f"{PREFIX}/{rid}/confirm", json={"acknowledgement": "yes"})
    assert rejected.status_code == 409
    assert rejected.headers["Cache-Control"] == "no-store"
    response = api.post(f"{PREFIX}/{rid}/confirm", json={"acknowledgement": acknowledgement})
    assert response.status_code == 200
    assert response.json()["state"] == "confirmed"
    assert response.json()["order_id"] is None, "The web API queues intent; it never submits to a broker."
    assert "U_TEST_PRIVATE" not in response.text
    assert "U_TEST_PRIVATE" not in api.get(PREFIX).text
    assert api.post(f"{PREFIX}/{rid}/confirm", json={"acknowledgement": acknowledgement}).json()["state"] == "confirmed"
    assert len(api.get(PREFIX).json()["orders"]) == 1
    assert not trading_control.get_status()["live_entries_enabled"]


@pytest.mark.parametrize("action", ["BUY", "SELL"])
def test_same_uuid_retries_are_idempotent_and_different_instructions_rejected(api, action):
    body = order_body(action)
    first = api.post(PREFIX, json=body)
    second = api.post(PREFIX, json=body)
    assert first.status_code == second.status_code == 200
    assert first.json() == second.json()
    changed = {"quantity": 4} if action == "SELL" else {"allocation": "101"}
    assert api.post(PREFIX, json=body | changed).status_code == 409
    assert api.post(PREFIX, json=body | {"ticker": "OTHER"}).status_code == 409
    assert len(api.get(PREFIX).json()["orders"]) == 1


def test_remaining_cash_is_an_explicit_purchase_choice(api):
    response = api.post(PREFIX, json=order_body(allocation=None, remaining=True))
    assert response.status_code == 200
    assert response.json()["allocation"] is None
    assert response.json()["action"] == "BUY"
    assert response.json()["state"] == "quote_requested"


@pytest.mark.parametrize("body,status", [
    (order_body("SELL", quantity=1.5), 422),
    (order_body("SELL", quantity=True), 422),
    (order_body("SELL", quantity="3"), 422),
    (order_body("SELL", quantity=0), 409),
    (order_body("SELL", quantity=-1), 409),
    (order_body("SELL", quantity=None), 409),
    (order_body("SELL", allocation="100"), 409),
    (order_body("SELL", remaining=True), 409),
    (order_body(quantity=1), 409),
    (order_body(allocation=100), 422),
    (order_body(remaining="true"), 422),
    (order_body(remaining=True), 409),
    (order_body(allocation="1e3"), 409),
    (order_body(allocation="1.001"), 409),
    (order_body(action="SHORT"), 409),
    (order_body(request_id="not-a-uuid"), 409),
])
def test_malformed_commands_never_create_durable_intent(api, body, status):
    assert api.post(PREFIX, json=body).status_code == status
    assert api.get(PREFIX).json()["orders"] == []


@pytest.mark.parametrize("ticker", ["MANUAL", "BOT", "EXTERNAL"])
def test_sale_requests_are_not_limited_to_ui_owned_holdings(api, ticker):
    response = api.post(PREFIX, json=order_body("SELL", ticker=ticker))
    assert response.status_code == 200
    assert response.json()["state"] == "quote_requested"
    assert response.json()["ticker"] == ticker
    assert response.json()["plan"] is None, "Only the executor validates inventory and creates an executable preview."


@pytest.mark.parametrize("mode,target", [("CALIBRATING", "LIVE"), ("LIVE", "CALIBRATING")])
def test_mode_confirmation_changes_only_future_purchase_default(api, mode, target):
    set_mode(mode)
    with store.transaction() as conn:
        conn.execute("INSERT INTO position_policy VALUES('MANUAL','MANUAL','MANUAL')")
        conn.execute("INSERT INTO position_policy VALUES('BOT','BOT','BOT')")
        conn.execute("INSERT INTO ui_management(ticker,managed,peak) VALUES('BOT',1,123)")
        conn.execute("INSERT INTO ui_protection VALUES('ui-protect:test','BOT','U_TEST',12,34,1,'STP')")
        before = {table: [tuple(row) for row in conn.execute(f"SELECT * FROM {table}")]
                  for table in ("position_policy", "ui_management", "ui_protection", "manual_ownership")}
    holdings = api.get(PREFIX).json()["holdings"]
    rid = str(uuid4())
    assert api.post(f"{PREFIX}/mode/preview", json={"request_id": rid, "target": target}).status_code == 200
    status = api.get(PREFIX).json()
    assert status["mode"]["mode"] == mode
    assert status["transitions"][0]["state"] == "preview"
    assert status["transitions"][0]["scope"] == []
    assert status["transitions"][0]["protocol"] == 2
    for old_consent in ("ENABLE AUTOMATIC EXITS", "CANCEL BOT PROTECTION"):
        assert api.post(f"{PREFIX}/mode/{rid}/confirm", json={"acknowledgement": old_consent}).status_code == 409
    response = api.post(f"{PREFIX}/mode/{rid}/confirm", json={"acknowledgement": f"NEW PURCHASES {target}"})
    assert response.status_code == 200
    assert response.json()["state"] == "applied"
    status = api.get(PREFIX).json()
    revision = status["mode"]["revision"]
    assert status["mode"]["mode"] == target
    assert status["holdings"] == holdings
    assert status["automation_locked"] is False
    assert not status["automated_entries_enabled"]
    with store.transaction(read_only=True) as conn:
        assert before == {table: [tuple(row) for row in conn.execute(f"SELECT * FROM {table}")] for table in before}
    assert api.post(f"{PREFIX}/mode/{rid}/confirm", json={"acknowledgement": f"NEW PURCHASES {target}"}).status_code == 200
    assert api.get(PREFIX).json()["mode"]["revision"] == revision


@pytest.mark.parametrize("action", ["BUY", "SELL"])
def test_mode_change_invalidates_purchase_preview_not_sale_of_existing_holding(api, action):
    rid = make_preview(api, action=action)
    set_mode("LIVE")
    consent = "BUY WITH AUTOMATIC EXITS" if action == "BUY" else "SELL AND REPLACE LISTED BOT PROTECTION"
    response = api.post(f"{PREFIX}/{rid}/confirm", json={"acknowledgement": consent})
    assert response.status_code == (409 if action == "BUY" else 200)
    assert store.status()["orders"][0]["state"] == ("preview" if action == "BUY" else "confirmed")


def test_expired_preview_cannot_confirm_but_can_be_discarded(api):
    rid = make_preview(api, expires=time.time() - 1)
    assert api.post(f"{PREFIX}/{rid}/confirm", json={"acknowledgement": "BUY WITHOUT AUTOMATIC EXITS"}).status_code == 409
    response = api.post(f"{PREFIX}/{rid}/discard", json={})
    assert response.status_code == 200
    assert response.json()["state"] == "discarded"
    assert api.post(f"{PREFIX}/{rid}/discard", json={}).json()["state"] == "discarded"


@pytest.mark.parametrize("problem", ["stale", "future", "unready", "old-protocol"])
def test_status_preserves_snapshot_and_reports_unready_executor_without_accepting_commands(api, problem):
    rid = make_preview(api)
    with store.transaction() as conn:
        if problem in ("stale", "future"):
            conn.execute("UPDATE manual_service SET updated=?", (time.time() + (-91 if problem == "stale" else 60),))
        elif problem == "unready":
            conn.execute("UPDATE manual_service SET ready=0")
        else:
            conn.execute("UPDATE manual_service SET protocol=1")
    response = api.get(PREFIX)
    assert response.status_code == 200
    assert response.json()["ready"] is False
    assert response.json()["cash"]["available_cents"] == 123456
    assert api.post(PREFIX, json=order_body()).status_code == 409
    assert api.post(f"{PREFIX}/{rid}/confirm", json={"acknowledgement": "BUY WITHOUT AUTOMATIC EXITS"}).status_code == 409
    assert api.post(f"{PREFIX}/mode/preview", json={"request_id": str(uuid4()), "target": "LIVE"}).status_code == 409
    assert api.post(f"{PREFIX}/{rid}/discard", json={}).status_code == 200


def test_unavailable_cash_retains_explicit_error_and_timestamp(api):
    snapshot = {"available_cents": None, "as_of": time.time(), "source": "IBKR",
                "account_hint": "1234", "error": "Settled cash snapshot unavailable"}
    store.service_status("Cash unavailable", ready=True, cash=snapshot)
    assert api.get(PREFIX).json()["cash"] == snapshot


@pytest.mark.parametrize("state", ["unknown", "partial", "filled", "cancelled"])
def test_unresolved_broker_or_booking_state_blocks_new_orders_and_mode_previews(api, state):
    rid = make_preview(api)
    store.update(rid, state, order_id=42, booked=0, filled=2)
    snapshot = api.get(PREFIX).json()["orders"][0]
    assert snapshot["state"] == state
    assert snapshot["order_id"] == 42
    assert snapshot["booked"] == 0
    assert api.post(PREFIX, json=order_body("SELL")).status_code == 409
    assert api.post(f"{PREFIX}/mode/preview", json={"request_id": str(uuid4()), "target": "LIVE"}).status_code == 409
    if state in ("filled", "cancelled"):
        store.update(rid, state, booked=1)
        assert api.post(PREFIX, json=order_body("SELL")).status_code == 200


@pytest.mark.parametrize("path,body", ROUTES)
@pytest.mark.parametrize("headers,status", [
    ({"Origin": "https://evil.example"}, 403),
    ({"Origin": "null"}, 403),
    ({"Sec-Fetch-Site": "cross-site"}, 403),
    ({"Sec-Fetch-Site": "same-site"}, 403),
    ({"Origin": "http://testserver.evil.example"}, 403),
    ({"Origin": "http://testserver/path"}, 403),
    ({"Origin": "http://testserver?query=value"}, 403),
    ({"Origin": "http://["}, 403),
    ({"Origin": "https://evil.example", "X-Forwarded-Host": "evil.example", "X-Forwarded-Proto": "https"}, 403),
    ({"X-Manual-Orders": ""}, 409),
    ({"X-Manual-Orders": "1"}, 409),
    ({"X-Manual-Orders": "3"}, 409),
])
def test_every_route_rejects_cross_origin_and_incompatible_clients_even_with_wildcard_cors(api, path, body, headers, status):
    response = send(api, path, body, headers)
    assert response.status_code == status
    assert response.headers["Cache-Control"] == "no-store"
    assert "MANUAL" not in response.text
    assert not store.status()["orders"]
    assert not store.status()["transitions"]


def test_header_is_required_not_just_checked_when_present(api):
    api.headers.pop("X-Manual-Orders")
    assert api.get(PREFIX).status_code == 409
    assert api.post(PREFIX, json=order_body()).status_code == 409
    assert not store.status()["orders"]


@pytest.mark.parametrize("origin", ["http://testserver", "https://testserver"])
def test_same_host_local_http_and_tls_proxy_are_supported(api, origin):
    response = api.get(PREFIX, headers={"Origin": origin, "Sec-Fetch-Site": "same-origin"})
    assert response.status_code == 200


def test_https_request_rejects_downgraded_origin(api):
    api.base_url = "https://testserver"
    assert api.get(PREFIX, headers={"Origin": "http://testserver"}).status_code == 403
    assert api.get(PREFIX, headers={"Origin": "https://testserver"}).status_code == 200


@pytest.mark.parametrize("path,body", [route for route in ROUTES if route[1] is not None])
@pytest.mark.parametrize("content_type", ["text/plain", "application/x-www-form-urlencoded", "multipart/form-data", ""])
def test_all_commands_reject_browser_form_content_types(api, path, body, content_type):
    response = api.post(PREFIX + path, headers={"Content-Type": content_type}, content=json.dumps(body))
    assert response.status_code == 415
    assert response.headers["Cache-Control"] == "no-store"
    assert not store.status()["orders"]
    assert not store.status()["transitions"]


def test_json_content_type_with_charset_is_accepted(api):
    response = api.post(PREFIX, headers={"Content-Type": "application/json; charset=utf-8"},
                        content=json.dumps(order_body()))
    assert response.status_code == 200


def test_password_access_and_unlock_endpoints_are_removed(api):
    assert api.get(PREFIX + "/access").status_code == 404
    assert api.post(PREFIX + "/unlock", json={}).status_code == 404


@pytest.mark.parametrize("failure", [sqlite3.OperationalError("private database path"), OSError("private mount path")])
def test_storage_failure_is_unavailable_not_an_empty_account(api, monkeypatch, failure):
    def unavailable():
        raise failure
    monkeypatch.setattr(store, "status", unavailable)
    response = api.get(PREFIX)
    assert response.status_code == 503
    assert response.headers["Cache-Control"] == "no-store"
    assert "lost response does not prove an order failed" in response.json()["detail"]
    assert "private" not in response.text


def test_commands_hold_operation_lock_without_retaining_a_sqlite_read_transaction(api, monkeypatch):
    original = store.request_quote
    entered, attempted, finished = threading.Event(), threading.Event(), threading.Event()

    def competing_transition():
        assert entered.wait(5)
        attempted.set()
        set_mode("LIVE")
        finished.set()

    def checked_quote(*args):
        assert store._lock_state.depth > 0
        entered.set()
        assert attempted.wait(5)
        assert not finished.wait(0.05)
        return original(*args)

    monkeypatch.setattr(store, "request_quote", checked_quote)
    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(competing_transition)
        response = api.post(PREFIX, json=order_body())
        future.result(timeout=5)
    assert response.status_code == 200
    assert response.json()["state"] == "quote_requested"
    assert finished.is_set()


def test_existing_frontend_catchall_serves_direct_manual_links_without_dashboard_imports(tmp_path):
    # Execute only the production catchall, not main.py's service initialization.
    module = ast.parse((ROOT / "backend/main.py").read_text())
    endpoint = next(node for node in ast.walk(module) if isinstance(node, ast.FunctionDef) and node.name == "serve_frontend")
    (tmp_path / "index.html").write_text("<html><div id='root'>standalone entry</div></html>")
    app = FastAPI()
    namespace = {"app": app, "os": os, "frontend_dist": str(tmp_path),
                 "HTTPException": HTTPException, "FileResponse": FileResponse}
    exec(compile(ast.Module(body=[endpoint], type_ignores=[]), "backend/main.py", "exec"), namespace)
    with TestClient(app) as client:
        for path in ("/manual", "/manual/"):
            response = client.get(path)
            assert response.status_code == 200
            assert "standalone entry" in response.text
        assert client.get("/api/not-a-route").status_code == 404
