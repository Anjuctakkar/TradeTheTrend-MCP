"""
Approximate order flow from repeated live quotes.

NSE and Breeze quotes (REST) give the last price, cumulative traded volume and, from Breeze, the best bid and offer with their quantities.
They do not give a trade-by-trade tape. So each time a stock's quote is fetched (every refresh of the Live tab, or a 'current move' request)
a snapshot is added here, and the flow over the last few minutes is estimated from the snapshots:

  * SIGNED VOLUME (delta) by Bulk Volume Classification: the volume traded between two snapshots is split into buying and selling in proportion
    to how the price moved compared with its usual move: buy share = Phi(price change / sigma), where Phi is the normal curve and sigma the
    standard deviation of the snapshot-to-snapshot price changes. A big rise gives mostly buying, a big fall mostly selling, no change a 50/50
    split. This is the standard way to classify volume that has already been grouped into time bars, and it is an estimate, not the tape.
  * TOUCH pressure: where the last price sat between the best bid and the best offer (at the offer = buyers lifting, at the bid = sellers hitting).
  * BOOK imbalance: best bid quantity against best offer quantity. It is only the top of the book, it changes constantly and it can be faked
    by orders that are pulled before they trade, so it carries the least weight.

Limits to keep in mind: the estimate is only as good as the sampling (one snapshot per refresh, so about one a minute), it needs about 6 snapshots
over 3 minutes before it says anything, it is kept in memory only (a restart or a quiet period empties it) and it is per server, not per user.
A tick stream (Breeze websocket) would give real last-trade sizes and 5-level depth; this module's summary() would take that as input unchanged.
"""
import collections
import math
import statistics
import time
from typing import Any, Optional

MAX_SAMPLES = 240
WINDOW_S = 900              # look at the last 15 minutes
MIN_SAMPLES = 6
MIN_SPAN_S = 180            # and at least 3 minutes of them


def _phi(x: float) -> float:
    return 0.5 * (1 + math.erf(x / math.sqrt(2)))


def _clip(x: float, lo: float = -1.0, hi: float = 1.0) -> float:
    return max(lo, min(hi, x))


class Tape:
    def __init__(self) -> None:
        self._s: dict[str, collections.deque] = {}

    def add(self, symbol: str, q: dict[str, Any], now: Optional[float] = None) -> bool:
        """Record one snapshot from a normalised quote (ltp, volume, and optionally bid, ask, bid_qty, ask_qty). False if it adds nothing."""
        ltp, vol = q.get("ltp"), q.get("volume")
        if ltp is None or vol is None or ltp <= 0:
            return False
        t = time.time() if now is None else now
        d = self._s.setdefault(symbol, collections.deque(maxlen=MAX_SAMPLES))
        snap = {"t": t, "ltp": float(ltp), "vol": float(vol), "bid": q.get("bid"), "ask": q.get("ask"), "bq": q.get("bid_qty"), "aq": q.get("ask_qty")}
        if d:
            last = d[-1]
            if snap["vol"] < last["vol"]:
                d.clear()                                     # volume went backwards: a new session (or a data reset), so start again
            elif snap["vol"] == last["vol"] and snap["ltp"] == last["ltp"] and snap["bid"] == last["bid"] and snap["ask"] == last["ask"]:
                return False                                  # the same quote again (cached): nothing new
        d.append(snap)
        return True

    def clear(self) -> None:
        self._s.clear()

    def summary(self, symbol: str, now: Optional[float] = None, window_s: float = WINDOW_S) -> dict[str, Any]:
        t = time.time() if now is None else now
        d = [s for s in self._s.get(symbol, ()) if t - s["t"] <= window_s]
        span = d[-1]["t"] - d[0]["t"] if len(d) > 1 else 0.0
        if len(d) < MIN_SAMPLES or span < MIN_SPAN_S:
            return {"available": False, "samples": len(d), "span_s": round(span), "needed_samples": MIN_SAMPLES, "needed_span_s": MIN_SPAN_S,
                    "reason": f"Order flow is still building: {len(d)} of {MIN_SAMPLES} snapshots over {round(span / 60, 1)} of {MIN_SPAN_S // 60} minutes. Keep the Live tab refreshing."}
        dps = [d[i]["ltp"] - d[i - 1]["ltp"] for i in range(1, len(d))]
        sigma = max(statistics.pstdev(dps) if len(dps) >= 3 else 0.0, 0.0003 * d[-1]["ltp"])        # never smaller than 0.03% of the price
        buy = sell = 0.0
        for i in range(1, len(d)):
            dv = d[i]["vol"] - d[i - 1]["vol"]
            if dv <= 0:
                continue
            bf = _phi(dps[i - 1] / sigma)
            buy, sell = buy + dv * bf, sell + dv * (1 - bf)
        total = buy + sell
        if total <= 0:
            return {"available": False, "samples": len(d), "span_s": round(span), "reason": "No shares traded in the last few minutes, so there is no flow to measure."}
        touch = [_clip((s["ltp"] - (s["bid"] + s["ask"]) / 2) / ((s["ask"] - s["bid"]) / 2)) for s in d
                 if s["bid"] and s["ask"] and s["ask"] > s["bid"] > 0]
        imb = [(s["bq"] - s["aq"]) / (s["bq"] + s["aq"]) for s in d if s["bq"] and s["aq"] and s["bq"] + s["aq"] > 0]
        return {"available": True, "samples": len(d), "span_s": round(span), "window_volume": round(total), "buy_volume": round(buy), "sell_volume": round(sell),
                "delta_ratio": round((buy - sell) / total, 3), "touch": round(statistics.fmean(touch), 3) if touch else None,
                "imbalance": round(statistics.fmean(imb), 3) if imb else None, "price_change_pct": round((d[-1]["ltp"] / d[0]["ltp"] - 1) * 100, 2),
                "basis": "volume, price and the best bid/offer" if touch and imb else "volume and price only (no best bid/offer in this quote)"}


TAPE = Tape()
