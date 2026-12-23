"""Regime + volatility overlay: market regime, stock filters, risk-based sizing, and the scan/recommend wiring. Run: python tests/test_alpha.py
These use made-up prices: they check the mechanics, they say nothing about real-market profit (that is what the Alpha lab is for)."""
import asyncio, datetime as dt, math, os, random, sys
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import alpha, backtest, recommend  # noqa: E402


def weekdays(n, start=dt.date(2026, 1, 1)):
    out, d = [], start
    while len(out) < n:
        if d.weekday() < 5: out.append(d.isoformat())
        d += dt.timedelta(1)
    return out


def calm_bull(n=150, seed=1):
    rnd = random.Random(seed)
    return [0.0012 + rnd.gauss(0, 0.008 - 0.005 * i / n) for i in range(n)]          # rising, and calming down


def crash(seed=2):
    rnd = random.Random(seed)
    return [0.001 + rnd.gauss(0, 0.004) for _ in range(100)] + [-0.011 + rnd.gauss(0, 0.015) for _ in range(25)]


def stocks_from(market, n=30, idio=0.008, seed=3):
    rnd = random.Random(seed); ds = weekdays(len(market))
    return {f"S{j}": {d: m + rnd.gauss(0, idio) for d, m in zip(ds, market)} for j in range(n)}


def test_proxy_index_is_an_equal_weight_average():
    r = {"A": {"d1": 0.10, "d2": 0.0, "d3": 0.0}, "B": {"d1": 0.0, "d2": 0.10, "d3": 0.0}, "C": {"d1": 0.0, "d2": 0.0, "d3": 0.0}}
    dates, idx = alpha.proxy_index(r, min_share=0.5)
    assert dates == ["d1", "d2", "d3"] and abs(idx[0] - 100 * (1 + 0.1 / 3)) < 1e-9 and abs(idx[1] - idx[0] * (1 + 0.1 / 3)) < 1e-9
    d, i = alpha.proxy_index({"A": {"d1": .1}, "B": {"d1": .1, "d2": .2}, "C": {"d1": .1, "d2": .2}, "D": {"d1": .1}}, 0.5)   # an index date needs at least 3 stocks
    assert d == ["d1"]


def test_regime_states_on_made_up_markets():
    assert alpha.market_regime(stocks_from(calm_bull()[:30]))["state"] == "unknown"                      # too little history: no judgement
    bull = alpha.market_regime(stocks_from(calm_bull()), above50=0.8, above20=0.8)
    assert bull["state"] == "risk_on" and bull["score"] >= 65 and bull["exposure"] == 1.0 and bull["breadth50"] == 80 and bull["reasons"]
    bear = alpha.market_regime(stocks_from(crash()), above50=0.1, above20=0.05)
    assert bear["state"] == "risk_off" and bear["exposure"] == 0.3 and bear["drawdown"] <= -8 and bear["vol_rank"] >= 90
    weak = alpha.market_regime(stocks_from(calm_bull()), above50=0.1, above20=0.1)                        # same index, narrow breadth: lower score
    assert weak["score"] < bull["score"]
    assert bull["ret63"] is not None and bull["as_of"] and bull["bars"] == 150 and bull["stocks"] == 30


def test_regime_uses_only_the_past():
    full = stocks_from(crash()); _, idx = alpha.proxy_index(full)
    at100 = alpha.regime_from_index(idx[:100], 0.6, 0.6); same = alpha.regime_from_index(list(idx[:100]) + [], 0.6, 0.6)
    assert at100 == same and at100["state"] != "risk_off"                                                # before the crash it is not risk-off
    assert alpha.regime_from_index(idx, 0.1, 0.1)["state"] == "risk_off"                                 # after it, it is


def test_stock_metrics():
    n = 80; c = [100 + i * 0.5 for i in range(n)]
    prep = {"c": c, "h": [x * 1.01 for x in c], "l": [x * 0.99 for x in c]}
    m = alpha.stock_metrics(prep)
    assert 1.9 < m["atr_pct"] < 2.4 and m["ret63"] == round((c[-1] / c[-64] - 1) * 100, 2) and m["rv20"] is not None
    assert alpha.stock_metrics({"c": [1.0] * 5, "h": [1.0] * 5, "l": [1.0] * 5}) == {"atr_pct": None, "rv20": None, "ret63": None}


def cand(sym, score="3/4", atr=2.5, r63=10.0):
    return {"symbol": sym, "score": score, "metrics": {"atr_pct": atr, "ret63": r63, "rv20": 30.0}}


def test_stock_filters_by_regime_and_volatility():
    on = {"state": "risk_on", "score": 80, "ret63": 5.0}
    kept, den = alpha.apply([cand("OK"), cand("QUIET", atr=0.5), cand("WILD", atr=7.0), cand("LAG", r63=-20.0)], on)
    assert [c["symbol"] for c in kept] == ["OK", "LAG"] and {d["symbol"] for d in den} == {"QUIET", "WILD"} and all(d["reason"] for d in den)     # risk-on: only the volatility limits
    cau = {"state": "cautious", "score": 55, "ret63": 5.0}
    kept, den = alpha.apply([cand("OK", r63=12.0), cand("LAG", r63=-3.0)], cau)
    assert [c["symbol"] for c in kept] == ["OK"] and "lagging" in den[0]["reason"] and kept[0]["alpha"]["size_mult"] == 0.6
    off = {"state": "risk_off", "score": 25, "ret63": -8.0}
    kept, den = alpha.apply([cand("TOP", "4/4", 2.0, 5.0), cand("THREE", "3/4", 2.0, 5.0), cand("WEAKRS", "4/4", 2.0, -6.0), cand("JUMPY", "4/4", 4.5, 5.0)], off)
    assert [c["symbol"] for c in kept] == ["TOP"] and len(den) == 3 and kept[0]["alpha"]["size_mult"] == 0.3
    assert alpha.apply([cand("X", "3/4", 9.0)], {"state": "unknown"})[0] == []                                   # the volatility limit still applies without a regime
    kept, _ = alpha.apply([cand("X", r63=0.0)], {"state": "unknown", "score": None})
    assert kept and kept[0]["alpha"]["size_mult"] == 1.0                                                          # unknown regime: no gating on strength


def test_alpha_ranks_relative_strength_and_rule_score():
    on = {"state": "risk_on", "score": 80, "ret63": 0.0}
    kept, _ = alpha.apply([cand("WEAK", "3/4", 2.5, -5.0), cand("STRONG", "3/4", 2.5, 15.0), cand("BEST", "4/4", 2.5, 15.0)], on)
    s = {c["symbol"]: c["alpha"]["score"] for c in kept}
    assert s["BEST"] > s["STRONG"] > s["WEAK"] and kept[0]["alpha"]["rs63"] == -5.0


def test_sizing_equalises_risk_and_scales_with_the_regime():
    p = lambda sym, stop: {"symbol": sym, "entry": 100.0, "cmp": 100.0, "stop_loss": stop, "alpha": {"size_mult": 1.0}}
    even = [p("A", 96.0), p("B", 95.0), p("C", 95.0), p("D", 94.0)]                                                  # no weight reaches the cap: equal risk
    out = alpha.size_positions(even, 400000, {"exposure": 1.0})
    risks = [x["risk_amount"] for x in even]; assert max(risks) / min(risks) < 1.08 and even[0]["weight_pct"] > even[3]["weight_pct"]        # wider stop, smaller position
    assert out["invested"] <= 400000 and out["cash_reserved"] == round(400000 - out["invested"], 2) and out["total_risk"] == round(sum(risks), 2)
    capped = [p("TIGHT", 98.0), p("WIDE", 92.0), p("MID", 95.0)]                                                     # a very tight stop would take over: the 35% cap limits it
    alpha.size_positions(capped, 300000, {"exposure": 1.0}); w = {x["symbol"]: x["weight_pct"] for x in capped}
    assert max(w.values()) <= 35.05 and abs(sum(w.values()) - 100) < 0.2 and w["TIGHT"] >= w["WIDE"]
    half = alpha.size_positions([p("A", 95.0), p("B", 95.0)], 100000, {"exposure": 0.6})
    assert half["deployable"] == 60000.0 and half["invested"] <= 60000 and half["cash_reserved"] >= 40000
    one = [p("ONLY", 95.0)]; alpha.size_positions(one, 50000, {"exposure": 0.3}); assert one[0]["invested"] <= 15000 and one[0]["quantity"] == 150
    assert alpha.size_positions([], 1000, {"exposure": 0.6})["cash_reserved"] == 1000.0


def series(seed, n=150):
    rnd = random.Random(seed); recs = []
    for i, d in enumerate(weekdays(n)):
        px = 100 + 12 * math.sin(i / 18) + i * 0.05 + rnd.gauss(0, 1.1); o = px + rnd.gauss(0, .5)
        recs.append({"date": d, "open": o, "high": max(o, px) + abs(rnd.gauss(0, .7)), "low": min(o, px) - abs(rnd.gauss(0, .7)), "close": px})
    return recs


def test_scan_builds_the_market_and_recommend_uses_it():
    syms = [f"S{i}" for i in range(120)]; hist = {s: series(i) for i, s in enumerate(syms)}
    async def fetch(url, sym, months): return hist[sym]
    info = {s: {"rank": i, "source": "top_by_value"} for i, s in enumerate(syms)}
    sc = asyncio.run(recommend.scan("u", syms, info, fetch, "trend"))
    assert sc["market"]["stocks"] == 120 and sc["market"]["state"] in ("risk_on", "cautious", "risk_off") and sc["market"]["score"] is not None
    assert sc["longs"] and all(l["metrics"]["atr_pct"] is not None for l in sc["longs"])
    sc["market"] = {"state": "risk_on", "label": "Risk-on", "score": 80, "exposure": 1.0, "ret63": 0.0, "reasons": []}              # fix the regime to test the wiring
    async def price(sym, entry, d): return {"cmp": entry, "source": "live", "as_of": "x", "change_pct": 0.5, "note": None}
    async def never(*a, **k): raise AssertionError("no re-scan")
    on = asyncio.run(recommend.recommend("u", [], 100000, never, never, price_lookup=price, scan_result=sc, alpha_on=True))
    assert on["picks"] and on["alpha"]["on"] and on["market"]["state"] == "risk_on" and on["alpha"]["sizing"]["invested"] <= 100000
    assert all("alpha" in p and "weight_pct" in p and p["risk_amount"] >= 0 for p in on["picks"])
    assert [p["alpha"]["score"] for p in on["picks"]] == sorted((p["alpha"]["score"] for p in on["picks"]), reverse=True) or len(on["picks"]) == 1
    off = asyncio.run(recommend.recommend("u", [], 100000, never, never, price_lookup=price, scan_result=sc, alpha_on=False))
    assert off["alpha"]["on"] is False and all("alpha" not in p for p in off["picks"]) and off["alpha"]["sizing"] is None
    each = 100000 / len(off["picks"]); assert all(abs(p["invested"] - each) <= p["entry"] for p in off["picks"])                     # the old equal split
    sc["market"] = {"state": "risk_off", "label": "Risk-off", "score": 20, "exposure": 0.3, "ret63": 50.0, "reasons": []}              # a market no stock can beat by 5 points
    none = asyncio.run(recommend.recommend("u", [], 100000, never, never, price_lookup=price, scan_result=sc, alpha_on=True))
    assert none["picks"] == [] and none["alpha"]["denied_count"] > 0 and none["alpha"]["denied"][0]["reason"] and none["longs_total"] > 0       # stands aside, and says why


def raw(state, dd_long=-2.0):
    return {"state": state, "label": alpha.LABEL[state], "exposure": alpha.EXPOSURE[state], "score": 50, "dd_long": dd_long, "reasons": ["base reason"]}


def test_a_sharp_rally_is_trusted_only_slowly():
    states = []
    for k in range(1, 11):                                                   # 12 days of Risk-off, then k days of a raw Risk-on rally
        r = alpha.confirm([raw("risk_off")] * 12 + [raw("risk_on")] * k, confirm_days=3, dd_cap=None)
        states.append((r["state"], r["exposure"]))
    assert [s for s, _ in states[:8]] == ["risk_off", "risk_off", "cautious", "cautious", "cautious", "risk_on", "risk_on", "risk_on"]      # one step per 3 days
    assert states[5][1] == 0.8 and states[7][1] == 0.8 and states[9][1] == 1.0                                  # a new Risk-on deploys 80% until it is 5 days old
    r = alpha.confirm([raw("risk_off")] * 12 + [raw("risk_on")] * 2, 3, None)
    assert r["raw_state"] == "risk_on" and r["raw_days"] == 2 and r["state"] == "risk_off" and r["state_age"] >= 1 and "needs 3 days in a row" in r["reasons"][0]
    assert r["exposure"] == alpha.EXPOSURE["risk_off"]


def test_downgrades_are_immediate_and_zero_confirmation_is_the_old_behaviour():
    assert alpha.confirm([raw("risk_on")] * 15 + [raw("risk_off")], 3, None)["state"] == "risk_off"
    assert alpha.confirm([raw("risk_on")] * 15 + [raw("cautious")], 3, None)["state"] == "cautious"
    old = alpha.confirm([raw("risk_off")] * 12 + [raw("risk_on")], confirm_days=0, dd_cap=None)
    assert old["state"] == "risk_on" and old["exposure"] == 1.0                                                   # switches at once, no ramp
    assert alpha.confirm([raw("risk_on")] * 15, 3, None)["state"] == "risk_on" and alpha.confirm([raw("risk_on")] * 15, 3, None)["exposure"] == 1.0
    assert alpha.confirm([raw("risk_on")] * 4 + [raw("cautious")] * 2 + [raw("risk_on")], 3, None)["state"] == "cautious"       # a one-day blip back to Risk-on is not believed


def test_risk_on_is_capped_while_far_below_the_longer_term_high():
    far = [raw("risk_on", dd_long=-14.0)] * 15
    capped = alpha.confirm(far, 3, -10.0)
    assert capped["state"] == "cautious" and "capped at Cautious" in capped["reasons"][0] and capped["exposure"] == alpha.EXPOSURE["cautious"]
    assert alpha.confirm(far, 3, None)["state"] == "risk_on"                                                          # cap off
    assert alpha.confirm([raw("risk_on", dd_long=-6.0)] * 15, 3, -10.0)["state"] == "risk_on"                        # only 6% below: no cap


def test_the_confirmed_regime_never_runs_ahead_of_the_raw_one():
    rnd = random.Random(4); order = ["risk_off", "cautious", "risk_on"]
    for _ in range(300):
        seq = [raw(rnd.choice(order), rnd.choice([-1.0, -12.0])) for _ in range(rnd.randint(1, 30))]
        for cd in (0, 3, 5):
            r = alpha.confirm(seq, cd, -10.0)
            assert alpha.RANK[r["state"]] <= alpha.RANK[seq[-1]["state"]] and r["raw_state"] == seq[-1]["state"]
    assert alpha.confirm([{"state": "unknown", "reasons": []}], 3, -10.0)["state"] == "unknown"


def test_market_regime_does_not_call_a_three_day_rally_risk_on():
    m = crash() + [0.025, 0.025, 0.025]                                           # a crash, then three very strong days
    rets = stocks_from(m); ds = weekdays(len(m))
    breadth = {d: ((0.10, 0.10) if i < len(ds) - 3 else (0.55, 0.60)) for i, d in enumerate(ds)}      # breadth jumps with the rally
    out = alpha.market_regime(rets, 0.55, 0.60, breadth)
    assert out["state"] != "risk_on" and out["raw_state"] in ("risk_off", "cautious", "risk_on") and out["state_age"] >= 1 and out["exposure"] <= 0.6
    flat = alpha.market_regime(rets, 0.55, 0.60)                                   # without breadth history: just the raw reading
    assert "raw_state" not in flat and flat["state"] in ("risk_off", "cautious", "risk_on")
    calm = alpha.market_regime(stocks_from(calm_bull()), 0.8, 0.8, {d: (0.8, 0.8) for d in weekdays(150)})
    assert calm["state"] == "risk_on" and calm["raw_days"] > 10 and calm["state_age"] >= alpha.RAMP_DAYS and calm["exposure"] == 1.0


def vix(level=14.0, pct=30.0, chg=-12.0):
    return {"level": level, "percentile": pct, "chg_1w": chg}


def test_a_rally_the_vix_is_not_answering_is_not_trusted():
    _, idx = alpha.proxy_index(stocks_from(calm_bull(150)[:-5] + [0.006] * 5))            # a calm uptrend with a strong last week (about +3%)
    assert idx[-1] / idx[-6] - 1 > 0.02
    plain = alpha.regime_from_index(idx, 0.8, 0.8)
    answered = alpha.regime_from_index(idx, 0.8, 0.8, vix(14.0, 30.0, -12.0))             # VIX fell 12% over the week with the rally
    ignored = alpha.regime_from_index(idx, 0.8, 0.8, vix(18.0, 30.0, +4.0))               # VIX rose while the index rallied
    assert plain["state"] == "risk_on" and answered["state"] == "risk_on" and answered["vix_confirms"] is True
    assert ignored["vix_confirms"] is False and ignored["state"] == "cautious" and any("not come down" in r for r in ignored["reasons"])
    assert alpha.regime_from_index(idx, 0.8, 0.8, vix(18.0, 30.0, -2.0))["vix_confirms"] is False                         # fell, but under 3%: not enough
    assert alpha.regime_from_index(idx, 0.8, 0.8, {"level": 14.0, "percentile": 30.0, "chg_1w": None})["vix_confirms"] is None     # no weekly change known: no opinion
    _, flat = alpha.proxy_index(stocks_from(calm_bull(150)))
    assert alpha.regime_from_index(flat, 0.8, 0.8, vix(18.0, 30.0, +4.0))["vix_confirms"] in (None, True, False)           # (no rally to judge)


def test_india_vix_replaces_the_lagging_volatility_reading():
    r8 = random.Random(8)
    _, idx = alpha.proxy_index(stocks_from([0.0012 + r8.gauss(0, 0.004) for _ in range(150)]))
    calm, wild = alpha.regime_from_index(idx, 0.7, 0.7, vix(12.0, 10.0, -5.0)), alpha.regime_from_index(idx, 0.7, 0.7, vix(26.0, 95.0, +20.0))
    assert calm["vol_source"] == "india_vix" and calm["vix_level"] == 12.0 and calm["vix_percentile"] == 10.0 and calm["score"] > wild["score"]
    assert wild["vol_spike"] is True and any("India VIX is 26.0" in r and "up 20.0% over the week" in r for r in wild["reasons"])
    plain = alpha.regime_from_index(idx, 0.7, 0.7)
    assert plain["vol_source"] == "index" and plain["vix_level"] is None and plain["vix_confirms"] is None
    r2 = random.Random(2)
    _, down = alpha.proxy_index(stocks_from([-0.0015 + r2.gauss(0, 0.003) for _ in range(150)]))
    spiked, nov = alpha.regime_from_index(down, 0.2, 0.2, vix(27.0, 96.0, +15.0)), alpha.regime_from_index(down, 0.2, 0.2)
    assert spiked["state"] == "risk_off" and spiked["vol_spike"] is True and spiked["score"] < nov["score"]            # a VIX spike makes a falling market worse


def test_market_regime_aligns_vix_to_the_index_days_and_can_be_switched_off():
    m = calm_bull(150)[:-5] + [0.006] * 5; rets = stocks_from(m); ds = weekdays(len(m))
    breadth = {d: (0.8, 0.8) for d in ds}
    vx = {d: vix(18.0, 30.0, +4.0) for d in ds[-25:]}
    on = alpha.market_regime(rets, 0.8, 0.8, breadth, vix_by_date=vx)
    assert on["vix_confirms"] is False and on["state"] != "risk_on" and on["vol_source"] == "india_vix"
    old = alpha.USE_VIX
    try:
        alpha.USE_VIX = False
        off = alpha.market_regime(rets, 0.8, 0.8, breadth, vix_by_date=vx)
        assert off["vol_source"] == "index" and off["vix_level"] is None
    finally:
        alpha.USE_VIX = old
    assert alpha.market_regime(rets, 0.8, 0.8, breadth, vix_by_date={})["vol_source"] == "index"                          # no VIX data: as before


if __name__ == "__main__":
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn(); print("ok", name)
