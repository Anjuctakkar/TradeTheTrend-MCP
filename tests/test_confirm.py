"""Confirmation (price action + technicals + market, and a daily-volume flow stand-in): inputs, daily flow, volume parsing, and its use in the scan and ranking.
Run: python tests/test_confirm.py"""
import asyncio, math, os, random, sys
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import alpha, backtest, confirm, livemove, recommend  # noqa: E402
from test_alpha import weekdays  # noqa: E402


def bars(n=120, seed=1, volume=True):
    rnd = random.Random(seed); recs = []
    for i, d in enumerate(weekdays(n)):
        px = 100 + i * 0.2 + 5 * math.sin(i / 12) + rnd.gauss(0, 0.8); o = px + rnd.gauss(0, 0.4)
        r = {"date": d, "open": o, "high": max(o, px) + 0.6, "low": min(o, px) - 0.6, "close": px}
        if volume: r["volume"] = 100000 + rnd.randint(0, 50000)
        recs.append(r)
    return recs


def test_volume_is_read_from_the_usual_field_names_and_is_optional():
    for key in ("volume", "TotalTradedQuantity", "TOTTRDQTY", "total_traded_qty", "TtlTrdQnty", "qty"):
        p = backtest.prepare([{"date": "2026-01-02", "close": 10, key: "1,234" if False else 1234}]); assert p["v"] == [1234.0], key
    p = backtest.prepare([{"date": "2026-01-02", "close": 10}, {"date": "2026-01-03", "close": 11, "volume": 0}, {"date": "2026-01-04", "close": 12, "volume": 500}])
    assert p["v"] == [None, None, 500.0] and len(p["c"]) == len(p["v"]) == 3 and set(p) == {"dates", "o", "h", "l", "c", "v"}


def test_daily_flow_standin_reads_buying_and_selling_and_skips_missing_volume():
    n = 40; c = [100 + ((i - 30) * 0.8 if i >= 30 else 0) + 0.05 * (i % 3) for i in range(n)]                 # a quiet stretch, then five strong up days
    p = {"c": c, "h": [x + 0.3 for x in c], "l": [x - 0.3 for x in c], "v": [1000.0] * n}
    f = confirm.flow_daily(p, n - 1)
    assert f["available"] and f["unit"] == "days" and f["delta_ratio"] > 0.4 and f["samples"] == 5 and f["touch"] is None and f["buy_volume"] > f["sell_volume"]
    down = {**p, "c": [100 - (i - 30) * 0.8 if i >= 30 else 100 + 0.05 * (i % 3) for i in range(n)]}
    assert confirm.flow_daily(down, n - 1)["delta_ratio"] < -0.4
    live = {**p, "v": p["v"][:-1] + [None]}                                                              # a provisional live bar has no volume: skipped, not zero
    assert confirm.flow_daily(live, n - 1)["samples"] == 4
    assert confirm.flow_daily({**p, "v": None}, n - 1) is None and confirm.flow_daily({**p, "v": [None] * n}, n - 1) is None and confirm.flow_daily(p, 3) is None
    assert confirm.flow_daily({**p, "v": [None] * (n - 2) + [900.0, 900.0]}, n - 1) is None             # fewer than 3 usable days: no opinion
    note = livemove.flow_component(f)[1][0]; assert "over the last 5 days" in note and "stand-in" in note and "minutes" not in note


def test_inputs_describe_the_bar_and_the_technicals_at_that_day_only():
    p = backtest.prepare(bars()); ind = confirm.indicators(p); i = 90
    a = confirm.inputs(p, ind, i)
    assert a["q"]["ltp"] == p["c"][i] and a["q"]["prev_close"] == p["c"][i - 1] and a["q"]["high"] == p["h"][i]
    assert abs(a["q"]["pct_change"] - (p["c"][i] / p["c"][i - 1] - 1) * 100) < 1e-9 and a["tech"]["prev_high"] == p["h"][i - 1] and a["tech"]["sma20"] == ind["s20"][i] and a["tech"]["atr_pct"] > 0
    cut = {k: (v[:i + 1] if isinstance(v, list) else v) for k, v in p.items()}
    b = confirm.inputs(cut, confirm.indicators(cut), i)
    assert b["tech"] == a["tech"] and b["q"] == a["q"] and b["flow"] == a["flow"]                        # nothing after day i was used
    assert confirm.inputs(p, ind, 0) is None and confirm.inputs(p, ind, len(p["c"])) is None


def test_confirmed_means_an_up_reading_with_no_part_strongly_against_it():
    q = {"ltp": 102.4, "high": 102.6, "low": 100.1, "prev_close": 100.0, "pct_change": 2.4}
    tech = {"sma20": 99.0, "sma50": 96.0, "macd": 1.2, "macd_signal": 0.8, "rsi": 63, "atr_pct": 2.0, "prev_high": 101.5, "prev_low": 98.7}
    good = confirm.summarize(confirm.assess({"q": q, "tech": tech, "flow": None}, confirm.market_context({"state": "risk_on", "label": "Risk-on", "score": 80}, 0.9)))
    assert good["confirmed"] is True and good["direction"] == "up" and good["agree"] == 3 and good["flow_proxy"] is False and good["components"]["flow"] is None
    bad = confirm.summarize(confirm.assess({"q": q, "tech": tech, "flow": None}, confirm.market_context({"state": "risk_off", "label": "Risk-off", "score": 20}, -1.2)))
    assert bad["confirmed"] is False and bad["conflicts"] and bad["score"] < good["score"]


def test_rank_value_blends_alpha_and_confirmation_and_treats_missing_as_neutral():
    assert confirm.rank_value(80, 1.0) == 0.6 * 80 + 40 and confirm.rank_value(80, -1.0) == 0.6 * 80 and confirm.rank_value(80, None) == confirm.rank_value(80, 0.0) == 0.6 * 80 + 20
    assert confirm.rank_value(70, 0.8) > confirm.rank_value(75, -0.2) > confirm.rank_value(60, -0.9)


def test_scan_attaches_a_confirmation_to_every_setup_and_ranking_can_use_it():
    syms = [f"S{i}" for i in range(120)]; hist = {s: bars(150, i, volume=(i % 2 == 0)) for i, s in enumerate(syms)}
    async def fetch(url, sym, months): return hist[sym]
    info = {s: {"rank": i, "source": "top_by_value"} for i, s in enumerate(syms)}
    sc = asyncio.run(recommend.scan("u", syms, info, fetch, "trend"))
    assert sc["longs"] and all("_conf" not in l and l["confirmation"] and set(l["confirmation"]["components"]) == {"price", "technicals", "flow", "market"} for l in sc["longs"])
    with_vol = [l for l in sc["longs"] if int(l["symbol"][1:]) % 2 == 0]; without = [l for l in sc["longs"] if int(l["symbol"][1:]) % 2 == 1]
    assert with_vol and without and all(l["confirmation"]["flow_proxy"] for l in with_vol) and not any(l["confirmation"]["flow_proxy"] for l in without)
    sc["market"] = {"state": "risk_on", "label": "Risk-on", "score": 80, "exposure": 1.0, "ret63": 0.0, "reasons": []}
    async def price(sym, entry, d): return {"cmp": entry, "source": "live", "as_of": "x", "change_pct": 0.5, "note": None}
    async def never(*a, **k): raise AssertionError("no re-scan")
    for i, l in enumerate(sc["longs"]):                                                                    # give the confirmation a clear, known spread
        l["confirmation"] = {**l["confirmation"], "score": (i % 7) / 3.5 - 1.0}
    on = asyncio.run(recommend.recommend("u", [], 100000, never, never, price_lookup=price, scan_result=sc, alpha_on=True, confirm_rank=True))
    off = asyncio.run(recommend.recommend("u", [], 100000, never, never, price_lookup=price, scan_result=sc, alpha_on=True, confirm_rank=False))
    assert on["confirm_rank"] is True and off["confirm_rank"] is False and all(p["confirmation"] for p in on["picks"])
    vals = [confirm.rank_value(p["alpha"]["score"], p["confirmation"]["score"]) for p in on["picks"]]
    assert vals == sorted(vals, reverse=True)                                                              # ranked by the blend
    assert [p["alpha"]["score"] for p in off["picks"]] == sorted((p["alpha"]["score"] for p in off["picks"]), reverse=True)    # unchanged without it
    plain = asyncio.run(recommend.recommend("u", [], 100000, never, never, price_lookup=price, scan_result=sc, alpha_on=False, confirm_rank=True))
    assert plain["confirm_rank"] is False                                                                  # confirmation ranking rides on the overlay
    learned = {"model": {"edges": {}}, "version": 1}
    ln = asyncio.run(recommend.recommend("u", [], 100000, never, never, price_lookup=price, scan_result=sc, alpha_on=True, confirm_rank=True, learned=learned))
    assert ln["confirm_rank"] is False                                                                     # a proven learned model keeps its own order


if __name__ == "__main__":
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn(); print("ok", name)
