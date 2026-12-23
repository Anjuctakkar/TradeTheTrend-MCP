"""NSE get_market_mood parsing, checked against a real answer pasted from the user's app (2026-12-11). Run: python tests/test_marketmood.py"""
import json, os, sys
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import marketmood  # noqa: E402

REAL = json.loads(r"""{"date":"2026-12-11","requested_date":"2026-12-12","benchmarks":{"Nifty 50":{"close":25921.8,"change_pct":0.79},"Nifty Next 50":{"close":73612.55,"change_pct":0.27},"Nifty 500":{"close":24227.25,"change_pct":0.48},"NIFTY Midcap 100":{"close":62360.75,"change_pct":0.13},"NIFTY Smallcap 100":{"close":19844.25,"change_pct":-0.4}},"index_breadth":{"up":100,"down":45,"unchanged":1,"up_pct":68.5,"reading":"broad advance","equity_indices":146},"stock_breadth":{"up":1248,"down":1715,"unchanged":42,"up_pct":41.5,"reading":"mixed","stocks":3005},"india_vix":{"level":14.85,"change_1d_pct":2.24,"vs_1w_ago":{"change_pct":-1.39,"base_level":15.06,"base_date":"2026-12-04","direction":"falling"},"vs_1m_ago":{"change_pct":-15.43,"base_level":17.56,"base_date":"2026-11-11","direction":"falling"},"range":{"min":9.15,"max":27.89,"mean":14.76,"percentile":58.5,"window_from":"2025-12-11","window_to":"2026-12-11","trading_days":246}},"method":"..."}""")


def test_parses_the_real_answer():
    m = marketmood.parse(REAL)
    assert m["date"] == "2026-12-11" and m["requested_date"] == "2026-12-12"
    assert m["nifty50"] == {"close": 25921.8, "change_pct": 0.79} and m["nifty500"]["close"] == 24227.25
    assert m["stock_breadth"]["up_pct"] == 41.5 and m["stock_breadth"]["down"] == 1715 and m["index_breadth"]["reading"] == "broad advance"
    v = m["vix"]
    assert v["level"] == 14.85 and v["chg_1d_pct"] == 2.24 and v["chg_1w_pct"] == -1.39 and v["dir_1w"] == "falling" and v["chg_1m_pct"] == -15.43
    assert v["percentile"] == 58.5 and v["min"] == 9.15 and v["max"] == 27.89 and v["days"] == 246 and v["window_to"] == "2026-12-11"


def test_the_vix_point_is_what_the_regime_needs():
    assert marketmood.vix_point(marketmood.parse(REAL)) == {"date": "2026-12-11", "level": 14.85, "percentile": 58.5, "chg_1w": -1.39, "dir_1w": "falling", "chg_1d": 2.24}
    assert marketmood.vix_point(None) is None


def test_odd_answers_never_raise():
    assert marketmood.parse(None) is None and marketmood.parse("text") is None and marketmood.parse([]) is None and marketmood.parse({"unrelated": 1}) is None
    assert marketmood.parse({"data": REAL})["vix"]["level"] == 14.85                                              # a wrapper around the answer
    no_vix = marketmood.parse({"date": "2026-12-11", "benchmarks": {"Nifty 50": {"close": "25,000"}}})
    assert no_vix["vix"] is None and no_vix["nifty50"]["close"] is None and marketmood.vix_point(no_vix) is None   # strings with commas are not guessed at
    partial = marketmood.parse({"india_vix": {"level": 13.2}})
    assert partial["vix"]["level"] == 13.2 and partial["vix"]["percentile"] is None and marketmood.vix_point(partial)["chg_1w"] is None


def test_the_server_fetches_vix_history_one_cached_call_per_day():
    import asyncio, datetime as dt, re
    src = open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "server.py"), encoding="utf-8").read()
    a, b = src.index("async def _market_mood"), src.index("# Big scans (Suggest stocks) hit NSE hard.")
    calls = []

    async def _call_tool(url, tool, args):
        calls.append(args["date"]); d = dt.date.fromisoformat(args["date"])
        if d.isoformat() == "2026-12-08": return {"is_error": True, "content": "no data"}                                  # one day NSE cannot answer
        if d.weekday() >= 5: d -= dt.timedelta(d.weekday() - 4)                                                           # a weekend: NSE answers for Friday
        return {"is_error": False, "content": {**REAL, "date": d.isoformat(), "requested_date": args["date"]}}
    ns = dict(asyncio=asyncio, dt=dt, Optional=__import__("typing").Optional, Any=object, SERVERS={"bhavcopy": "b"}, _call_tool=_call_tool, marketmood=marketmood, IST=dt.timezone(dt.timedelta(hours=5, minutes=30)))
    exec(src[a:b], ns)
    seen = []
    out = asyncio.run(ns["_vix_history"](dates=["2026-12-04", "2026-12-07", "2026-12-08", "2026-12-12"], progress=lambda d, t: seen.append((d, t))))
    assert sorted(out) == ["2026-12-04", "2026-12-07", "2026-12-11"]                                                       # the failed day is missing; the Saturday maps to Friday
    assert out["2026-12-07"]["level"] == 14.85 and out["2026-12-07"]["percentile"] == 58.5 and out["2026-12-07"]["chg_1w"] == -1.39
    assert len(calls) == 4 and seen[-1] == (4, 4)
    calls.clear(); recent = asyncio.run(ns["_vix_history"](days=14)); assert recent and all(dt.date.fromisoformat(d).weekday() < 5 for d in recent)
    assert all(dt.date.fromisoformat(c).weekday() < 5 for c in calls) and len(calls) <= 11                                   # weekends are never asked for


def test_the_mood_answer_is_cached_for_a_day_once_the_date_is_past():
    import datetime as dt, types
    try:
        import sqlalchemy  # noqa: F401
    except ImportError:                                                           # only the policy table is needed here, not the database
        sys.modules.setdefault("sqlalchemy", types.SimpleNamespace(func=None)); sys.modules.setdefault("db", types.SimpleNamespace())
    import nse_cache
    now = dt.datetime(2026, 12, 12, 11, 0, tzinfo=dt.timezone(dt.timedelta(hours=5, minutes=30)))
    p = nse_cache.POLICIES["get_market_mood"]
    assert p.ttl({"date": "2026-11-20"}, now) == 24 * 3600 and 0 < p.ttl({"date": "today"}, now) <= 6 * 3600 and p.ttl({"date": "2026-12-11"}, now) <= 6 * 3600 and p.stale_for == 24 * 3600
    assert p.ttl({"date": "garbage"}, now) <= 6 * 3600


if __name__ == "__main__":
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn(); print("ok", name)
