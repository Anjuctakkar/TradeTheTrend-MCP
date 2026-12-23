"""
Does confirmation improve the ranking of suggestions?

Suggest stocks shows the few best LONG setups out of many. This replays that choice on history. On every day with setups, each ranking method picks
its top few from that day's setups (the same number every day, as the live list does) and the picks' results are compared:

  plain rules            ranked by the rule score (3/4 or 4/4), ties broken at random
  alpha overlay          what Suggest stocks does now: setups the overlay allows, ranked by the alpha score
  confirmation alone     every setup ranked by the confirmation score (confirm.py)
  alpha + confirmation   the overlay's setups ranked by 60% alpha score + 40% confirmation
  alpha, confirmed only  the overlay's setups that are also confirmed (an up reading and no part strongly against it), ranked by alpha score

Because it is a RANKING test, each method is also checked against luck: if the same number of setups were drawn at random each day from the
SAME pool the method chose from, how often would they have matched its average result? (Days are drawn separately, so a method gets no credit for
merely choosing a better pool of days.) A small value (0.05 or less) says the ranking added something beyond chance. It also reports each
part's information coefficient: the rank correlation between a score and what the trade went on to return.

What it cannot test: order flow. There is no history of quote snapshots, so the order-flow part is only a daily-volume stand-in (and only when your
price history carries volume). The live Current moves flow estimate can only be judged by logging it and checking later.
"""
import collections
import math
import random
import statistics
from typing import Any, Callable, Optional

import alpha
import confirm

TOP_N = 3
DRAWS = 1000
P_BAR = 0.05
SMALL = 30
METHODS = (
    ("plain", "Plain rules (rule score)"),
    ("alpha", "Alpha overlay ranking (what Suggest stocks does now)"),
    ("confirm", "Confirmation score alone"),
    ("alpha_confirm", "Alpha overlay + confirmation (60/40)"),
    ("alpha_confirmed_only", "Alpha overlay, confirmed setups only"),
)


def _tie(r: dict[str, Any]) -> float:
    return random.Random(f"{r['symbol']}|{r['day']}").random()          # a fixed, repeatable "random" tie-break


def _pool_and_score(key: str) -> tuple[Callable[[dict], bool], Callable[[dict], float]]:
    if key == "plain":
        return (lambda r: True), (lambda r: r["rule"])
    if key == "alpha":
        return (lambda r: r["alpha"] is not None), (lambda r: r["alpha"])
    if key == "confirm":
        return (lambda r: True), (lambda r: r["conf"])
    if key == "alpha_confirm":
        return (lambda r: r["alpha"] is not None), (lambda r: confirm.rank_value(r["alpha"], r["conf"]))
    return (lambda r: r["alpha"] is not None and r["confirmed"]), (lambda r: r["alpha"])


def build_rows(ctx: dict[str, Any], regime_fn: Callable[[str], dict[str, Any]]) -> list[dict[str, Any]]:
    """Every trade with the scores each method would have given it on its signal day (using only data up to that day)."""
    cache: dict[str, dict[str, Any]] = {}
    rows = []
    for t in ctx["trades"]:
        inp = t.get("conf_in")
        if not inp:
            continue
        d = t["entry_date"]
        reg = cache.get(d) or cache.setdefault(d, regime_fn(d))
        kept, _ = alpha.apply([{"symbol": t["symbol"], "score": t["score"], "metrics": t["metrics"]}], reg)
        k = ctx["pos"].get(d)
        mkt = (ctx["idx"][k] / ctx["idx"][k - 1] - 1) * 100 if k and k >= 1 else None
        s = confirm.summarize(confirm.assess(inp, confirm.market_context(reg, mkt)))
        rows.append({"day": d, "exit_date": t["exit_date"], "symbol": t["symbol"], "r": t["r"], "ret_pct": t["ret_pct"], "rule": int(str(t["score"])[0]),
                     "alpha": kept[0]["alpha"]["score"] if kept else None, "conf": s["score"], "confirmed": s["confirmed"], "comp": s["components"]})
    return rows


def _summ(rows: list[dict[str, Any]]) -> dict[str, Any]:
    if not rows:
        return {"n": 0, "win_rate": None, "avg_return_pct": None, "avg_r": None, "profit_factor": None, "max_drawdown_r": None, "worst_pct": None}
    gain = sum(r["ret_pct"] for r in rows if r["ret_pct"] > 0)
    loss = -sum(r["ret_pct"] for r in rows if r["ret_pct"] <= 0)
    cum = peak = dd = 0.0
    for r in sorted(rows, key=lambda x: x["exit_date"]):
        cum += r["r"]
        peak = max(peak, cum)
        dd = max(dd, peak - cum)
    return {"n": len(rows), "win_rate": round(100 * sum(1 for r in rows if r["ret_pct"] > 0) / len(rows), 1), "avg_return_pct": round(sum(r["ret_pct"] for r in rows) / len(rows), 2),
            "avg_r": round(sum(r["r"] for r in rows) / len(rows), 3), "profit_factor": round(gain / loss, 2) if loss > 0 else None, "max_drawdown_r": round(dd, 1),
            "worst_pct": round(min(r["ret_pct"] for r in rows), 2)}


def _spearman(xs: list[float], ys: list[float]) -> Optional[float]:
    def ranks(v: list[float]) -> list[float]:
        order = sorted(range(len(v)), key=lambda i: v[i])
        out, i = [0.0] * len(v), 0
        while i < len(order):
            j = i
            while j + 1 < len(order) and v[order[j + 1]] == v[order[i]]:
                j += 1
            for k in range(i, j + 1):
                out[order[k]] = (i + j) / 2 + 1
            i = j + 1
        return out
    if len(xs) < 5 or len(set(xs)) < 2 or len(set(ys)) < 2:
        return None
    rx, ry = ranks(xs), ranks(ys)
    mx, my = statistics.fmean(rx), statistics.fmean(ry)
    sx, sy = math.sqrt(sum((a - mx) ** 2 for a in rx)), math.sqrt(sum((b - my) ** 2 for b in ry))
    return sum((a - mx) * (b - my) for a, b in zip(rx, ry)) / (sx * sy) if sx and sy else None


def _ic(label: str, pairs: list[tuple[float, float]]) -> dict[str, Any]:
    n = len(pairs)
    ic = _spearman([a for a, _ in pairs], [b for _, b in pairs]) if n else None
    p = None
    if ic is not None and n > 12 and abs(ic) < 1:
        p = round(math.erfc(abs(ic * math.sqrt((n - 2) / (1 - ic * ic))) / math.sqrt(2)), 3)      # a normal approximation; trades on the same day are correlated, so it is generous
    return {"label": label, "n": n, "ic": None if ic is None else round(ic, 3), "p_value": p}


def evaluate(ctx: dict[str, Any], regime_fn: Callable[[str], dict[str, Any]], top_n: int = TOP_N, draws: int = DRAWS) -> dict[str, Any]:
    rows = build_rows(ctx, regime_fn)
    if not rows:
        return {"top_n": top_n, "methods": [], "ic": [], "verdict": {"label": "too_few", "text": "No trades to rank."}, "trades": 0, "days": 0}
    days_all = sorted({r["day"] for r in rows})
    mid = rows[len(rows) // 2]["day"] if rows else None
    rnd = random.Random(20260101)
    methods = []
    for key, label in METHODS:
        in_pool, score = _pool_and_score(key)
        by_day: dict[str, list[dict[str, Any]]] = collections.defaultdict(list)
        for r in rows:
            if in_pool(r):
                by_day[r["day"]].append(r)
        picks: list[dict[str, Any]] = []
        for d in sorted(by_day):
            rs = sorted(by_day[d], key=lambda r: (-score(r), _tie(r)))
            picks += rs[:top_n]
        choice_days = [d for d, rs in by_day.items() if len(rs) > top_n]
        actual = (sum(r["r"] for r in picks) / len(picks)) if picks else None
        p = None
        if actual is not None and len(choice_days) >= 10:
            sizes = {d: min(top_n, len(rs)) for d, rs in by_day.items()}
            pools = {d: [r["r"] for r in rs] for d, rs in by_day.items()}
            hits = 0
            for _ in range(draws):
                tot = sum(sum(rnd.sample(pools[d], sizes[d])) if len(pools[d]) > sizes[d] else sum(pools[d]) for d in pools)
                hits += (tot / len(picks)) >= actual
            p = round((hits + 1) / (draws + 1), 3)
        methods.append({"key": key, "label": label, "pool_trades": sum(len(v) for v in by_day.values()), "days": len(by_day), "choice_days": len(choice_days),
                        "summary": _summ(picks), "first": _summ([r for r in picks if r["day"] < mid]), "second": _summ([r for r in picks if r["day"] >= mid]), "p_value": p})
    comp_pairs: dict[str, list[tuple[float, float]]] = collections.defaultdict(list)
    for r in rows:
        for k, v in r["comp"].items():
            if v is not None:
                comp_pairs[k].append((v, r["r"]))
    ic = [_ic("Rule score (3/4 or 4/4)", [(r["rule"], r["r"]) for r in rows]),
          _ic("Alpha overlay score (allowed setups)", [(r["alpha"], r["r"]) for r in rows if r["alpha"] is not None]),
          _ic("Confirmation score (all parts)", [(r["conf"], r["r"]) for r in rows])]
    names = {"price": "Price action part", "technicals": "Technicals part", "market": "Market part", "flow": "Daily-volume flow stand-in"}
    ic += [_ic(names[k], comp_pairs[k]) for k in ("price", "technicals", "market", "flow") if comp_pairs.get(k)]
    out = {"top_n": top_n, "trades": len(rows), "days": len(days_all), "methods": methods, "ic": ic, "flow_proxy_trades": sum(1 for r in rows if r["comp"].get("flow") is not None),
           "confirmed_share": round(100 * sum(1 for r in rows if r["confirmed"]) / len(rows))}
    out["verdict"] = _verdict({m["key"]: m for m in methods}, top_n)
    return out


def _verdict(m: dict[str, dict[str, Any]], top_n: int) -> dict[str, Any]:
    a, ac = m["alpha"], m["alpha_confirm"]
    if a["summary"]["n"] < SMALL or ac["summary"]["n"] < SMALL:
        return {"label": "too_few", "text": f"Only {a['summary']['n']} trades were picked by the overlay ranking: too few to judge. Test more stocks or a longer period."}
    if ac["choice_days"] < 15:
        return {"label": "too_few", "text": f"The ranking only had a real choice (more setups than picks) on {ac['choice_days']} days, so there is little for confirmation to do in this test. Test more stocks."}
    lift = (ac["summary"]["avg_r"] or 0) - (a["summary"]["avg_r"] or 0)
    halves = []
    for h in ("first", "second"):
        if a[h]["n"] >= 10 and ac[h]["n"] >= 10:
            halves.append((ac[h]["avg_r"] or 0) - (a[h]["avg_r"] or 0))
    stable = all(x > 0 for x in halves) if halves else None
    p = ac["p_value"]
    co = m["alpha_confirmed_only"]
    text = (f"Picking the top {top_n} setups a day, the alpha overlay ranking averaged {a['summary']['avg_r']:+.2f}R per trade; adding confirmation to the ranking averaged "
            f"{ac['summary']['avg_r']:+.2f}R ({lift:+.2f}R). ")
    if halves:
        text += f"In the first and second halves the difference was {halves[0]:+.2f}R and {halves[-1]:+.2f}R. "
    if p is not None:
        text += f"Chance check: random picks from the same pool would have matched the combined ranking {'under 1%' if p < 0.01 else str(round(p * 100)) + '%'} of the time" + (" (so it plausibly adds nothing beyond luck). " if p > P_BAR else " (so its choices beat chance at the 5% level). ")
    if co["summary"]["n"] >= 10:
        text += f"Taking only confirmed setups gave {co['summary']['avg_r']:+.2f}R over {co['summary']['n']} trades."
    label = "helped" if (lift >= 0.05 and stable is not False and p is not None and p <= P_BAR) else "did_not_help" if lift <= 0 else "mixed"
    return {"label": label, "text": text.strip(), "lift_r": round(lift, 3)}
