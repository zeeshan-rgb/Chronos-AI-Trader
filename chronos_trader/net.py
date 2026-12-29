"""
Downloads that read the list of trusted certificates once.

`requests.get` reads that list from disk again for every call, which cost more
processor time than everything else Chronos does together. Here one checked
context is kept and used by every call. Certificates and host names are checked
as before, and every call still opens its own connection, so none is left half
dead when the PC sleeps.
"""
import threading
import time

import requests
from requests.adapters import HTTPAdapter
from urllib3.util.ssl_ import create_urllib3_context

_lock = threading.Lock()
_context = None


def context():
    global _context
    with _lock:
        if _context is None:
            c = create_urllib3_context()           # checks certificate and host name
            c.load_verify_locations(requests.certs.where())
            _context = c
        return _context


class _Adapter(HTTPAdapter):
    def init_poolmanager(self, *a, **kw):
        super().init_poolmanager(*a, ssl_context=context(), **kw)

    def cert_verify(self, conn, url, verify, cert):
        super().cert_verify(conn, url, verify, cert)
        if verify is True:                         # the list `context` already holds
            conn.ca_certs = None


def request(method, url, **kw):
    with requests.Session() as s:
        s.mount("https://", _Adapter())
        return s.request(method, url, **kw)


def pause(rest, pace, started):
    """Seconds to wait before the next round: at least `rest`, and no round sooner
    than `pace` seconds after the last one began. Faster downloads must not turn
    into more of them, or the free price sources would block this PC."""
    return max(rest, pace - (time.monotonic() - started))


def get(url, **kw):
    return request("GET", url, **kw)


def post(url, **kw):
    return request("POST", url, **kw)
