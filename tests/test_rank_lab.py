"""The ranking backtest for confirmation: picks per day, pools, the chance check, information coefficients, verdicts, and the full replay. Prices are made up;
these check the mechanics and that the verdict tells informative confirmation from uninformative. Run: python tests/test_rank_lab.py"""
import datetime as dt, os, random, sys
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import alpha_lab, confirm, rank_lab  # noqa: E402
from test_alpha_lab import hist, regime_market, weekdays  # noqa: E402

REG = {"state": "risk_on", "label": "Risk-on", "score": 80, "ret63": 0.0, "exposure": 1.0}
STRONG_Q = {"ltp": 102.4, "high": 102.6, "low": 100.1, "prev_close": 100.0, "pct_change": 2.4}
STRONG_T = {"sma20": 99.0, "sma50": 96.0, "macd": 1.2, "macd_signal": 0.8, "rsi": 63, "atr_pct": 2.0, "prev_high": 101.5, "prev_low": 98.7}
WEAK_Q = {"ltp": 99.0, "high": 100.6, "low": 98.9, "prev_close": 100.0, "pct_change": -1.0}
WEAK_T = {"sma20": 99.5, "sma50": 99.0, "macd": -0.1, "macd_signal": 0.1, "rsi": 47, "atr_pct": 2.0, "prev_high": 101.0, "prev_low": 98.0}


def make_ctx(days=70, per_day=8, informative=True, seed=1):
    """Each day has `per_day` LONG setups, half with strong confirmation and half weak. If informative, strong ones return more on average."""
    rnd = random.Random(seed); ds = weekdays(days + 5); trades = []
    for i, d in enumerate(ds[:days]):
        for k in range(per_day):
            strong = rnd.random() < 0.5
            mu = (0.5 if strong else -0.2) if informative else 0.1
            r = rnd.gauss(mu, 0.8)
            trades.append({"symbol": f"S{k}", "entry_date": d, "exit_date": ds[i + 3], "ret_pct": round(r * 2.0, 3), "r": round(r, 3), "score": rnd.choice(["3/4", "4/4"]),
                           "metrics": {"atr_pct": 2.5, "ret63": 5.0},
                           "conf_in": {"q": STRONG_Q if strong else WEAK_Q, "tech": STRONG_T if strong else WEAK_T, "flow": None}})
    return {"trades": trades, "pos": {d: i for i, d in enumerate(ds)}, "idx": [100 + 0.1 * i for i in range(len(ds))]}


def test_methods_pick_the_same_number_a_day_from_their_own_pool():
    ctx = make_ctx(); r = rank_lab.evaluate(ctx, lambda d: REG, top_n=3, draws=200)
    m = {x["key"]: x for x in r["methods"]}
    assert list(m) == ["plain", "alpha", "confirm", "alpha_confirm", "alpha_confirmed_only"] and r["top_n"] == 3 and r["trades"] == 70 * 8 and r["days"] == 70
    for x in m.values():
        assert x["summary"]["n"] <= 3 * x["days"] and x["choice_days"] <= x["days"]
    assert m["plain"]["pool_trades"] == 560 and m["alpha"]["pool_trades"] == 560 and m["plain"]["summary"]["n"] == 210
    assert m["alpha_confirmed_only"]["pool_trades"] < m["alpha"]["pool_trades"] and 0 < r["confirmed_share"] < 100
    assert m["alpha_confirmed_only"]["pool_trades"] == sum(1 for t in ctx["trades"] if t["conf_in"]["q"] is STRONG_Q)                 # only the strong setups are "confirmed"
    again = rank_lab.evaluate(ctx, lambda d: REG, top_n=3, draws=200)
    assert [x["summary"] for x in again["methods"]] == [x["summary"] for x in r["methods"]]                                         # the same data always gives the same answer


def test_informative_confirmation_is_credited_and_beats_chance():
    r = rank_lab.evaluate(make_ctx(informative=True), lambda d: REG, top_n=3, draws=500)
    m = {x["key"]: x for x in r["methods"]}
    assert m["confirm"]["summary"]["avg_r"] > m["plain"]["summary"]["avg_r"] + 0.2 and m["alpha_confirm"]["summary"]["avg_r"] > m["alpha"]["summary"]["avg_r"] + 0.2
    assert m["alpha_confirm"]["p_value"] <= 0.05 and m["confirm"]["p_value"] <= 0.05
    assert r["verdict"]["label"] == "helped" and r["verdict"]["lift_r"] > 0.2 and "beat chance" in r["verdict"]["text"] and "under 1%" in r["verdict"]["text"]
    ic = {x["label"]: x for x in r["ic"]}
    assert ic["Confirmation score (all parts)"]["ic"] > 0.15 and ic["Confirmation score (all parts)"]["p_value"] < 0.01 and abs(ic["Rule score (3/4 or 4/4)"]["ic"]) < 0.15


def test_uninformative_confirmation_is_not_credited():
    r = rank_lab.evaluate(make_ctx(informative=False, seed=4), lambda d: REG, top_n=3, draws=500)
    ic = {x["label"]: x for x in r["ic"]}
    assert abs(ic["Confirmation score (all parts)"]["ic"]) < 0.15 and r["verdict"]["label"] != "helped"


def test_it_is_not_fooled_by_random_outcomes():
    helped = 0
    for seed in range(20):
        r = rank_lab.evaluate(make_ctx(days=60, informative=False, seed=100 + seed), lambda d: REG, top_n=3, draws=300)
        helped += r["verdict"]["label"] == "helped"
    assert helped <= 3, helped                                                                  # nominal 5%: 3 or fewer of 20 is the ordinary 95th-percentile limit


def test_it_says_when_there_is_nothing_to_rank():
    few = rank_lab.evaluate(make_ctx(days=12, per_day=2), lambda d: REG, top_n=3, draws=100)       # never more setups than picks: ranking cannot matter
    assert few["verdict"]["label"] == "too_few" and all(x["p_value"] is None for x in few["methods"])
    assert rank_lab.evaluate({"trades": [], "pos": {}, "idx": []}, lambda d: REG)["verdict"]["label"] == "too_few"
    small = rank_lab.evaluate(make_ctx(days=12, per_day=8), lambda d: REG, top_n=3, draws=100); assert small["verdict"]["label"] == "too_few"     # 36 picks but only 12 choice days


def test_information_coefficient_handles_ties_and_flat_inputs():
    assert abs(rank_lab._spearman([1, 2, 3, 4, 5, 6], [2, 4, 6, 8, 10, 12]) - 1) < 1e-9 and abs(rank_lab._spearman([1, 2, 3, 4, 5, 6], [6, 5, 4, 3, 2, 1]) + 1) < 1e-9
    assert rank_lab._spearman([1, 1, 1, 1, 1], [1, 2, 3, 4, 5]) is None and rank_lab._spearman([1, 2], [1, 2]) is None
    assert 0.5 < rank_lab._spearman([1, 1, 2, 2, 3, 3], [1, 2, 2, 3, 3, 4]) < 1.0


def test_the_full_replay_runs_with_and_without_volume_and_without_ranking():
    m = regime_market(); h = hist(m)
    plain = alpha_lab.run(h)
    assert plain["ranking"] is None and "baseline" in plain
    r = alpha_lab.run(h, ranking=True)["ranking"]
    assert r["trades"] > 100 and len(r["methods"]) == 5 and r["flow_proxy_trades"] == 0 and not any("stand-in" in x["label"] for x in r["ic"]) and r["verdict"]["label"] in ("helped", "mixed", "did_not_help", "too_few")
    rnd = random.Random(7); hv = {s: [{**row, "volume": 100000 + rnd.randint(0, 80000)} for row in recs] for s, recs in h.items()}
    rv = alpha_lab.run(hv, ranking=True)["ranking"]
    assert rv["flow_proxy_trades"] > 0 and any("stand-in" in x["label"] for x in rv["ic"]) and rv["trades"] == r["trades"]
    assert all(set(x) >= {"key", "label", "summary", "first", "second", "p_value", "choice_days", "pool_trades"} for x in rv["methods"])


def test_no_look_ahead_in_the_confirmation_replay():
    m = regime_market(); full = hist(m); cut = {s: recs[:250] for s, recs in full.items()}
    a = alpha_lab._prepare(full, 20, 0.2, "trend"); b = alpha_lab._prepare(cut, 20, 0.2, "trend")
    last = cut["S0"][-1]["date"]; fa = {(t["symbol"], t["entry_date"]): t for t in a["trades"]}; same = 0
    for t in b["trades"]:
        k = (t["symbol"], t["entry_date"])
        if t["exit_date"] <= last and k in fa:
            same += 1; assert t["conf_in"] == fa[k]["conf_in"], k                                  # the day's bar and technicals never saw later data
    assert same > 40


if __name__ == "__main__":
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn(); print("ok", name)
