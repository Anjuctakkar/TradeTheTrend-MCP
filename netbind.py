"""
Where the dashboard listens by default, and what counts as "this computer".

Defaults: address 127.0.0.2, port 8200 (the whole 127.x.x.x range is loopback: it only ever accepts connections from the same computer).
Override with the environment (or .env): DASHBOARD_HOST and DASHBOARD_PORT; a host's own PORT variable (Render and similar) wins over DASHBOARD_PORT.

is_loopback() is the one rule used both when starting (refuse to listen on a non-local address without a password) and in Settings (only this
computer may change the API key when sign-in is not configured). It accepts any 127.x.x.x address, ::1, IPv4-mapped loopback addresses and "localhost".
"""
import ipaddress
import os

DEFAULT_HOST = "127.0.0.2"
DEFAULT_PORT = 8200


def is_loopback(host: object) -> bool:
    h = str(host or "").strip().strip("[]").lower()
    if h == "localhost":
        return True
    try:
        ip = ipaddress.ip_address(h.split("%")[0])        # a scope id such as fe80::1%lo0 is dropped
    except ValueError:
        return False
    mapped = getattr(ip, "ipv4_mapped", None)
    return bool((mapped or ip).is_loopback)


def resolve() -> tuple[str, int]:
    """(host, port) from DASHBOARD_HOST and PORT / DASHBOARD_PORT, falling back to the defaults. Raises ValueError for a port that is not a number."""
    host = (os.getenv("DASHBOARD_HOST") or "").strip() or DEFAULT_HOST
    raw = (os.getenv("PORT") or os.getenv("DASHBOARD_PORT") or "").strip()
    try:
        port = int(raw) if raw else DEFAULT_PORT
    except ValueError:
        raise ValueError(f"The port '{raw}' is not a number. Check PORT and DASHBOARD_PORT in the environment or the .env file.")
    if not 1 <= port <= 65535:
        raise ValueError(f"The port {port} is outside 1 to 65535.")
    return host, port
