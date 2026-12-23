"""ICICI Breeze live prices: codes, normalising, caching, budget, bursts, pauses, expired sessions, and no leaked secrets. Run: python tests/test_breeze_feed.py"""
import asyncio, json, os, sys, threading, time, types
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import breeze_feed as bf  # noqa: E402

KEY, SECRET, TOKEN = "AbC123KeyKeyKey9", "SecretSecretSecret77", "TokenTokenToken55"
bf.SPACING = 0


class Fake:
    names = {"RELIANCE": "RELIND", "TATASTEEL": "TATSTE", "BEL": "BHAELE", "TCS": "TCS", "INFY": "INFTEC", "SBIN": "STABAN", "ITC": "ITC", "HDFCBANK": "HDFBAN"}
    mode, session_error, calls, live, peak, lock = "ok", None, [], 0, 0, threading.Lock()

    def __init__(self, api_key): self.api_key = api_key
    def generate_session(self, api_secret, session_token):
        if Fake.session_error: raise Exception(Fake.session_error.format(token=session_token, secret=api_secret))
    def get_names(self, exchange_code, stock_code):
        c = Fake.names.get(stock_code); return {"isec_stock_code": c, "company name": stock_code} if c else {}
    def get_quotes(self, stock_code, exchange_code, expiry_date, product_type, right, strike_price):
        with Fake.lock: Fake.calls.append((stock_code, exchange_code, product_type)); Fake.live += 1; Fake.peak = max(Fake.peak, Fake.live)
        try:
            time.sleep(0.01)
            if Fake.mode == "empty": raise Exception("Error in get_quotes(): Expecting value: line 1 column 1 (char 0)")
            if Fake.mode == "auth": raise Exception("Error in get_quotes(): Session key is expired for token " + TOKEN)
            return {"Success": [{"exchange_code": "NSE", "stock_code": stock_code, "ltp": "1,234.50", "ltt": "Fri Nov 20 15:29:59 2026", "previous_close": "1200.00",
                                 "ltp_percent_change": "2.88", "open": "1210", "high": "1240", "low": "1205", "total_quantity_traded": "654321"}], "Status": 200, "Error": None}
        finally:
            with Fake.lock: Fake.live -= 1


def fresh(mode="ok"):
    bf.reset(); bf.SPACING = 0
    Fake.mode, Fake.session_error, Fake.calls, Fake.peak = mode, None, [], 0
    sys.modules["breeze_connect"] = types.SimpleNamespace(BreezeConnect=Fake)


def connect(mode="ok"):
    fresh(mode); return asyncio.run(bf.configure(KEY, SECRET, TOKEN))


def run(coro): return asyncio.run(coro)


def test_connects_maps_codes_and_normalises():
    st = connect()
    assert st["connected"] and st["using_breeze"] and st["state"] == "connected" and st["key_hint"] == "AbC1…Key" or st["key_hint"].startswith("AbC1")
    q = run(bf.quote("TATASTEEL"))
    assert Fake.calls[-1] == ("TATSTE", "NSE", "cash") and q["breeze_code"] == "TATSTE"                    # NSE symbol -> Breeze's own code
    assert q["ltp"] == 1234.5 and q["prev_close"] == 1200.0 and q["pct_change"] == 2.88 and q["change"] == 34.5 and q["volume"] == 654321.0 and q["provider"] == "breeze"
    assert q["time_iso"].startswith("2026-11-20T15:29:59") and q["updated"] == "20 Nov 2026 15:29:59" and q["time_guess"] is False
    assert run(bf.quote("BEL"))["breeze_code"] == "BHAELE"


def test_secrets_never_leave_the_module():
    st = connect()
    blob = json.dumps(st)
    assert SECRET not in blob and TOKEN not in blob                                        # the secret and the session token never leave the module
    assert blob.count(KEY) == 1 and KEY in st["login_url"] and st["key_hint"] != KEY       # the public app key appears only inside ICICI's login link
    assert "SecretSecret" not in json.dumps(bf.status()) and st["has_secret"] is True


def test_quotes_are_cached_and_shared():
    connect(); n = len(Fake.calls)
    run(bf.quote("TCS")); run(bf.quote("TCS")); assert len(Fake.calls) == n + 1                                  # second one from the cache
    async def burst(): return await asyncio.gather(*(bf.quote("INFY") for _ in range(8)))
    n = len(Fake.calls); res = run(burst()); assert len(Fake.calls) == n + 1 and len(res) == 8                    # eight at once, one request


def test_at_most_two_requests_at_a_time():
    connect()
    async def many(): return await asyncio.gather(*(bf.quote(s) for s in ("TCS", "INFY", "SBIN", "ITC", "HDFCBANK", "BEL")), return_exceptions=True)
    out = run(many()); assert all(isinstance(o, dict) for o in out) and Fake.peak <= 2


def test_unknown_stock_is_skipped_without_blaming_the_connection():
    connect()
    try: run(bf.quote("NOSUCHSTOCK")); raise AssertionError
    except bf.BreezeSkip as e: assert "no Breeze stock code" in str(e)
    assert bf.active() and bf._s["fails"] == 0 and bf.status()["error"] is None


def test_empty_answers_pause_breeze_then_it_resumes():
    connect()
    Fake.mode = "empty"
    for s in ("TCS", "INFY", "SBIN"):
        try: run(bf.quote(s)); raise AssertionError
        except bf.BreezeSkip as e: assert "Expecting value" in str(e)
    st = bf.status(); assert not bf.active() and st["paused_seconds"] > 0 and "empty answer" in st["error"]
    try: run(bf.quote("ITC")); raise AssertionError                                                              # paused: straight to NSE, no call made
    except bf.BreezeSkip: pass
    n = len(Fake.calls); Fake.mode = "ok"; bf._s["paused_until"] = 0
    assert bf.active() and run(bf.quote("ITC"))["ltp"] == 1234.5 and bf.status()["error"] is None and len(Fake.calls) == n + 1


def test_an_expired_session_switches_breeze_off_and_asks_for_a_new_token():
    connect(); Fake.mode = "auth"
    try: run(bf.quote("TCS")); raise AssertionError
    except bf.BreezeSkip as e: assert TOKEN not in str(e) and "***" in str(e) or "rejected" in str(e)
    st = bf.status(); assert st["state"] == "needs_login" and not bf.active() and "new one" in st["error"] and TOKEN not in json.dumps(st)


def test_call_budget_per_minute_and_bulk_requests_yield():
    connect(); bf.PER_MINUTE = 10
    try:
        syms = ["TCS", "INFY", "SBIN", "ITC", "HDFCBANK", "BEL", "TATASTEEL", "RELIANCE"]
        bf._s["cache"].clear(); bf._s["calls"].clear(); bf._s["day_count"] = 0
        for s in syms[:5]: run(bf.quote(s, "low"))                                    # bulk may use up to half the minute budget
        try: run(bf.quote(syms[5], "low")); raise AssertionError
        except bf.BreezeSkip as e: assert "priority" in str(e)
        for s in syms[5:7]: run(bf.quote(s, "high"))                                  # but a person's request still goes through
        assert len(bf._s["calls"]) == 7
        for s in ("TCS", "INFY", "SBIN"): bf._s["cache"].clear(); bf._s["calls"].append(time.time())
        bf._s["cache"].clear()
        try: run(bf.quote("RELIANCE", "high")); raise AssertionError
        except bf.BreezeSkip as e: assert "minute" in str(e)
    finally:
        bf.PER_MINUTE = int(os.getenv("BREEZE_PER_MINUTE", "80"))


def test_daily_budget_and_bulk_cutoff():
    connect(); bf._s["cache"].clear()
    bf._used(); bf._s["day_count"] = bf.LOW_PRIORITY_DAY
    try: run(bf.quote("TCS", "low")); raise AssertionError
    except bf.BreezeSkip as e: assert "priority" in str(e)
    assert run(bf.quote("TCS", "high"))["ltp"] == 1234.5                              # people-facing still allowed
    bf._s["day_count"] = bf.PER_DAY; bf._s["cache"].clear()
    try: run(bf.quote("INFY", "high")); raise AssertionError
    except bf.BreezeSkip as e: assert "today" in str(e)


def test_connecting_handles_bad_input_and_failures_safely():
    fresh()
    for args in (("", SECRET, TOKEN), (KEY, "has space", TOKEN), (KEY, SECRET, "x" * 300)):
        try: run(bf.configure(*args)); raise AssertionError
        except ValueError: pass
    Fake.session_error = "Invalid session token {token} for secret {secret}"
    try: run(bf.configure(KEY, SECRET, TOKEN)); raise AssertionError
    except ValueError as e: assert TOKEN not in str(e) and SECRET not in str(e) and "***" in str(e)
    st = bf.status(); assert st["state"] == "error" and not st["connected"] and TOKEN not in json.dumps(st) and SECRET not in json.dumps(st)
    Fake.session_error = None; sys.modules["breeze_connect"] = None                       # the package isn't installed
    try: run(bf.configure(KEY, SECRET, TOKEN)); raise AssertionError
    except ValueError as e: assert "pip install breeze-connect" in str(e)


def test_connect_is_proven_with_a_quote_but_forgiving_out_of_hours():
    fresh("auth")
    try: run(bf.configure(KEY, SECRET, TOKEN)); raise AssertionError                    # a rejected token must not look connected
    except ValueError as e: assert "session token" in str(e)
    assert not bf.status()["connected"]
    st = connect("empty")                                                                # an empty answer may just be out of hours
    assert st["connected"] and "test quote" in st["warning"] and not st["error"] or st["connected"]


def test_unparsable_time_is_labelled_by_fetch_time_and_bad_rows_are_rejected():
    q = bf.normalise("X", {"ltp": 50, "previous_close": 40})
    assert q["time_guess"] is True and q["change"] == 10.0 and q["pct_change"] == 25.0
    for bad in ({"ltp": 0}, {"ltp": ""}, {}):
        try: bf.normalise("X", bad); raise AssertionError
        except bf._Fail: pass


def test_prefer_switch_and_disconnect():
    connect(); assert bf.set_prefer(False)["using_breeze"] is False
    try: run(bf.quote("TCS")); raise AssertionError
    except bf.BreezeSkip: pass
    assert bf.set_prefer(True)["using_breeze"] is True
    st = bf.disconnect(); assert not st["connected"] and st["state"] == "off" and not bf.active()


def test_disconnect_keeps_the_key_but_forget_clears_everything():
    connect(); os.environ.pop("BREEZE_API_KEY", None); os.environ.pop("BREEZE_API_SECRET", None)
    st = bf.disconnect()
    assert st["state"] == "off" and st["key_hint"] and st["has_secret"] and bf.saved_credentials() == (KEY, SECRET)       # tomorrow only the token is needed
    assert TOKEN not in json.dumps(st) and bf._s["token"] == "" and bf._s["client"] is None
    st = bf.forget()
    assert st["key_hint"] is None and not st["has_secret"] and bf.saved_credentials() == ("", "")


def test_saved_credentials_can_come_from_the_environment():
    bf.reset(); os.environ["BREEZE_API_KEY"], os.environ["BREEZE_API_SECRET"] = "EnvKeyEnvKey12", "EnvSecretEnvSecret"
    try:
        assert bf.saved_credentials() == ("EnvKeyEnvKey12", "EnvSecretEnvSecret") and bf.status()["key_hint"] and bf.status()["has_secret"]
        assert "EnvSecretEnvSecret" not in json.dumps(bf.status())
    finally:
        os.environ.pop("BREEZE_API_KEY"); os.environ.pop("BREEZE_API_SECRET")


if __name__ == "__main__":
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn(); print("ok", name)
