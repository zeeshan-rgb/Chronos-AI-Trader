"""
Who may call Chronos.

- Dashboard and API: a session cookie (given to the browser on this computer)
  or `Authorization: Bearer <token>`.
- MT5 bridge: its own token, valid for /mt5/* only.
- TradingView webhook: the shared secret inside the alert's JSON.
- Host and Origin are checked, so another website open in the browser cannot
  use the local API.

Tokens are made on first use and kept in data_store (never in git, never
logged).
"""
import hashlib
import hmac
import ipaddress
import os
import re
import secrets
from urllib.parse import urlsplit

from .. import config

COOKIE = "chronos_session"
LOCAL_NAMES = {"127.0.0.1", "localhost", "::1"}
MAX_BODY = 64 * 1024


def _token(name, env):
    given = os.getenv(env, "").strip()
    if given:
        return given
    path = config.DATA_DIR / name
    try:
        t = path.read_text(encoding="utf-8").strip()
        if len(t) >= 32:
            return t
    except OSError:
        pass
    t = secrets.token_urlsafe(32)
    path.write_text(t, encoding="utf-8")
    try:
        path.chmod(0o600)
    except OSError:
        pass
    return t


def api_token():
    return _token("api_token.txt", "CHRONOS_API_TOKEN")


def bridge_token():
    return _token("bridge_token.txt", "CHRONOS_BRIDGE_TOKEN")


def session_value():
    return hmac.new(api_token().encode(), b"chronos-session-v1", hashlib.sha256).hexdigest()


def same(a, b):
    return bool(a) and bool(b) and hmac.compare_digest(str(a).encode(), str(b).encode())


def split_host(value):
    """'127.0.0.1:8000' or '[::1]:8000' -> name without port, lower case."""
    try:
        return (urlsplit("//" + (value or "")).hostname or "").lower()
    except ValueError:
        return ""


def host_ok(value):
    name = split_host(value)
    return name in LOCAL_NAMES or name in config.ALLOWED_HOSTS


def is_loopback(client):
    try:
        return ipaddress.ip_address(client or "").is_loopback
    except ValueError:
        return False


def may_auto_login(request):
    """The browser on this computer gets a session without typing a token.
    Never when Chronos is set up for remote use or sits behind a proxy."""
    h = request.headers
    return (not config.ALLOWED_HOSTS
            and is_loopback(request.client.host if request.client else "")
            and split_host(h.get("host")) in LOCAL_NAMES
            and not any(k in h for k in ("x-forwarded-for", "forwarded", "x-real-ip")))


def has_session(request):
    auth = request.headers.get("authorization", "")
    if auth.lower().startswith("bearer ") and same(auth[7:].strip(), api_token()):
        return True
    return same(request.cookies.get(COOKIE), session_value())


def check(request):
    """(status, message) to refuse with, or None to let the request through."""
    h, path = request.headers, request.url.path
    if not host_ok(h.get("host")):
        return 421, "unknown host"
    try:
        if int(h.get("content-length") or 0) > MAX_BODY:
            return 413, "request too large"
    except ValueError:
        return 400, "bad content length"
    if path == "/webhook/tradingview":
        return None                      # checks its own secret
    if path == "/mt5" or path.startswith("/mt5/"):
        return None if same(h.get("x-bridge-token"), bridge_token()) \
            else (401, "bridge token missing or wrong")
    origin = h.get("origin")
    if origin and origin != "null":
        o = urlsplit(origin)
        if (o.netloc or "").lower() != (h.get("host") or "").lower():
            return 403, "cross-site request refused"
    elif origin == "null" and request.method not in ("GET", "HEAD"):
        return 403, "cross-site request refused"
    if path in ("/", "/login") or path.startswith("/static/"):
        return None
    return None if has_session(request) else (401, "sign in first")


# ------------------------------------------------ keep secrets out of text
_KEYISH = re.compile(r"(?i)((?:key|token|secret|password)[\"']?\s*[=:]\s*[\"']?)[^\s&\"',}]+")


def redact(text):
    """Remove credentials from anything about to be logged or returned."""
    out = str(text)
    for k, v in os.environ.items():
        if len(v) >= 6 and re.search(r"KEY|SECRET|PASSWORD|TOKEN", k) and v in out:
            out = out.replace(v, "[hidden]")
    return _KEYISH.sub(r"\1[hidden]", out)
