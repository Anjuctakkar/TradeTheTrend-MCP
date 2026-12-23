"""
Today's live price as the newest price bar, so signals use the latest data instead of yesterday's close.

End-of-day history ends at the last published close. During the session (and after it, until the day's end-of-day file is
published) the newest information is the live quote. with_live_bar() adds a provisional bar for today built from that quote
(open, high, low so far, and the last traded price as the close), so every indicator, setup, entry, stop and target is computed
as of now. The bar is provisional: until the close it can change, and a setup found mid-session may not be there at the close.

A live bar is NOT added (the records come back unchanged) when
  * the quote has no usable price or date, or its date is not later than the last bar (nothing newer to add);
  * the quote is more than a week ahead of the last bar (something is wrong with one of them);
  * the quote's time is only a guess (the fetch time) and the market is closed, which could be a stale price on a holiday;
  * the quote's previous close differs from our last close by more than 10%: usually a split or bonus today, which would
    make the live price and the history different scales.
"""
import datetime as dt
from typing import Any, Optional

MAX_GAP = 0.10
MAX_DAYS_AHEAD = 7


def _f(v: Any) -> Optional[float]:
    try:
        return None if v is None or isinstance(v, bool) else float(v)
    except (TypeError, ValueError):
        return None


def with_live_bar(records: list[dict[str, Any]], q: Optional[dict[str, Any]], market_open: bool = True) -> tuple[list[dict[str, Any]], Optional[dict[str, Any]]]:
    """(records plus today's provisional bar, info about it), or (records unchanged, None)."""
    if not records or not isinstance(q, dict):
        return records, None
    ltp = _f(q.get("ltp"))
    qd = str(q.get("time_iso") or "")[:10]
    last = records[-1]
    last_date = str(last.get("date", ""))[:10]
    if not ltp or ltp <= 0 or len(qd) != 10 or len(last_date) != 10 or qd <= last_date:
        return records, None
    try:
        if (dt.date.fromisoformat(qd) - dt.date.fromisoformat(last_date)).days > MAX_DAYS_AHEAD:
            return records, None
    except ValueError:
        return records, None
    if q.get("time_guess") and not market_open:
        return records, None
    last_close, prev = _f(last.get("close")), _f(q.get("prev_close"))
    if last_close and prev and abs(prev / last_close - 1) > MAX_GAP:
        return records, None
    o = _f(q.get("open")) or prev or last_close or ltp
    hi = max(x for x in (_f(q.get("high")), ltp, o) if x)
    lo = min(x for x in (_f(q.get("low")), ltp, o) if x)
    bar = {"date": qd, "open": o, "high": hi, "low": lo, "close": ltp}
    return list(records) + [bar], {"date": qd, "ltp": ltp, "provider": q.get("provider"), "as_of": q.get("updated")}
