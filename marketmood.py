"""
NSE's get_market_mood tool (Bhavcopy server): one call per date gives India VIX (level; change over 1 day, 1 week and 1 month; and its
percentile over the past year), the closes and day changes of Nifty 50 / Nifty Next 50 / Nifty 500 / Midcap 100 / Smallcap 100, the
advance/decline counts of about 3,000 stocks and of the equity indices. The tool takes a date and answers for the last trading day on or
before it. The VIX figures are end-of-day, so during a session they are yesterday's close. parse() reads the tool's answer defensively;
vix_point() boils it down to what the regime uses.
"""
from typing import Any, Optional


def _f(v: Any) -> Optional[float]:
    try:
        return None if v is None or isinstance(v, bool) else float(v)
    except (TypeError, ValueError):
        return None


def parse(content: Any) -> Optional[dict[str, Any]]:
    """The mood answer in a flat, predictable shape, or None if it isn't one."""
    c = content if isinstance(content, dict) else None
    if c is not None and "india_vix" not in c and "benchmarks" not in c:
        for k in ("data", "result", "content"):                         # a wrapper around the answer
            if isinstance(c.get(k), dict):
                return parse(c[k])
        return None
    if c is None:
        return None
    bench = c.get("benchmarks") if isinstance(c.get("benchmarks"), dict) else {}

    def idx(name: str) -> dict[str, Optional[float]]:
        b = bench.get(name) if isinstance(bench.get(name), dict) else {}
        return {"close": _f(b.get("close")), "change_pct": _f(b.get("change_pct"))}

    def breadth(key: str) -> dict[str, Any]:
        b = c.get(key) if isinstance(c.get(key), dict) else {}
        return {"up": b.get("up"), "down": b.get("down"), "unchanged": b.get("unchanged"), "up_pct": _f(b.get("up_pct")), "reading": b.get("reading")}

    v = c.get("india_vix") if isinstance(c.get("india_vix"), dict) else {}
    w1 = v.get("vs_1w_ago") if isinstance(v.get("vs_1w_ago"), dict) else {}
    m1 = v.get("vs_1m_ago") if isinstance(v.get("vs_1m_ago"), dict) else {}
    rng = v.get("range") if isinstance(v.get("range"), dict) else {}
    level = _f(v.get("level"))
    return {"date": str(c.get("date") or "")[:10] or None, "requested_date": str(c.get("requested_date") or "")[:10] or None,
            "nifty50": idx("Nifty 50"), "nifty500": idx("Nifty 500"), "stock_breadth": breadth("stock_breadth"), "index_breadth": breadth("index_breadth"),
            "vix": None if level is None else {"level": level, "chg_1d_pct": _f(v.get("change_1d_pct")), "chg_1w_pct": _f(w1.get("change_pct")), "dir_1w": w1.get("direction"),
                                               "chg_1m_pct": _f(m1.get("change_pct")), "dir_1m": m1.get("direction"), "percentile": _f(rng.get("percentile")),
                                               "min": _f(rng.get("min")), "max": _f(rng.get("max")), "mean": _f(rng.get("mean")), "window_from": rng.get("window_from"),
                                               "window_to": rng.get("window_to"), "days": rng.get("trading_days")}}


def vix_point(m: Optional[dict[str, Any]]) -> Optional[dict[str, Any]]:
    """What the market regime needs from one day's mood: the VIX level, its percentile over the past year, and its 1-week change (%)."""
    v = (m or {}).get("vix")
    if not v:
        return None
    return {"date": m.get("date"), "level": v["level"], "percentile": v["percentile"], "chg_1w": v["chg_1w_pct"], "dir_1w": v["dir_1w"], "chg_1d": v["chg_1d_pct"]}
