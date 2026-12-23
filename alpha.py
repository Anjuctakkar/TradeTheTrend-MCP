"""
Regime-aware alpha overlay for the rule-based long setups.

The plain rules (trend or support/resistance) say WHAT looks good in one stock. They know nothing about the market around it,
and trend setups are known to do much worse when the market is falling or swinging wildly. This overlay adds three things, all
with thresholds fixed in advance (nothing here is fitted to data, so there is nothing to over-fit; the lab in alpha_lab.py checks
whether it helps on your own stocks):

  1. MARKET REGIME (0 to 100, then risk-on / cautious / risk-off), from an equal-weight index of the scanned stocks. Each day's raw reading is
     then CONFIRMED: a downgrade applies at once, but an upgrade needs 3 days in a row of the better reading and moves one step at a time
     (risk-off to cautious to risk-on), so a sharp bear-market rally cannot jump the market straight to risk-on. A new risk-on deploys 80% for
     its first 5 days. And risk-on is capped at cautious while the index is 10% or more below its longer-term high (up to 250 days).
     India VIX (from NSE's get_market_mood), when available, replaces the index's own realised volatility as the "calm" input (its percentile
     over the past year), and a rally the VIX is not answering (index up 2%+ in 5 days, VIX down less than 3% over the week) is not trusted:
       trend 40   index above its 50-day average, 20-day above 50-day, 50-day rising, index above its 20-day
       breadth 30 share of stocks above their own 50-day (70%) and 20-day (30%) averages
       calm 20    the index's 20-day volatility against its own history (low percentile = calm)
       drawdown 10 distance from the 60-day high
     risk-off if the score is under 40, or the index is 8% or more below its 60-day high, or volatility is in its top 10% while the
     trend is down. risk-on if the score is 65 or more and volatility is not in its top 10%. Otherwise cautious.
  2. STOCK FILTERS using volatility and relative strength: a stock whose average daily range (ATR) is under 1% of its price
     (stop inside the noise, costs eat the move) or over 5.5% (stops hit by noise) is left out; in a cautious market a stock lagging the
     market over 3 months is left out; in a risk-off market only 4/4 setups that beat the market by 5+ points with ATR under 3.5% pass.
  3. RISK-BASED SIZING: each pick risks about the same amount (weight proportional to 1 / stop distance, capped), and the total
     deployed is scaled by the regime (risk-on 100%, cautious 60%, risk-off 30%); the rest stays in cash.

Ranking inside what passes: 40 points rule score, 30 relative strength vs the market (3 months), 15 volatility fit (ATR 1.5% to 3.5%),
15 regime score. Information only, not investment advice.
"""
import math
import os
import statistics
from typing import Any, Optional

MIN_PROXY_BARS = 60
CONFIRM_DAYS = int(os.getenv("ALPHA_CONFIRM_DAYS", "3"))   # days in a row an upgrade must hold (0 = switch at once, the original behaviour)
RAMP_DAYS = 5            # a new risk-on deploys RAMP_EXPOSURE until it is this many days old
RAMP_EXPOSURE = 0.8
USE_VIX = os.getenv("ALPHA_USE_VIX", "1").strip().lower() not in ("0", "false", "no", "off")   # use India VIX in the regime when it is available
VIX_RALLY_RET = 2.0       # index gain over 5 days (%) that the VIX should be answering
VIX_RALLY_CHG = -3.0      # the VIX's 1-week change (%) must be at or below this, else the rally is not confirmed
DD_CAP: Optional[float] = None if os.getenv("ALPHA_DD_CAP", "-10").strip().lower() in ("", "none", "off", "0") else float(os.getenv("ALPHA_DD_CAP", "-10"))   # risk-on is capped at cautious while the index is this far (%) below its longer-term high
LONG_LOOKBACK = 250
WINDOW = 20              # days of history the confirmation looks at
RANK = {"risk_off": 0, "cautious": 1, "risk_on": 2}
STATES = ("risk_off", "cautious", "risk_on")
RV_WINDOW = 20
MIN_ATR, MAX_ATR = 1.0, 5.5              # average daily range, % of price
SWEET_ATR = (1.5, 3.5)
RISK_OFF_MIN_RS, RISK_OFF_MAX_ATR = 5.0, 3.5
EXPOSURE = {"risk_on": 1.0, "cautious": 0.6, "risk_off": 0.3, "unknown": 1.0}
MAX_WEIGHT = 0.35
LABEL = {"risk_on": "Risk-on", "cautious": "Cautious", "risk_off": "Risk-off", "unknown": "Unknown"}


def _clamp(x: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, x))


def _mean(xs: list[float]) -> float:
    return sum(xs) / len(xs)


# ------------------------------------------------------------------ market
def proxy_index(rets: dict[str, dict[str, float]], min_share: float = 0.5) -> tuple[list[str], list[float]]:
    """Equal-weight index (starting at 100) from each stock's {date: daily return}. A date needs at least half the stocks."""
    by_date: dict[str, list[float]] = {}
    for r in rets.values():
        for d, v in r.items():
            by_date.setdefault(d, []).append(v)
    need = max(3, int(len(rets) * min_share))
    dates = sorted(d for d, v in by_date.items() if len(v) >= need)
    idx, level = [], 100.0
    for d in dates:
        level *= 1 + _mean(by_date[d])
        idx.append(level)
    return dates, idx


def _unknown(why: str) -> dict[str, Any]:
    return {"state": "unknown", "label": LABEL["unknown"], "score": None, "exposure": EXPOSURE["unknown"], "ret63": None, "reasons": [why]}


def regime_from_index(idx: list[float], above50: Optional[float] = None, above20: Optional[float] = None, vix: Optional[dict[str, Any]] = None) -> dict[str, Any]:
    """The market regime as of the last point of an index series. above50/above20: share (0 to 1) of stocks above their averages.
    vix: that day's India VIX {"level", "percentile" (0 to 100, over the past year), "chg_1w" (%)}; without it the index's own volatility is used."""
    if len(idx) < MIN_PROXY_BARS:
        return _unknown("Not enough stocks or history to judge the market regime.")
    ma20, ma50 = _mean(idx[-20:]), _mean(idx[-50:])
    ma50_before = _mean(idx[-60:-10])
    last = idx[-1]
    trend_pts = 15 * (last > ma50) + 10 * (ma20 > ma50) + 5 * (ma50 > ma50_before) + 10 * (last > ma20)
    b50 = 0.5 if above50 is None else above50
    b20 = b50 if above20 is None else above20
    breadth_pts = 30 * (0.7 * b50 + 0.3 * b20)
    daily = [idx[i] / idx[i - 1] - 1 for i in range(1, len(idx))]
    rolling = [statistics.pstdev(daily[i - RV_WINDOW + 1:i + 1]) * math.sqrt(252) * 100 for i in range(RV_WINDOW - 1, len(daily))]
    rv, rank = rolling[-1], 100 * sum(1 for v in rolling if v <= rolling[-1]) / len(rolling)
    vix_used = bool(vix) and vix.get("percentile") is not None
    if vix_used:
        rank = float(vix["percentile"])                      # India VIX's place in its own past year replaces the lagging realised-volatility rank
    ret5 = (last / idx[-6] - 1) * 100 if len(idx) >= 6 else None
    vix_confirms: Optional[bool] = None
    if vix_used and vix.get("chg_1w") is not None and ret5 is not None and ret5 >= VIX_RALLY_RET:
        vix_confirms = vix["chg_1w"] <= VIX_RALLY_CHG       # the index is rallying: has the VIX come down with it?
    calm_pts = 20 * (1 - rank / 100)
    dd = (last / max(idx[-60:]) - 1) * 100
    dd_long = (last / max(idx[-LONG_LOOKBACK:]) - 1) * 100
    dd_pts = 10 if dd > -3 else 5 if dd > -7 else 0
    score = round(trend_pts + breadth_pts + calm_pts + dd_pts)
    trend_down = last < ma50 and ma20 < ma50
    spike = rank >= 90
    if score < 40 or dd <= -8 or (spike and trend_down):
        state = "risk_off"
    elif score >= 65 and not spike and last > ma50 and vix_confirms is not False:
        state = "risk_on"
    else:
        state = "cautious"
    reasons = [f"The market index is {'above' if last > ma50 else 'below'} its 50-day average and the 20-day average is {'above' if ma20 > ma50 else 'below'} the 50-day.",
               f"{round(b50 * 100)}% of stocks are above their 50-day average.",
               (f"India VIX is {vix['level']:.1f}, higher than {rank:.0f}% of the days in the past year" + (f", and {'down' if vix['chg_1w'] < 0 else 'up'} {abs(vix['chg_1w']):.1f}% over the week." if vix.get("chg_1w") is not None else "."))
               if vix_used else f"Volatility is {rv:.0f}% a year, in the {'top' if rank >= 70 else 'middle' if rank >= 30 else 'bottom'} part of its own history ({rank:.0f}th percentile).",
               f"The index is {abs(dd):.1f}% {'below its 60-day high' if dd < -0.05 else 'at its 60-day high'}."]
    if vix_confirms is False:
        reasons.append(f"The index is up {ret5:.1f}% in 5 days but India VIX has not come down with it ({vix['chg_1w']:+.1f}% over the week), so the rally is not trusted yet.")
    r63 = (last / idx[-64] - 1) * 100 if len(idx) >= 64 else None
    return {"state": state, "label": LABEL[state], "score": score, "exposure": EXPOSURE[state], "trend_down": trend_down, "vol_spike": spike,
            "breadth50": round(b50 * 100), "breadth20": round(b20 * 100), "rv": round(rv, 1), "vol_rank": round(rank), "vol_source": "india_vix" if vix_used else "index", "vix_level": vix["level"] if vix_used else None,
            "vix_percentile": rank if vix_used else None, "vix_chg_1w": vix.get("chg_1w") if vix_used else None, "vix_confirms": vix_confirms, "drawdown": round(dd, 1), "dd_long": round(dd_long, 1),
            "ret63": None if r63 is None else round(r63, 2), "reasons": reasons}


def confirm(raws: list[dict[str, Any]], confirm_days: int = CONFIRM_DAYS, dd_cap: Optional[float] = DD_CAP) -> dict[str, Any]:
    """Today's regime after confirmation. raws: the raw regime for consecutive days, oldest first, the last one being today.
    Downgrades apply the same day. An upgrade needs confirm_days days in a row of the better reading and moves one step at a time;
    confirm_days=0 switches at once (the original behaviour). Risk-on is capped at cautious while far below the longer-term high (dd_cap).
    Adds raw_state, raw_days (how long the raw reading has held), state_age (days in the confirmed state) and the reasons for any hold-back."""
    today = dict(raws[-1])
    window = [r for r in raws[-WINDOW:] if r.get("state") in RANK]
    if today.get("state") not in RANK or not window:
        today.update(raw_state=today.get("state"), raw_days=0, state_age=0)
        return today
    raw_state = window[-1]["state"]
    raw_days = 1
    for r in reversed(window[:-1]):
        if r["state"] != raw_state:
            break
        raw_days += 1
    eff = min(RANK[r["state"]] for r in window[:5])            # start cautiously: the lowest reading of the window's first days
    streak, age = 0, 1
    capped_today = False
    for r in window:
        capped = dd_cap is not None and r.get("dd_long") is not None and r["dd_long"] <= dd_cap
        target = min(RANK[r["state"]], 1) if capped else RANK[r["state"]]
        if r is window[-1]:
            capped_today = capped and RANK[r["state"]] == 2
        if target < eff:
            eff, streak, age = target, 0, 1
        elif target > eff:
            streak += 1
            if streak >= confirm_days:
                eff = target if confirm_days == 0 else eff + 1
                streak, age = 0, 1
            else:
                age += 1
        else:
            streak, age = 0, age + 1
    state = STATES[eff]
    exposure = EXPOSURE[state]
    if state == "risk_on" and confirm_days > 0 and age < RAMP_DAYS:
        exposure = RAMP_EXPOSURE
    reasons = list(today.get("reasons", []))
    if state != raw_state:
        if capped_today and RANK[raw_state] == 2 and eff <= 1:
            reasons.insert(0, f"The raw reading is Risk-on, but the index is still {abs(window[-1]['dd_long']):.0f}% below its longer-term high, so Risk-on is capped at Cautious.")
        elif RANK[raw_state] > eff:
            reasons.insert(0, f"The raw reading is {LABEL[raw_state]} (for {raw_days} day{'s' if raw_days != 1 else ''}), but an upgrade needs {confirm_days} days in a row and moves one step at a time, so the market is treated as {LABEL[state]}.")
    today.update(state=state, label=LABEL[state], exposure=exposure, raw_state=raw_state, raw_days=raw_days, state_age=age, reasons=reasons)
    return today


def regime_confirmed(idx: list[float], b50: list[Optional[float]], b20: list[Optional[float]], confirm_days: int = CONFIRM_DAYS, dd_cap: Optional[float] = DD_CAP,
                     raw_cache: Optional[dict[int, dict[str, Any]]] = None, vix: Optional[list[Optional[dict[str, Any]]]] = None) -> dict[str, Any]:
    """The confirmed regime as of the last point of the index. b50/b20 hold the share of stocks above their averages on each day (None where unknown)."""
    cache = raw_cache if raw_cache is not None else {}
    n = len(idx)
    raws = []
    for k in range(max(MIN_PROXY_BARS - 1, n - WINDOW), n):
        if k not in cache:
            cache[k] = regime_from_index(idx[:k + 1], b50[k], b20[k], vix[k] if vix else None)
        raws.append(cache[k])
    if not raws:
        return regime_from_index(idx, b50[-1] if b50 else None, b20[-1] if b20 else None, vix[-1] if vix else None)
    return confirm(raws, confirm_days, dd_cap)


def market_regime(rets: dict[str, dict[str, float]], above50: Optional[float] = None, above20: Optional[float] = None,
                  breadth: Optional[dict[str, tuple[Optional[float], Optional[float]]]] = None, confirm_days: int = CONFIRM_DAYS, dd_cap: Optional[float] = DD_CAP,
                  vix_by_date: Optional[dict[str, dict[str, Any]]] = None) -> dict[str, Any]:
    """The market regime from stocks' daily returns. With breadth ({date: (share above 50-day, share above 20-day)} for recent days) the reading is
    confirmed (see confirm); without it, only today's raw reading is given."""
    dates, idx = proxy_index(rets)
    vix = [vix_by_date.get(d) for d in dates] if vix_by_date and USE_VIX else None      # India VIX by day, aligned to the index (None where unknown)
    if breadth and len(idx) >= MIN_PROXY_BARS:
        b50 = [(breadth.get(d) or (None, None))[0] for d in dates]
        b20 = [(breadth.get(d) or (None, None))[1] for d in dates]
        if above50 is not None:
            b50[-1] = above50
        if above20 is not None:
            b20[-1] = above20
        out = regime_confirmed(idx, b50, b20, confirm_days, dd_cap, None, vix)
    else:
        out = regime_from_index(idx, above50, above20, vix[-1] if vix else None)
    out.update(bars=len(idx), stocks=len(rets), as_of=dates[-1] if dates else None)
    return out


# ------------------------------------------------------------------ stock
def stock_metrics(prep: dict[str, list]) -> dict[str, Any]:
    """Volatility and momentum from prepared bars (backtest.prepare): ATR% (14-day average true range / price), 20-day volatility, 3-month return."""
    c, h, l = prep["c"], prep["h"], prep["l"]
    n = len(c)
    out: dict[str, Any] = {"atr_pct": None, "rv20": None, "ret63": None}
    if n >= 15 and c[-1]:
        tr = [max(h[i] - l[i], abs(h[i] - c[i - 1]), abs(l[i] - c[i - 1])) for i in range(n - 14, n)]
        out["atr_pct"] = round(_mean(tr) / c[-1] * 100, 2)
    if n >= 21:
        rets = [c[i] / c[i - 1] - 1 for i in range(n - 20, n) if c[i - 1]]
        if len(rets) > 5:
            out["rv20"] = round(statistics.pstdev(rets) * math.sqrt(252) * 100, 1)
    if n >= 64 and c[-64]:
        out["ret63"] = round((c[-1] / c[-64] - 1) * 100, 2)
    return out


def apply(longs: list[dict[str, Any]], market: Optional[dict[str, Any]]) -> tuple[list[dict[str, Any]], list[dict[str, str]]]:
    """Gate and score setups. Each kept setup gets an 'alpha' dict; the rest come back with the reason they were left out."""
    state = (market or {}).get("state", "unknown")
    mret = (market or {}).get("ret63")
    reg_part = ((market or {}).get("score") or 50) / 100
    kept: list[dict[str, Any]] = []
    denied: list[dict[str, str]] = []
    for c in longs:
        m = c.get("metrics") or {}
        atr, r63 = m.get("atr_pct"), m.get("ret63")
        rs = None if r63 is None or mret is None else round(r63 - mret, 1)
        pts = int(str(c.get("score") or "0")[0])
        why = None
        if atr is not None and atr < MIN_ATR:
            why = f"too quiet (average daily range {atr:.1f}% of price): the stop would sit inside normal noise and costs would eat the move"
        elif atr is not None and atr > MAX_ATR:
            why = f"too volatile (average daily range {atr:.1f}% of price): normal swings would hit the stop"
        elif state == "risk_off":
            if pts < 4:
                why = "the market is risk-off, so only 4/4 setups are allowed"
            elif rs is None or rs < RISK_OFF_MIN_RS:
                why = f"the market is risk-off, so a stock must beat it by {RISK_OFF_MIN_RS:g}+ points over 3 months (this one: {rs if rs is not None else 'unknown'})"
            elif atr is not None and atr > RISK_OFF_MAX_ATR:
                why = f"the market is risk-off, so only calmer stocks (daily range under {RISK_OFF_MAX_ATR:g}%) are allowed"
        elif state == "cautious" and rs is not None and rs < 0:
            why = f"the market is cautious and this stock is lagging it by {abs(rs):g} points over 3 months"
        if why:
            denied.append({"symbol": c["symbol"], "reason": why})
            continue
        fit = 1.0 if atr is None or SWEET_ATR[0] <= atr <= SWEET_ATR[1] else 0.6
        rs_part = 0.5 if rs is None else _clamp((rs + 10) / 30, 0, 1)
        c["alpha"] = {"score": round(40 * pts / 4 + 30 * rs_part + 15 * fit + 15 * reg_part, 1), "rs63": rs, "atr_pct": atr, "ret63": r63, "state": state,
                      "size_mult": 1.0 if state in ("risk_on", "unknown") else 0.6 if state == "cautious" else 0.3}
        kept.append(c)
    return kept, denied


def _cap(w: dict[str, float], cap: float) -> dict[str, float]:
    w = dict(w)
    for _ in range(len(w)):
        over = [k for k, v in w.items() if v > cap + 1e-12]
        if not over:
            break
        excess = sum(w[k] - cap for k in over)
        for k in over:
            w[k] = cap
        free = [k for k in w if k not in over and w[k] < cap - 1e-12]
        tot = sum(w[k] for k in free)
        if not free or tot == 0:
            break
        for k in free:
            w[k] += excess * w[k] / tot
    return w


def risk_weights(raw: dict[str, float], max_weight: float = MAX_WEIGHT) -> dict[str, float]:
    """Normalise raw risk-based weights (size multiplier / stop distance) to sum to 1 and cap each at max_weight (never below an equal share)."""
    tot = sum(raw.values())
    if not raw or tot <= 0:
        return {}
    return _cap({k: v / tot for k, v in raw.items()}, max(max_weight, 1 / len(raw)))


def allocate(items: list[dict[str, Any]], market: Optional[dict[str, Any]], max_weight_pct: float = MAX_WEIGHT * 100) -> tuple[dict[str, dict[str, Any]], float]:
    """Capital split for a set of analysed stocks under the overlay. items: [{"symbol", "buy" (price you would pay), "stop_loss", "allowed" (bool: a LONG
    setup the overlay lets through), "size_mult", "why_not"}]. Only allowed setups get capital, in proportion to size multiplier / stop distance (each risks about
    the same), capped per stock, and the total is scaled by the regime's exposure; the rest is cash. Returns ({symbol: {"weight", "basis"}}, unallocated fraction)."""
    exposure = (market or {}).get("exposure", 1.0)
    raw: dict[str, float] = {}
    for it in items:
        if it.get("allowed") and it.get("buy") and it.get("stop_loss") is not None:
            dist = (it["buy"] - it["stop_loss"]) / it["buy"]
            raw[it["symbol"]] = it.get("size_mult", 1.0) / (dist if dist > 0.005 else 0.05)
    w = risk_weights(raw, max_weight_pct / 100)
    out: dict[str, dict[str, Any]] = {}
    for it in items:
        s = it["symbol"]
        if s in w:
            out[s] = {"weight": w[s] * exposure, "basis": f"allowed by the overlay; sized to risk about the same as the others; {round(exposure * 100)}% of capital deployed in a {LABEL.get((market or {}).get('state', 'unknown'), 'unknown').lower()} market"}
        else:
            out[s] = {"weight": 0.0, "basis": "left out by the overlay: " + (it.get("why_not") or "no LONG setup")}
    return out, max(0.0, 1.0 - sum(v["weight"] for v in out.values()))


def size_positions(picks: list[dict[str, Any]], budget: float, market: Optional[dict[str, Any]]) -> dict[str, Any]:
    """Risk-based split with whole shares. Weight is proportional to 1 / stop distance, so a wide stop gets a smaller position and each pick
    risks about the same; the total deployed is budget x the regime's exposure, and the rest is cash. Fills quantity, invested, weight_pct
    and the rupees that would be lost at the stop on each pick."""
    exposure = (market or {}).get("exposure", 1.0)
    if not picks:
        return {"exposure": exposure, "deployable": round(budget * exposure, 2), "invested": 0.0, "cash_reserved": round(budget, 2), "total_risk": 0.0, "total_risk_pct": 0.0}
    raw: dict[str, float] = {}
    price: dict[str, float] = {}
    for p in picks:
        buy = p.get("cmp") or p["entry"]
        price[p["symbol"]] = buy
        dist = (buy - p["stop_loss"]) / buy if buy else 0.0
        raw[p["symbol"]] = (p.get("alpha") or {}).get("size_mult", 1.0) / (dist if dist > 0.005 else 0.05)
    w = risk_weights(raw)
    deployable = budget * exposure
    invested = risk = 0.0
    for p in picks:
        buy = price[p["symbol"]]
        qty = int((w[p["symbol"]] * deployable) // buy) if buy else 0
        p["quantity"], p["invested"] = qty, round(qty * buy, 2)
        p["weight_pct"] = round(w[p["symbol"]] * 100, 1)
        p["risk_amount"] = round(qty * max(0.0, buy - p["stop_loss"]), 2)
        invested += p["invested"]
        risk += p["risk_amount"]
    return {"exposure": exposure, "deployable": round(deployable, 2), "invested": round(invested, 2), "cash_reserved": round(budget - invested, 2),
            "total_risk": round(risk, 2), "total_risk_pct": round(risk / budget * 100, 2) if budget else 0.0}
