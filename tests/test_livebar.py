"""Signals use the latest: today's live price as a provisional newest bar. Run: python tests/test_livebar.py"""
import asyncio, datetime as dt, math, os, random, re, sys, types
ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, ROOT)
import livebar, recommend  # noqa: E402

IST = dt.timezone(dt.timedelta(hours=5, minutes=30))


def series(seed, n=260):
    rnd = random.Random(seed)
    recs, d = [], dt.date(2026, 1, 1)
    for i in range(n):
        px = 100 + 12 * math.sin(i / 18) + i * 0.05 + rnd.gauss(0, 1.1); o = px + rnd.gauss(0, .5)
        while d.weekday() >= 5: d += dt.timedelta(1)
        recs.append({"date": d.isoformat(), "open": o, "high": max(o, px) + abs(rnd.gauss(0, .7)), "low": min(o, px) - abs(rnd.gauss(0, .7)), "close": px}); d += dt.timedelta(1)
    return recs


def next_day(iso):
    d = dt.date.fromisoformat(iso) + dt.timedelta(1)
    while d.weekday() >= 5: d += dt.timedelta(1)
    return d.isoformat()


def quote(recs, move=0.01, **kw):
    last = recs[-1]; day = next_day(last["date"]); ltp = round(last["close"] * (1 + move), 2)
    q = {"ltp": ltp, "open": last["close"], "high": ltp * 1.004, "low": last["close"] * 0.998, "prev_close": last["close"], "time_iso": day + "T11:02:00+05:30", "updated": day + " 11:02", "provider": "nse"}
    q.update(kw); return q


def test_the_live_bar_is_added_only_when_it_is_safe():
    recs = series(1); q = quote(recs)
    out, info = livebar.with_live_bar(recs, q)
    assert len(out) == len(recs) + 1 and info["date"] == q["time_iso"][:10] and out[-1]["close"] == q["ltp"] and out[-1]["date"] == info["date"]
    assert out[-1]["open"] == q["open"] and out[-1]["high"] >= q["ltp"] >= out[-1]["low"] and len(recs) == 260              # the history itself is untouched
    for bad in (dict(ltp=None), dict(ltp=0), dict(time_iso=None), dict(time_iso=recs[-1]["date"] + "T15:30:00+05:30"),            # no price / date / nothing newer
                dict(time_iso=(dt.date.fromisoformat(recs[-1]["date"]) + dt.timedelta(20)).isoformat() + "T10:00:00"),               # absurdly far ahead
                dict(prev_close=recs[-1]["close"] * 1.3)):                                                                            # a split or bonus today: different scale
        o, i = livebar.with_live_bar(recs, quote(recs, **bad)); assert o is recs and i is None, bad
    o, i = livebar.with_live_bar(recs, quote(recs, time_guess=True), market_open=False); assert i is None                       # guessed time + closed market: maybe a holiday
    o, i = livebar.with_live_bar(recs, quote(recs, time_guess=True), market_open=True); assert i is not None
    o, i = livebar.with_live_bar(recs, quote(recs, open=None, high=None, low=None)); assert i and o[-1]["open"] == recs[-1]["close"] and o[-1]["high"] >= o[-1]["close"] >= o[-1]["low"]
    assert livebar.with_live_bar([], q)[1] is None and livebar.with_live_bar(recs, None)[1] is None


def test_scan_uses_the_latest_and_falls_back_per_stock():
    syms = [f"S{i}" for i in range(40)]; hist = {s: series(i) for i, s in enumerate(syms)}
    last = hist["S0"][-1]["date"]; live_day = next_day(last)
    async def fetch(url, sym, months): return hist[sym]
    async def lq(sym):
        n = int(sym[1:])
        if n % 10 == 3: raise RuntimeError("quote failed")                       # this stock keeps its last close
        if n % 10 == 4: return None
        if n % 10 == 5: return quote(hist[sym], time_iso=last + "T15:30:00+05:30")   # nothing newer than the history
        return quote(hist[sym], 0.012)
    info = {s: {"rank": i, "source": "top_by_value"} for i, s in enumerate(syms)}
    live = asyncio.run(recommend.scan("u", syms, info, fetch, "trend", live_quote=lq))
    old = asyncio.run(recommend.scan("u", syms, info, fetch, "trend"))
    expected = sum(1 for s in syms if int(s[1:]) % 10 not in (3, 4, 5))
    assert live["live_requested"] and live["live_bars"] == expected and old["live_requested"] is False and old["live_bars"] == 0
    assert live["scanned"] == old["scanned"] == 40 and live["failed"] == 0
    assert live["longs"] and all(l["basis"] in ("live", "eod") for l in live["longs"]) and all(l["basis"] == "eod" for l in old["longs"])
    got = [l for l in live["longs"] if l["basis"] == "live"]
    assert got and all(l["as_of"] == live_day and l["entry"] == round(hist[l["symbol"]][-1]["close"] * 1.012, 2) for l in got)       # entry is today's price, as of today
    assert all(l["as_of"] == last for l in old["longs"]) and all(l["as_of"] == last for l in live["longs"] if l["basis"] == "eod")
    both = {l["symbol"]: l for l in old["longs"]}
    common = [l for l in got if l["symbol"] in both]
    assert common and any(l["rsi"] != both[l["symbol"]]["rsi"] for l in common)                                     # indicators really moved with the live bar


def test_analysis_signals_include_today_and_leave_the_close_alone():
    src = open(os.path.join(ROOT, "server.py"), encoding="utf-8").read()
    a, b = src.index("def _fill_position"), src.index('@app.post("/api/analyze")')
    c, d = src.index("def _apply_cmp_to_week52"), src.index('@app.get("/api/cmp")')
    import allocation, backtest, holding, technical
    sr_model = __import__("sr_model")
    recs = series(7); live_day = next_day(recs[-1]["date"]); state = {"q": quote(recs, 0.02), "live": True}
    async def _fetch_history(url, sym, months, partial_ok=False): return [dict(r) for r in recs]
    async def _corporate_actions(url, sym, a_, b_): return {"status": "ok", "notes": [], "adjustments": []}
    async def _call_tool(url, tool, args): return {"content": recs[-1]["close"] if tool == "get_ltp_by_date" else 100.0}
    async def get_cmp(sym, eod, d_): return {"cmp": state["q"]["ltp"] if state["q"] else eod, "source": "live", "as_of": "x", "age_seconds": 5, "change_pct": 1.0, "note": None, "provider": "nse", "as_of_iso": None, "prev_close": eod}
    async def _live_quote(sym, priority="low"): return state["q"]
    ns = dict(asyncio=asyncio, dt=dt, Optional=__import__("typing").Optional, Any=object, technical=technical, holding=holding, backtest=backtest, allocation=allocation, sr_model=sr_model, livebar=livebar,
              _fetch_history=_fetch_history, _corporate_actions=_corporate_actions, _call_tool=_call_tool, get_cmp=get_cmp, _live_quote=_live_quote, ANALYSIS_HISTORY_MONTHS=12,
              _market_status=lambda: {"state": "open"}, _adjust_records=lambda r, adj: r, _describe_error=str,
              _to_float=lambda v: None if v is None or isinstance(v, bool) else float(v), recommend=recommend, StockAllocation=object,
              flow=__import__("flow"), livemove=__import__("livemove"), confirm=__import__("confirm"), _analysis_extras=lambda *a, **k: {})      # extras are tested in test_analysis_extras.py
    exec(src[c:d], ns); exec(src[a:b], ns)
    stock = types.SimpleNamespace(symbol="TCS", allocation=100000)
    run = lambda live: asyncio.run(ns["_analyze_one"]("u", stock, dt.date.today().isoformat(), live))
    e = run(True)
    assert "error" not in e, e.get("error")
    assert e["signal_basis"] == "live" and e["signal_date"] == live_day and e["signal_live"]["ltp"] == state["q"]["ltp"]
    assert len(e["dates"]) == len(e["close"]) == len(recs) + 1 and e["dates"][-1] == live_day and e["close"][-1] == state["q"]["ltp"]      # charts and indicators include today
    assert e["ltp_date"] == recs[-1]["date"] and e["eod_close"] == recs[-1]["close"]                                                       # the published close is still shown as such
    sig = e["trade_signal"]
    if sig["signal"] == "LONG": assert sig["entry"] == state["q"]["ltp"]
    off = run(False)
    assert off["signal_basis"] == "eod" and len(off["dates"]) == len(recs) and off["signal_date"] == recs[-1]["date"] and off["signal_live"] is None
    assert off["rsi"][-1] != e["rsi"][-1]
    state["q"] = None; none = run(True); assert none["signal_basis"] == "eod" and len(none["dates"]) == len(recs)                            # no quote: last close, no error
    state["q"] = quote(recs, 0.0, prev_close=recs[-1]["close"] * 1.5); split = run(True); assert split["signal_basis"] == "eod"            # split-sized gap: never mixed in


if __name__ == "__main__":
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn(); print("ok", name)
