"""Mode-aware operator access to durable commands; never a broker connection."""
import base64
import binascii
from collections import deque
import hmac
import os
import sqlite3
import time
from urllib.parse import urlsplit

from fastapi import APIRouter, HTTPException, Request
from fastapi.routing import APIRoute
from pydantic import BaseModel, StrictBool, StrictStr
from typing import Optional

import manual_orders as store

def browser_request(request):
    """Do not inherit the dashboard's permissive development CORS policy."""
    if request.headers.get("sec-fetch-site", "none") not in ("same-origin", "none"):
        raise HTTPException(403, "Use Manual purchases from the dashboard's own address.")
    origin = request.headers.get("origin")
    if origin:
        try:
            parsed = urlsplit(origin)
        except ValueError as exc:
            raise HTTPException(403, "Invalid browser origin.") from exc
        # Match the actual Host, never caller-supplied X-Forwarded-Host/Proto.
        # HTTPS is allowed over an HTTP upstream for the existing TLS proxy.
        if (parsed.scheme not in ("http", "https") or parsed.netloc != request.url.netloc
                or parsed.path or parsed.query or parsed.fragment
                or (request.url.scheme == "https" and parsed.scheme != "https")):
            raise HTTPException(403, "Cross-origin manual-order requests are not allowed.")
    if request.headers.get("x-manual-orders") != "1":
        raise HTTPException(403, "Use the manual-order dashboard request header.")
    if request.method == "POST" and request.headers.get("content-type", "").split(";")[0].strip().lower() != "application/json":
        raise HTTPException(415, "Manual-order commands require application/json.")


class ManualRoute(APIRoute):
    def get_route_handler(self):
        handler = super().get_route_handler()

        async def protected(request):
            try:
                if request.url.path != "/api/manual-orders/access":
                    browser_request(request)
                response = await handler(request)
                response.headers["Cache-Control"] = "no-store"
                return response
            except HTTPException as exc:
                exc.headers = {**(exc.headers or {}), "Cache-Control": "no-store"}
                raise

        return protected


router = APIRouter(prefix="/api/manual-orders", route_class=ManualRoute)
# Bounded, process-local throttling; Cloudflare remains the external access gate.
_failed_passwords = deque(maxlen=5)


def authorize(request):
    password = os.environ.get("MANUAL_ORDER_PASSWORD", "")
    if not password or password == "@bws":
        raise HTTPException(503, "LIVE is locked: configure MANUAL_ORDER_PASSWORD privately on the server.")
    authorization = request.headers.get("authorization", "")
    if not authorization:
        raise HTTPException(401, "Enter the LIVE password.")
    now = time.monotonic()
    while _failed_passwords and now - _failed_passwords[0] >= 60:
        _failed_passwords.popleft()
    if len(_failed_passwords) == _failed_passwords.maxlen:
        raise HTTPException(429, "Too many incorrect passwords. Wait one minute and try again.",
                            headers={"Retry-After": "60"})
    supplied = b""
    if authorization.startswith("Basic ") and len(authorization) <= 8192:
        try:
            decoded = base64.b64decode(authorization[6:], validate=True)
            if decoded.startswith(b":"):
                supplied = decoded[1:]
        except (ValueError, binascii.Error):
            pass
    if not hmac.compare_digest(supplied, password.encode("utf-8")):
        _failed_passwords.append(now)
        raise HTTPException(401, "Incorrect LIVE password.")


def access_state(conn):
    mode = store.mode_status(conn)
    pending = store.pending_mode(conn) is not None
    password = os.environ.get("MANUAL_ORDER_PASSWORD", "")
    return {
        "mode": mode["mode"], "revision": mode["revision"],
        "password_required": mode["mode"] == "LIVE" or pending,
        "password_configured": bool(password and password != "@bws"),
        "transition_pending": pending,
    }


def guarded(request, function, *args, require_password=False, mode_request_id=None):
    def run():
        # The reentrant operation/file lock also fences the executor's transition.
        # End the read transaction before the command opens its own transaction.
        with store.operation():
            with store.transaction(read_only=True) as conn:
                required = access_state(conn)["password_required"] or require_password
                if mode_request_id is not None:
                    row = conn.execute("SELECT target FROM mode_requests WHERE id=?", (mode_request_id,)).fetchone()
                    required = required or bool(row and row["target"] == "LIVE")
            if required:
                authorize(request)
            return function(*args)
    return call(run)


class QuoteRequest(BaseModel):
    request_id: StrictStr
    ticker: StrictStr
    allocation: Optional[StrictStr] = None
    remaining: StrictBool = False


class Confirmation(BaseModel):
    acknowledgement: StrictStr


class ModeRequest(BaseModel):
    request_id: StrictStr
    target: StrictStr


def call(function, *args):
    try:
        return function(*args)
    except store.ManualOrderError as exc:
        raise HTTPException(409, str(exc)) from exc
    except (sqlite3.Error, OSError) as exc:
        raise HTTPException(503, "Manual-order storage unavailable; do not assume a submission failed. Refresh its status.") from exc


@router.get("/access")
def access():
    def read():
        with store.operation(), store.transaction(read_only=True) as conn:
            return access_state(conn)
    return call(read)


@router.post("/unlock")
def unlock(request: Request):
    return guarded(request, store.status, require_password=True)


@router.get("")
def status(request: Request):
    return guarded(request, store.status)


@router.post("")
def quote(request: Request, body: QuoteRequest):
    return guarded(request, store.request_quote, body.request_id, body.ticker, body.allocation, body.remaining)


@router.post("/{request_id}/confirm")
def confirm(request: Request, request_id: str, body: Confirmation):
    return guarded(request, store.confirm, request_id, body.acknowledgement)


@router.post("/{request_id}/discard")
def discard(request: Request, request_id: str):
    return guarded(request, store.discard, request_id)


@router.post("/mode/preview")
def preview_mode(request: Request, body: ModeRequest):
    return guarded(request, store.request_mode, body.request_id, body.target,
                   require_password=body.target == "LIVE")


@router.post("/mode/{request_id}/confirm")
def confirm_mode(request: Request, request_id: str, body: Confirmation):
    return guarded(request, store.confirm_mode, request_id, body.acknowledgement,
                   mode_request_id=request_id)
