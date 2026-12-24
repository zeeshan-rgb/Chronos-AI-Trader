"""
How the Indian market is doing, beside a setup on an Indian stock.

NIFTY 50, the stock's sector index, India VIX and the stock itself, from daily Yahoo
prices. It is information only: no vote, no score, no risk rule reads it. It is also
saved with each new setup, so its warnings can be checked against results later.
NSE's own figures (nse.py) are for the screen only and are never used here.
"""
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from zoneinfo import ZoneInfo

from . import config, feeds

IST = ZoneInfo("Asia/Kolkata")
NIFTY, VIX = "^NSEI", "^INDIAVIX"
SECTORS = {"^NSEBANK": "Bank", "^CNXIT": "IT", "^CNXAUTO": "Auto", "^CNXFMCG": "Consumer goods",
           "^CNXPHARMA": "Pharma", "^CNXMETAL": "Metal", "^CNXENERGY": "Energy",
           "^CNXPSUBANK": "State banks", "NIFTY_FIN_SERVICE.NS": "Finance",
           "^CNXINFRA": "Infrastructure"}
SECTOR_OF = {
    "BANKNIFTY": "^NSEBANK", "HDFCBANK": "^NSEBANK", "ICICIBANK": "^NSEBANK",
    "KOTAKBANK": "^NSEBANK", "AXISBANK": "^NSEBANK", "SBIN": "^CNXPSUBANK",
    "BAJFINANCE": "NIFTY_FIN_SERVICE.NS", "TCS": "^CNXIT", "INFY": "^CNXIT",
    "TMPV": "^CNXAUTO", "TMCV": "^CNXAUTO", "MARUTI": "^CNXAUTO", "ITC": "^CNXFMCG",
    "HINDUNILVR": "^CNXFMCG", "SUNPHARMA": "^CNXPHARMA", "ADANIENT": "^CNXMETAL",
    "TATASTEEL": "^CNXMETAL", "RELIANCE": "^CNXENERGY", "NTPC": "^CNXENERGY",
    "LT": "^CNXINFRA", "BHARTIARTL": "^CNXINFRA"}
FRESH, RETRY = 300, 120          # seconds before asking Yahoo again, after success or failure
OLD_DAYS = 6                     # older than this says nothing about now (long weekends are 4)
SHOCK = 1.0                      # a day this many % against the trade counts, whatever the trend

_lock = threading.Lock()
_days, _next = {}, {}            # yahoo symbol -> closes by day; when to ask again
_running = False


def traded_in_india(asset):
    """Shares and indexes of NSE. They get the report."""
    return bool(asset) and ((asset.get("yahoo") or "").endswith(".NS")
                            or asset["symbol"] in ("NIFTY50", "BANKNIFTY"))


def is_indian(asset):
    """For the India / International choice on the screens: also the rupee pairs."""
    return traded_in_india(asset) or (asset["type"] == "forex" and asset["symbol"][3:] == "INR")


# ------------------------------------------------------------- prices
def _fetch(yahoo):
    candles = feeds._watched("yahoo", lambda: feeds._yahoo(yahoo, "1d", 130), timed=False)
    # the running day can come twice: the later one counts
    return sorted({datetime.fromtimestamp(c["t"], IST).date(): c["c"] for c in candles}.items())


def _update(symbols):
    global _running

    def one(s):
        try:
            got = _fetch(s)
        except Exception:                      # data health has written down why
            got = None
        with _lock:
            _next[s] = time.time() + (FRESH if got else RETRY)
            if got:
                _days[s] = got
    try:
        with ThreadPoolExecutor(4) as pool:
            list(pool.map(one, symbols))
    finally:
        _running = False


def refresh(assets=()):
    """Ask for what is missing or old, in the background. Never waits."""
    global _running
    if not config.INDIA_REPORT:
        return
    want = [NIFTY, VIX, *SECTORS, *(a["yahoo"] for a in assets if traded_in_india(a))]
    with _lock:
        stale = [s for s in dict.fromkeys(want) if time.time() >= _next.get(s, 0)]
        if not stale or _running:
            return
        _running = True
    threading.Thread(target=_update, args=(stale,), daemon=True).start()


# ------------------------------------------------------------- reading them
def _look(yahoo, now):
    """One market in a few numbers, or None when there is no usable price."""
    with _lock:
        days = _days.get(yahoo) or []
    if len(days) < 26 or (datetime.fromtimestamp(now, IST).date() - days[-1][0]).days > OLD_DAYS:
        return None
    c = [x for _, x in days]
    average, before = sum(c[-20:]) / 20, sum(c[-25:-5]) / 20
    trend = 1 if c[-1] > average > before else -1 if c[-1] < average < before else 0
    return {"last": c[-1], "day": days[-1][0].isoformat(), "pct": 100 * (c[-1] / c[-2] - 1),
            "month_pct": 100 * (c[-1] / c[-21] - 1), "trend": trend,
            "higher_than": sum(x < c[-1] for x in c) / len(c)}


def _nerves(v):
    share = v["higher_than"]
    return "nervous" if share >= 0.8 else "calm" if share <= 0.2 else "normal"


TREND = {1: "rising", 0: "without a clear direction", -1: "falling"}


def market(now=None):
    """NIFTY 50, India VIX and the sectors, for the scanner screen. None without prices."""
    if not config.INDIA_REPORT:
        return None
    refresh()
    now = time.time() if now is None else now
    n, v = _look(NIFTY, now), _look(VIX, now)
    if not n:
        return None
    rows = [{"name": name, **x} for s, name in SECTORS.items() if (x := _look(s, now))]
    return {"nifty": n, "vix": v and v | {"mood": _nerves(v)},
            "sectors": sorted(rows, key=lambda r: -r["pct"])}


def context(asset, side, now=None):
    """What the Indian market says about this trade: {} for other markets."""
    if not config.INDIA_REPORT or not traded_in_india(asset):
        return {}
    refresh([asset])
    now = time.time() if now is None else now
    sign, sym = (1 if side == "BUY" else -1), asset["symbol"]
    n, v, me = _look(NIFTY, now), _look(VIX, now), _look(asset["yahoo"], now)
    if not n:
        return {"verdict": "unknown", "notes": ["No recent NIFTY 50 prices from Yahoo."]}
    index = SECTOR_OF.get(sym)
    s = _look(index, now) if index else None

    def said(name, x):
        return f"{name} is {TREND[x['trend']]}, {x['pct']:+.2f}% on the day"
    notes = [said("NIFTY 50", n)]
    m = -1 if n["pct"] * sign <= -SHOCK else n["trend"] * sign
    k = s["trend"] * sign if s else 0
    if s and index != asset["yahoo"]:
        notes.append(said(f"The {SECTORS[index]} index", s))
    if me and sym != "NIFTY50" and me["day"] == n["day"]:
        gap = me["month_pct"] - n["month_pct"]
        notes.append(f"{sym} did {abs(gap):.1f}% {'better' if gap >= 0 else 'worse'} than NIFTY 50 "
                     "over 20 trading days")
    if v:
        notes.append(f"India VIX is {v['last']:.1f}: the market is {_nerves(v)}, "
                     "compared with the last six months")
    verdict = "against" if m < 0 or (m == 0 and k < 0) else "with" if m > 0 and k >= 0 and (s or not index) \
        else "mixed"               # also when the sector has no prices yet
    return {"verdict": verdict, "notes": notes, "day": n["day"], "nifty_pct": round(n["pct"], 2),
            "nifty_trend": n["trend"], "sector_trend": s and s["trend"],
            "vix": v and round(v["last"], 2), "source": "yahoo"}
