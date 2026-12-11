"""Offline access/race tests: only isolated SQLite state, never a broker."""
import base64
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
import json
import threading
import time
from uuid import uuid4

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.testclient import TestClient
import pytest

from backend import manual_orders_api as api_module
import manual_orders as store
import trading_control


def password_header(value):
    return {"Authorization": "Basic " + base64.b64encode((":" + value).encode()).decode()}


@pytest.fixture
def api(monkeypatch):
    monkeypatch.delenv("MANUAL_ORDER_PASSWORD", raising=False)
    api_module._failed_passwords.clear()
    trading_control.set_entries_enabled(False)
    store.service_status("ready", [{"ticker": "PRIVATE", "shares": 12}], ready=True)
    app = FastAPI()
    app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_credentials=True,
                       allow_methods=["*"], allow_headers=["*"])
    app.include_router(api_module.router)
    return TestClient(app, headers={"X-Manual-Orders": "1"})


def set_mode(mode):
    with store.operation(), store.transaction() as conn:
        conn.execute("UPDATE management_mode SET mode=?,revision=revision+1", (mode,))


def transition(target="LIVE", state="preview"):
    rid = str(uuid4())
    with store.transaction() as conn:
        revision = store.mode_status(conn)["revision"]
        conn.execute("INSERT INTO mode_requests VALUES(?,?,?,?,?,?,?,?)",
                     (rid, target, revision, state, "[]", time.time(), time.time() + 60, "private scope"))
    return rid


def quote_preview():
    rid = str(uuid4())
    store.request_quote(rid, "TEST", "100", False)
    store.update(rid, "preview", plan=json.dumps({"mode": "CALIBRATING", "expires": time.time() + 60}))
    return rid


def test_calibrating_status_and_confirmed_intent_work_without_any_secret(api):
    response = api.get("/api/manual-orders")
    assert response.status_code == 200
    assert response.json()["holdings"][0]["ticker"] == "PRIVATE"
    assert response.json()["automated_entries_enabled"] is False
    rid = quote_preview()
    response = api.post(f"/api/manual-orders/{rid}/confirm",
                        json={"acknowledgement": "BUY WITHOUT AUTOMATIC EXITS"})
    assert response.status_code == 200
    assert response.json()["state"] == "confirmed"
    assert not trading_control.get_status()["live_entries_enabled"]


@pytest.mark.parametrize("configured", [None, "", "@bws", "test"])
@pytest.mark.parametrize("mode", ["CALIBRATING", "LIVE"])
def test_public_access_only_reveals_mode_lock_and_setup(api, monkeypatch, mode, configured):
    if configured is not None:
        monkeypatch.setenv("MANUAL_ORDER_PASSWORD", configured)
    set_mode(mode)
    response = api.get("/api/manual-orders/access", headers={"X-Manual-Orders": ""})
    assert response.status_code == 200
    assert response.headers["Cache-Control"] == "no-store"
    body = response.json()
    assert set(body) == {"mode", "revision", "password_required", "password_configured", "transition_pending"}
    assert body["password_required"] == (mode == "LIVE")
    assert body["password_configured"] == bool(configured and configured != "@bws")
    assert "PRIVATE" not in response.text


@pytest.mark.parametrize("path,body", [
    ("", None), ("", {"request_id": str(uuid4()), "ticker": "TEST", "allocation": "100"}),
    ("/missing/confirm", {"acknowledgement": "BUY WITH AUTOMATIC EXITS"}),
    ("/missing/discard", {}), ("/mode/preview", {"request_id": str(uuid4()), "target": "CALIBRATING"}),
    ("/mode/missing/confirm", {"acknowledgement": "CANCEL BOT PROTECTION"}),
])
@pytest.mark.parametrize("credential,status", [(None, 401), ("wrong", 401), ("test", 200)])
def test_all_live_routes_are_password_guarded(api, monkeypatch, path, body, credential, status):
    monkeypatch.setenv("MANUAL_ORDER_PASSWORD", "test")
    set_mode("LIVE")
    headers = password_header(credential) if credential else {}
    response = (api.get("/api/manual-orders" + path, headers=headers) if body is None else
                api.post("/api/manual-orders" + path, headers=headers, json=body))
    if status == 200 and "missing" in path:
        assert response.status_code == 409
    else:
        assert response.status_code == status
    assert response.headers["Cache-Control"] == "no-store"
    if status == 401:
        assert "PRIVATE" not in response.text
        assert not store.status()["orders"]
        assert not store.status()["transitions"]


def test_missing_password_does_not_disable_calibrating_but_blocks_live(api):
    assert api.get("/api/manual-orders").status_code == 200
    assert api.post("/api/manual-orders/mode/preview", json={
        "request_id": str(uuid4()), "target": "LIVE",
    }).status_code == 503
    assert not store.status()["transitions"]
    set_mode("LIVE")
    result = api.get("/api/manual-orders")
    assert result.status_code == 503
    assert "MANUAL_ORDER_PASSWORD" in result.json()["detail"]
    assert "PRIVATE" not in result.text


def test_live_preview_and_old_confirmation_need_password_while_calibrating(api, monkeypatch):
    monkeypatch.setenv("MANUAL_ORDER_PASSWORD", "test")
    rid = str(uuid4())
    body = {"request_id": rid, "target": "LIVE"}
    assert api.post("/api/manual-orders/mode/preview", json=body).status_code == 401
    assert api.post("/api/manual-orders/mode/preview", json=body,
                    headers=password_header("test")).status_code == 200
    with store.transaction() as conn:
        conn.execute("UPDATE mode_requests SET state='preview' WHERE id=?", (rid,))
    confirm = {"acknowledgement": "ENABLE AUTOMATIC EXITS"}
    assert api.post(f"/api/manual-orders/mode/{rid}/confirm", json=confirm).status_code == 401
    assert api.post(f"/api/manual-orders/mode/{rid}/confirm", json=confirm,
                    headers=password_header("wrong")).status_code == 401
    assert api.post(f"/api/manual-orders/mode/{rid}/confirm", json=confirm,
                    headers=password_header("test")).status_code == 200
    assert api.get("/api/manual-orders").status_code == 401
    assert not trading_control.get_status()["live_entries_enabled"]


@pytest.mark.parametrize("last_mode,target", [
    ("CALIBRATING", "LIVE"), ("LIVE", "CALIBRATING"), ("CALIBRATING", "CALIBRATING"),
])
@pytest.mark.parametrize("state", ["confirmed", "applying", "blocked"])
def test_transitions_remain_locked_until_safe_calibrating_completion(api, monkeypatch, last_mode, target, state):
    monkeypatch.setenv("MANUAL_ORDER_PASSWORD", "test")
    set_mode(last_mode)
    rid = transition(target, state)
    assert api.get("/api/manual-orders/access").json()["password_required"]
    assert api.get("/api/manual-orders").status_code == 401
    assert api.post("/api/manual-orders/mode/preview", json={
        "request_id": str(uuid4()), "target": "CALIBRATING",
    }).status_code == 401
    assert api.post(f"/api/manual-orders/mode/{rid}/confirm",
                    json={"acknowledgement": "CANCEL BOT PROTECTION"}).status_code == 401
    assert api.get("/api/manual-orders", headers=password_header("test")).status_code == 200
    with store.operation(), store.transaction() as conn:
        conn.execute("UPDATE management_mode SET mode='CALIBRATING'")
        conn.execute("UPDATE mode_requests SET state='applied' WHERE id=?", (rid,))
    assert not api.get("/api/manual-orders/access").json()["password_required"]
    assert api.get("/api/manual-orders").status_code == 200
    if target == "LIVE":
        # A guessed historical UUID still cannot replay a LIVE confirmation.
        assert api.post(f"/api/manual-orders/mode/{rid}/confirm",
                        json={"acknowledgement": "ENABLE AUTOMATIC EXITS"}).status_code == 401


def test_live_to_calibrating_keeps_explicit_cancellation_consent(api, monkeypatch):
    monkeypatch.setenv("MANUAL_ORDER_PASSWORD", "test")
    set_mode("LIVE")
    rid = transition("CALIBRATING")
    headers = password_header("test")
    assert api.post(f"/api/manual-orders/mode/{rid}/confirm", headers=headers,
                    json={"acknowledgement": "ENABLE AUTOMATIC EXITS"}).status_code == 409
    assert api.post(f"/api/manual-orders/mode/{rid}/confirm", headers=headers,
                    json={"acknowledgement": "CANCEL BOT PROTECTION"}).status_code == 200
    assert store.status()["mode"]["mode"] == "LIVE"
    assert store.status()["automation_locked"]


@pytest.mark.parametrize("headers", [
    {"Origin": "https://evil.example"}, {"Origin": "null"},
    {"Sec-Fetch-Site": "cross-site"}, {"Sec-Fetch-Site": "same-site"},
    {"Origin": "https://evil.example", "X-Forwarded-Host": "evil.example", "X-Forwarded-Proto": "https"},
    {"X-Manual-Orders": ""}, {"Origin": "http://testserver.evil.example"},
    {"Origin": "http://["},
])
def test_scoped_origin_checks_override_wildcard_cors_for_reads_and_writes(api, headers):
    assert api.get("/api/manual-orders", headers=headers).status_code == 403
    assert api.post("/api/manual-orders", headers=headers, json={
        "request_id": str(uuid4()), "ticker": "TEST", "allocation": "100",
    }).status_code == 403
    assert not store.status()["orders"]


@pytest.mark.parametrize("origin", ["http://testserver", "https://testserver"])
def test_same_host_local_http_and_tls_proxy_are_supported(api, origin):
    assert api.get("/api/manual-orders", headers={"Origin": origin, "Sec-Fetch-Site": "same-origin"}).status_code == 200


@pytest.mark.parametrize("content_type", ["text/plain", "application/x-www-form-urlencoded", "multipart/form-data"])
def test_simple_form_requests_cannot_create_orders(api, content_type):
    response = api.post("/api/manual-orders", headers={"Content-Type": content_type}, content=json.dumps({
        "request_id": str(uuid4()), "ticker": "TEST", "allocation": "100",
    }))
    assert response.status_code == 415
    assert not store.status()["orders"]


def test_short_and_unicode_passwords_are_supported_without_body_or_response_secrets(api, monkeypatch):
    value = "tést"
    monkeypatch.setenv("MANUAL_ORDER_PASSWORD", value)
    set_mode("LIVE")
    response = api.post("/api/manual-orders/unlock", json={}, headers=password_header(value))
    assert response.status_code == 200
    assert value not in response.text
    monkeypatch.setenv("MANUAL_ORDER_PASSWORD", "changed")
    assert api.get("/api/manual-orders", headers=password_header(value)).status_code == 401
    assert api.get("/api/manual-orders", headers={"Authorization": "Basic !!!"}).status_code == 401


def test_password_attempts_bounded_and_missing_poll_does_not_consume_attempts(api, monkeypatch):
    monkeypatch.setenv("MANUAL_ORDER_PASSWORD", "test")
    monkeypatch.setattr(api_module.time, "monotonic", lambda: 100)
    set_mode("LIVE")
    for _ in range(10):
        assert api.get("/api/manual-orders").status_code == 401
    assert not api_module._failed_passwords
    for _ in range(5):
        assert api.get("/api/manual-orders", headers=password_header("wrong")).status_code == 401
    response = api.get("/api/manual-orders", headers=password_header("test"))
    assert response.status_code == 429
    assert response.headers["Retry-After"] == "60"
    assert len(api_module._failed_passwords) == 5
    monkeypatch.setattr(api_module.time, "monotonic", lambda: 161)
    assert api.get("/api/manual-orders", headers=password_header("test")).status_code == 200


@pytest.mark.parametrize("kind", ["status", "quote", "confirm", "discard"])
def test_mode_switch_between_arrival_and_operation_cannot_bypass_password(api, monkeypatch, kind):
    rid = quote_preview() if kind in ("confirm", "discard") else str(uuid4())
    monkeypatch.setenv("MANUAL_ORDER_PASSWORD", "test")
    original = store.operation
    reached = threading.Event()
    release = threading.Event()

    @contextmanager
    def wait_for_mode():
        reached.set()
        assert release.wait(5)
        with original():
            yield

    monkeypatch.setattr(store, "operation", wait_for_mode)

    def request():
        if kind == "status":
            return api.get("/api/manual-orders")
        path, body = {
            "quote": ("", {"request_id": rid, "ticker": "TEST", "allocation": "100"}),
            "confirm": (f"/{rid}/confirm", {"acknowledgement": "BUY WITHOUT AUTOMATIC EXITS"}),
            "discard": (f"/{rid}/discard", {}),
        }[kind]
        return api.post("/api/manual-orders" + path, json=body)

    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(request)
        try:
            assert reached.wait(5)
            with original(), store.transaction() as conn:
                conn.execute("UPDATE management_mode SET mode='LIVE',revision=revision+1")
        finally:
            release.set()
        response = future.result(timeout=5)
    assert response.status_code == 401
    assert "PRIVATE" not in response.text
    assert all(order["state"] == "preview" for order in store.status()["orders"])


def test_authorization_and_mutation_share_operation_lock_without_nested_write_transaction(api, monkeypatch):
    original = store.request_quote
    entered = threading.Event()
    attempted = threading.Event()
    finished = threading.Event()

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
        # The real INSERT must work, so the API cannot retain a SQLite read txn.
        return original(*args)

    monkeypatch.setattr(store, "request_quote", checked_quote)
    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(competing_transition)
        response = api.post("/api/manual-orders", json={
            "request_id": str(uuid4()), "ticker": "TEST", "allocation": "100",
        })
        future.result(timeout=5)
    assert response.status_code == 200
    assert finished.is_set()
    assert response.json()["state"] == "quote_requested"


def test_short_password_environment_is_injected_by_existing_compose_env_file():
    from pathlib import Path
    root = Path(__file__).resolve().parents[1]
    template = (root / ".env.template").read_text()
    assert "\nMANUAL_ORDER_PASSWORD=\n" in template
    compose = (root / "docker-compose.yml").read_text().split("  trading-bot:", 1)[1]
    assert "env_file:\n      - .env" in compose
