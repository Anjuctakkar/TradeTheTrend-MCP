"""Approximate order flow from repeated quotes: volume classification, touch and book pressure, windows and resets. Run: python tests/test_flow.py"""
import os, random, sys
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import flow  # noqa: E402


def feed(tape, sym, prices, vol_step=1000, t0=1000.0, gap=60.0, spread=0.10, bq=500, aq=500, vols=None):
    vol = 0
    for i, p in enumerate(prices):
        vol += (vols[i] if vols else vol_step)
        tape.add(sym, {"ltp": p, "volume": vol, "bid": round(p - spread / 2, 2), "ask": round(p + spread / 2, 2), "bid_qty": bq, "ask_qty": aq}, now=t0 + i * gap)
    return t0 + (len(prices) - 1) * gap


def test_a_steady_rise_reads_as_buying_and_a_steady_fall_as_selling():
    up, down = flow.Tape(), flow.Tape()
    rnd = random.Random(1)
    now = feed(up, "UP", [100 + i * 0.12 + rnd.gauss(0, 0.03) for i in range(12)])
    s = up.summary("UP", now=now)
    assert s["available"] and s["delta_ratio"] > 0.4 and s["buy_volume"] > s["sell_volume"] and s["price_change_pct"] > 0.5 and s["samples"] == 12
    now = feed(down, "DN", [100 - i * 0.12 + rnd.gauss(0, 0.03) for i in range(12)])
    s = down.summary("DN", now=now)
    assert s["available"] and s["delta_ratio"] < -0.4 and s["sell_volume"] > s["buy_volume"]


def test_no_price_change_is_a_neutral_split_and_volume_is_conserved():
    t = flow.Tape(); now = feed(t, "FLAT", [100.0, 100.0, 100.0, 100.0, 100.01, 100.0, 100.0, 100.0])
    s = t.summary("FLAT", now=now)
    assert s["available"] and abs(s["delta_ratio"]) < 0.25
    assert abs(s["buy_volume"] + s["sell_volume"] - s["window_volume"]) <= 2 and s["window_volume"] == 7000           # 8 snapshots, 7 intervals of 1,000


def test_more_volume_on_the_rising_intervals_gives_a_stronger_reading():
    a, b = flow.Tape(), flow.Tape()
    prices = [100, 100.2, 100.1, 100.3, 100.2, 100.4, 100.3, 100.5]
    na = feed(a, "X", prices, vols=[1000, 3000, 500, 3000, 500, 3000, 500, 3000]); nb = feed(b, "X", prices, vols=[1000, 500, 3000, 500, 3000, 500, 3000, 500])
    assert a.summary("X", now=na)["delta_ratio"] > b.summary("X", now=nb)["delta_ratio"]                              # volume on the up-moves vs on the pullbacks


def test_touch_and_book_pressure():
    t = flow.Tape()
    for i in range(8):                                                           # last trade at the offer, big bid, small offer
        p = 100 + i * 0.05
        t.add("B", {"ltp": p + 0.05, "volume": 1000 * (i + 1), "bid": p - 0.05, "ask": p + 0.05, "bid_qty": 900, "ask_qty": 100}, now=1000 + i * 60)
    s = t.summary("B", now=1000 + 7 * 60)
    assert s["touch"] > 0.9 and abs(s["imbalance"] - 0.8) < 1e-9 and s["basis"] == "volume, price and the best bid/offer"
    s2 = flow.Tape()
    for i in range(8):
        p = 100 - i * 0.05
        s2.add("S", {"ltp": p - 0.05, "volume": 1000 * (i + 1), "bid": p - 0.05, "ask": p + 0.05, "bid_qty": 100, "ask_qty": 900}, now=1000 + i * 60)
    r = s2.summary("S", now=1000 + 7 * 60); assert r["touch"] < -0.9 and r["imbalance"] < -0.7
    v = flow.Tape(); feed_no_book = [v.add("N", {"ltp": 100 + i * 0.1, "volume": 1000 * (i + 1)}, now=1000 + i * 60) for i in range(8)]
    n = v.summary("N", now=1000 + 7 * 60); assert n["available"] and n["touch"] is None and n["imbalance"] is None and "volume and price only" in n["basis"]


def test_it_says_when_it_does_not_know_yet():
    t = flow.Tape(); now = feed(t, "E", [100, 100.1, 100.2])
    s = t.summary("E", now=now); assert not s["available"] and s["samples"] == 3 and "still building" in s["reason"]
    t2 = flow.Tape(); now = feed(t2, "F", [100 + i * 0.01 for i in range(8)], gap=10.0)                           # plenty of snapshots but only 70 seconds
    assert not t2.summary("F", now=now)["available"]
    assert not flow.Tape().summary("NONE", now=5.0)["available"]
    t3 = flow.Tape()
    for i in range(8): t3.add("Z", {"ltp": 100 + i * 0.1, "volume": 5000}, now=1000 + i * 60)                    # no shares traded at all
    z = t3.summary("Z", now=1000 + 7 * 60); assert not z["available"] and "No shares traded" in z["reason"]


def test_old_snapshots_leave_the_window_and_a_new_session_resets():
    t = flow.Tape(); now = feed(t, "W", [100 + i * 0.1 for i in range(8)], t0=1000.0)
    assert t.summary("W", now=now)["available"] and not t.summary("W", now=now + 2000)["available"]                 # an hour later the snapshots are too old
    for i in range(3): t.add("W", {"ltp": 101, "volume": 100 * (i + 1)}, now=now + 100 + i)                          # volume fell: a new session
    assert len(t._s["W"]) == 3 and t._s["W"][0]["vol"] == 100


def test_repeated_identical_quotes_are_ignored_and_junk_is_refused():
    t = flow.Tape(); q = {"ltp": 100.0, "volume": 1000, "bid": 99.95, "ask": 100.05, "bid_qty": 10, "ask_qty": 20}
    assert t.add("R", q, now=1) is True and t.add("R", dict(q), now=2) is False and t.add("R", {**q, "ltp": 100.05}, now=3) is True and len(t._s["R"]) == 2
    assert t.add("R", {"ltp": None, "volume": 5}, now=4) is False and t.add("R", {"ltp": 100, "volume": None}, now=4) is False and t.add("R", {"ltp": 0, "volume": 5}, now=4) is False
    big = flow.Tape()
    for i in range(flow.MAX_SAMPLES + 50): big.add("M", {"ltp": 100 + (i % 7) * 0.01, "volume": i + 1}, now=i)
    assert len(big._s["M"]) == flow.MAX_SAMPLES


if __name__ == "__main__":
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn(); print("ok", name)
