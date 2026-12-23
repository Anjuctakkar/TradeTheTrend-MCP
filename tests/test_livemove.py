"""Combining price action, live technicals, order flow and the market into the current move. Run: python tests/test_livemove.py"""
import copy, os, sys
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import livemove as lm  # noqa: E402

Q_UP = {"ltp": 102.4, "open": 100.2, "high": 102.6, "low": 100.1, "prev_close": 100.0, "pct_change": 2.4}
TECH_UP = {"sma20": 99.0, "sma50": 96.0, "macd": 1.2, "macd_signal": 0.8, "rsi": 63, "atr_pct": 2.0, "prev_high": 101.5, "prev_low": 98.7}
FLOW_UP = {"available": True, "samples": 12, "span_s": 660, "buy_volume": 70000, "sell_volume": 30000, "delta_ratio": 0.4, "touch": 0.6, "imbalance": 0.3}
MKT_UP = {"regime": "risk_on", "regime_label": "Risk-on", "regime_score": 78, "nifty_chg": 0.9}
FLOW_WAIT = {"available": False, "samples": 3, "span_s": 120, "reason": "Order flow is still building: 3 of 6 snapshots over 2.0 of 3 minutes. Keep the Live tab refreshing."}


def mirror(q, tech, flow, mkt):
    """The same picture upside down: every sign reversed."""
    q2 = {**q, "ltp": 200 - q["ltp"], "high": 200 - q["low"], "low": 200 - q["high"], "prev_close": 100.0, "pct_change": -q["pct_change"]}
    t2 = {**tech, "sma20": 200 - tech["sma20"], "sma50": 200 - tech["sma50"], "macd": -tech["macd"], "macd_signal": -tech["macd_signal"], "rsi": 100 - tech["rsi"],
          "prev_high": 200 - tech["prev_low"], "prev_low": 200 - tech["prev_high"]}
    f2 = {**flow, "buy_volume": flow["sell_volume"], "sell_volume": flow["buy_volume"], "delta_ratio": -flow["delta_ratio"], "touch": -flow["touch"], "imbalance": -flow["imbalance"]}
    m2 = {**mkt, "regime": "risk_off", "regime_label": "Risk-off", "nifty_chg": -mkt["nifty_chg"]}
    return q2, t2, f2, m2


def test_everything_pointing_up_is_a_strong_high_confidence_up_move():
    r = lm.assess(Q_UP, TECH_UP, FLOW_UP, MKT_UP)
    assert r["direction"] == "up" and r["strength"] == "strong" and r["label"] == "Up move, strong" and r["confidence"] == "high"
    assert r["agree"] == 4 and r["available"] == 4 and r["conflicts"] == [] and r["flow_available"] and r["score"] >= 0.5
    c = r["components"]
    assert all(c[k]["score"] > 0.3 for k in c) and abs(sum(c[k]["weight"] for k in c) - 1) < 0.01 and c["price"]["weight"] == 0.3
    assert any("2.4% today" in n or "2.40% today" in n for n in c["price"]["notes"]) and any("Above yesterday's high" in n for n in c["price"]["notes"])
    assert any("buying" in n for n in c["flow"]["notes"]) and any("Nifty is up 0.90%" in n for n in c["market"]["notes"]) and any("beating" in n for n in c["market"]["notes"])


def test_the_mirror_image_is_an_equally_strong_down_move():
    q, t, f, m = mirror(Q_UP, TECH_UP, FLOW_UP, MKT_UP)
    r, up = lm.assess(q, t, f, m), lm.assess(Q_UP, TECH_UP, FLOW_UP, MKT_UP)
    assert r["direction"] == "down" and r["label"] == "Down move, strong" and r["confidence"] == "high" and r["conflicts"] == []
    assert abs(r["score"] + up["score"]) < 0.12                                                    # same size, opposite sign (the range-position term is not perfectly symmetric)


def test_a_rise_on_selling_flow_in_a_falling_market_is_flagged_not_hidden():
    flow = {**FLOW_UP, "delta_ratio": -0.5, "touch": -0.7, "imbalance": -0.4, "buy_volume": 25000, "sell_volume": 75000}
    mkt = {"regime": "risk_off", "regime_label": "Risk-off", "regime_score": 25, "nifty_chg": -1.1}
    r = lm.assess(Q_UP, TECH_UP, flow, mkt)                                                        # price and technicals up; flow and market down
    assert r["direction"] == "mixed" and r["label"] == "Mixed signals" and r["strength"] is None and r["confidence"] is None
    assert any("Price action and Technicals point up, while Order flow and Market point down" in c for c in r["conflicts"]) and any("Order flow disagrees" in c and "selling" in c for c in r["conflicts"])
    assert r["components"]["flow"]["score"] < -0.3 and r["components"]["market"]["score"] < -0.3 and r["components"]["price"]["score"] > 0.3
    q = {**Q_UP, "ltp": 97.6, "pct_change": -2.4, "high": 100.2, "low": 97.5}                       # a fall into bullish flow, technicals and market
    r2 = lm.assess(q, TECH_UP, FLOW_UP, MKT_UP)
    assert r2["direction"] in ("mixed", "none", "down") and (r2["direction"] != "mixed" or any("buying" in c for c in r2["conflicts"]))


def test_one_dissenting_part_lowers_confidence_but_keeps_the_direction():
    flow = {**FLOW_UP, "delta_ratio": -0.45, "touch": -0.2, "imbalance": -0.3}
    r = lm.assess(Q_UP, TECH_UP, flow, MKT_UP)
    assert r["direction"] == "up" and r["agree"] == 3 and r["conflicts"] and "Order flow disagrees" in r["conflicts"][0] and r["confidence"] == "medium"
    r2 = lm.assess(Q_UP, TECH_UP, FLOW_UP, MKT_UP); assert r2["confidence"] == "high" and r["score"] < r2["score"]


def test_missing_order_flow_is_left_out_and_the_rest_re_weighted():
    r = lm.assess(Q_UP, TECH_UP, FLOW_WAIT, MKT_UP)
    assert r["flow_available"] is False and r["available"] == 3 and r["components"]["flow"]["score"] is None and r["components"]["flow"]["weight"] == 0.0
    assert "still building" in r["components"]["flow"]["notes"][0] and abs(sum(c["weight"] for c in r["components"].values()) - 1) < 0.01
    w = {k: lm.WEIGHTS[k] for k in ("price", "technicals", "market")}; tot = sum(w.values())
    expect = sum(w[k] * r["components"][k]["score"] for k in w) / tot
    assert abs(r["score"] - expect) < 0.002 and r["direction"] == "up" and r["confidence"] == "medium"        # never "high" without order flow
    assert lm.assess(Q_UP, TECH_UP, None, MKT_UP)["flow_available"] is False


def test_no_clear_move_when_the_parts_cancel_or_are_small():
    q = {"ltp": 100.1, "high": 100.5, "low": 99.7, "prev_close": 100.0, "pct_change": 0.1}
    tech = {**TECH_UP, "macd": -0.1, "macd_signal": 0.1, "rsi": 49, "sma20": 100.4, "prev_high": 101.0, "prev_low": 99.0}
    flow = {**FLOW_UP, "delta_ratio": 0.02, "touch": 0.0, "imbalance": -0.05}
    r = lm.assess(q, tech, flow, {"regime": "cautious", "nifty_chg": 0.05})
    assert r["direction"] == "none" and r["strength"] is None and r["label"] == "No clear move" and r["confidence"] is None and r["conflicts"] == [] and abs(r["score"]) < 0.25


def test_each_part_handles_missing_data():
    assert lm.price_component({"ltp": None}, {})[0] is None and lm.technical_component({}, 100.0)[0] is None and lm.market_component(1.0, None)[0] is None
    assert lm.market_component(1.0, {"regime": "unknown"})[0] is None
    s, n = lm.price_component({"ltp": 100.0, "prev_close": 99.0, "high": 100.0, "low": 100.0}, {})                # no ATR, no range: the change still counts
    assert s is not None and s > 0 and len(n) >= 1
    s, _ = lm.technical_component({"rsi": 80}, None); assert s == 0.3                                               # stretched high is damped, not read as strong
    s, _ = lm.technical_component({"rsi": 20}, None); assert s == -0.3
    r = lm.assess({"ltp": 100.0}, {}, None, None); assert r["direction"] == "none" and r["available"] == 0 and r["score"] == 0
    only_market = lm.assess({"ltp": 100.0, "pct_change": 0.5}, {}, None, {"regime": "risk_on", "nifty_chg": 1.0})
    assert only_market["available"] >= 1 and only_market["components"]["market"]["weight"] <= 1.0


def test_flow_parts_are_weighted_and_degrade_gracefully():
    full = lm.flow_component({**FLOW_UP, "delta_ratio": 0.5, "touch": 0.0, "imbalance": 0.0})[0]
    assert abs(full - 0.3) < 1e-6                                                                                  # 0.6 x 0.5 of (0.6 + 0.25 + 0.15)... = 0.30
    only = lm.flow_component({**FLOW_UP, "delta_ratio": 0.5, "touch": None, "imbalance": None})[0]
    assert abs(only - 0.5) < 1e-6                                                                                  # volume and price only: the delta alone
    assert lm.flow_component(None)[0] is None


if __name__ == "__main__":
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn(); print("ok", name)
