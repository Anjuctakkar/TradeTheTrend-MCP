"""The alpha lab: structure, no look-ahead, and that it can tell a market where regimes matter from one where they do not.
Prices are made up. These check the lab's mechanics and honesty; they say nothing about real NSE results. Run: python tests/test_alpha_lab.py"""
import datetime as dt, os, random, sys
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import alpha, alpha_lab  # noqa: E402


def weekdays(n, start=dt.date(2025, 6, 2)):
    out, d = [], start
    while len(out) < n:
        if d.weekday() < 5: out.append(d.isoformat())
        d += dt.timedelta(1)
    return out


def regime_market(seed=5):                       # a calm bull market, then a violent bear market with sharp rallies
    rnd = random.Random(seed); m = [0.0010 + rnd.gauss(0, 0.006) for _ in range(150)]
    while len(m) < 330:
        m += [-0.009 + rnd.gauss(0, 0.012) for _ in range(12)] + [0.011 + rnd.gauss(0, 0.012) for _ in range(7)]
    return m[:330]


def hist(m, n_stocks=40, seed=9):
    rnd = random.Random(seed); ds = weekdays(len(m)); out = {}
    for j in range(n_stocks):
        beta = rnd.uniform(0.8, 1.3); px = 100.0; recs = []
        for d, mk in zip(ds, m):
            o = px * (1 + rnd.gauss(0, 0.003)); px = px * (1 + beta * mk + rnd.gauss(0, 0.009))
            recs.append({"date": d, "open": o, "high": max(o, px) * (1 + abs(rnd.gauss(0, .004))), "low": min(o, px) * (1 - abs(rnd.gauss(0, .004))), "close": px})
        out[f"S{j}"] = recs
    return out


def test_structure_and_bookkeeping():
    r = alpha_lab.run(hist(regime_market()), keep_rows=True)
    rows = r["rows"]; kept = [x for x in rows if x["allowed"]]
    assert r["trades"] == len(rows) == r["baseline"]["n"] and r["overlay"]["n"] == len(kept) <= r["baseline"]["n"] and r["skipped"] == len(rows) - len(kept) == sum(r["skipped_because"].values())
    assert sum(v["n"] for v in r["by_regime"].values()) == r["baseline"]["n"] and set(x["size_mult"] for x in kept) <= {0.3, 0.6, 0.8, 1.0} and all(x["size_mult"] == 0 for x in rows if not x["allowed"])
    assert all(x["why_not"] for x in rows if not x["allowed"]) and 0 < r["p_value"] <= 1 and sum(r["days_by_regime"].values()) in range(98, 103)
    assert r["halves"]["first"]["baseline"]["n"] + r["halves"]["second"]["baseline"]["n"] == r["baseline"]["n"] and r["caveats"] and r["regime_now"]["state"] in ("risk_on", "cautious", "risk_off")
    assert all(x["exit_date"] >= x["entry_date"] for x in rows) and r["period"][0] < r["period"][1]


def test_the_regime_matters_when_the_market_is_built_so_it_does():
    r = alpha_lab.run(hist(regime_market()))
    on, off = r["by_regime"]["risk_on"], r["by_regime"]["risk_off"]
    assert off["avg_r"] < on["avg_r"] and off["win_rate"] < on["win_rate"]                              # entries in a violent falling market are worse
    assert r["overlay"]["avg_r"] > r["baseline"]["avg_r"] and r["overlay"]["max_drawdown_r"] < r["baseline"]["max_drawdown_r"] and r["verdict"]["label"] == "helped"
    assert r["p_value"] <= alpha_lab.P_BAR and "beat chance" in r["verdict"]["text"] and "Chance check" in r["verdict"]["text"]


def test_no_look_ahead_the_decision_on_a_day_ignores_later_data():
    full = hist(regime_market()); cut = {s: recs[:250] for s, recs in full.items()}
    a = {(x["symbol"], x["entry_date"]): x for x in alpha_lab.run(full, keep_rows=True)["rows"]}
    b = {(x["symbol"], x["entry_date"]): x for x in alpha_lab.run(cut, keep_rows=True)["rows"]}
    last = cut["S0"][-1]["date"]; same = 0
    for k, x in b.items():
        if x["exit_date"] <= last and k in a:                                                          # trades that were already over at the cut-off
            same += 1; y = a[k]
            assert (x["state"], x["allowed"], x["size_mult"], x["ret_pct"]) == (y["state"], y["allowed"], y["size_mult"], y["ret_pct"]), k
    assert same > 40


def test_it_is_not_easily_fooled_by_markets_with_no_regimes():
    helped = low_p = 0
    for seed in range(20):
        rnd = random.Random(1000 + seed); m = [0.0004 + rnd.gauss(0, 0.009) for _ in range(330)]
        r = alpha_lab.run(hist(m, 40, seed)); helped += r["verdict"]["label"] == "helped"; low_p += (r["p_value"] or 1) <= alpha_lab.P_BAR
    # nominal rate is 5%: over 20 random markets, 3 or fewer is the ordinary 95th-percentile limit (measured over 40 markets: 2 "helped", 5.0% at p <= 0.05)
    assert helped <= 3 and low_p <= 3, (helped, low_p)


def test_small_inputs_are_refused_or_reported():
    try: alpha_lab.run({k: v for k, v in list(hist(regime_market(), 8).items())[:3]}); raise AssertionError
    except ValueError as e: assert "at least 5" in str(e)
    short = {k: v[:60] for k, v in hist(regime_market(), 10).items()}
    try: alpha_lab.run(short); raise AssertionError
    except ValueError: pass
    few = alpha_lab.run(hist(regime_market()[:200], 12))                                                # works, but must not claim a verdict on few trades
    assert few["verdict"]["label"] in ("too_few", "mixed", "did_not_help", "helped") and (few["baseline"]["n"] >= 30 or few["verdict"]["label"] == "too_few")


def test_the_support_resistance_rule_set_runs_too():
    r = alpha_lab.run(hist(regime_market()), model="sr")
    assert r["params"]["model"] == "sr" and r["baseline"]["n"] >= 0 and r["verdict"]["label"] in ("too_few", "mixed", "did_not_help", "helped")


def test_confirmation_variants_and_the_age_table():
    r = alpha_lab.run(hist(regime_market()), keep_rows=True)
    v = {x["key"]: x for x in r["variants"]["list"]}
    assert list(v) == ["instant", "confirm3_nocap", "confirm3", "confirm5"] and all(x["overlay"]["n"] > 0 and x["first"]["n"] + x["second"]["n"] == x["overlay"]["n"] for x in v.values())
    assert v["instant"]["overlay"]["n"] >= v["confirm5"]["overlay"]["n"] - 25                                   # same trades, different settings
    sel = r["variants"]["selected"]; cands = [x for x in v.values() if x["first"]["n"] >= 10]
    assert sel["key"] == max(cands, key=lambda x: x["first"]["avg_r"])["key"]                                    # chosen on the first half only
    assert sel["second_half_avg_r"] == v[sel["key"]]["second"]["avg_r"] and isinstance(sel["confirmed_on_second_half"], bool)
    assert [x["label"] for x in r["by_age"]] == ["1 to 2 days", "3 to 5 days", "6 days or more"] and sum(x["n"] for x in r["by_age"]) <= r["baseline"]["n"]
    assert all(x["raw_state"] in ("risk_on", "cautious", "risk_off", "unknown") and x["raw_days"] >= 0 for x in r["rows"])
    order = {"risk_off": 0, "cautious": 1, "risk_on": 2}
    assert all(order[x["state"]] <= order[x["raw_state"]] for x in r["rows"] if x["state"] != "unknown")           # confirming can only hold back, never run ahead
    ctx = alpha_lab._prepare(hist(regime_market()), 20, 0.2, "trend")
    inst = alpha_lab._evaluate(ctx, 0, None); assert all(x["state"] == x["raw_state"] for x in inst)               # zero confirmation = the original behaviour
    assert r["params"]["confirm_days"] == alpha.CONFIRM_DAYS and r["live_setting"]["confirm_days"] == alpha.CONFIRM_DAYS


def make_vix(m, start=dt.date(2025, 6, 2)):
    """A made-up India VIX built only from the market's own past: 20-day realised volatility plus a premium, with its trailing-year percentile and 1-week change."""
    import math, statistics
    ds = weekdays(len(m), start); lv = []
    for i in range(len(m)):
        w = m[max(0, i - 19):i + 1]
        lv.append(8 + 100 * statistics.pstdev(w) * math.sqrt(252) if len(w) > 5 else 15.0)
    out = {}
    for i, d in enumerate(ds):
        past = lv[max(0, i - 245):i + 1]
        out[d] = {"date": d, "level": round(lv[i], 2), "percentile": round(100 * sum(1 for x in past if x < lv[i]) / len(past), 1),
                  "chg_1w": round((lv[i] / lv[i - 5] - 1) * 100, 2) if i >= 5 else None, "dir_1w": None, "chg_1d": None}
    return out


def test_the_vix_version_is_tested_and_reported():
    m = regime_market(); h = hist(m)
    r = alpha_lab.run(h, vix_by_date=make_vix(m))
    assert r["vix"] == {"requested": True, "coverage_pct": 100, "used": True} and r["params"]["use_vix"] is True and r["live_setting"]["use_vix"] is True
    keys = [x["key"] for x in r["variants"]["list"]]
    assert keys == ["instant", "confirm3_nocap", "confirm3", "confirm3_vix", "confirm5"] and all(x["overlay"]["n"] > 0 for x in r["variants"]["list"])
    vv = next(x for x in r["variants"]["list"] if x["key"] == "confirm3_vix"); assert vv["use_vix"] is True and vv["confirm_days"] == 3
    assert r["verdict"]["label"] in ("helped", "mixed", "did_not_help", "too_few") and r["p_value"] is not None
    thin = {d: v for i, (d, v) in enumerate(make_vix(m).items()) if i % 3 == 0}                                      # a third of the days: too patchy to trust
    t = alpha_lab.run(h, vix_by_date=thin)
    assert t["vix"]["used"] is False and t["vix"]["requested"] is True and t["vix"]["coverage_pct"] < 80 and "confirm3_vix" not in [x["key"] for x in t["variants"]["list"]]
    n = alpha_lab.run(h); assert n["vix"] == {"requested": False, "coverage_pct": 0, "used": False}


def test_the_vix_version_never_uses_data_after_the_decision_day():
    m = regime_market(); full = hist(m); vx = make_vix(m)
    cut = {s: recs[:250] for s, recs in full.items()}; last = cut["S0"][-1]["date"]
    a = {(x["symbol"], x["entry_date"]): x for x in alpha_lab.run(full, keep_rows=True, vix_by_date=vx)["rows"]}
    b = {(x["symbol"], x["entry_date"]): x for x in alpha_lab.run(cut, keep_rows=True, vix_by_date={d: v for d, v in vx.items() if d <= last})["rows"]}
    same = 0
    for k, x in b.items():
        if x["exit_date"] <= last and k in a:
            same += 1; assert (x["state"], x["allowed"], x["size_mult"]) == (a[k]["state"], a[k]["allowed"], a[k]["size_mult"]), k
    assert same > 40


if __name__ == "__main__":
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn(); print("ok", name)
