"""
Confirmation: do price action, technicals and the market back a setup? One definition, used twice, so what is backtested is what is used.

For a LONG setup on a day, livemove.assess() reads the day's bar (today's change against the stock's normal range, position in the day's range,
a break of the previous day's high), the technicals at that close, and the market (regime and the market index's move that day). The result is a
confirmation score from -1 to +1, how many parts agree, and whether the setup is CONFIRMED: an up reading with no part pointing strongly the
other way. In the live scan the day's bar is today's live bar; in the history replay (rank_lab.py) it is each trade's signal day.

Order flow cannot be rebuilt for past days (there is no history of quote snapshots), so the history and the scan use a daily-volume stand-in when the
price history carries volume: the day-by-day volume split into buying and selling by how the close moved against its usual daily move (bulk
volume classification), over the last 5 days. Without volume that part is simply left out and the others are re-weighted.
"""
import math
import statistics
from typing import Any, Optional

import alpha
import livemove
import technical

RANK_WEIGHTS = (0.6, 0.4)        # alpha score, confirmation score: fixed in advance, not fitted
FLOW_DAYS = 5


def _phi(x: float) -> float:
    return 0.5 * (1 + math.erf(x / math.sqrt(2)))


def indicators(p: dict[str, list]) -> dict[str, list]:
    """The indicator series for prepared bars (each value uses only data up to its own day)."""
    c = p["c"]
    ml, ms = technical.macd(c)
    return {"s20": technical.sma(c, 20), "s50": technical.sma(c, 50), "rsi": technical.rsi(c, 14), "macd": ml, "macd_signal": ms}


def flow_daily(p: dict[str, list], i: int) -> Optional[dict[str, Any]]:
    """A rough daily stand-in for order flow at bar i, or None without volume. Days with no volume (such as a provisional live bar) are skipped."""
    v, c = p.get("v"), p["c"]
    if not v or i < 6:
        return None
    dps = [c[j] - c[j - 1] for j in range(max(1, i - 19), i + 1)]
    sigma = max(statistics.pstdev(dps), 0.0003 * c[i])
    buy = sell = 0.0
    used = 0
    for j in range(max(1, i - FLOW_DAYS + 1), i + 1):
        if not v[j]:
            continue
        bf = _phi((c[j] - c[j - 1]) / sigma)
        buy, sell, used = buy + v[j] * bf, sell + v[j] * (1 - bf), used + 1
    if used < 3 or buy + sell <= 0:
        return None
    return {"available": True, "unit": "days", "samples": used, "span_s": used * 86400, "buy_volume": round(buy), "sell_volume": round(sell),
            "delta_ratio": round((buy - sell) / (buy + sell), 3), "touch": None, "imbalance": None, "basis": "daily volume and price (a rough stand-in for order flow)"}


def inputs(p: dict[str, list], ind: dict[str, list], i: int) -> Optional[dict[str, Any]]:
    """What the confirmation needs at bar i: the day's bar as a quote, the technicals, and the daily flow stand-in."""
    c, h, l = p["c"], p["h"], p["l"]
    if i < 1 or i >= len(c):
        return None
    m = alpha.stock_metrics({"c": c[:i + 1], "h": h[:i + 1], "l": l[:i + 1]})
    q = {"ltp": c[i], "high": h[i], "low": l[i], "prev_close": c[i - 1], "pct_change": (c[i] / c[i - 1] - 1) * 100 if c[i - 1] else None}
    tech = {"sma20": ind["s20"][i], "sma50": ind["s50"][i], "rsi": ind["rsi"][i], "macd": ind["macd"][i], "macd_signal": ind["macd_signal"][i],
            "atr_pct": m["atr_pct"], "prev_high": h[i - 1], "prev_low": l[i - 1]}
    return {"q": q, "tech": tech, "flow": flow_daily(p, i)}


def market_context(market: Optional[dict[str, Any]], market_chg: Optional[float]) -> dict[str, Any]:
    market = market or {}
    return {"regime": market.get("state", "unknown"), "regime_label": market.get("label"), "regime_score": market.get("score"), "nifty_chg": market_chg}


def assess(inp: dict[str, Any], mctx: dict[str, Any]) -> dict[str, Any]:
    return livemove.assess(inp["q"], inp["tech"], inp.get("flow"), mctx)


def summarize(a: dict[str, Any]) -> dict[str, Any]:
    """The compact form kept on a suggestion and in the history replay. confirmed = an up reading with no part strongly against it."""
    return {"score": a["score"], "agree": a["agree"], "available": a["available"], "direction": a["direction"], "confirmed": a["direction"] == "up" and not a["conflicts"],
            "label": a["label"], "conflicts": a["conflicts"], "flow_proxy": a["flow_available"],
            "components": {k: v["score"] for k, v in a["components"].items()}}


def rank_value(alpha_score: float, conf_score: Optional[float]) -> float:
    """The combined ranking value (0 to 100): 60% alpha score, 40% confirmation (a missing confirmation counts as neutral)."""
    cs = 0.0 if conf_score is None else conf_score
    return RANK_WEIGHTS[0] * alpha_score + RANK_WEIGHTS[1] * 100 * (cs + 1) / 2
