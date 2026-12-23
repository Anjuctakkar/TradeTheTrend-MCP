"""ICICI Breeze settings routes. Administrators only (the connection is shared by everyone: one key, one call budget).
The API key and secret may be remembered in the server's .env file if asked; today's session token is only ever kept in memory.
No route returns the secret or the token."""
import os

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel

import breeze_feed
from settings_routes import _require_local, _write_env

router = APIRouter()


class ConnectBody(BaseModel):
    api_key: str = ""
    api_secret: str = ""
    session_token: str = ""
    remember: bool = False
    prefer: bool = True


class SymbolBody(BaseModel):
    symbol: str = "RELIANCE"


class OnBody(BaseModel):
    on: bool = True


@router.get("/api/breeze/status")
async def breeze_status(request: Request):
    _require_local(request)
    return breeze_feed.status()


@router.post("/api/breeze/connect")
async def breeze_connect(body: ConnectBody, request: Request):
    """Start a session with today's token. Leave the key or secret blank to reuse the saved ones."""
    _require_local(request)
    saved_key, saved_secret = breeze_feed.saved_credentials()
    key, secret = body.api_key.strip() or saved_key, body.api_secret.strip() or saved_secret
    try:
        status = await breeze_feed.configure(key, secret, body.session_token, body.prefer)
    except ValueError as exc:
        raise HTTPException(400, str(exc))
    if body.remember:
        _write_env({"BREEZE_API_KEY": key, "BREEZE_API_SECRET": secret})
        os.environ["BREEZE_API_KEY"], os.environ["BREEZE_API_SECRET"] = key, secret
    return status


@router.post("/api/breeze/disconnect")
async def breeze_disconnect(request: Request):
    _require_local(request)
    return breeze_feed.disconnect()


@router.post("/api/breeze/forget")
async def breeze_forget(request: Request):
    """Disconnect and remove the saved key and secret from memory and from the .env file."""
    _require_local(request)
    _write_env({"BREEZE_API_KEY": None, "BREEZE_API_SECRET": None})
    os.environ.pop("BREEZE_API_KEY", None)
    os.environ.pop("BREEZE_API_SECRET", None)
    return breeze_feed.forget()


@router.post("/api/breeze/prefer")
async def breeze_prefer(body: OnBody, request: Request):
    _require_local(request)
    return breeze_feed.set_prefer(body.on)


@router.post("/api/breeze/test")
async def breeze_test(body: SymbolBody, request: Request):
    """One fresh quote, to prove the connection and show which Breeze code the symbol maps to."""
    _require_local(request)
    sym = body.symbol.strip().upper()
    if not (1 <= len(sym) <= 20 and all(ch.isalnum() or ch in "-&_" for ch in sym)):
        raise HTTPException(400, "That doesn't look like an NSE symbol.")
    try:
        q = await breeze_feed.test_quote(sym)
    except breeze_feed.BreezeSkip as exc:
        raise HTTPException(502, f"Breeze: {exc}")
    return {"symbol": sym, "price": q["ltp"], "time": q["updated"], "change_pct": q["pct_change"], "breeze_code": q.get("breeze_code"), "time_guess": q.get("time_guess")}
