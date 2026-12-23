"""
NSE India figures, to LOOK AT only (docs/NSE_USAGE_RESTRICTIONS.md).

NSE's terms ban its data from virtual trading, simulation and training, and from
being stored. So nothing here may reach the scanner, council, risk rules, orders,
studies or learning, and nothing is written to disk. tests/test_nse.py checks that
no trading module imports this file, and `marketdata.build` refuses "nse" as a
candle source.

It asks NSE's two public MCP servers, which need no key, only while NSE_VIEW=true
and only when a screen asks. Prices are raw: not adjusted for splits or bonuses.
"""
import json
import math
import re
import threading
import time
from collections import OrderedDict
from dataclasses import asdict, dataclass, field
from datetime import datetime, time as dtime, timedelta

import requests

from . import config, data_health, market_hours

LIVE, EOD = "nse.live", "nse.eod"
URL = {LIVE: "https://mcp.nseindia.in/cmmkt/mcp",
       EOD: "https://mcp.nseindia.in/bhavcopy/cm/mcp"}
# the only tools Chronos may call (the servers also offer one that clears NSE's cache)
TOOLS = {"cm_get_live_indices": LIVE, "cm_get_stock_quote": LIVE, "cm_get_market_wrap": LIVE,
         "get_stock_history": EOD, "get_index_history": EOD, "get_corporate_actions": EOD,
         "get_stock_vs_index": EOD}
GROUPS = ("derivatives", "broad", "sectoral", "strategy", "thematic", "fixed_income")
TTL = {LIVE: 60, EOD: 3600}          # seconds an answer is kept, in memory only
KEEP = 64                            # answers
TIMEOUT = 15
MAX_BYTES = 4_000_000
GIVE_UP, REST = 3, 300               # failures in a row, then seconds of silence
BIG_MOVE = 20.0                      # percent in a day: likely a split or bonus
DELAY = 10 * 60                      # older than this while the market is open = old
IST = market_hours.CASH["nse"][1]
CLOSE = dtime(15, 30)


class Unavailable(Exception):
    """No figures, and why, in words for the screen."""


@dataclass(frozen=True)
class Record:
    provider: str
    instrument: str
    data_type: str
    ts: float | None                 # NSE's own time for the figure
    freshness: str                   # delayed 1-3 min | closing | old | unknown
    values: dict
    problems: list = field(default_factory=list)
    exchange: str = "NSE"

    @property
    def ok(self):
        return not self.problems

    def as_dict(self):
        return asdict(self) | {"validation": "ok" if self.ok else "; ".join(self.problems)}


# ------------------------------------------------------------- asking NSE

_lock = threading.Lock()             # one question at a time
_cache = OrderedDict()
_ready, _failed = set(), {}


def reset():
    with _lock:
        _cache.clear()
        _ready.clear()
        _failed.clear()


def _post(server, method, params):
    r = requests.post(URL[server], timeout=TIMEOUT, allow_redirects=False,
                      json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params},
                      headers={"Accept": "application/json, text/event-stream"})
    r.raise_for_status()
    if r.status_code != 200 or len(r.content) > MAX_BYTES:
        raise ValueError("unexpected answer")
    text = r.content.decode("utf-8")
    if "event-stream" in r.headers.get("content-type", ""):
        text = [ln[5:] for ln in text.splitlines() if ln.startswith("data:")][-1]
    body = json.loads(text)
    if "result" not in body:
        raise ValueError("refused")
    return body["result"]


def _fetch(server, tool, args):
    if server not in _ready:
        _post(server, "initialize", {"protocolVersion": "2025-06-18", "capabilities": {},
                                     "clientInfo": {"name": "local-viewer", "version": "1"}})
        _ready.add(server)
    res = _post(server, "tools/call", {"name": tool, "arguments": args})
    if res.get("isError"):
        raise ValueError("tool error")
    body = json.loads(res["content"][0]["text"])
    if not isinstance(body, dict):
        raise ValueError("unexpected answer")
    return body


def ask(tool, **args):
    """NSE's answer as a dict, or Unavailable."""
    if not config.NSE_VIEW:
        raise Unavailable("NSE figures are off (NSE_VIEW=false)")
    server = TOOLS.get(tool)
    if server is None:
        raise ValueError(f"not an allowed NSE tool: {tool}")
    key = (tool, json.dumps(args, sort_keys=True))
    with _lock:
        now = time.time()
        hit = _cache.get(key)
        if hit and now - hit[0] < TTL[server]:
            body = hit[1]
        else:
            count, last = _failed.get(server, (0, 0.0))
            if count >= GIVE_UP and now - last < REST:
                raise Unavailable("NSE is not answering; trying again in a few minutes")
            t0 = time.perf_counter()
            try:
                body = _fetch(server, tool, args)
            except Exception as e:
                _failed[server] = (count + 1, now)
                _ready.discard(server)
                why = data_health.reason(e)
                data_health.HEALTH.record(server, False, error=why)
                raise Unavailable(f"NSE did not answer ({why})") from None
            _failed.pop(server, None)
            data_health.HEALTH.record(server, True, 1000 * (time.perf_counter() - t0))
            _cache[key] = (now, body)
            _cache.move_to_end(key)
            while len(_cache) > KEEP:
                _cache.popitem(last=False)
    if body.get("error"):            # an answer, but not a figure: e.g. unknown symbol
        raise Unavailable("NSE: " + str(body["error"])[:200])
    return json.loads(json.dumps(body))          # callers may change their copy


# ------------------------------------------------------- checking the answer

def when(text):
    """NSE's India time as unix time. A date alone means that day's close."""
    for fmt in ("%d-%b-%Y %H:%M:%S", "%d-%b-%Y %H:%M", "%Y-%m-%d %H:%M:%S", "%Y-%m-%d"):
        try:
            d = datetime.strptime(str(text), fmt)
        except ValueError:
            continue
        if fmt == "%Y-%m-%d":
            d = datetime.combine(d, CLOSE)
        return d.replace(tzinfo=IST).timestamp()
    return None


def freshness(ts, now=None):
    """Judged by NSE's time for the figure, never by when its server last looked."""
    now = time.time() if now is None else now
    if ts is None or ts > now + 120:
        return "unknown"
    day = datetime.fromtimestamp(now, IST).date()
    for back in range(8):
        for start, end in market_hours._cash_day("nse", day - timedelta(days=back)):
            if start.timestamp() <= now < end.timestamp():
                return "delayed 1-3 min" if now - ts <= DELAY else "old"
            if end.timestamp() <= now:
                return "closing" if ts >= end.timestamp() else "old"
    return "old"


def _n(v):
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) \
        and math.isfinite(v) else None


def _check(price, high=None, low=None, pct=None):
    out = []
    if price is None or price <= 0:
        out.append("no usable price")
    if high is not None and low is not None and high < low:
        out.append("high is below low")
    if pct is not None and abs(pct) > BIG_MOVE:
        out.append(f"moved {pct:+.1f}% in a day: possible split or bonus")
    return out


def _symbol(s):
    s = str(s).strip().upper()
    if not re.fullmatch(r"[A-Z0-9&\-]{1,20}", s):
        raise Unavailable("not an NSE symbol")
    return s


def _index(s):
    s = str(s).strip()
    if not re.fullmatch(r"[A-Za-z0-9 &:/.\-]{1,50}", s):
        raise Unavailable("not an NSE index name")
    return s


# ---------------------------------------------------------------- the figures

def indices(group="sectoral", now=None):
    if group not in GROUPS:
        raise Unavailable("not an index group")
    body = ask("cm_get_live_indices", group=group, nameFilter="")
    out, seen = [], set()
    for r in (body.get("indices") or {}).get(group) or []:
        name = str(r.get("indexName") or "")
        if not name or name in seen:
            continue
        seen.add(name)
        v = {"last": _n(r.get("last")), "change": _n(r.get("change")),
             "pct": _n(r.get("percChange")), "open": _n(r.get("open")),
             "high": _n(r.get("high")), "low": _n(r.get("low"))}
        ts = when(body.get("nseTimestamp"))
        out.append(Record(LIVE, name, "index", ts, freshness(ts, now), v,
                          _check(v["last"], v["high"], v["low"])))
    if not out:
        raise Unavailable("NSE sent no indices")
    return out


def quote(symbol, now=None):
    symbol = _symbol(symbol)
    r = ask("cm_get_stock_quote", symbol=symbol).get("stock") or {}
    if r.get("symbol") != symbol:
        raise Unavailable("NSE answered for another symbol")
    v = {"last": _n(r.get("lastTradedPrice")), "change": _n(r.get("change")),
         "pct": _n(r.get("perChange")), "open": _n(r.get("openPrice")),
         "high": _n(r.get("highPrice")), "low": _n(r.get("lowPrice")),
         "volume": _n(r.get("volume")), "year_high": _n(r.get("fiftyTwoWeekHigh")),
         "year_low": _n(r.get("fiftyTwoWeekLow"))}
    ts = when(r.get("latestTimestamp"))
    return Record(LIVE, symbol, "quote", ts, freshness(ts, now), v,
                  _check(v["last"], v["high"], v["low"], v["pct"]))


def overview(now=None):
    """Breadth, movers, most traded and 52-week marks. Stocks with a very large move
    are taken out of the lists and named in `flagged`."""
    b = ask("cm_get_market_wrap")
    flagged = {}

    def rows(items, *extra):
        out = []
        for r in items or []:
            row = {"symbol": r.get("symbol"), "name": r.get("name"),
                   "last": _n(r.get("lastPrice")), "pct": _n(r.get("percChange"))}
            bad = _check(row["last"], pct=row["pct"])
            if bad:
                flagged[row["symbol"]] = row | {"why": "; ".join(bad)}
            else:
                out.append(row | {k: r.get(k) for k in extra})
        return out

    st, active = b.get("stocks") or {}, b.get("mostActive") or {}
    year, movers = b.get("fiftyTwoWeek") or {}, b.get("niftyMovers") or {}
    v = {"breadth": {"group": f"{st.get('segment')} stocks, series {', '.join(st.get('series') or [])}",
                     "count": _n(st.get("count")), "up": _n(st.get("advanced")),
                     "down": _n(st.get("declined")), "same": _n(st.get("unchanged"))},
         "movers_of": movers.get("index"),
         "gainers": rows(movers.get("gainers")), "losers": rows(movers.get("losers")),
         "by_value": rows(active.get("byValue"), "valueCrore"),
         "by_volume": rows(active.get("byVolume"), "volume", "volumeUnit"),
         "new_highs": _n(year.get("newHighs")), "new_lows": _n(year.get("newLows")),
         "highs": rows(year.get("highs"), "yearHigh"), "lows": rows(year.get("lows"), "yearLow"),
         "vix": {"last": _n((b.get("vix") or {}).get("last")),
                 "pct": _n((b.get("vix") or {}).get("percChange"))},
         "missing": b.get("notAvailable") or [], "flagged": list(flagged.values())}
    w = v["breadth"]
    problems = [] if None not in (w["count"], w["up"], w["down"], w["same"]) \
        and w["up"] + w["down"] + w["same"] == w["count"] else ["breadth does not add up"]
    ts = when(b.get("nseTimestamp"))
    return Record(LIVE, "NSE market", "breadth", ts, freshness(ts, now), v, problems)


def _daily(name, body, now):
    days, problems = {}, []
    for r in body.get("data") or []:
        d, row = str(r.get("date")), {k: _n(r.get(k)) for k in ("open", "high", "low", "close", "volume")}
        if when(d) is None or _check(row["close"], row["high"], row["low"]):
            problems.append(f"{d}: unusable day left out")
        elif d in days:
            problems.append(f"{d}: repeated")
        else:
            days[d] = {"date": d} | row
    rows = [days[d] for d in sorted(days)]
    if not rows:
        raise Unavailable("NSE sent no usable days")
    for a, b in zip(rows, rows[1:]):
        pct = 100 * (b["close"] / a["close"] - 1)
        if abs(pct) > BIG_MOVE:
            problems.append(f"{b['date']}: moved {pct:+.1f}% in a day: possible split or bonus")
    ts = when(rows[-1]["date"])
    return Record(EOD, name, "daily", ts, freshness(ts, now),
                  {"days": rows, "adjusted": False, "older_until": body.get("next_end_date")}, problems)


def _end(end):
    if end != "today" and (when(end) is None or len(str(end)) != 10):
        raise Unavailable("not a date")
    return end


def stock_history(symbol, months=3, end="today", now=None):
    symbol = _symbol(symbol)
    return _daily(symbol, ask("get_stock_history", symbol=symbol, endDate=_end(end),
                              months=min(3, max(1, int(months)))), now)


def index_history(name, months=3, end="today", now=None):
    name = _index(name)
    return _daily(name, ask("get_index_history", indexName=name, endDate=_end(end),
                            months=min(12, max(1, int(months)))), now)


def corporate_actions(symbol, years=1, now=None):
    symbol = _symbol(symbol)
    today = datetime.fromtimestamp(time.time() if now is None else now, IST).date()
    b = ask("get_corporate_actions", symbol=symbol, toDate=today.isoformat(),
            fromDate=(today - timedelta(days=366 * min(5, max(1, int(years))))).isoformat())
    rows = [{"date": a.get("exDate"), "kind": a.get("actionType"), "what": a.get("purpose"),
             "factor": _n(a.get("adjustmentFactor"))} for a in b.get("actions") or []]
    return Record(EOD, symbol, "corporate_actions", None, "unknown",
                  {"from": b.get("from"), "to": b.get("to"), "actions": rows},
                  [str(b["warning"])[:200]] if b.get("warning") else [])


def against_index(symbol, index="Nifty 50", months=12, now=None):
    symbol, index = _symbol(symbol), _index(index)
    b = ask("get_stock_vs_index", symbol=symbol, indexName=index, date="today",
            months=min(24, max(1, int(months))))
    stock, bench = (_n((b.get(k) or {}).get("return_pct")) for k in ("stock", "index"))
    problems = [] if None not in (stock, bench) else ["a return is missing"]
    problems += [str(w)[:200] for w in [b.get("warning"), *(b.get("warnings") or [])] if w]
    ts = when(b.get("date"))
    return Record(EOD, symbol, "comparison", ts, freshness(ts, now),
                  {"index": index, "from": b.get("base_date"), "to": b.get("date"),
                   "stock_pct": stock, "index_pct": bench,
                   "ahead_points": _n(b.get("outperformance_pct_points")),
                   "beta": _n(b.get("beta")), "correlation": _n(b.get("correlation"))}, problems)
