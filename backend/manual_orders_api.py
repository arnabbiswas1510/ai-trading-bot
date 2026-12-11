"""Authenticated durable manual commands. This process has no broker connection."""
import hmac
import os
import sqlite3

from fastapi import APIRouter, Depends, Header, HTTPException, Response
from pydantic import BaseModel, StrictBool, StrictStr
from typing import Optional

import manual_orders as store

router = APIRouter(prefix="/api/manual-orders")


def authorize(response: Response, authorization: str = Header(default="")):
    response.headers["Cache-Control"] = "no-store"
    token = os.environ.get("MANUAL_ORDER_TOKEN", "")
    if len(token) < 32:
        raise HTTPException(503, "Manual orders locked: configure a separate MANUAL_ORDER_TOKEN (32+ characters).")
    if token == os.environ.get("TRADING_CONTROL_TOKEN"):
        raise HTTPException(503, "Manual-order and trading-control tokens must be different.")
    if not hmac.compare_digest(authorization.encode(), f"Bearer {token}".encode()):
        raise HTTPException(403, "Invalid manual-order token.")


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


@router.get("", dependencies=[Depends(authorize)])
def status():
    return call(store.status)


@router.post("", dependencies=[Depends(authorize)])
def quote(body: QuoteRequest):
    return call(store.request_quote, body.request_id, body.ticker, body.allocation, body.remaining)


@router.post("/{request_id}/confirm", dependencies=[Depends(authorize)])
def confirm(request_id: str, body: Confirmation):
    return call(store.confirm, request_id, body.acknowledgement)


@router.post("/{request_id}/discard", dependencies=[Depends(authorize)])
def discard(request_id: str):
    return call(store.discard, request_id)


@router.post("/mode/preview", dependencies=[Depends(authorize)])
def preview_mode(body: ModeRequest):
    return call(store.request_mode, body.request_id, body.target)


@router.post("/mode/{request_id}/confirm", dependencies=[Depends(authorize)])
def confirm_mode(request_id: str, body: Confirmation):
    return call(store.confirm_mode, request_id, body.acknowledgement)
