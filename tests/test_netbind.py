"""Default address 127.0.0.2 and port 8200, what counts as this computer, the startup guard and the Settings check. Run: python tests/test_netbind.py"""
import os, socket, sys, types
ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, ROOT)
import netbind  # noqa: E402


def with_env(**kw):
    class Ctx:
        def __enter__(self):
            self.old = {k: os.environ.get(k) for k in ("DASHBOARD_HOST", "DASHBOARD_PORT", "PORT")}
            for k in self.old: os.environ.pop(k, None)
            os.environ.update({k: v for k, v in kw.items() if v is not None})
        def __exit__(self, *a):
            for k, v in self.old.items():
                os.environ.pop(k, None)
                if v is not None: os.environ[k] = v
    return Ctx()


def test_defaults_and_overrides():
    assert (netbind.DEFAULT_HOST, netbind.DEFAULT_PORT) == ("127.0.0.2", 8200)
    with with_env(): assert netbind.resolve() == ("127.0.0.2", 8200)
    with with_env(DASHBOARD_HOST="127.0.0.1", DASHBOARD_PORT="9001"): assert netbind.resolve() == ("127.0.0.1", 9001)
    with with_env(DASHBOARD_PORT="9001", PORT="10000"): assert netbind.resolve() == ("127.0.0.2", 10000)          # the host's own PORT wins
    with with_env(DASHBOARD_HOST="  ", DASHBOARD_PORT=" "): assert netbind.resolve() == ("127.0.0.2", 8200)        # blanks fall back to the defaults
    for bad in ("abc", "0", "70000", "-5"):
        with with_env(DASHBOARD_PORT=bad):
            try: netbind.resolve(); raise AssertionError(bad)
            except ValueError as e: assert "port" in str(e).lower()


def test_what_counts_as_this_computer():
    for ok in ("127.0.0.1", "127.0.0.2", "127.255.255.254", "::1", "[::1]", "::ffff:127.0.0.1", "::ffff:127.0.0.2", "localhost", "LOCALHOST", " 127.0.0.2 "):
        assert netbind.is_loopback(ok), ok
    for bad in ("0.0.0.0", "::", "192.168.1.5", "10.0.0.7", "8.8.8.8", "128.0.0.1", "126.255.255.255", "example.com", "", None, "127.0.0", "127.0.0.2.5", "::ffff:10.0.0.1"):
        assert not netbind.is_loopback(bad), bad


def _startup(env, auth_enabled=False):
    src = open(os.path.join(ROOT, "server.py"), encoding="utf-8").read()
    block = src[src.index('if __name__ == "__main__":'):]
    ran = []
    ns = {"__name__": "__main__", "netbind": netbind, "auth": types.SimpleNamespace(AUTH_ENABLED=auth_enabled), "print": lambda *a, **k: ran.append(("print", a[0])),
          "uvicorn": types.SimpleNamespace(run=lambda app, host, port: ran.append(("run", app, host, port))), "os": os}
    with with_env(**env):
        try: exec(block, ns); return ran, None
        except SystemExit as e: return ran, str(e)


def test_startup_uses_the_new_default_and_keeps_the_safety_guard():
    ran, err = _startup({})
    assert err is None and ("run", "server:app", "127.0.0.2", 8200) in ran and any("http://127.0.0.2:8200" in str(r) for r in ran if r[0] == "print")
    ran, err = _startup({"DASHBOARD_HOST": "127.0.0.1", "DASHBOARD_PORT": "8000"}); assert err is None and ("run", "server:app", "127.0.0.1", 8000) in ran
    ran, err = _startup({"DASHBOARD_HOST": "0.0.0.0"}); assert err and "Refusing to listen on 0.0.0.0" in err and "sign-in" in err and not any(r[0] == "run" for r in ran)
    ran, err = _startup({"DASHBOARD_HOST": "192.168.1.5"}); assert err and "Refusing" in err
    ran, err = _startup({"DASHBOARD_HOST": "0.0.0.0", "PORT": "10000"}, auth_enabled=True); assert err is None and ("run", "server:app", "0.0.0.0", 10000) in ran     # fine behind a sign-in
    ran, err = _startup({"DASHBOARD_PORT": "eighty"}); assert err and "not a number" in err and not any(r[0] == "run" for r in ran)


def _require_local():
    src = open(os.path.join(ROOT, "settings_routes.py"), encoding="utf-8").read()
    block = src[src.index("def _require_local"):src.index("def _hint")]
    class HTTPException(Exception):
        def __init__(self, code, msg): self.code, self.msg = code, msg
    state = {"auth": False}
    ns = {"HTTPException": HTTPException, "netbind": netbind, "auth": types.SimpleNamespace(), "Request": object}
    ns["auth"] = types.SimpleNamespace(AUTH_ENABLED=False)
    exec(block, ns)
    return ns["_require_local"], HTTPException


def test_settings_accept_any_loopback_client_and_refuse_others():
    fn, Http = _require_local()
    req = lambda host: types.SimpleNamespace(client=None if host is None else types.SimpleNamespace(host=host), state=types.SimpleNamespace())
    for host in ("127.0.0.1", "127.0.0.2", "::1", "::ffff:127.0.0.2", "localhost"): assert fn(req(host)) is None, host
    for host in ("192.168.1.9", "10.1.2.3", "8.8.8.8", "", None):
        try: fn(req(host)); raise AssertionError(host)
        except Http as e: assert e.code == 403 and "computer running the dashboard" in e.msg
    assert "LOCAL_HOSTS" not in open(os.path.join(ROOT, "settings_routes.py"), encoding="utf-8").read()


def test_127_0_0_2_really_accepts_connections_on_this_machine():
    srv = socket.socket(); srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    try:
        srv.bind(("127.0.0.2", 0))
    except OSError as e:                                                       # e.g. macOS without the alias: say so rather than fail
        print("  (skipped: this machine cannot bind 127.0.0.2:", e, ")"); srv.close(); return
    srv.listen(1); port = srv.getsockname()[1]
    c = socket.create_connection(("127.0.0.2", port), timeout=3); conn, peer = srv.accept()
    assert netbind.is_loopback(peer[0]) and netbind.is_loopback(srv.getsockname()[0])                # whatever source address the OS picks, it counts as this computer
    c.sendall(b"hi"); assert conn.recv(2) == b"hi"; c.close(); conn.close(); srv.close()


if __name__ == "__main__":
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn(); print("ok", name)
