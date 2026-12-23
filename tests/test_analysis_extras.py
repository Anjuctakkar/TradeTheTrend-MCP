"""Run Analysis with the current move, order flow and alpha overlay: the per-stock extras, the market for an analysis, the end-to-end analysis, and the alpha capital split in the route.
Prices are made up. Run: python tests/test_analysis_extras.py"""
import asyncio, datetime as dt, math, os, random, sys, types
ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, ROOT)
import alpha, allocation, backtest, confirm, flow, holding, livebar, livemove, recommend, sr_model, technical  # noqa: E402
from test_livebar import series, next_day, quote  # noqa: E402

IST = dt.timezone(dt.timedelta(hours=5, minutes=30))
SRC = open(os.path.join(ROOT, "server.py"), encoding="utf-8").read()
RISK_ON = {"state": "risk_on", "label": "Risk-on", "score": 80, "exposure": 1.0, "ret63": 2.0, "reasons": []}
CAUTIOUS = {"state": "cautious", "label": "Cautious", "score": 52, "exposure": 0.6, "ret63": 2.0, "reasons": []}
RISK_OFF = {"state": "risk_off", "label": "Risk-off", "score": 20, "exposure": 0.3, "ret63": -6.0, "reasons": []}


def base_ns(**over):
    ns = dict(asyncio=asyncio, dt=dt, IST=IST, Optional=__import__("typing").Optional, Any=object, alpha=alpha, backtest=backtest, confirm=confirm, flow=flow, holding=holding, livebar=livebar,
              livemove=livemove, recommend=recommend, sr_model=sr_model, technical=technical, allocation=allocation, StockAllocation=object, HTTPException=Exception,
              _to_float=lambda v: None if v is None or isinstance(v, bool) else float(v), _describe_error=str, _market_status=lambda: {"state": "open"},
              _adjust_records=lambda r, a: r, ANALYSIS_HISTORY_MONTHS=12, ANALYSIS_SERVER="bhavcopy", ANALYSIS_CONCURRENCY=3, _server_url=lambda k: "u",
              Depends=lambda f: None, auth=types.SimpleNamespace(current_user=None), app=types.SimpleNamespace(get=lambda *a, **k: (lambda f: f), post=lambda *a, **k: (lambda f: f)))
    ns.update(over); return ns


def extras_ns(**over):
    a, b = SRC.index("async def _market_for_analysis"), SRC.index('@app.get("/api/livemove")')
    ns = base_ns(**over); exec(SRC[a:b], ns); return ns


def prepared(n=120, seed=3, volume=True):
    recs = series(seed, n)
    if volume:
        rnd = random.Random(seed); recs = [{**r, "volume": 100000 + rnd.randint(0, 60000)} for r in recs]
    return recs, backtest.prepare(recs)


LONG = {"signal": "LONG", "score": "4/4", "entry": 100.0, "stop_loss": 96.0, "target": 108.0}
NO = {"signal": "NO_TRADE", "score": "2/4"}


def test_alpha_verdict_follows_the_regime_volatility_and_strength():
    recs, p = prepared(); ns = extras_ns(); q = quote(recs, 0.01, volume=500000)
    ex = lambda market, tsig=LONG, ssig=NO: ns["_analysis_extras"]("TCS", q, recs, p, tsig, ssig, {"regime": (market or {}).get("state", "unknown")}, market, True)
    on = ex(RISK_ON)["alpha"]
    assert on["state"] == "risk_on" and on["trend"]["applies"] and on["sr"]["applies"] is False and "no LONG setup" in on["sr"]["reason"]
    assert on["atr_pct"] is not None and on["market_ret63"] == 2.0 and on["rs63"] == round(on["ret63"] - 2.0, 1)
    if on["atr_band"] == "ok":
        assert on["trend"]["allowed"] is True and on["trend"]["score"] > 0 and on["trend"]["size_mult"] == 1.0 and on["trend"]["reason"] is None
    off = ex(RISK_OFF, tsig={**LONG, "score": "3/4"})["alpha"]
    assert off["trend"]["allowed"] is False and ("risk-off" in off["trend"]["reason"] or "too " in off["trend"]["reason"])
    unknown = ex(None)["alpha"]; assert unknown["state"] == "unknown" and unknown["market_ret63"] is None and unknown["rs63"] is None
    nothing = ex(RISK_ON, tsig=NO)["alpha"]; assert nothing["trend"]["applies"] is False and nothing["trend"]["allowed"] is False
    wild = [{**r, "high": r["high"] + 6, "low": r["low"] - 6} for r in recs]; pw = backtest.prepare(wild)          # a very wide daily range
    w = ns["_analysis_extras"]("TCS", q, wild, pw, LONG, NO, {}, RISK_ON, True)["alpha"]
    assert w["atr_band"] == "too_wild" and w["trend"]["allowed"] is False and "too volatile" in w["trend"]["reason"]


def test_order_flow_comes_from_the_live_tape_when_it_has_built_up_and_from_daily_volume_before():
    recs, p = prepared(); ns = extras_ns(); flow.TAPE.clear()
    clock = [9000.0]; real = flow.time; flow.time = types.SimpleNamespace(time=lambda: clock[0])
    try:
        q0 = quote(recs, 0.01, volume=500000); flow.TAPE.add("TCS", q0)
        early = ns["_analysis_extras"]("TCS", q0, recs, p, LONG, NO, {"regime": "risk_on"}, RISK_ON, True)
        assert early["flow"]["available"] is False and early["flow_standin"]["unit"] == "days" and early["current_move"]["flow_source"] == "daily"
        assert early["current_move"]["components"]["flow"]["score"] is not None and any("last 5 days" in n for n in early["current_move"]["components"]["flow"]["notes"])
        vol = 500000
        for i in range(9):
            vol += 30000; clock[0] += 60; flow.TAPE.add("TCS", quote(recs, 0.01 + i * 0.002, volume=vol))
        q9 = quote(recs, 0.03, volume=vol)
        late = ns["_analysis_extras"]("TCS", q9, recs, p, LONG, NO, {"regime": "risk_on"}, RISK_ON, True)
        assert late["flow"]["available"] is True and late["flow_standin"] is None and late["current_move"]["flow_source"] == "live" and late["flow"]["delta_ratio"] > 0.2
        flow.TAPE.clear()
        nov_recs, nov_p = prepared(volume=False)
        n = ns["_analysis_extras"]("TCS", quote(nov_recs, 0.01, volume=500000), nov_recs, nov_p, LONG, NO, {"regime": "risk_on"}, RISK_ON, True)
        assert n["flow_standin"] is None and n["current_move"]["flow_source"] is None and n["current_move"]["components"]["flow"]["score"] is None      # no volume at all: flow is left out
    finally:
        flow.time = real; flow.TAPE.clear()


def test_the_current_move_combines_the_parts_and_survives_a_missing_quote():
    recs, p = prepared(); ns = extras_ns()
    q = quote(recs, 0.025, volume=500000, provider="breeze")
    m = ns["_analysis_extras"]("TCS", q, recs, p, LONG, NO, {"regime": "risk_on", "regime_label": "Risk-on", "regime_score": 80, "nifty_chg": 0.8}, RISK_ON, True)["current_move"]
    assert m["label"] and set(m["components"]) == {"price", "technicals", "flow", "market"} and m["provider"] == "breeze" and m["available"] >= 3 and m["components"]["market"]["score"] > 0
    gone = ns["_analysis_extras"]("TCS", None, recs, p, LONG, NO, {}, RISK_ON, True)
    assert gone["current_move"] is None and "No live quote" in gone["move_note"] and gone["alpha"]["trend"]["applies"]           # the alpha verdict still works without a quote


def test_the_market_for_an_analysis_is_the_latest_scan_or_a_quick_one_and_never_hangs():
    cached = {**RISK_ON, "scanned_at": "t"}
    ns = extras_ns(_latest_market=lambda: cached, _scan_universe=None)
    assert asyncio.run(ns["_market_for_analysis"]()) is cached
    calls = []
    async def quick(model, size, live):
        calls.append((model, size, live)); return {"market": {**CAUTIOUS}, "scanned_at": "now"}
    ns = extras_ns(_latest_market=lambda: None, _scan_universe=quick)
    got = asyncio.run(ns["_market_for_analysis"]()); assert got["state"] == "cautious" and got["scanned_at"] == "now" and calls == [("trend", 30, False)]
    async def slow(model, size, live):
        await asyncio.sleep(0.5); return {"market": {**CAUTIOUS}}
    async def go():
        ns2 = extras_ns(_latest_market=lambda: None, _scan_universe=slow)
        t0 = asyncio.get_running_loop().time(); r = await ns2["_market_for_analysis"](0.05)
        return r, asyncio.get_running_loop().time() - t0
    r, took = asyncio.run(go()); assert r is None and took < 0.4                                                        # gives up quickly, the analysis goes on without a regime
    async def boom(model, size, live): raise RuntimeError("NSE down")
    assert asyncio.run(extras_ns(_latest_market=lambda: None, _scan_universe=boom)["_market_for_analysis"]()) is None


def analyze_ns(recs, quote_box, market=None, extras_raise=False):
    a, b = SRC.index("def _fill_position"), SRC.index('@app.post("/api/analyze")')
    async def _fetch_history(url, sym, months, partial_ok=False): return [dict(r) for r in recs]
    async def _corporate_actions(url, sym, a_, b_): return {"status": "ok", "notes": [], "adjustments": []}
    async def _call_tool(url, tool, args): return {"content": recs[-1]["close"] if tool == "get_ltp_by_date" else 100.0}
    async def get_cmp(sym, eod, d_): q = quote_box["q"]; return {"cmp": q["ltp"] if q else eod, "source": "live", "as_of": "x", "age_seconds": 5, "change_pct": 1.0, "note": None, "provider": "breeze", "as_of_iso": None, "prev_close": eod}
    async def _live_quote(sym, priority="low"): return quote_box["q"]
    ns = base_ns(_fetch_history=_fetch_history, _corporate_actions=_corporate_actions, _call_tool=_call_tool, get_cmp=get_cmp, _live_quote=_live_quote)
    exec(SRC[SRC.index("def _apply_cmp_to_week52"):SRC.index('@app.get("/api/cmp")')], ns)
    exec(SRC[a:b], ns)
    e = extras_ns(_live_quote=_live_quote, _latest_market=lambda: market, _scan_universe=None)
    ns["_analysis_extras"] = (lambda *a_, **k: (_ for _ in ()).throw(RuntimeError("extras exploded"))) if extras_raise else e["_analysis_extras"]
    return ns


def test_run_analysis_adds_the_extras_and_a_failure_in_them_never_loses_the_analysis():
    recs, _ = prepared(); box = {"q": quote(recs, 0.02, volume=500000)}; flow.TAPE.clear()
    ns = analyze_ns(recs, box, RISK_ON)
    stock = types.SimpleNamespace(symbol="TCS", allocation=100000)
    e = asyncio.run(ns["_analyze_one"]("u", stock, dt.date.today().isoformat(), True, RISK_ON, {"regime": "risk_on", "regime_label": "Risk-on", "regime_score": 80, "nifty_chg": 0.5}))
    assert "error" not in e and "extras_error" not in e and e["current_move"]["label"] and e["alpha"]["state"] == "risk_on" and "flow" in e and e["trade_signal"]["signal"] in ("LONG", "NO_TRADE")
    assert e["signal_basis"] == "live" and flow.TAPE.summary("TCS")["samples"] == 1                                      # the analysis fed the tape with its live quote
    box["q"] = None; e2 = asyncio.run(ns["_analyze_one"]("u", stock, dt.date.today().isoformat(), True, RISK_ON, {})); assert "error" not in e2 and e2["current_move"] is None and e2["alpha"]
    bad = analyze_ns(recs, {"q": quote(recs, 0.02, volume=500000)}, RISK_ON, extras_raise=True)
    e3 = asyncio.run(bad["_analyze_one"]("u", stock, dt.date.today().isoformat(), True, RISK_ON, {})); assert "error" not in e3 and "extras exploded" in e3["extras_error"] and e3["trade_signal"] and "current_move" not in e3
    flow.TAPE.clear()


def test_the_alpha_split_gives_capital_only_to_allowed_setups_scaled_by_the_market():
    allowed = [{"symbol": s, "buy": 100.0, "stop_loss": stop, "allowed": True, "size_mult": 1.0} for s, stop in (("A", 96.0), ("B", 95.0), ("E", 94.0), ("F", 93.0))]
    items = allowed + [{"symbol": "C", "buy": 100.0, "stop_loss": 95.0, "allowed": False, "why_not": "the market is risk-off, so only 4/4 setups are allowed"}, {"symbol": "D", "buy": None, "stop_loss": None, "allowed": False}]
    w, cash = alpha.allocate(items, RISK_ON)
    assert w["C"]["weight"] == 0 and "risk-off" in w["C"]["basis"] and w["D"]["weight"] == 0 and "no LONG setup" in w["D"]["basis"]
    assert abs(sum(w[s]["weight"] for s in "ABEF") - 1) < 1e-9 and abs(cash) < 1e-9 and max(w[s]["weight"] for s in "ABEF") < 0.35                 # all deployed, no weight reaches the cap
    assert w["A"]["weight"] > w["B"]["weight"] > w["E"]["weight"] > w["F"]["weight"]                                                           # the tighter the stop, the bigger the position
    risks = [w[s]["weight"] * d for s, d in (("A", 4), ("B", 5), ("E", 6), ("F", 7))]; assert max(risks) / min(risks) < 1.01                         # about the same rupees at risk in each
    w2, cash2 = alpha.allocate(items, CAUTIOUS); assert abs(sum(w2[s]["weight"] for s in "ABEF") - 0.6) < 1e-9 and abs(cash2 - 0.4) < 1e-9 and "60%" in w2["A"]["basis"]
    two, _ = alpha.allocate(allowed[:2], RISK_ON); assert abs(two["A"]["weight"] - 0.5) < 1e-9 and abs(two["B"]["weight"] - 0.5) < 1e-9             # with two stocks the cap cannot go below an equal share
    w3, cash3 = alpha.allocate([{"symbol": "X", "allowed": False, "why_not": "r"}], RISK_ON); assert w3["X"]["weight"] == 0 and cash3 == 1.0
    many = [{"symbol": f"S{i}", "buy": 100.0, "stop_loss": 99.0 - i * 0.01, "allowed": True} for i in range(6)]
    wm, _ = alpha.allocate(many, RISK_ON, 20.0); assert max(v["weight"] for v in wm.values()) <= 0.2 + 1e-9 or len(many) * 0.2 < 1               # per-stock cap
    ws, _ = alpha.allocate(allowed[:1], None); assert abs(ws["A"]["weight"] - 1.0) < 1e-9                                                        # unknown market: no scaling


def route_ns(results, market, mctx):
    a, b = SRC.index("def _fill_position"), SRC.index("async def _analyze_one")
    r0, r1 = SRC.index('@app.post("/api/analyze")'), SRC.index("def _adjust_records")
    async def _market_for_analysis(max_wait=40.0): return market
    async def _move_context(): return mctx
    async def _analyze_one(url, stock, today, live_bar=True, market=None, mctx=None): return dict(results[stock.symbol])
    funding = types.SimpleNamespace(load_rules=lambda uid: {"stocks": {}}, margin_for=lambda s, r: {"own": 1.0}, plan_exposure=lambda *a: None,
                                    stock_funding=lambda r, rules, mtf: {"position": 0}, summarize=lambda *a: {"mtf": False})
    class Req:
        def __init__(self, **kw): self.__dict__.update({"stocks": [], "mode": "equal", "total_capital": 0, "max_weight_pct": 35.0, "use_mtf": False, "mtf_limit": None, "live_bar": True, "signal_model": "trend"}); self.__dict__.update(kw)
    ns = base_ns(_market_for_analysis=_market_for_analysis, _move_context=_move_context, _analyze_one=_analyze_one, funding=funding, allocation=allocation, AnalyzeRequest=object)
    exec(SRC[a:b], ns); exec(SRC[r0:r1], ns)
    return ns, Req


def result(sym, price=100.0, trend="LONG", allowed=True, why=None, stop=96.0, holds="ok", sr="NO_TRADE", sr_allowed=False):
    sig = {"signal": trend, "entry": price, "stop_loss": stop, "target": price * 1.1, "score": "4/4"}
    return {"symbol": sym, "allocation": 0, "latest_price": price, "cmp": price, "annual_vol_pct": 25.0, "trade_signal": sig, "sr_signal": {"signal": sr, "stop_loss": stop},
            "cmp_check": {"status": holds}, "sr_cmp_check": {"status": "ok"}, "buy_price": price if holds == "ok" else None, "hold": {"status": "none"}, "sr_hold": {"status": "none"},
            "alpha": {"trend": {"applies": trend == "LONG", "allowed": allowed, "size_mult": 1.0, "reason": why, "score": 70}, "sr": {"applies": sr == "LONG", "allowed": sr_allowed, "size_mult": 1.0, "reason": None, "score": 60}}}


def test_the_route_splits_capital_with_the_overlay_and_reports_the_market():
    res = {"A": result("A", stop=96.0), "B": result("B", stop=95.0), "F": result("F", stop=94.0), "G": result("G", stop=93.0),
           "C": result("C", allowed=False, why="too volatile (average daily range 7.0% of price): normal swings would hit the stop"),
           "D": result("D", trend="NO_TRADE", allowed=False), "E": result("E", holds="below_stop")}
    mctx = {"regime": "cautious", "nifty_chg": -0.2}
    ns, Req = route_ns(res, {**CAUTIOUS, "scanned_at": "t", "breadth50": 40, "vix_level": 15.0}, mctx)
    stocks = [types.SimpleNamespace(symbol=s, allocation=0) for s in res]
    out = asyncio.run(ns["analyze"](Req(stocks=stocks, mode="alpha", total_capital=1000000), {"id": 1}))
    by = {r["symbol"]: r for r in out["results"]}
    assert out["mode"] == "alpha" and by["C"]["allocation"] == 0 and by["D"]["allocation"] == 0 and by["E"]["allocation"] == 0
    assert "too volatile" in by["C"]["alloc_basis"]["basis"] and "no LONG setup" in by["D"]["alloc_basis"]["basis"] and "already moved past" in by["E"]["alloc_basis"]["basis"]
    got = sum(by[s]["allocation"] for s in "ABFG")
    assert abs(got - 600000) < 10 and by["A"]["allocation"] > by["B"]["allocation"] > by["F"]["allocation"] > by["G"]["allocation"] and abs(out["unallocated"]["amount"] - 400000) < 10 and out["unallocated"]["pct"] == 40.0     # cautious: 60% deployed, 40% cash
    assert by["A"]["quantity"] == int(by["A"]["allocation"] // 100) and by["C"]["quantity"] == 0
    assert out["market"]["state"] == "cautious" and out["market"]["exposure"] == 0.6 and out["market"]["breadth50"] == 40 and out["move_context"] == mctx
    off = asyncio.run(ns["analyze"](Req(stocks=stocks[:1], mode="alpha", total_capital=100000, max_weight_pct=35.0), {"id": 1}))
    assert abs(off["results"][0]["allocation"] - 60000) < 5                                                                      # a single allowed stock may exceed the cap (it is the only one)
    none = asyncio.run(ns["analyze"](Req(stocks=stocks[4:6], mode="alpha", total_capital=100000), {"id": 1}))
    assert none["mode"] == "alpha" and none["unallocated"]["amount"] == 100000.0 and all(r["allocation"] == 0 for r in none["results"])
    eq = asyncio.run(ns["analyze"](Req(stocks=stocks[:2], mode="equal", total_capital=100000), {"id": 1})); assert eq["mode"] == "equal" and eq["unallocated"] is None
    zero = asyncio.run(ns["analyze"](Req(stocks=stocks[:2], mode="alpha", total_capital=0), {"id": 1})); assert zero["mode"] == "equal"
    unk_ns, Req2 = route_ns(res, None, {"regime": "unknown"})
    unk = asyncio.run(unk_ns["analyze"](Req2(stocks=stocks[:2], mode="alpha", total_capital=100000), {"id": 1}))
    assert unk["market"] is None and unk["mode"] == "alpha" and abs(sum(r["allocation"] for r in unk["results"]) - 100000) < 5          # unknown regime: no scaling, nothing hidden
    sr = {"A": result("A", trend="NO_TRADE", allowed=False, sr="LONG", sr_allowed=True), "B": result("B", sr="LONG", sr_allowed=False)}
    sr["B"]["alpha"]["sr"]["reason"] = "the market is cautious and this stock is lagging it by 3 points over 3 months"
    sns, Req3 = route_ns(sr, RISK_ON, {})
    s = asyncio.run(sns["analyze"](Req3(stocks=stocks[:2], mode="alpha", total_capital=100000, signal_model="sr"), {"id": 1}))
    sb = {r["symbol"]: r for r in s["results"]}; assert sb["A"]["allocation"] > 99000 and sb["B"]["allocation"] == 0 and "lagging" in sb["B"]["alloc_basis"]["basis"]            # the S/R model's verdicts drive the S/R split


if __name__ == "__main__":
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn(); print("ok", name)
