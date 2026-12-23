"""
The current move in a stock: price action, live technicals, order flow and the market backdrop, scored together.

Each part gives a reading from -1 (down) to +1 (up), with its reasons; they are combined with fixed weights (nothing here is fitted to data):

  price action 30%   today's change against the stock's normal daily range (ATR), where the price sits in today's range, and whether it has broken
                     yesterday's high or low
  technicals   25%   the daily indicators with today's live price as the newest bar: 20-day vs 50-day average, price vs the 20-day, MACD vs its
                     signal line, RSI (a stretched RSI above 75 or below 25 is damped)
  order flow   25%   the estimated buying/selling volume, touch pressure and book imbalance from flow.py. If there is not enough flow data yet
                     this part is left out and the others are re-weighted, and the answer says so
  market       20%   the regime from the scan (risk-on / cautious / risk-off), the live move of the Nifty (via the NIFTYBEES ETF), and how the stock
                     is doing against it

The label is "up move" at +0.25 or more and "down move" at -0.25 or less (strong from 0.5). It also reports how many parts agree and, more
usefully, where they DISAGREE: a rise on selling flow, a move against the market, or technicals that point the other way. This describes what
is happening now; it is not a forecast and not a recommendation to trade.
"""
from typing import Any, Optional

WEIGHTS = {"price": 0.30, "technicals": 0.25, "flow": 0.25, "market": 0.20}
NAMES = {"price": "Price action", "technicals": "Technicals", "flow": "Order flow", "market": "Market"}
MOVE_AT, STRONG_AT, AGREE_AT, CONFLICT_AT = 0.25, 0.50, 0.15, 0.30


def _clip(x: float, lo: float = -1.0, hi: float = 1.0) -> float:
    return max(lo, min(hi, x))


def _f(v: Any) -> Optional[float]:
    try:
        return None if v is None or isinstance(v, bool) else float(v)
    except (TypeError, ValueError):
        return None


def price_component(q: dict[str, Any], tech: dict[str, Any]) -> tuple[Optional[float], list[str]]:
    ltp, prev = _f(q.get("ltp")), _f(q.get("prev_close"))
    chg = _f(q.get("pct_change"))
    if chg is None and ltp and prev:
        chg = (ltp / prev - 1) * 100
    if ltp is None or chg is None:
        return None, ["No price change available."]
    atr = _f(tech.get("atr_pct")) or 2.0
    a = _clip((chg / atr) / 1.5)                                   # 1.5 normal daily ranges in a day saturates the reading
    notes = [f"{'Up' if chg >= 0 else 'Down'} {abs(chg):.2f}% today, {abs(chg) / atr:.1f}x its normal daily range ({atr:.1f}%)."]
    hi, lo = _f(q.get("high")), _f(q.get("low"))
    loc, brk = 0.0, 0.0
    if hi and lo and hi > lo:
        width_pct = (hi - lo) / ltp * 100
        loc = (2 * (ltp - lo) / (hi - lo) - 1) * min(1.0, width_pct / (0.5 * atr))    # a tiny range early in the day says little
        notes.append(f"Trading in the {'upper' if loc > 0.2 else 'lower' if loc < -0.2 else 'middle'} part of today's range ({(ltp - lo) / (hi - lo) * 100:.0f}% of the way up).")
    ph, pl = _f(tech.get("prev_high")), _f(tech.get("prev_low"))
    if ph and ltp > ph:
        brk = 1.0
        notes.append(f"Above yesterday's high (₹{ph:g}).")
    elif pl and ltp < pl:
        brk = -1.0
        notes.append(f"Below yesterday's low (₹{pl:g}).")
    return round(0.5 * a + 0.3 * loc + 0.2 * brk, 3), notes


def technical_component(tech: dict[str, Any], ltp: Optional[float]) -> tuple[Optional[float], list[str]]:
    parts: list[float] = []
    notes: list[str] = []
    s20, s50 = _f(tech.get("sma20")), _f(tech.get("sma50"))
    if s20 is not None and s50 is not None:
        parts.append(1.0 if s20 > s50 else -1.0)
        notes.append(f"20-day average {'above' if s20 > s50 else 'below'} the 50-day.")
    if ltp is not None and s20 is not None:
        parts.append(1.0 if ltp > s20 else -1.0)
        notes.append(f"Price {'above' if ltp > s20 else 'below'} the 20-day average (₹{s20:.2f}).")
    m, ms = _f(tech.get("macd")), _f(tech.get("macd_signal"))
    if m is not None and ms is not None:
        parts.append(1.0 if m > ms else -1.0)
        notes.append(f"MACD {'above' if m > ms else 'below'} its signal line.")
    r = _f(tech.get("rsi"))
    if r is not None:
        v = _clip((r - 50) / 20)
        if r > 75:
            v = 0.3
        elif r < 25:
            v = -0.3
        parts.append(v)
        notes.append(f"RSI {r:.0f}" + (" (stretched high: the move may be tiring)." if r > 75 else " (stretched low)." if r < 25 else "."))
    if not parts:
        return None, ["No indicator data."]
    return round(sum(parts) / len(parts), 3), notes


def flow_component(f: Optional[dict[str, Any]]) -> tuple[Optional[float], list[str]]:
    if not f or not f.get("available"):
        return None, [(f or {}).get("reason") or "Order flow is not available yet."]
    parts = [(0.60, float(f["delta_ratio"]))]
    if f.get("touch") is not None:
        parts.append((0.25, float(f["touch"])))
    if f.get("imbalance") is not None:
        parts.append((0.15, float(f["imbalance"])))
    tot = sum(w for w, _ in parts)
    score = sum(w * v for w, v in parts) / tot
    d = f["delta_ratio"]
    if f.get("unit") == "days":                                       # the daily-volume stand-in used for history and for scan-wide ranking
        notes = [f"Estimated {abs(d) * 100:.0f}% net {'buying' if d >= 0 else 'selling'} volume over the last {f['samples']} days "
                 f"({f['buy_volume']:,} bought against {f['sell_volume']:,} sold; daily volume and price only, a rough stand-in for order flow)."]
    else:
        notes = [f"Estimated {abs(d) * 100:.0f}% net {'buying' if d >= 0 else 'selling'} volume over the last {max(1, round(f['span_s'] / 60))} minutes "
                 f"({f['buy_volume']:,} bought against {f['sell_volume']:,} sold, from {f['samples']} snapshots)."]
    if f.get("touch") is not None:
        notes.append(f"Last trades sit {'near the offer (buyers paying up)' if f['touch'] > 0.25 else 'near the bid (sellers hitting)' if f['touch'] < -0.25 else 'mid-spread'}.")
    if f.get("imbalance") is not None:
        notes.append(f"Best bid size is {'larger' if f['imbalance'] > 0.15 else 'smaller' if f['imbalance'] < -0.15 else 'about the same as'} the best offer size (top of the book only).")
    return round(score, 3), notes


def market_component(stock_chg: Optional[float], m: Optional[dict[str, Any]]) -> tuple[Optional[float], list[str]]:
    m = m or {}
    state = m.get("regime", "unknown")
    notes: list[str] = []
    score = {"risk_on": 0.5, "cautious": 0.0, "risk_off": -0.5}.get(state, 0.0)
    if state in ("risk_on", "cautious", "risk_off"):
        notes.append(f"Market regime: {m.get('regime_label') or state.replace('_', '-').title()}" + (f" ({m['regime_score']}/100)." if m.get("regime_score") is not None else "."))
    nifty = _f(m.get("nifty_chg"))
    if nifty is not None:
        score += 0.3 * _clip(nifty / 1.0)
        notes.append(f"Nifty is {'up' if nifty >= 0 else 'down'} {abs(nifty):.2f}% today.")
        if stock_chg is not None:
            score += 0.2 * _clip((stock_chg - nifty) / 2.0)
            notes.append(f"The stock is {'beating' if stock_chg > nifty else 'lagging'} the Nifty by {abs(stock_chg - nifty):.2f} points.")
    if not notes:
        return None, ["No market data."]
    return round(_clip(score), 3), notes


CONFLICT_TEXT = {
    ("flow", 1): "Order flow disagrees: the estimated volume is leaning to selling while the price is rising, so the rise is not confirmed.",
    ("flow", -1): "Order flow disagrees: the estimated volume is leaning to buying while the price is falling, so the fall is not confirmed.",
    ("technicals", 1): "The daily technicals point down against this move.",
    ("technicals", -1): "The daily technicals point up against this move.",
    ("market", 1): "The market backdrop works against an up move.",
    ("market", -1): "The market backdrop works against a down move.",
    ("price", 1): "Price action has not followed the other signals yet.",
    ("price", -1): "Price action has not followed the other signals yet.",
}


def assess(q: dict[str, Any], tech: dict[str, Any], flow: Optional[dict[str, Any]], market: Optional[dict[str, Any]]) -> dict[str, Any]:
    """The combined reading. components holds each part's score (or None), weight, reasons; conflicts lists where parts disagree."""
    ltp = _f(q.get("ltp"))
    p = price_component(q, tech)
    chg = _f(q.get("pct_change"))
    if chg is None and ltp and _f(q.get("prev_close")):
        chg = (ltp / _f(q["prev_close"]) - 1) * 100
    comps = {"price": p, "technicals": technical_component(tech, ltp), "flow": flow_component(flow), "market": market_component(chg, market)}
    avail = {k: v[0] for k, v in comps.items() if v[0] is not None}
    wsum = sum(WEIGHTS[k] for k in avail)
    total = sum(WEIGHTS[k] * s for k, s in avail.items()) / wsum if wsum else 0.0
    direction = 1 if total >= MOVE_AT else -1 if total <= -MOVE_AT else 0
    strength = "strong" if abs(total) >= STRONG_AT else "building" if abs(total) >= MOVE_AT else None
    agree = [k for k, s in avail.items() if direction and s * direction >= AGREE_AT]
    against = [k for k, s in avail.items() if direction and s * direction <= -CONFLICT_AT]
    conflicts = [CONFLICT_TEXT[(k, direction)] for k in against]
    pos = [k for k, v in avail.items() if v >= CONFLICT_AT]
    neg = [k for k, v in avail.items() if v <= -CONFLICT_AT]
    mixed = direction == 0 and bool(pos) and bool(neg)                # no net move, but parts pull strongly in opposite directions: say so, do not hide it
    if mixed:
        names = lambda ks: " and ".join(NAMES[k] for k in ks)
        conflicts = [f"{names(pos)} point{'s' if len(pos) == 1 else ''} up, while {names(neg)} point{'s' if len(neg) == 1 else ''} down."]
        if "flow" in neg and "price" in pos:
            conflicts.append(CONFLICT_TEXT[("flow", 1)])
        elif "flow" in pos and "price" in neg:
            conflicts.append(CONFLICT_TEXT[("flow", -1)])
    confidence = None
    if direction:
        net = len(agree) - len(against)
        confidence = "high" if net >= 3 else "medium" if net == 2 else "low"
        if "flow" not in avail and confidence == "high":
            confidence = "medium"                                    # without order flow the picture is never called high-confidence
    label = "Mixed signals" if mixed else "No clear move" if not direction else f"{'Up' if direction > 0 else 'Down'} move, {strength}"
    return {"direction": "mixed" if mixed else "up" if direction > 0 else "down" if direction < 0 else "none", "strength": strength, "label": label, "score": round(total, 3), "confidence": confidence,
            "agree": len(agree), "available": len(avail), "of": len(comps), "flow_available": "flow" in avail,
            "components": {k: {"name": NAMES[k], "score": comps[k][0], "weight": round(WEIGHTS[k] / wsum, 3) if k in avail and wsum else 0.0, "notes": comps[k][1]} for k in comps},
            "conflicts": conflicts}
