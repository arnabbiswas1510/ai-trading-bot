"""Site-authorized, same-origin commands. Brokerage stays in the executor."""
import sqlite3
from urllib.parse import urlsplit

from fastapi import APIRouter, HTTPException, Request
from fastapi.routing import APIRoute
from pydantic import BaseModel, StrictBool, StrictInt, StrictStr
from typing import Optional

import manual_orders as store
import gateway_control


def browser_request(request):
    if request.headers.get("sec-fetch-site", "none") not in ("same-origin", "none"):
        raise HTTPException(403, "Use the manual site from its own address.")
    origin = request.headers.get("origin")
    if origin:
        try:
            parsed = urlsplit(origin)
        except ValueError as exc:
            raise HTTPException(403, "Invalid browser origin.") from exc
        if (parsed.scheme not in ("http", "https") or parsed.netloc != request.url.netloc
                or parsed.path or parsed.query or parsed.fragment
                or (request.url.scheme == "https" and parsed.scheme != "https")):
            raise HTTPException(403, "Cross-origin manual-order requests are not allowed.")
    if request.headers.get("x-manual-orders") != str(store.PROTOCOL):
        raise HTTPException(409, "Reload the manual site; a compatible client is required.")
    if request.method == "POST" and request.headers.get("content-type", "").split(";")[0].strip().lower() != "application/json":
        raise HTTPException(415, "Manual-order commands require application/json.")


class ManualRoute(APIRoute):
    def get_route_handler(self):
        handler = super().get_route_handler()

        async def protected(request):
            try:
                browser_request(request)
                response = await handler(request)
                response.headers["Cache-Control"] = "no-store"
                return response
            except HTTPException as exc:
                exc.headers = {**(exc.headers or {}), "Cache-Control": "no-store"}
                raise

        return protected


router = APIRouter(prefix="/api/manual-orders", route_class=ManualRoute)


def call(function, *args):
    try:
        with store.operation():
            return function(*args)
    except (store.ManualOrderError, gateway_control.GatewayControlError) as exc:
        raise HTTPException(409, str(exc)) from exc
    except (sqlite3.Error, OSError) as exc:
        raise HTTPException(503, "Manual storage unavailable. Refresh status; a lost response does not prove an order failed.") from exc


class QuoteRequest(BaseModel):
    request_id: StrictStr
    ticker: StrictStr
    allocation: Optional[StrictStr] = None
    remaining: StrictBool = False
    action: StrictStr = "BUY"
    quantity: Optional[StrictInt] = None


class Confirmation(BaseModel):
    acknowledgement: StrictStr


class ModeRequest(BaseModel):
    request_id: StrictStr
    target: StrictStr


class GatewayRequest(BaseModel):
    connected: StrictBool
    revision: StrictInt
    request_id: StrictStr
    acknowledgement: StrictStr


@router.post("/gateway")
def set_gateway(body: GatewayRequest):
    return call(gateway_control.request, body.connected, body.revision,
                body.request_id, body.acknowledgement)


@router.get("")
def status():
    return call(store.status)


@router.post("")
def quote(body: QuoteRequest):
    return call(store.request_quote, body.request_id, body.ticker, body.allocation,
                body.remaining, body.action, body.quantity)


@router.post("/{request_id}/confirm")
def confirm(request_id: str, body: Confirmation):
    return call(store.confirm, request_id, body.acknowledgement)


@router.post("/{request_id}/discard")
def discard(request_id: str):
    return call(store.discard, request_id)


@router.post("/mode/preview")
def preview_mode(body: ModeRequest):
    return call(store.request_mode, body.request_id, body.target)


@router.post("/mode/{request_id}/confirm")
def confirm_mode(request_id: str, body: Confirmation):
    return call(store.confirm_mode, request_id, body.acknowledgement)
