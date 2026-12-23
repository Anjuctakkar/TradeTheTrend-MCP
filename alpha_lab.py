"""
Alpha lab: does the regime and volatility overlay (alpha.py) actually help? It does not assume so. It replays the plain rules on each
stock's history (backtest.run), then asks of EVERY trade what the overlay would have said on the day it was entered, using only data up
to that day: the market regime (from an equal-weight index of the tested stocks and their breadth), the stock's volatility and its
3-month strength against that index. Trades the overlay would have skipped are set aside, the rest are weighted by the regime's size
(100% / 60% / 30%), and the two sets are compared:

  * all trades vs overlay trades: win rate, average return, average R (return divided by the stop distance, so trades with wide and tight
    stops are comparable), profit factor, and the worst run of losses (drawdown in R)
  * the plain rules' trades split by the regime they were entered in: this is the real test of whether the market matters. If trades
    entered in risk-off and cautious markets are no worse than those in risk-on markets, a regime filter has nothing to offer on this data.
  * the same comparison for the first and second half of the period, to see whether any gain is stable
Nothing here is fitted: the thresholds are fixed in alpha.py. Even so, a good-looking result on past data of today's liquid stocks is
not a promise: see the caveats it returns.
"""
import collections
import datetime as dt
import random
from typing import Any, Optional

import alpha
import backtest
import confirm
import rank_lab
import sr_model
import technical

MIN_BARS = 80
SMALL = 30
P_BAR = 0.05        # a 'helped' verdict needs the overlay's choices to beat a random filter at this level


def _returns(dates: list[str], closes: list[float]) -> dict[str, float]:
    return {dates[i][:10]: closes[i] / closes[i - 1] - 1 for i in range(1, len(closes)) if closes[i - 1]}


def _summ(rows: list[dict[str, Any]], weighted: bool = False) -> dict[str, Any]:
    if not rows:
        return {"n": 0, "win_rate": None, "avg_return_pct": None, "avg_r": None, "profit_factor": None, "total_r": None, "max_drawdown_r": None, "worst_pct": None}
    w = [r["size_mult"] if weighted else 1.0 for r in rows]
    tw = sum(w)
    gain = sum(wi * r["ret_pct"] for wi, r in zip(w, rows) if r["ret_pct"] > 0)
    loss = -sum(wi * r["ret_pct"] for wi, r in zip(w, rows) if r["ret_pct"] <= 0)
    cum = peak = dd = 0.0
    for wi, r in sorted(zip(w, rows), key=lambda x: x[1]["exit_date"]):
        cum += wi * r["r"]
        peak = max(peak, cum)
        dd = max(dd, peak - cum)
    return {"n": len(rows), "win_rate": round(100 * sum(1 for r in rows if r["ret_pct"] > 0) / len(rows), 1),
            "avg_return_pct": round(sum(wi * r["ret_pct"] for wi, r in zip(w, rows)) / tw, 2), "avg_r": round(sum(wi * r["r"] for wi, r in zip(w, rows)) / tw, 3),
            "profit_factor": round(gain / loss, 2) if loss > 0 else None, "total_r": round(sum(wi * r["r"] for wi, r in zip(w, rows)), 1),
            "max_drawdown_r": round(dd, 1), "worst_pct": round(min(r["ret_pct"] for r in rows), 2)}


def _perm_p(rows: list[dict[str, Any]], draws: int = 2000) -> Optional[float]:
    """If the overlay's choice of which trades to keep were no better than luck, how often would keeping the same NUMBER of trades at random
    give an average R at least as good? A small value (0.05 or less) says the overlay's choices beat chance; a large one says a random
    filter would have done as well. Trades entered on the same day move together (the market drives them), so the shuffle works on whole
    DAYS, not single trades: that keeps the clustering and is much harder to pass than a trade-by-trade shuffle, which flatters the overlay.
    Fixed seed, so the same data always gives the same answer."""
    k = sum(1 for r in rows if r["allowed"])
    if k < 10 or k >= len(rows):
        return None
    by_day: dict[str, list[float]] = collections.defaultdict(list)
    for r in rows:
        by_day[r["entry_date"]].append(r["r"])
    days = list(by_day)
    actual = sum(r["r"] for r in rows if r["allowed"]) / k
    rnd = random.Random(12345)
    hits = 0
    for _ in range(draws):
        rnd.shuffle(days)
        chosen: list[float] = []
        for d in days:
            if len(chosen) >= k:
                break
            chosen += by_day[d]
        hits += sum(chosen[:k]) / k >= actual
    return round((hits + 1) / (draws + 1), 3)


def _reason_key(why: str) -> str:
    return ("too quiet" if why.startswith("too quiet") else "too volatile" if why.startswith("too volatile")
            else "risk-off rules" if "risk-off" in why else "cautious: lagging the market")


VARIANTS = (                # fixed in advance: what to confirm, whether to cap risk-on far below the longer-term high, and whether to use India VIX
    ("instant", "Switch at once (original)", 0, None, False),
    ("confirm3_nocap", "3-day confirmation", 3, None, False),
    ("confirm3", "3-day confirmation + 10% cap", 3, -10.0, False),
    ("confirm3_vix", "3-day confirmation + 10% cap + India VIX", 3, -10.0, True),
    ("confirm5", "5-day confirmation + 10% cap", 5, -10.0, False),
)
DEFAULT_VARIANT = "confirm3"


def _prepare(histories: dict[str, list[dict[str, Any]]], max_hold: int, cost_pct: float, model: str, vix_by_date: Optional[dict[str, dict[str, Any]]] = None) -> dict[str, Any]:
    """Everything that does not depend on the overlay's settings: bars, the market index, breadth by day, and every trade the plain rules would have taken."""
    preps: dict[str, dict[str, list]] = {}
    for sym, recs in histories.items():
        p = backtest.prepare(recs)
        if len(p["c"]) >= MIN_BARS:
            preps[sym] = p
    if len(preps) < 5:
        raise ValueError(f"Only {len(preps)} stocks have enough history ({MIN_BARS}+ days). The lab needs at least 5, and works best with 30 or more.")
    rets = {s: _returns(p["dates"], p["c"]) for s, p in preps.items()}
    dates, idx = alpha.proxy_index(rets)
    pos = {d: k for k, d in enumerate(dates)}
    flags: dict[str, list[list[bool]]] = collections.defaultdict(lambda: [[], []])      # date -> [above50 flags, above20 flags]
    for p in preps.values():
        s50, s20 = technical.sma(p["c"], 50), technical.sma(p["c"], 20)
        for i, d in enumerate(p["dates"]):
            if s50[i] is not None:
                flags[d[:10]][0].append(p["c"][i] > s50[i])
            if s20[i] is not None:
                flags[d[:10]][1].append(p["c"][i] > s20[i])
    vix = [vix_by_date.get(d) for d in dates] if vix_by_date else None                 # India VIX by day (None where NSE gave nothing)
    tested = dates[alpha.MIN_PROXY_BARS - 1:]
    vix_cov = (sum(1 for d in tested if vix_by_date.get(d)) / len(tested)) if vix_by_date and tested else 0.0
    b50 = [(sum(flags[d][0]) / len(flags[d][0])) if flags.get(d) and flags[d][0] else None for d in dates]
    b20 = [(sum(flags[d][1]) / len(flags[d][1])) if flags.get(d) and flags[d][1] else None for d in dates]
    trades: list[dict[str, Any]] = []
    for sym, p in preps.items():
        try:
            bt = backtest.run(histories[sym], max_hold, cost_pct, signal_fn=sr_model.signal_from_prepared if model == "sr" else None)
        except ValueError:
            continue
        at = {d[:10]: i for i, d in enumerate(p["dates"])}
        ind = confirm.indicators(p) if bt["trades"] else None
        for t in bt["trades"]:
            i = at.get(t["entry_date"][:10])
            stop_pct = (t["entry"] - t["stop"]) / t["entry"] * 100 if t["entry"] else 0
            if t["reason"] == "open" or i is None or stop_pct <= 0:
                continue
            trades.append({"symbol": sym, "entry_date": t["entry_date"][:10], "exit_date": t["exit_date"][:10], "ret_pct": t["ret_pct"], "r": round(t["ret_pct"] / stop_pct, 3),
                           "score": t["score"], "reason": t["reason"],
                           "metrics": alpha.stock_metrics({"c": p["c"][:i + 1], "h": p["h"][:i + 1], "l": p["l"][:i + 1]}), "conf_in": confirm.inputs(p, ind, i)})
    trades.sort(key=lambda r: r["entry_date"])
    return {"preps": len(preps), "dates": dates, "idx": idx, "pos": pos, "b50": b50, "b20": b20, "trades": trades, "raw": {}, "max_hold": max_hold, "cost_pct": cost_pct, "model": model,
            "vix": vix if vix_cov >= 0.8 else None, "vix_coverage": round(100 * vix_cov), "vix_requested": vix_by_date is not None}


def _regime_at(ctx: dict[str, Any], d: str, confirm_days: int, dd_cap: Optional[float], use_vix: bool = False) -> dict[str, Any]:
    """The regime as of day d, using only the index and breadth up to d."""
    k = ctx["pos"].get(d)
    if k is None:
        return alpha._unknown("No market data for this date.")
    raws = []
    vx = ctx["vix"] if use_vix else None
    for j in range(max(alpha.MIN_PROXY_BARS - 1, k - alpha.WINDOW + 1), k + 1):
        if (j, bool(vx)) not in ctx["raw"]:
            ctx["raw"][(j, bool(vx))] = alpha.regime_from_index(ctx["idx"][:j + 1], ctx["b50"][j], ctx["b20"][j], vx[j] if vx else None)
        raws.append(ctx["raw"][(j, bool(vx))])
    return alpha.confirm(raws, confirm_days, dd_cap) if raws else alpha._unknown("Not enough history.")


def _evaluate(ctx: dict[str, Any], confirm_days: int, dd_cap: Optional[float], use_vix: bool = False) -> list[dict[str, Any]]:
    """Every trade with what the overlay (with these settings) would have said on its entry day."""
    cache: dict[str, dict[str, Any]] = {}
    rows = []
    for t in ctx["trades"]:
        reg = cache.get(t["entry_date"])
        if reg is None:
            reg = cache[t["entry_date"]] = _regime_at(ctx, t["entry_date"], confirm_days, dd_cap, use_vix)
        kept, denied = alpha.apply([{"symbol": t["symbol"], "score": t["score"], "metrics": t["metrics"]}], reg)
        rows.append({"symbol": t["symbol"], "entry_date": t["entry_date"], "exit_date": t["exit_date"], "ret_pct": t["ret_pct"], "r": t["r"], "state": reg["state"],
                     "raw_state": reg.get("raw_state", reg["state"]), "raw_days": reg.get("raw_days", 0), "allowed": bool(kept),
                     "size_mult": (reg["exposure"] if reg["state"] == "risk_on" and kept and reg["exposure"] < 1 else kept[0]["alpha"]["size_mult"]) if kept else 0.0,
                     "why_not": denied[0]["reason"] if denied else None, "reason": t["reason"]})
    return rows


def _age_table(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The plain rules' trades entered while the RAW reading was risk-on, by how many days that reading had held (before any confirmation).
    If the first days are worse than later ones, a rally needs confirming; if not, waiting only costs good trades."""
    out = []
    for label, lo, hi in (("1 to 2 days", 1, 2), ("3 to 5 days", 3, 5), ("6 days or more", 6, 10 ** 6)):
        sub = [r for r in rows if r["raw_state"] == "risk_on" and lo <= r["raw_days"] <= hi]
        out.append({"label": label, **_summ(sub)})
    return out


def _variants(ctx: dict[str, Any], mid: Optional[str]) -> dict[str, Any]:
    out = []
    for key, label, cd, cap, use_vix in VARIANTS:
        if use_vix and not ctx["vix"]:
            continue                                            # no usable India VIX history: that version cannot be tested
        rows = _evaluate(ctx, cd, cap, use_vix)
        taken = [r for r in rows if r["allowed"]]
        halves = {h: _summ([r for r in taken if (r["entry_date"] < mid) == (h == "first")], True) for h in ("first", "second")} if mid else {}
        out.append({"key": key, "label": label, "confirm_days": cd, "dd_cap": cap, "use_vix": use_vix, "overlay": _summ(taken, True), **halves})
    cands = [v for v in out if v.get("first") and v["first"]["n"] >= 10]
    sel = None
    if cands:
        best = max(cands, key=lambda v: v["first"]["avg_r"] if v["first"]["avg_r"] is not None else -9)
        inst = next(v for v in out if v["key"] == "instant")
        sec, isec = best.get("second", {}), inst.get("second", {})
        sel = {"key": best["key"], "label": best["label"], "first_half_avg_r": best["first"]["avg_r"], "second_half_avg_r": sec.get("avg_r"),
               "instant_second_half_avg_r": isec.get("avg_r"),
               "confirmed_on_second_half": bool(sec.get("n", 0) >= 5 and isec.get("n", 0) >= 5 and best["key"] != "instant" and (sec["avg_r"] or 0) > (isec["avg_r"] or 0))}
    return {"list": out, "selected": sel}


def run(histories: dict[str, list[dict[str, Any]]], max_hold: int = 20, cost_pct: float = 0.2, model: str = "trend", keep_rows: bool = False,
        vix_by_date: Optional[dict[str, dict[str, Any]]] = None, ranking: bool = False) -> dict[str, Any]:
    """histories: {symbol: split/bonus-adjusted daily records}. Returns the comparison described in the module docstring.
    ranking=True also runs the ranking backtest for confirmation (rank_lab.py)."""
    ctx = _prepare(histories, max_hold, cost_pct, model, vix_by_date)
    default = ("live", "The current setting", alpha.CONFIRM_DAYS, alpha.DD_CAP, bool(ctx["vix"]) and alpha.USE_VIX)      # the headline uses whatever the live Suggest stocks uses
    rows = _evaluate(ctx, default[2], default[3], default[4])
    dates = ctx["dates"]

    taken = [r for r in rows if r["allowed"]]
    by_regime = {}
    for st in ("risk_on", "cautious", "risk_off", "unknown"):
        sub = [r for r in rows if r["state"] == st]
        if sub:
            by_regime[st] = _summ(sub)
    skipped_why = collections.Counter(_reason_key(r["why_not"]) for r in rows if not r["allowed"])
    mid = rows[len(rows) // 2]["entry_date"] if rows else None
    halves = {"first": {"baseline": _summ([r for r in rows if r["entry_date"] < mid]), "overlay": _summ([r for r in taken if r["entry_date"] < mid], True)},
              "second": {"baseline": _summ([r for r in rows if r["entry_date"] >= mid]), "overlay": _summ([r for r in taken if r["entry_date"] >= mid], True)}} if mid else None
    base, over = _summ(rows), _summ(taken, True)
    days = collections.Counter(_regime_at(ctx, d, default[2], default[3], default[4])["state"] for d in dates[alpha.MIN_PROXY_BARS - 1:])
    total_days = sum(days.values()) or 1
    p_value = _perm_p(rows)
    verdict = _verdict(base, over, by_regime, halves, p_value)
    out = {"params": {"max_hold": max_hold, "cost_pct": cost_pct, "model": model, "confirm_days": default[2], "dd_cap": default[3], "use_vix": default[4]}, "stocks": ctx["preps"], "trades": len(rows),
           "baseline": base, "overlay": over, "by_regime": by_regime, "skipped_because": dict(skipped_why), "skipped": len(rows) - len(taken), "halves": halves, "p_value": p_value,
           "days_by_regime": {k: round(100 * v / total_days) for k, v in days.items()}, "period": [dates[0], dates[-1]] if dates else None,
           "by_age": _age_table(rows), "variants": _variants(ctx, mid), "live_setting": {"confirm_days": alpha.CONFIRM_DAYS, "dd_cap": alpha.DD_CAP, "use_vix": default[4]},
           "vix": {"requested": ctx["vix_requested"], "coverage_pct": ctx["vix_coverage"], "used": bool(ctx["vix"])},
           "regime_now": _regime_at(ctx, dates[-1], default[2], default[3], default[4]) if dates else None, "verdict": verdict,
           "caveats": ["The tested stocks are today's liquid names, so stocks that fell out of favour (or were delisted) are missing: results look better than a live run would.",
                       "Trades on the same days are correlated, so the number of independent results is smaller than the trade count.",
                       "The market index is built from the tested stocks themselves, not from NSE's official index.",
                       "The overlay's thresholds were fixed beforehand, not tuned to this data; do not tune them to this result either, or the test stops meaning anything.",
                       "Several versions of the overlay are compared. Choosing the best of several on the same data flatters it, which is why the choice is made on the first half only and then checked on the second half.",
                       "A better past result is not a promise. Judge it on a period the overlay has not seen: watch it live on the Evaluation tab before relying on it."]}
    out["ranking"] = rank_lab.evaluate(ctx, lambda d: _regime_at(ctx, d, default[2], default[3], default[4])) if ranking else None
    if keep_rows:
        out["rows"] = rows
    return out


def _verdict(base: dict, over: dict, by_regime: dict, halves: Optional[dict], p_value: Optional[float] = None) -> dict[str, Any]:
    if base["n"] < SMALL:
        return {"label": "too_few", "text": f"Only {base['n']} closed trades: too few to judge. Test more stocks or a longer period (aim for 100+ trades)."}
    if over["n"] < 10:
        return {"label": "too_few", "text": f"The overlay kept only {over['n']} of {base['n']} trades, too few to compare."}
    better_r = (over["avg_r"] or 0) > (base["avg_r"] or 0)
    better_pf = (over["profit_factor"] or 0) >= (base["profit_factor"] or 0)
    stable = None
    if halves:
        ok = []
        for h in ("first", "second"):
            b, o = halves[h]["baseline"], halves[h]["overlay"]
            if b["n"] >= 10 and o["n"] >= 5:
                ok.append((o["avg_r"] or 0) >= (b["avg_r"] or 0))
        stable = all(ok) if ok else None
    risk = by_regime.get("risk_on"), [by_regime[k] for k in ("cautious", "risk_off") if k in by_regime]
    matters = bool(risk[0] and risk[1] and (risk[0]["avg_r"] or 0) > sum((x["avg_r"] or 0) * x["n"] for x in risk[1]) / max(1, sum(x["n"] for x in risk[1])))
    parts = [f"Average result per trade went from {base['avg_r']:+.2f}R to {over['avg_r']:+.2f}R and the profit factor from {base['profit_factor']} to {over['profit_factor']}, "
             f"keeping {over['n']} of {base['n']} trades. The worst run of losses went from {base['max_drawdown_r']}R to {over['max_drawdown_r']}R (the overlay also deploys less money)."]
    parts.append("Trades entered in cautious or risk-off markets were worse than those in risk-on markets, so the market does matter on this data." if matters
                 else "Trades entered in cautious or risk-off markets were NOT worse than those in risk-on markets on this data, so a regime filter has little to offer here.")
    if stable is False:
        parts.append("The improvement does not hold in both halves of the period, so treat it as unproven.")
    elif stable:
        parts.append("The improvement holds in both halves of the period.")
    if p_value is not None:
        parts.append(f"Chance check: keeping the same number of trades, picked at random by whole days, would have matched this result {round(p_value * 100)}% of the time" + (" (so it is plausibly luck)." if p_value > P_BAR else " (so the overlay's choices beat chance at the 5% level; even so, a result like this still arises by luck about 1 time in 20)."))
    if better_r and better_pf and stable is not False and matters and p_value is not None and p_value <= P_BAR:
        label = "helped"
    elif not better_r and not better_pf:
        label = "did_not_help"
    else:
        label = "mixed"
    return {"label": label, "text": " ".join(parts)}
