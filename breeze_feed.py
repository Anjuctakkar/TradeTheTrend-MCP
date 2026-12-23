"""
ICICI Direct Breeze Connect as the first choice for live prices.

When an administrator connects it (Settings > ICICI Breeze), every current price in the app asks Breeze first: portfolio analysis,
suggestions, the Live tab, sectors, the Evaluation tab and the assistant all go through server.get_cmp / the Live route. If Breeze
is not connected, is paused, has used its call budget, or has no code for a stock, the app quietly uses NSE's CM live feed as before,
so a Breeze problem never leaves a screen without a price.

Things this module is careful about (the reasons are ICICI's limits and what goes wrong in practice)
  * Call budget: ICICI allows 100 calls a minute and 5,000 a day across everything. We stay under PER_MINUTE (80) and PER_DAY (4,500).
    Bulk, low-priority work (sector charts) only uses Breeze while plenty of the day's budget is left; people-facing requests come first.
  * Bursts: dozens of quote calls at once make ICICI answer with an empty body ("Expecting value: line 1 column 1"), so calls are
    spread (at most two at a time) and every stock is cached for TTL seconds.
  * Stock codes: Breeze uses its own codes (BEL is BHAELE, TATASTEEL is TATSTE). They come from the SDK's security master via
    get_names('NSE', symbol) and are remembered.
  * Session token: it lasts one trading day. An auth error switches Breeze off and asks for a new token rather than retrying.
  * Failures: after a few empty or failed answers in a row Breeze is paused for a minute and NSE's feed is used meanwhile.
  * Secrets: never returned by any route, never logged; error text is scrubbed of them. The session token is kept in memory only.
"""
import asyncio
import collections
import datetime as dt
import os
import re
import time
from typing import Any, Optional
from urllib.parse import quote as urlquote

IST = dt.timezone(dt.timedelta(hours=5, minutes=30))
PER_MINUTE = int(os.getenv("BREEZE_PER_MINUTE", "80"))                 # ICICI allows 100
PER_DAY = int(os.getenv("BREEZE_PER_DAY", "4500"))                     # ICICI allows 5,000
LOW_PRIORITY_DAY = int(os.getenv("BREEZE_LOW_PRIORITY_DAY", "2500"))   # bulk work stops using Breeze after this many calls today
TTL = float(os.getenv("BREEZE_TTL", "30"))                             # seconds a quote is reused
SPACING = float(os.getenv("BREEZE_SPACING", "0.25"))                   # pause after each call
PAUSE_SECONDS, FAILS_BEFORE_PAUSE = 60, 3
LOGIN_URL = "https://api.icicidirect.com/apiuser/login?api_key="


class BreezeSkip(Exception):
    """Use NSE's feed for this price (not connected, paused, budget used, unknown stock, or Breeze failed)."""


class _Fail(Exception):
    pass


def _fresh() -> dict[str, Any]:
    return {"api_key": "", "secret": "", "token": "", "client": None, "state": "off", "error": None, "warning": None, "prefer": True, "connected_at": None,
            "last_ok": None, "fails": 0, "paused_until": 0.0, "calls": collections.deque(), "day": None, "day_count": 0, "codes": {}, "cache": {},
            "inflight": {}, "sem": None, "sem_loop": None}


_s: dict[str, Any] = _fresh()


def reset() -> None:
    global _s
    _s = _fresh()


# ------------------------------------------------------------------ small helpers
def _nk(k: Any) -> str:
    return re.sub(r"[^a-z0-9]", "", str(k).lower())


def _num(v: Any) -> Optional[float]:
    if isinstance(v, bool) or v is None:
        return None
    try:
        return float(str(v).replace(",", "").replace("%", "").strip())
    except ValueError:
        return None


def _clean(msg: str) -> str:
    """Error text with the key, secret and session token removed, short enough to show."""
    for secret in (_s["api_key"], _s["secret"], _s["token"]):
        if secret and len(secret) >= 4:
            msg = msg.replace(secret, "***")
    return re.sub(r"\s+", " ", msg).strip()[:240]


_FORMATS = ("%a %b %d %H:%M:%S %Y", "%d-%b-%Y %H:%M:%S", "%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S", "%d-%m-%Y %H:%M:%S", "%d/%m/%Y %H:%M:%S")


def _parse_ltt(v: Any) -> Optional[dt.datetime]:
    if v in (None, ""):
        return None
    txt = str(v).strip()
    for fmt in _FORMATS:
        try:
            return dt.datetime.strptime(txt, fmt).replace(tzinfo=IST)
        except ValueError:
            continue
    try:
        d = dt.datetime.fromisoformat(txt.replace("Z", "+00:00"))
        return d if d.tzinfo else d.replace(tzinfo=IST)
    except ValueError:
        return None


def normalise(symbol: str, row: dict[str, Any]) -> dict[str, Any]:
    """A Breeze quote row in the same shape as server._normalise_quote, so every caller works unchanged."""
    m = {_nk(k): v for k, v in row.items()}

    def pick(*names: str) -> Any:
        for n in names:
            if m.get(n) not in (None, ""):
                return m[n]
        return None

    ltp = _num(pick("ltp", "lasttradedprice", "lastprice"))
    if not ltp:
        raise _Fail("the answer had no last traded price")
    prev = _num(pick("previousclose", "prevclose", "closeprice"))
    pct = _num(pick("ltppercentchange", "percentchange", "pchange"))
    chg = ltp - prev if prev else None
    if pct is None and chg is not None and prev:
        pct = chg / prev * 100
    ts = _parse_ltt(pick("ltt", "lasttradetime", "time"))
    now = dt.datetime.now(IST)
    guessed = ts is None
    ts = ts or now                                   # no usable trade time: label it by when it was fetched
    return {"symbol": symbol, "ltp": round(ltp, 2), "open": _num(pick("open")), "high": _num(pick("high")), "low": _num(pick("low")),
            "prev_close": prev, "change": None if chg is None else round(chg, 2), "pct_change": None if pct is None else round(pct, 2),
            "volume": _num(pick("totalquantitytraded", "volume", "totaltradedqty", "totaltradedvolume")),
            "bid": _num(pick("bestbidprice")), "ask": _num(pick("bestofferprice")), "bid_qty": _num(pick("bestbidquantity")), "ask_qty": _num(pick("bestofferquantity")), "high_52w": None, "low_52w": None, "series": "EQ",
            "time_iso": ts.isoformat(), "updated": ts.strftime("%d %b %Y %H:%M:%S"), "age_seconds": max(0, int((now - ts).total_seconds())),
            "time_guess": guessed, "provider": "breeze", "raw": row}


# ------------------------------------------------------------------ state
def active() -> bool:
    return _s["client"] is not None and _s["prefer"] and _s["state"] == "connected" and time.time() >= _s["paused_until"]


def _used() -> tuple[int, int]:
    now = time.time()
    while _s["calls"] and now - _s["calls"][0] > 60:
        _s["calls"].popleft()
    today = dt.datetime.now(IST).date()
    if _s["day"] != today:
        _s["day"], _s["day_count"] = today, 0
    return len(_s["calls"]), _s["day_count"]


def status() -> dict[str, Any]:
    """Everything the Settings page shows. Never includes the secret or the token."""
    try:
        import breeze_connect  # noqa: F401
        installed = True
    except ImportError:
        installed = False
    minute, today = _used()
    key = _s["api_key"] or os.getenv("BREEZE_API_KEY", "")
    return {"sdk_installed": installed, "state": _s["state"], "connected": _s["client"] is not None, "using_breeze": active(), "prefer": _s["prefer"],
            "key_hint": (f"{key[:4]}…{key[-3:]}" if len(key) > 9 else ("set" if key else None)), "has_secret": bool(_s["secret"] or os.getenv("BREEZE_API_SECRET")),
            "error": _s["error"], "warning": _s["warning"], "connected_at": _s["connected_at"], "last_ok": _s["last_ok"],
            "paused_seconds": max(0, int(_s["paused_until"] - time.time())), "calls_last_minute": minute, "calls_today": today,
            "limits": {"per_minute": PER_MINUTE, "per_day": PER_DAY, "bulk_until": LOW_PRIORITY_DAY}, "codes_known": len(_s["codes"]),
            "login_url": (LOGIN_URL + urlquote(key, safe="")) if key else None}


def _take(priority: str) -> None:
    """Spend one call from the budget, or say no. Bulk work yields to people-facing requests."""
    minute, today = _used()
    if today >= PER_DAY:
        raise BreezeSkip("today's Breeze call budget is used")
    if priority == "low" and (today >= LOW_PRIORITY_DAY or minute >= PER_MINUTE // 2):
        raise BreezeSkip("kept for priority requests")
    if minute >= PER_MINUTE:
        raise BreezeSkip("this minute's Breeze call budget is used")
    _s["calls"].append(time.time())
    _s["day_count"] += 1


def _failed(exc: BaseException) -> str:
    msg = _clean(str(exc) or type(exc).__name__)
    if re.search(r"session|token|unauthori[sz]ed|not authenticated|invalid api|expired|checksum|forbidden", msg, re.I):
        _s.update(state="needs_login", error="ICICI rejected the session token (it lasts one trading day). Get a new one and connect again.")
        return _s["error"]
    _s["fails"] += 1
    if "expecting value" in msg.lower():
        msg = "ICICI sent an empty answer (an expired session token, too many calls at once, or a wrong stock code). " + msg
    _s["error"] = msg
    if _s["fails"] >= FAILS_BEFORE_PAUSE:
        _s["paused_until"], _s["fails"] = time.time() + PAUSE_SECONDS, 0
    return msg


def _code_for(client: Any, symbol: str) -> Optional[str]:
    """Breeze's own stock code for an NSE symbol, from the SDK's security master (remembered after the first lookup)."""
    if symbol in _s["codes"]:
        return _s["codes"][symbol]
    code = None
    try:
        r = client.get_names("NSE", symbol)
        code = r.get("isec_stock_code") if isinstance(r, dict) else None
    except Exception:  # noqa: BLE001 - an unknown stock is not a failure of the connection
        code = None
    code = str(code).strip() if code else None
    _s["codes"][symbol] = code
    return code


def _semaphore() -> asyncio.Semaphore:
    loop = asyncio.get_running_loop()
    if _s["sem"] is None or _s["sem_loop"] is not loop:
        _s["sem"], _s["sem_loop"] = asyncio.Semaphore(2), loop
    return _s["sem"]


async def _fetch(symbol: str, priority: str) -> dict[str, Any]:
    client = _s["client"]
    if client is None:
        raise BreezeSkip("not connected")
    code = await asyncio.to_thread(_code_for, client, symbol)
    if not code:
        raise BreezeSkip(f"no Breeze stock code for {symbol}")
    _take(priority)
    async with _semaphore():
        try:
            resp = await asyncio.to_thread(client.get_quotes, stock_code=code, exchange_code="NSE", expiry_date="", product_type="cash", right="", strike_price="")
            if not isinstance(resp, dict):
                raise _Fail("unexpected answer from ICICI")
            rows = resp.get("Success")
            row = rows[0] if isinstance(rows, list) and rows and isinstance(rows[0], dict) else rows if isinstance(rows, dict) else None
            if row is None:
                raise _Fail(str(resp.get("Error") or "ICICI returned no quote"))
            q = normalise(symbol, row)
        except _Fail as exc:
            raise BreezeSkip(_failed(exc))
        except Exception as exc:  # noqa: BLE001 - SDK and network errors
            raise BreezeSkip(_failed(exc))
        finally:
            await asyncio.sleep(SPACING)
    _s["fails"], _s["last_ok"] = 0, dt.datetime.now(IST).strftime("%d %b %H:%M:%S")
    if _s["state"] == "connected":
        _s["error"] = None
    q["breeze_code"] = code
    _s["cache"][symbol] = (time.time(), q)
    return q


async def quote(symbol: str, priority: str = "high") -> dict[str, Any]:
    """A normalised live quote from Breeze, or BreezeSkip (the caller then uses NSE's feed). priority: 'high' or 'low' (bulk)."""
    if not active():
        raise BreezeSkip("Breeze is not in use")
    sym = str(symbol).strip().upper()
    hit = _s["cache"].get(sym)
    if hit and time.time() - hit[0] < TTL:
        return dict(hit[1])
    task = _s["inflight"].get(sym)
    if task is None:
        task = _s["inflight"][sym] = asyncio.ensure_future(_fetch(sym, priority))
        task.add_done_callback(lambda _t, s=sym: _s["inflight"].pop(s, None))
    return dict(await asyncio.shield(task))


async def test_quote(symbol: str) -> dict[str, Any]:
    """A fresh quote for the Settings 'Test' button (ignores the cache and the 'prefer' switch)."""
    if _s["client"] is None:
        raise BreezeSkip("not connected")
    q = await _fetch(str(symbol).strip().upper(), "high")
    return {k: v for k, v in q.items() if k != "raw"}


async def configure(api_key: str, api_secret: str, session_token: str, prefer: bool = True) -> dict[str, Any]:
    """Start a Breeze session with today's token and prove it with one real quote. Raises ValueError with a message that is safe to show."""
    api_key, api_secret, session_token = api_key.strip(), api_secret.strip(), session_token.strip()
    if not (api_key and api_secret and session_token):
        raise ValueError("Enter the API key, the secret key and today's session token.")
    if any(len(x) > 200 or re.search(r"\s", x) for x in (api_key, api_secret, session_token)):
        raise ValueError("One of the values looks wrong (it has spaces, or is too long). Paste only the value itself.")
    try:
        import breeze_connect
    except ImportError:
        raise ValueError("The breeze-connect package isn't installed on the server. Run: pip install breeze-connect")

    def connect() -> Any:
        c = breeze_connect.BreezeConnect(api_key=api_key)
        c.generate_session(api_secret=api_secret, session_token=session_token)
        return c

    reset_keep = {"prefer": prefer}
    reset()
    _s.update(api_key=api_key, secret=api_secret, token=session_token, state="connecting", **reset_keep)
    try:
        client = await asyncio.to_thread(connect)
    except Exception as exc:  # noqa: BLE001
        msg = _clean(str(exc) or type(exc).__name__)
        _s.update(client=None, state="error", error=f"Could not start a session: {msg}")
        raise ValueError(_s["error"])
    _s.update(client=client, state="connected", connected_at=dt.datetime.now(IST).strftime("%d %b %H:%M"), error=None)
    try:
        await _fetch("RELIANCE", "high")
    except BreezeSkip as exc:
        if _s["state"] == "needs_login":
            _s["client"] = None
            raise ValueError(_s["error"])
        _s["warning"] = f"Connected, but a test quote for RELIANCE failed ({_clean(str(exc))}). This can happen outside market hours; prices fall back to NSE until Breeze answers."
    return status()


def saved_credentials() -> tuple[str, str]:
    """The API key and secret already known (typed earlier this run, or from BREEZE_API_KEY / BREEZE_API_SECRET), so each day only the token is needed."""
    return (_s["api_key"] or os.getenv("BREEZE_API_KEY", ""), _s["secret"] or os.getenv("BREEZE_API_SECRET", ""))


def disconnect() -> dict[str, Any]:
    """End the session and forget the token; the key and secret stay so tomorrow's token is all that has to be entered."""
    keep = {k: _s[k] for k in ("prefer", "api_key", "secret")}
    reset()
    _s.update(keep)
    return status()


def forget() -> dict[str, Any]:
    reset()
    return status()


def set_prefer(on: bool) -> dict[str, Any]:
    _s["prefer"] = bool(on)
    return status()


async def autoconnect() -> None:
    """At startup: reconnect from BREEZE_API_KEY / BREEZE_API_SECRET / BREEZE_SESSION_TOKEN if all three are set."""
    k, sec, tok = (os.getenv(n, "") for n in ("BREEZE_API_KEY", "BREEZE_API_SECRET", "BREEZE_SESSION_TOKEN"))
    if k and sec and tok:
        try:
            await configure(k, sec, tok)
        except ValueError as exc:
            print(f"[breeze] startup connection failed: {exc}", flush=True)
