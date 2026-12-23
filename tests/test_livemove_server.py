"""The server's current-move assembly (context, history with today's live bar, the order-flow tape across refreshes), run with stand-ins for NSE.
Run: python tests/test_livemove_server.py"""
import asyncio, datetime as dt, math, os, random, sys, types
ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, ROOT)
import alpha, backtest, flow, livebar, livemove, technical  # noqa: E402

IST = dt.timezone(dt.timedelta(hours=5, minutes=30))


def history(n=120, seed=3):
    rnd = random.Random(seed); recs, d = [], dt.date(2026, 6, 1)
    for i in range(n):
        while d.weekday() >= 5: d += dt.timedelta(1)
        px = 100 + i * 0.25 + 4 * math.sin(i / 9) + rnd.gauss(0, 0.6); o = px + rnd.gauss(0, 0.3)
        recs.append({"date": d.isoformat(), "open": o, "high": max(o, px) + 0.5, "low": min(o, px) - 0.5, "close": px}); d += dt.timedelta(1)
    return recs


def next_day(iso):
    d = dt.date.fromisoformat(iso) + dt.timedelta(1)
    while d.weekday() >= 5: d += dt.timedelta(1)
    return d.isoformat()


def build(recs, market=True, history_fails=False, nifty=0.8, open_=True):
    src = open(os.path.join(ROOT, "server.py"), encoding="utf-8").read()
    a, b = src.index("async def _move_context"), src.index('@app.get("/api/livemove")')
    st = {"q": None, "n": None}
    async def _live_quote(sym, priority="low"):
        if sym == "NIFTYBEES": return None if nifty is None else {"ltp": 250.0, "pct_change": nifty}
        return st["q"]
    async def _fetch_history_adjusted(url, sym, months, partial_ok=False):
        if history_fails: raise RuntimeError("NSE did not reply")
        return [dict(r) for r in recs]
    ns = dict(Any=object, Optional=__import__("typing").Optional, dt=dt, flow=flow, livemove=livemove, livebar=livebar, backtest=backtest, technical=technical, alpha=alpha,
              _live_quote=_live_quote, _fetch_history_adjusted=_fetch_history_adjusted, _to_float=lambda v: None if v is None or isinstance(v, bool) else float(v),
              _describe_error=str, _market_status=lambda: {"state": "open" if open_ else "closed"},
              _latest_market=lambda: {"state": "risk_on", "label": "Risk-on", "score": 78, "vix_level": 13.5, "vix_percentile": 30.0, "scanned_at": "x"} if market else None,
              HTTPException=Exception, Depends=lambda f: None, auth=types.SimpleNamespace(current_user=None), re=__import__("re"), IST=IST, asyncio=asyncio,
              _server_url=lambda k: "u", ANALYSIS_SERVER="bhavcopy", app=types.SimpleNamespace(get=lambda *a, **k: (lambda f: f)))
    exec(src[a:b], ns)
    return ns, st


def quote(recs, ltp, vol, day=None, **kw):
    last = recs[-1]; day = day or next_day(last["date"])
    q = {"ltp": ltp, "open": last["close"], "high": max(ltp, last["close"]) + 0.2, "low": min(ltp, last["close"]) - 0.2, "prev_close": last["close"], "pct_change": round((ltp / last["close"] - 1) * 100, 2),
         "volume": vol, "time_iso": day + "T11:00:00+05:30", "updated": day + " 11:00", "age_seconds": 5, "provider": "breeze", "bid": ltp - 0.05, "ask": ltp + 0.05, "bid_qty": 800, "ask_qty": 300}
    q.update(kw); return q


def test_context_and_a_first_reading_with_no_flow_yet():
    recs = history(); ns, st = build(recs)
    ctx = asyncio.run(ns["_move_context"]())
    assert ctx["regime"] == "risk_on" and ctx["regime_score"] == 78 and ctx["nifty_chg"] == 0.8 and ctx["nifty_source"].startswith("NIFTYBEES") and ctx["regime_note"] is None
    flow.TAPE.clear(); st["q"] = quote(recs, recs[-1]["close"] * 1.02, 100000)
    m = asyncio.run(ns["_live_move"]("u", "TCS", ctx))
    assert m["symbol"] == "TCS" and m["flow"]["available"] is False and m["live_bar"] is True and m["tech"]["sma20"] and m["tech"]["rsi"] and m["tech"]["atr_pct"]
    assert m["components"]["flow"]["score"] is None and m["available"] == 3 and m["tech"]["prev_high"] == round(recs[-1]["high"], 2) and m["provider"] == "breeze"       # yesterday's bar is the last full one
    assert m["direction"] in ("up", "mixed", "none", "down") and m["rule_signal"] in ("LONG", "NO_TRADE")
    ns2, _ = build(recs, market=False, nifty=None); c2 = asyncio.run(ns2["_move_context"]())
    assert c2["regime"] == "unknown" and "Run Suggest stocks" in c2["regime_note"] and c2["nifty_chg"] is None and c2["nifty_source"] is None


def test_order_flow_builds_up_over_repeated_refreshes():
    recs = history(); ns, st = build(recs); flow.TAPE.clear()
    clock = [5000.0]; real = flow.time; flow.time = types.SimpleNamespace(time=lambda: clock[0])
    try:
        ctx = asyncio.run(ns["_move_context"]()); base = recs[-1]["close"]; vol = 100000; seen = []
        for i in range(10):                                                         # ten refreshes a minute apart: price creeps up, volume rolls in
            vol += 40000; st["q"] = quote(recs, base * (1.01 + i * 0.002), vol); clock[0] += 60
            seen.append(asyncio.run(ns["_live_move"]("u", "TCS", ctx)))
        assert [m["flow"]["available"] for m in seen[:5]] == [False] * 5 and seen[-1]["flow"]["available"] is True and seen[-1]["flow"]["samples"] == 10
        last = seen[-1]; assert last["flow"]["delta_ratio"] > 0.3 and last["flow"]["touch"] is not None and last["components"]["flow"]["score"] > 0.3 and last["flow_available"]
        assert last["available"] == 4 and last["direction"] == "up" and last["agree"] >= 3 and "Up move" in last["label"]
        assert seen[0]["score"] != last["score"] or seen[0]["available"] < last["available"]
    finally:
        flow.time = real; flow.TAPE.clear()


def test_after_the_close_the_last_full_bar_is_yesterdays_and_a_failed_history_is_survived():
    recs = history(); ns, st = build(recs, open_=False); flow.TAPE.clear()
    ctx = asyncio.run(ns["_move_context"]())
    st["q"] = quote(recs, recs[-1]["close"] * 1.005, 90000, day=recs[-1]["date"])               # the quote is from the last session, already in the history
    m = asyncio.run(ns["_live_move"]("u", "TCS", ctx))
    assert m["live_bar"] is False and m["tech"]["prev_high"] == round(recs[-2]["high"], 2)          # today's bar is the last one: yesterday's is the one before
    ns3, st3 = build(recs, history_fails=True); st3["q"] = quote(recs, recs[-1]["close"] * 1.02, 100000)
    m3 = asyncio.run(ns3["_live_move"]("u", "TCS", ctx))
    assert m3["tech_error"] and "NSE did not reply" in m3["tech_error"] and m3["available"] >= 1 and m3["components"]["technicals"]["score"] is None      # still answers from price, flow and market
    st3["q"] = None; m4 = asyncio.run(ns3["_live_move"]("u", "TCS", ctx)); assert m4 == {"symbol": "TCS", "error": "No live price for this stock right now."}
    flow.TAPE.clear()


if __name__ == "__main__":
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn(); print("ok", name)
