"""Data behind the buy-vs-sell order-flow bars: what a scanned setup carries, the scan feeding the tape, the order-flow endpoint, and attaching the live estimate to picks.
Run: python tests/test_orderflow_view.py"""
import asyncio, datetime as dt, os, random, sys, types
ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, ROOT)
import backtest, confirm, flow, recommend  # noqa: E402
from test_confirm import bars  # noqa: E402
from test_livebar import next_day, quote  # noqa: E402

SRC = open(os.path.join(ROOT, "server.py"), encoding="utf-8").read()
IST = dt.timezone(dt.timedelta(hours=5, minutes=30))


def test_a_scanned_setup_carries_the_daily_flow_reading_and_the_waiting_orders():
    syms = [f"S{i}" for i in range(120)]; hist = {s: bars(150, i, volume=(i % 2 == 0)) for i, s in enumerate(syms)}
    async def fetch(url, sym, months): return hist[sym]
    async def lq(sym):
        n = int(sym[1:])
        q = quote(hist[sym], 0.01, volume=400000)
        if n % 3 == 0: q.update(bid_qty=None, ask_qty=None)                    # this source gave no best bid/offer sizes
        else: q.update(bid_qty=9000 + n, ask_qty=3000 + n)
        return q
    info = {s: {"rank": i, "source": "top_by_value"} for i, s in enumerate(syms)}
    sc = asyncio.run(recommend.scan("u", syms, info, fetch, "trend", live_quote=lq))
    assert sc["longs"]
    for l in sc["longs"]:
        n = int(l["symbol"][1:])
        assert "_conf" not in l and ("flow_daily" in l and "book" in l)
        if n % 2 == 0: assert l["flow_daily"]["available"] and l["flow_daily"]["unit"] == "days" and l["flow_daily"]["buy_volume"] + l["flow_daily"]["sell_volume"] > 0
        else: assert l["flow_daily"] is None                                                    # no volume in that history: no stand-in
        if n % 3 == 0: assert l["book"] is None
        else: assert l["book"] == {"bid": l["book"]["bid"], "ask": l["book"]["ask"], "bid_qty": 9000 + n, "ask_qty": 3000 + n}
    old = asyncio.run(recommend.scan("u", syms, info, fetch, "trend"))                            # a scan without live quotes has no waiting orders to show
    assert old["longs"] and all(l["book"] is None for l in old["longs"])


def server_ns(**over):
    a, b = SRC.index("async def _scan_quote"), SRC.index("def _apply_cmp_to_week52")
    c, d = SRC.index("def _attach_flow"), SRC.index("async def _live_move")
    st = {"open": True, "q": None, "history": None, "fail_history": False}
    async def _live_quote(sym, priority="low"): return st["q"]
    async def _fetch_history_adjusted(url, sym, months, partial_ok=False):
        if st["fail_history"]: raise RuntimeError("NSE did not reply")
        return st["history"]
    ns = dict(Optional=__import__("typing").Optional, Any=object, dt=dt, IST=IST, asyncio=asyncio, re=__import__("re"), flow=flow, confirm=confirm, backtest=backtest, _live_quote=_live_quote,
              _market_status=lambda: {"state": "open" if st["open"] else "closed"}, _fetch_history_adjusted=_fetch_history_adjusted, HTTPException=Exception, Depends=lambda f: None,
              auth=types.SimpleNamespace(current_user=None), _server_url=lambda k: "u", ANALYSIS_SERVER="bhavcopy", app=types.SimpleNamespace(get=lambda *a, **k: (lambda f: f)))
    ns.update(over); exec(SRC[a:b], ns); exec(SRC[c:d], ns)
    return ns, st


def test_the_scan_feeds_the_tape_only_while_the_market_is_open():
    flow.TAPE.clear(); ns, st = server_ns(); recs = bars(60)
    st["q"] = quote(recs, 0.01, volume=500000, bid_qty=900, ask_qty=300)
    got = asyncio.run(ns["_scan_quote"]("TCS")); assert got is st["q"] and flow.TAPE.summary("TCS")["samples"] == 1
    st["open"] = False; flow.TAPE.clear()
    asyncio.run(ns["_scan_quote"]("TCS")); assert flow.TAPE.summary("TCS")["samples"] == 0                 # quotes do not move after the close: nothing to add
    st["q"] = None; assert asyncio.run(ns["_scan_quote"]("TCS")) is None
    flow.TAPE.clear()
    assert "live_quote=_scan_quote if live else None" in SRC                                                 # the scan really uses it


def test_picks_carry_the_live_estimate_the_tape_holds():
    flow.TAPE.clear(); ns, st = server_ns(); p = {"symbol": "TCS"}
    ns["_attach_flow"](p); assert p["flow"]["available"] is False and p["flow"]["samples"] == 0
    clock = [3000.0]; real = flow.time; flow.time = types.SimpleNamespace(time=lambda: clock[0])
    try:
        recs = bars(60); vol = 100000
        for i in range(9):
            vol += 30000; clock[0] += 60; flow.TAPE.add("TCS", quote(recs, 0.01 + i * 0.002, volume=vol))
        q = {"symbol": "TCS"}; ns["_attach_flow"](q); assert q["flow"]["available"] is True and q["flow"]["delta_ratio"] > 0.2 and q["flow"]["buy_volume"] > q["flow"]["sell_volume"]
    finally:
        flow.time = real; flow.TAPE.clear()
    assert "_attach_flow(p)" in SRC.split("async def enrich(p")[1][:120]                                      # every recommended stock is given it


def test_the_order_flow_endpoint_gives_what_a_bar_needs():
    flow.TAPE.clear(); ns, st = server_ns(); recs = [{**r} for r in bars(120)]; st["history"] = recs
    st["q"] = quote(recs, 0.01, volume=500000, provider="breeze", bid=100.0, ask=100.1, bid_qty=8000, ask_qty=2000)
    one = asyncio.run(ns["_orderflow_one"]("u", "TCS"))
    assert one["symbol"] == "TCS" and one["market_open"] is True and one["live"]["available"] is False and one["live"]["samples"] == 1 and one["provider"] == "breeze"
    assert one["standin"]["unit"] == "days" and one["standin"]["buy_volume"] > 0 and one["book"] == {"bid": 100.0, "ask": 100.1, "bid_qty": 8000, "ask_qty": 2000}
    st["q"] = quote(recs, 0.01, volume=500000)                                                                  # a source without best bid/offer sizes
    assert asyncio.run(ns["_orderflow_one"]("u", "TCS"))["book"] is None
    st["fail_history"] = True; r = asyncio.run(ns["_orderflow_one"]("u", "TCS")); assert r["standin"] is None and r["live"]["available"] is False       # history down: still answers
    st["fail_history"] = False; st["open"] = False; flow.TAPE.clear()
    c = asyncio.run(ns["_orderflow_one"]("u", "TCS")); assert c["market_open"] is False and c["live"]["samples"] == 0 and c["standin"]                  # closed: no tape update, the stand-in shows
    st["q"] = None; assert asyncio.run(ns["_orderflow_one"]("u", "TCS")) == {"symbol": "TCS", "error": "No live quote right now."}
    clock = [7000.0]; real = flow.time; flow.time = types.SimpleNamespace(time=lambda: clock[0]); st["open"] = True; flow.TAPE.clear(); vol = 100000
    try:
        for i in range(8):
            vol += 40000; clock[0] += 60; st["q"] = quote(recs, 0.01 + i * 0.003, volume=vol, bid_qty=700, ask_qty=500)
            last = asyncio.run(ns["_orderflow_one"]("u", "TCS"))
        assert last["live"]["available"] is True and last["standin"] is None and last["live"]["delta_ratio"] > 0.3                                        # built up: live estimate, no stand-in
    finally:
        flow.time = real; flow.TAPE.clear()


def test_the_order_flow_route_validates_and_collects():
    flow.TAPE.clear(); ns, st = server_ns(); recs = bars(120); st["history"] = recs; st["q"] = quote(recs, 0.01, volume=500000)
    out = asyncio.run(ns["orderflow_route"]("tcs, infy ,TCS", {"id": 1}))
    assert [f["symbol"] for f in out["flows"]] == ["TCS", "INFY"] and out["market"]["state"] == "open" and out["fetched_at"]                              # upper-cased, de-duplicated
    many = ",".join(f"S{i}" for i in range(30)); assert len(asyncio.run(ns["orderflow_route"](many, {"id": 1}))["flows"]) == 12                           # at most 12
    for bad in ("", " , ", "TC$", "A" * 21):
        try: asyncio.run(ns["orderflow_route"](bad, {"id": 1})); raise AssertionError(bad)
        except Exception as e: assert "AssertionError" != type(e).__name__, bad
    flow.TAPE.clear()


if __name__ == "__main__":
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn(); print("ok", name)
