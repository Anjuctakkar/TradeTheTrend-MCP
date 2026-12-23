"""
Stock suggestions for the Portfolio Analysis tab.

Two steps, so the expensive part is done once and can be shared between users:

  1. scan()       Evaluate a wide universe of cash-market stocks: the top names by traded value (Bhavcopy
                  get_top_by_volume, asked for SCAN_SIZE = at least 250), topped up from the sector lists when that tool
                  returns fewer. Every stock is run through the chosen rule set(s) (trend and momentum,
                  support and resistance, or either); the ones with a LONG setup are kept with their levels and daily
                  returns. The server caches a scan for a few minutes.
  2. recommend()  Personalise a scan: drop stocks already held, rank by rule score and low correlation with the holdings,
                  check each against the current cash-market price (CM live feed) and skip setups already past their
                  stop or target, then split the budget equally across the top picks.

Mechanical screen only: not investment advice.
"""
import asyncio
import datetime as dt
import os
from typing import Any, Awaitable, Callable, Optional

import alpha
import backtest
import confirm
import learning
import livebar
import sr_model
import technical

MODELS = ("trend", "sr", "either")         # which rule set(s) may produce a pick
MIN_SCAN = 250                              # the wide scan covers at least this many stocks
SCAN_SIZE = max(MIN_SCAN, int(os.getenv("SUGGEST_SCAN_SIZE", "250")))
QUICK_SIZE = 30                             # the fast option: only the 30 most traded
MAX_PICKS = 5
PRICE_BATCH = 5          # setups price-checked per round against the live cash-market price
MAX_PRICE_CHECKS = 40    # most setups price-checked in total (each is one live quote)
STALE_DAYS = 7           # a setup whose latest price bar is this much older than the newest one is stale data and is left out
HISTORY_MONTHS = 6
CONCURRENCY = int(os.getenv("SUGGEST_SCAN_CONCURRENCY", "6"))


def size_choice(n: Any) -> int:
    """The two scan sizes on offer: QUICK_SIZE (30 most traded) or SCAN_SIZE (the wide scan, at least 250)."""
    try:
        return QUICK_SIZE if int(n) <= QUICK_SIZE else SCAN_SIZE
    except (TypeError, ValueError):
        return SCAN_SIZE


def find_records(content: Any) -> list[dict[str, Any]]:
    if isinstance(content, list) and content and isinstance(content[0], dict):
        return content
    if isinstance(content, dict):
        for v in content.values():
            if isinstance(v, list) and v and isinstance(v[0], dict):
                return v
    return []


def _returns(dates: list[str], closes: list[Optional[float]]) -> dict[str, float]:
    out: dict[str, float] = {}
    for i in range(1, len(closes)):
        a, b = closes[i - 1], closes[i]
        if a and b:
            out[dates[i][:10]] = b / a - 1
    return out


def _corr(x: dict[str, float], y: dict[str, float]) -> Optional[float]:
    keys = sorted(set(x) & set(y))
    if len(keys) < 20:
        return None
    xs, ys = [x[k] for k in keys], [y[k] for k in keys]
    mx, my = sum(xs) / len(xs), sum(ys) / len(ys)
    sxx = sum((a - mx) ** 2 for a in xs)
    syy = sum((b - my) ** 2 for b in ys)
    if sxx == 0 or syy == 0:
        return None
    return sum((a - mx) * (b - my) for a, b in zip(xs, ys)) / (sxx * syy) ** 0.5


def _portfolio_returns(existing: list[dict[str, Any]]) -> dict[str, float]:
    per = [_returns([str(d) for d in e.get("dates", [])], e.get("close", [])) for e in existing]
    per = [p for p in per if p]
    days = sorted(set().union(*per)) if per else []
    return {d: sum(p[d] for p in per if d in p) / sum(1 for p in per if d in p) for d in days}


def technical_float(v: Any) -> Optional[float]:
    try:
        return None if v is None or isinstance(v, bool) else float(v)
    except (TypeError, ValueError):
        return None


def _traded_value(r: dict[str, Any]) -> Optional[float]:
    """The traded value (turnover) field of a get_top_by_volume row, whatever the server calls it."""
    for k, v in r.items():
        key = "".join(c for c in str(k).lower() if c.isalnum())
        if "turnover" in key or key == "value" or key.endswith("tradedvalue"):
            return technical_float(str(v).replace(",", "")) if isinstance(v, str) else technical_float(v)
    return None


async def universe(url: str, call_tool: Callable[..., Awaitable[Any]], extra: Any = (), size: Optional[int] = None) -> tuple[list[str], dict[str, dict[str, Any]], dict[str, Any]]:
    """The stocks to scan: the top cash-market names by traded value, then `extra` (the sector lists) until there are `size` (30 or the wide size)."""
    size = size_choice(size) if size else SCAN_SIZE
    info: dict[str, dict[str, Any]] = {}
    order: list[str] = []
    note: Optional[str] = None
    try:
        raw = await call_tool(url, "get_top_by_volume", {"date": dt.date.today().isoformat(), "n": size, "sortBy": "value"})
        if raw.get("is_error"):
            note = f"The top-by-traded-value list failed ({str(raw.get('note') or raw.get('content'))[:120]})."
        else:
            for r in find_records(raw.get("content")):
                sym = str(r.get("symbol") or "").strip().upper()
                if len(order) >= size:
                    break
                if sym and sym not in info:
                    info[sym] = {"source": "top_by_value", "traded_value": _traded_value(r), "rank": len(order)}
                    order.append(sym)
    except Exception as exc:  # noqa: BLE001 - fall back to the sector lists
        note = f"The top-by-traded-value list failed ({type(exc).__name__})."
    n_top = len(order)
    for sym in extra:
        if len(order) >= size:
            break
        sym = str(sym).strip().upper()
        if sym and sym not in info:
            info[sym] = {"source": "sector_lists", "rank": len(order)}
            order.append(sym)
    if n_top < size and not note:
        note = f"The top-by-traded-value list returned {n_top}; the rest came from the sector lists."
    return order, info, {"top_by_value": n_top, "from_sector_lists": len(order) - n_top, "total": len(order), "size": size, "note": note}


def _evaluate(sym: str, recs: list[dict[str, Any]], model: str) -> tuple[Optional[dict[str, Any]], Optional[bool]]:
    """One stock: (its LONG setup from the chosen rule set(s) with levels and daily returns, or None; whether it is above its 50-day average)."""
    dates = [str(r.get("date", "")) for r in recs]
    closes = [technical_float(r.get("close")) for r in recs]
    macd_l, macd_s = technical.macd(closes)
    s20, s50, rsi = technical.sma(closes, 20), technical.sma(closes, 50), technical.rsi(closes, 14)
    l50, last = technical.latest_value(s50), technical.latest_value(closes)
    above50 = None if l50 is None or last is None else last > l50
    found: list[tuple[str, dict[str, Any]]] = []
    if model in ("trend", "either"):
        t_sig = technical.generate_trade_signal(closes, s20, s50, rsi, macd_l, macd_s)
        if t_sig.get("signal") == "LONG":
            found.append(("trend", t_sig))
    if model in ("sr", "either"):
        p = backtest.prepare(recs)
        s_sig = sr_model.generate_sr_signal(p["o"], p["h"], p["l"], p["c"])
        if s_sig.get("signal") == "LONG":
            found.append(("sr", s_sig))
    if not found:
        return None, above50
    used, sig = max(found, key=lambda f: (int(f[1]["score"][0]), f[0] == "trend"))     # higher score wins; trend wins a tie
    return {"symbol": sym, "as_of": dates[-1][:10], "score": sig["score"], "entry": sig["entry"], "stop_loss": sig["stop_loss"],
            "target": sig["target"], "rsi": round(technical.latest_value(rsi) or 0, 1), "model": used,
            "setup": sig.get("setup", "trend_momentum"), "returns": _returns(dates, closes)}, above50


async def scan(url: str, symbols: list[str], info: dict[str, dict[str, Any]], fetch_history: Callable[..., Awaitable[list[dict[str, Any]]]],
               model: str = "trend", progress: Optional[Callable[[int, int], None]] = None, tiers: Optional[dict[str, str]] = None,
               live_quote: Optional[Callable[[str], Awaitable[Optional[dict[str, Any]]]]] = None, market_open: bool = True,
               vix_by_date: Optional[dict[str, dict[str, Any]]] = None) -> dict[str, Any]:
    """Run every symbol through the rule set(s). progress(done, total) is called as stocks finish.
    live_quote(symbol) -> a normalised live quote or None: where it gives a newer session than the history, today's live price becomes the newest bar
    (see livebar.py), so the signals, entry, stop and target are as of now instead of yesterday's close."""
    sem = asyncio.Semaphore(CONCURRENCY)
    total, state = len(symbols), {"done": 0, "failed": 0, "above": [], "above20": [], "live": 0, "rets": {}, "flags": {}}

    async def one(sym: str) -> Optional[dict[str, Any]]:
        recs = None
        try:
            async with sem:
                recs = await fetch_history(url, sym, HISTORY_MONTHS)
        except Exception:  # noqa: BLE001 - one bad symbol must not stop the scan
            state["failed"] += 1
        out, above, used_live, lq = None, None, False, None
        if recs and live_quote is not None:
            try:
                lq = await live_quote(sym)
                recs, info = livebar.with_live_bar(recs, lq, market_open)
                used_live = info is not None
            except Exception:  # noqa: BLE001 - a failed quote just means this stock uses the last close
                pass
        if recs:
            try:
                out, above = _evaluate(sym, recs, model)
                if out:
                    out["basis"] = "live" if used_live else "eod"
                state["live"] += 1 if used_live else 0
                p = backtest.prepare(recs)                       # every stock feeds the market index, so the regime reflects the whole scan
                state["rets"][sym] = _returns(p["dates"], p["c"])
                if len(p["c"]) >= 20:
                    state["above20"].append(p["c"][-1] > sum(p["c"][-20:]) / 20)
                n_bars = len(p["c"])
                s50, s20 = technical.sma(p["c"], 50), technical.sma(p["c"], 20)
                for i in range(max(0, n_bars - 25), n_bars):             # recent days' breadth, so the regime can be confirmed over several days
                    f = state["flags"].setdefault(p["dates"][i][:10], [0, 0, 0, 0])
                    if s50[i] is not None:
                        f[0] += p["c"][i] > s50[i]; f[1] += 1
                    if s20[i] is not None:
                        f[2] += p["c"][i] > s20[i]; f[3] += 1
                if out:
                    out["metrics"] = alpha.stock_metrics(p)      # ATR%, 20-day volatility, 3-month return
                    out["_conf"] = confirm.inputs(p, confirm.indicators(p), len(p["c"]) - 1)      # today's bar, technicals and the daily flow stand-in
                    out["book"] = ({"bid": lq.get("bid"), "ask": lq.get("ask"), "bid_qty": lq.get("bid_qty"), "ask_qty": lq.get("ask_qty")}
                                   if lq and lq.get("bid_qty") and lq.get("ask_qty") else None)      # the waiting buy and sell orders at the best prices, when the quote has them
            except Exception:  # noqa: BLE001
                state["failed"] += 1
        elif recs is not None:
            state["failed"] += 1
        if above is not None:
            state["above"].append(above)
        state["done"] += 1
        if progress:
            progress(state["done"], total)
        return out

    results = await asyncio.gather(*(one(s) for s in symbols))
    longs = [r for r in results if r]
    ab = state["above"]
    regime = round(100 * sum(ab) / len(ab)) if ab else None          # market regime: % of scanned stocks above their 50-day average
    a20 = state["above20"]
    breadth = {d: ((f[0] / f[1]) if f[1] else None, (f[2] / f[3]) if f[3] else None) for d, f in state["flags"].items()}
    market = alpha.market_regime(state["rets"], (sum(ab) / len(ab)) if ab else None, (sum(a20) / len(a20)) if a20 else None, breadth, vix_by_date=vix_by_date)   # trend, breadth, volatility (India VIX when known), confirmed
    _, pidx = alpha.proxy_index(state["rets"])
    mctx = confirm.market_context(market, (pidx[-1] / pidx[-2] - 1) * 100 if len(pidx) >= 2 else None)
    for r in longs:                                                  # confirmation: do price action, technicals and the market back this setup?
        inp = r.pop("_conf", None)
        r["confirmation"] = confirm.summarize(confirm.assess(inp, mctx)) if inp else None
        r["flow_daily"] = inp.get("flow") if inp else None               # the daily-volume stand-in, shown as a buy-vs-sell bar until live flow has built up
    state["rets"], state["flags"] = {}, {}
    for r in longs:
        r.update({k: v for k, v in info.get(r["symbol"], {}).items()})
        r["features"] = learning.features_for(r, regime, (tiers or {}).get(r["symbol"]))
    return {"model": model, "regime": regime, "market": market, "live_bars": state["live"], "live_requested": live_quote is not None, "scanned": total, "evaluated": total - state["failed"], "failed": state["failed"], "longs": longs,
            "scanned_at": dt.datetime.now().isoformat(timespec="seconds")}


async def recommend(
    url: str,
    existing: list[dict[str, Any]],
    budget: float,
    fetch_history: Callable[..., Awaitable[list[dict[str, Any]]]],
    call_tool: Callable[..., Awaitable[Any]],
    price_lookup: Optional[Callable[..., Awaitable[dict[str, Any]]]] = None,
    model: str = "trend",
    scan_result: Optional[dict[str, Any]] = None,
    extra_symbols: Any = (),
    scan_size: Optional[int] = None,
    learned: Optional[dict[str, Any]] = None,
    progress: Optional[Callable[[int, int], None]] = None,
    alpha_on: bool = True,
    confirm_rank: bool = False,
) -> dict[str, Any]:
    """Personalise a scan (passed in, or run now). price_lookup(symbol, eod_close, eod_date) -> {cmp, source, as_of, ...} supplies the
    current cash-market price: setups already below their stop or above their target at that price are skipped, and quantities use it."""
    if model not in MODELS:
        raise ValueError(f"model must be one of {MODELS}")
    if scan_result is None:
        symbols, info, uni = await universe(url, call_tool, extra_symbols, scan_size)
        if not symbols:
            return {"budget": budget, "scanned": 0, "longs_found": 0, "picks": [], "model": model, "note": uni.get("note") or "No stocks to scan."}
        scan_result = await scan(url, symbols, info, fetch_history, model, progress)
        scan_result["universe"] = uni
    held = {str(e.get("symbol", "")).upper() for e in existing}
    port_ret = _portfolio_returns(existing)
    longs: list[dict[str, Any]] = []
    held_skipped = 0
    for l in scan_result["longs"]:
        if l["symbol"] in held:
            held_skipped += 1
            continue
        corr = _corr(l["returns"], port_ret) if port_ret else None
        longs.append({**{k: v for k, v in l.items() if k != "returns"}, "correlation": None if corr is None else round(corr, 2)})
    stale = 0
    if longs:                                   # a stock whose data stopped weeks ago (delisted, renamed, wrong ticker) must not take a place
        newest = max(l["as_of"] for l in longs)
        cutoff = (dt.date.fromisoformat(newest) - dt.timedelta(days=STALE_DAYS)).isoformat()
        fresh = [l for l in longs if l["as_of"] >= cutoff]
        stale, longs = len(longs) - len(fresh), fresh
    market = scan_result.get("market")
    denied: list[dict[str, str]] = []
    if alpha_on and market:                     # market regime + volatility + relative strength: leave out what the conditions argue against
        longs, denied = alpha.apply(longs, market)
    avoided = 0
    if learned and learned.get("model"):
        # A calibration that proved itself on unseen setups: rank by learned edge, and leave out setups the evidence says to avoid.
        kept = []
        for l in longs:
            sc = learning.score(learned["model"], l.get("features") or {})
            if sc:
                l["learned_edge"], l["learned_n"], l["learned_win_prob"] = sc["edge"], sc["n"], sc["win_prob"]
                if sc["edge"] < learning.AVOID_EDGE and sc["n"] >= learning.AVOID_MIN_N:
                    avoided += 1
                    continue
            kept.append(l)
        longs = kept
        longs.sort(key=lambda e: (-e.get("learned_edge", 0.0), -int(e["score"][0]), 2 if e["correlation"] is None else e["correlation"]))
    else:
        # Higher score first, then lowest correlation with the current portfolio.
        def rank_value(e: dict[str, Any]) -> float:
            if not (alpha_on and market and e.get("alpha")):
                return 0.0
            a = e["alpha"]["score"]
            return confirm.rank_value(a, (e.get("confirmation") or {}).get("score")) if confirm_rank else a
        longs.sort(key=lambda e: (-rank_value(e), -int(e["score"][0]), 2 if e["correlation"] is None else e["correlation"]))
    skipped: list[dict[str, Any]] = []
    if price_lookup is None:
        picks = longs[:MAX_PICKS]
    else:
        picks = []
        checked = 0
        for start in range(0, len(longs), PRICE_BATCH):      # keep going down the ranking until there are enough picks that still apply
            if len(picks) >= MAX_PICKS or checked >= MAX_PRICE_CHECKS:
                break
            batch = longs[start:start + PRICE_BATCH]
            checked += len(batch)
            infos = await asyncio.gather(*(price_lookup(p["symbol"], p["entry"], p["as_of"]) for p in batch), return_exceptions=True)
            for p, info in zip(batch, infos):
                if len(picks) >= MAX_PICKS:
                    break
                if isinstance(info, BaseException) or not isinstance(info, dict) or info.get("cmp") is None:
                    info = {"cmp": None, "source": "none", "as_of": None, "change_pct": None, "note": "Current price unavailable."}
                p.update({"cmp": info["cmp"], "cmp_source": info.get("source"), "cmp_as_of": info.get("as_of"),
                          "cmp_change_pct": info.get("change_pct"), "cmp_note": info.get("note"), "cmp_provider": info.get("provider")})
                p["cmp_check"] = technical.check_price(p["entry"], p["stop_loss"], p["target"], info["cmp"]) if info["cmp"] is not None else None
                if p["cmp_check"] and p["cmp_check"]["status"] != "ok":
                    skipped.append({"symbol": p["symbol"], "cmp": info["cmp"], "entry": p["entry"],
                                    "reason": "price is already below its stop" if p["cmp_check"]["status"] == "below_stop" else "price has already reached its target"})
                    continue
                picks.append(p)
    sizing = None
    if alpha_on and market:
        sizing = alpha.size_positions(picks, budget, market)      # equal risk per pick, scaled by the regime; the rest stays in cash
    else:
        each = budget / len(picks) if picks else 0
        for p in picks:
            buy = p.get("cmp") or p["entry"]             # what you would pay now, not last night's close
            p["quantity"] = int(each // buy) if buy else 0
            p["invested"] = round(p["quantity"] * buy, 2)
    return {"budget": budget, "scanned": scan_result["scanned"], "evaluated": scan_result.get("evaluated"), "failed": scan_result.get("failed", 0),
            "longs_found": len(longs), "longs_total": len(scan_result["longs"]), "stale_skipped": stale, "held_skipped": held_skipped, "picks": picks, "skipped_by_price": skipped, "model": model,
            "universe": scan_result.get("universe"), "scanned_at": scan_result.get("scanned_at"), "regime": scan_result.get("regime"),
            "live_bars": scan_result.get("live_bars", 0), "live_requested": scan_result.get("live_requested", False),
            "market": market, "confirm_rank": bool(alpha_on and market and confirm_rank and not (learned and learned.get("model"))), "alpha": {"on": bool(alpha_on and market), "denied": denied[:25], "denied_count": len(denied), "sizing": sizing},
            "learning": ({"used": True, "version": learned.get("version"), "avoided": avoided, "reason": learned.get("reason")} if learned and learned.get("model") else {"used": False})}
