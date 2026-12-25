"""
Live market data feeds with multi-source fallback.

Priority chains (free / unlimited sources only):
  crypto : Binance -> Binance.Vision -> OKX -> Kraken -> Coinbase -> Yahoo -> SIM
  stock/forex/index/futures/fund : Yahoo -> SIM (Stooq for daily candles only)

If every real source is unreachable (offline / firewalled sandbox) the feed
drops into a realistic random-walk SIMULATOR so the whole bot keeps running,
and clearly labels the data as "SIMULATED".
"""
import math
import calendar
import random
import time
import threading
import zlib
from datetime import datetime, timezone

from dataclasses import dataclass
from typing import Callable

import requests

from . import config, data_health

UA = {"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) ChronosTrader/1.0"}
TIMEOUT = 6

_cache = {}          # symbol -> (ts, candles, source)
_long_cache = {}
_cache_lock = threading.Lock()
from . import config as _cfg
HISTORY_TTL = 600                    # seconds a long history is used again
CACHE_TTL = _cfg.PERF["cache_ttl"]   # perf-mode dependent feed cache

# --------------------------------------------------------------------------- #
#  Timeframe support: native + resampled intervals
#  native: 1m 5m 15m 30m 1h    resampled: 2m (2x1m), 10m (2x5m)
# --------------------------------------------------------------------------- #
RESAMPLE = {"2m": ("1m", 2), "10m": ("5m", 2)}
VALID_INTERVALS = ["1m", "2m", "5m", "10m", "15m", "30m", "1h", "1d", "1w", "1mo"]
# built from daily candles; "1mo" because "1m" is a minute
LONG = ("1w", "1mo")
LONG_TTL = 6 * 3600                  # seconds the finished weeks and months are kept


def daily(rows):
    """One candle per trading date, stamped midnight UTC. Exchanges stamp a day
    with its local opening time, which moves with the clocks, and the running
    day with the time of the last trade. London's midnight is 23:00 UTC in
    summer, hence the hour."""
    out = []
    for c in rows:
        t = float((c["t"] + 3600) // 86400 * 86400)
        if out and out[-1]["t"] == t:
            b = out[-1]
            b["h"], b["l"] = max(b["h"], c["h"]), min(b["l"], c["l"])
            b["c"], b["v"] = c["c"], max(b["v"], c["v"])
        else:
            out.append(dict(c, t=t))
    return out


def _resample(candles, k, step=None):
    """Aggregate candles into buckets of k, aligned to the clock (a 10m candle
    starts at :00, :10, :20 ... whatever candle the list starts with)."""
    if not candles:
        return []
    step = step or min((b["t"] - a["t"] for a, b in zip(candles, candles[1:])
                        if b["t"] > a["t"]), default=60)
    out = []
    for c in candles:
        t = c["t"] - c["t"] % (step * k)
        if out and out[-1]["t"] == t:
            b = out[-1]
            b["h"], b["l"] = max(b["h"], c["h"]), min(b["l"], c["l"])
            b["c"], b["v"] = c["c"], b["v"] + c["v"]
        else:
            out.append(dict(c, t=t))
    # the first bucket may have started before the data did
    return out[1:] if candles[0]["t"] % (step * k) else out


# --------------------------------------------------------------------------- #
#  Real sources
# --------------------------------------------------------------------------- #

def _binance(symbol, interval="5m", limit=200, host="https://api.binance.com"):
    r = requests.get(f"{host}/api/v3/klines",
                     params={"symbol": symbol, "interval": interval, "limit": limit},
                     headers=UA, timeout=TIMEOUT)
    r.raise_for_status()
    rows = r.json()
    return [{"t": k[0] / 1000, "o": float(k[1]), "h": float(k[2]),
             "l": float(k[3]), "c": float(k[4]), "v": float(k[5])} for k in rows]


def _binance_pages(symbol, interval, bars, host):
    """As many candles as asked for, 1000 at a time, newest page first."""
    end, got = None, {}
    while len(got) < bars:
        prm = {"symbol": symbol, "interval": interval, "limit": 1000}
        if end:
            prm["endTime"] = end
        r = requests.get(f"{host}/api/v3/klines", params=prm, headers=UA, timeout=TIMEOUT)
        r.raise_for_status()
        new = {k[0]: k for k in r.json() if k[0] not in got}
        if not new:
            break
        got.update(new)
        end = min(new) - 1
    return [{"t": k[0] / 1000, "o": float(k[1]), "h": float(k[2]),
             "l": float(k[3]), "c": float(k[4]), "v": float(k[5])}
            for _, k in sorted(got.items())]


def _okx(symbol, interval="5m", limit=200):
    inst = symbol.replace("USDT", "-USDT")
    bar = {"1m": "1m", "5m": "5m", "15m": "15m", "30m": "30m", "1h": "1H", "1d": "1Dutc"}.get(interval, "5m")
    r = requests.get("https://www.okx.com/api/v5/market/candles",
                     params={"instId": inst, "bar": bar, "limit": min(limit, 300)},
                     headers=UA, timeout=TIMEOUT)
    r.raise_for_status()
    rows = r.json().get("data", [])
    out = [{"t": int(k[0]) / 1000, "o": float(k[1]), "h": float(k[2]),
            "l": float(k[3]), "c": float(k[4]), "v": float(k[5])} for k in rows]
    return list(reversed(out))


def _kraken(symbol, interval="5m", limit=200):
    pair = symbol.replace("BTC", "XBT").replace("USDT", "USD")
    mins = {"1m": 1, "5m": 5, "15m": 15, "30m": 30, "1h": 60, "1d": 1440}.get(interval, 5)
    r = requests.get("https://api.kraken.com/0/public/OHLC",
                     params={"pair": pair, "interval": mins}, headers=UA, timeout=TIMEOUT)
    r.raise_for_status()
    data = r.json()["result"]
    key = [k for k in data if k != "last"][0]
    return [{"t": k[0], "o": float(k[1]), "h": float(k[2]),
             "l": float(k[3]), "c": float(k[4]), "v": float(k[6])}
            for k in data[key]][-limit:]


def _coinbase(symbol, interval="5m", limit=200):
    prod = symbol.replace("USDT", "-USD")
    gran = {"1m": 60, "5m": 300, "15m": 900, "30m": 1800, "1h": 3600, "1d": 86400}.get(interval, 300)
    r = requests.get(f"https://api.exchange.coinbase.com/products/{prod}/candles",
                     params={"granularity": gran}, headers=UA, timeout=TIMEOUT)
    r.raise_for_status()
    rows = sorted(r.json(), key=lambda k: k[0])
    return [{"t": k[0], "o": float(k[3]), "h": float(k[2]),
             "l": float(k[1]), "c": float(k[4]), "v": float(k[5])} for k in rows][-limit:]


def _yahoo(yahoo_symbol, interval="5m", limit=200, rng=None):
    rng = rng or {"1m": "1d" if limit <= 200 else "5d", "5m": "5d",
                  "15m": "1mo", "30m": "1mo", "1h": "3mo"}.get(interval, "1y")
    r = requests.get(f"https://query1.finance.yahoo.com/v8/finance/chart/{yahoo_symbol}",
                     params={"range": rng, "interval": interval},
                     headers=UA, timeout=TIMEOUT)
    r.raise_for_status()
    res = r.json()["chart"]["result"][0]
    ts = res["timestamp"]
    q = res["indicators"]["quote"][0]
    out = []
    for i, t in enumerate(ts):
        c = q["close"][i]
        if c is None:
            continue
        out.append({"t": t, "o": q["open"][i] or c, "h": q["high"][i] or c,
                    "l": q["low"][i] or c, "c": c, "v": q["volume"][i] or 0})
    return out[-limit:]


def _stooq(stooq_symbol, interval="5m", limit=200):
    r = requests.get("https://stooq.com/q/d/l/",
                     params={"s": stooq_symbol, "i": "d"}, headers=UA, timeout=TIMEOUT)
    r.raise_for_status()
    lines = r.text.strip().splitlines()[1:]
    out = []
    for ln in lines[-limit:]:
        p = ln.split(",")
        if len(p) < 5:
            continue
        out.append({"t": calendar.timegm(time.strptime(p[0], "%Y-%m-%d")),
                    "o": float(p[1]), "h": float(p[2]), "l": float(p[3]),
                    "c": float(p[4]), "v": float(p[5]) if len(p) > 5 and p[5] else 0})
    return out


# --------------------------------------------------------------------------- #
#  Simulator (only used when every real source is unreachable)
# --------------------------------------------------------------------------- #

_SIM_BASE = {
    "BTCUSDT": 118000, "ETHUSDT": 4400, "SOLUSDT": 195, "BNBUSDT": 830,
    "XRPUSDT": 3.1, "ADAUSDT": 0.95, "DOGEUSDT": 0.24, "AVAXUSDT": 28,
    "DOTUSDT": 4.5, "LINKUSDT": 22, "LTCUSDT": 115, "TRXUSDT": 0.35,
    "AAPL": 232, "MSFT": 520, "GOOGL": 200, "AMZN": 230, "NVDA": 182,
    "META": 780, "TSLA": 335, "AMD": 175, "NFLX": 1200, "INTC": 22,
    "BA": 230, "JPM": 300, "V": 350, "DIS": 118, "KO": 70, "PLTR": 180,
    "COIN": 320, "UBER": 95, "RELIANCE": 1420, "TCS": 3050, "HDFCBANK": 2000,
    "INFY": 1450, "ICICIBANK": 1450, "SBIN": 820, "TMPV": 250, "TMCV": 400,
    "BHARTIARTL": 1940, "LT": 4220, "ITC": 297, "HINDUNILVR": 2125, "KOTAKBANK": 510,
    "AXISBANK": 1393, "MARUTI": 13230, "SUNPHARMA": 2130, "BAJFINANCE": 1075, "NTPC": 316,
    "TITAN": 4776, "TATASTEEL": 158,
    "ADANIENT": 2600, "EURUSD": 1.093, "GBPUSD": 1.286, "USDJPY": 147.2,
    "USDCHF": 0.81, "USDCAD": 1.38, "AUDUSD": 0.655, "NZDUSD": 0.60,
    "EURGBP": 0.85, "EURJPY": 160.8, "EURCHF": 0.885, "EURCAD": 1.507,
    "EURAUD": 1.667, "EURNZD": 1.822, "GBPJPY": 189.2, "GBPCHF": 1.042,
    "GBPCAD": 1.773, "GBPAUD": 1.962, "GBPNZD": 2.144, "AUDJPY": 96.4,
    "AUDCHF": 0.531, "AUDCAD": 0.904, "AUDNZD": 1.093, "NZDJPY": 88.2,
    "NZDCHF": 0.486, "NZDCAD": 0.827, "CADJPY": 106.7, "CADCHF": 0.587,
    "CHFJPY": 181.7, "USDINR": 87.5, "EURINR": 95.6, "GBPINR": 112.5,
    "XAUUSD": 3350, "XAGUSD": 38, "CL=F": 63.5, "NG=F": 2.9,
    "SPX": 6450, "NDX": 23500, "DJI": 44900, "NIFTY50": 24600,
    "BANKNIFTY": 55600, "DAX": 24300, "FTSE": 9150, "N225": 43400,
    "SPY": 643, "QQQ": 572, "GLD": 310,
}
_sim_state = {}
_sim_lock = threading.Lock()


class _SimSeries:
    def __init__(self, symbol, step_sec=300):
        self.step_sec = step_sec
        self.rng = random.Random(zlib.crc32(symbol.encode()))
        base = _SIM_BASE.get(symbol, 100.0)
        self.candles = []
        price = base
        now = time.time()
        trend = 0.0
        for i in range(300):
            trend = trend * 0.97 + self.rng.gauss(0, base * 0.0007)
            o = price
            drift = trend + self.rng.gauss(0, base * 0.0012)
            c = max(base * 0.2, o + drift)
            h = max(o, c) + abs(self.rng.gauss(0, base * 0.0006))
            l = min(o, c) - abs(self.rng.gauss(0, base * 0.0006))
            self.candles.append({"t": now - (300 - i) * self.step_sec, "o": o, "h": h,
                                 "l": l, "c": c, "v": abs(self.rng.gauss(1000, 400))})
            price = c
        self.trend = trend

    def step(self):
        last = self.candles[-1]
        now = time.time()
        base = last["c"]
        if now - last["t"] >= self.step_sec:
            self.trend = self.trend * 0.97 + self.rng.gauss(0, base * 0.0007)
            o = base
            c = max(base * 0.2, o + self.trend + self.rng.gauss(0, base * 0.0012))
            h = max(o, c) + abs(self.rng.gauss(0, base * 0.0006))
            l = min(o, c) - abs(self.rng.gauss(0, base * 0.0006))
            self.candles.append({"t": now, "o": o, "h": h, "l": l, "c": c,
                                 "v": abs(self.rng.gauss(1000, 400))})
            self.candles = self.candles[-350:]
        else:
            c = max(base * 0.2, base + self.rng.gauss(0, base * 0.0004) + self.trend * 0.05)
            last["c"] = c
            last["h"] = max(last["h"], c)
            last["l"] = min(last["l"], c)
            last["v"] += abs(self.rng.gauss(30, 10))


_IV_SEC = {"1m": 60, "5m": 300, "15m": 900, "30m": 1800, "1h": 3600, "1d": 86400}


def _simulated(symbol, limit=200, interval="5m"):
    key = f"{symbol}:{interval}"
    with _sim_lock:
        if key not in _sim_state:
            _sim_state[key] = _SimSeries(symbol, _IV_SEC.get(interval, 300))
        s = _sim_state[key]
        s.step()
        return [dict(c) for c in s.candles[-limit:]]

# --------------------------------------------------------------------------- #
#  Sources behind one interface. To add one: write a function that returns
#  candles oldest first ({t,o,h,l,c,v}, t = open time in seconds) and list it
#  here. The order is the order they are tried in.
# --------------------------------------------------------------------------- #

@dataclass(frozen=True)
class Provider:
    name: str
    serves: Callable       # (asset, interval) -> bool
    candles: Callable      # (asset, interval, limit) -> candles, or raises


def _is_crypto(a, iv):
    return a["type"] == "crypto"


PROVIDERS = [
    Provider("binance", _is_crypto, lambda a, iv, n: _binance(a["symbol"], iv, n)),
    Provider("binance.vision", _is_crypto, lambda a, iv, n: _binance(
        a["symbol"], iv, n, host="https://data-api.binance.vision")),
    Provider("okx", _is_crypto, lambda a, iv, n: _okx(a["symbol"], iv, n)),
    Provider("kraken", _is_crypto, lambda a, iv, n: _kraken(a["symbol"], iv, n)),
    Provider("coinbase", _is_crypto, lambda a, iv, n: _coinbase(a["symbol"], iv, n)),
    Provider("yahoo", lambda a, iv: bool(a.get("yahoo")),
             lambda a, iv, n: _yahoo(a["yahoo"], iv, n)),
    # Stooq's free file is DAILY only: never pass it off as intraday candles
    Provider("stooq", lambda a, iv: bool(a.get("stooq")) and iv == "1d",
             lambda a, iv, n: _stooq(a["stooq"], iv, n)),
]


def chain(asset, interval):
    return [p for p in PROVIDERS if p.serves(asset, interval)]


def _watched(name, fn, need=1, timed=True):
    """Run one download and write down how it went."""
    t0 = time.perf_counter()
    try:
        candles = fn()
        if not candles or len(candles) < need:
            raise ShortAnswer(len(candles or []))
    except Exception as e:
        why = str(e) if isinstance(e, ShortAnswer) else data_health.reason(e)
        data_health.HEALTH.record(name, False, error=why)
        raise
    data_health.HEALTH.record(name, True, 1000 * (time.perf_counter() - t0) if timed else None)
    return candles


class ShortAnswer(Exception):
    def __init__(self, n):
        super().__init__(f"only {n} candles")


def _ask(p, asset, interval, limit):
    candles = _watched(p.name, lambda: p.candles(asset, interval, limit), need=30)
    if interval == "1d":
        candles = daily(candles)
    try:                      # a fault in the report must never cost us the prices
        if interval in _IV_SEC:
            data_health.HEALTH.inspected(
                asset["symbol"], interval, p.name,
                data_health.inspect(asset, candles, _IV_SEC[interval]))
    except Exception:
        pass
    return candles


# --------------------------------------------------------------------------- #
#  Public API
# --------------------------------------------------------------------------- #

def group(days, interval):
    """Weeks (from Monday) or calendar months out of daily candles, stamped
    midnight UTC of their first day."""
    out = []
    for c in days:
        if not all(math.isfinite(c[k]) for k in ("o", "h", "l", "c", "v")):
            continue
        if interval == "1w":
            t = c["t"] - (c["t"] - 4 * 86400) % (7 * 86400)       # 1970-01-05 was a Monday
        else:
            t = datetime.fromtimestamp(c["t"], timezone.utc).replace(
                day=1, hour=0, minute=0, second=0).timestamp()
        # the open and close were traded, so they belong inside the range
        h, l = max(c["h"], c["o"], c["c"]), min(c["l"], c["o"], c["c"])
        if out and out[-1]["t"] == t:
            b = out[-1]
            b["h"], b["l"], b["c"] = max(b["h"], h), min(b["l"], l), c["c"]
            b["v"] += c["v"]
        else:
            out.append({"t": t, "o": c["o"], "h": h, "l": l, "c": c["c"], "v": c["v"]})
    return out


def _long(asset, interval, limit):
    """(weeks or months, source): ten years kept for hours, plus the newest days."""
    recent, src = get_candles(asset, "1d", 60)
    new = group(recent, interval)
    if src == "SIMULATED":
        return new[-limit:], src
    key = f"long:{asset['symbol']}:{interval}"
    with _cache_lock:
        old = _long_cache.get(key)
    if not old or time.time() - old[0] >= LONG_TTL:
        rows, came = _history(asset, "1d", 3650)
        rows = daily(rows)
        # one download serves both; the first week or month began before the data did
        made = {iv: (time.time(), group(rows, iv)[1:], came) for iv in LONG}
        old = made[interval]
        if rows:
            with _cache_lock:
                _long_cache.update({f"long:{asset['symbol']}:{iv}": v for iv, v in made.items()})
    if old[2].split(".")[0] != src.split(".")[0]:       # never mix two providers
        return new[1:][-limit:], src
    # the first group of the newest days may be cut off, so the old one counts
    out = [b for b in old[1] if len(new) < 2 or b["t"] < new[1]["t"]] + new[1:]
    return [dict(b) for b in out[-limit:]], src


def get_candles(asset, interval="5m", limit=200):
    """Returns (candles, source_name). Never raises.
    Supports 1m 2m 5m 10m 15m 30m 1h 1d 1w 1mo (2m/10m are resampled)."""
    if interval in LONG:
        return _long(asset, interval, limit)
    if interval in RESAMPLE:
        base, k = RESAMPLE[interval]
        candles, src = get_candles(asset, base, limit * k + k)
        return _resample(candles, k, _IV_SEC[base])[-limit:], src
    key = f"{asset['symbol']}:{interval}:{limit}"
    with _cache_lock:
        hit = _cache.get(key)
        if hit and time.time() - hit[0] < CACHE_TTL:
            return [dict(c) for c in hit[1]], hit[2]

    sym = asset["symbol"]
    for p in chain(asset, interval):
        try:
            candles = _ask(p, asset, interval, limit)
        except Exception:
            continue
        _remember(key, candles, p.name)
        return [dict(c) for c in candles], p.name

    candles = _simulated(sym, limit, interval)
    _remember(key, candles, "SIMULATED")
    return [dict(c) for c in candles], "SIMULATED"


def _remember(key, candles, source):
    """Keep an answer for a while. Old ones are dropped here: a long history is
    over 1 MB, and there is one per market and timeframe."""
    now = time.time()
    with _cache_lock:
        for k in [k for k, v in _cache.items() if now - v[0] >= HISTORY_TTL]:
            del _cache[k]
        _cache[key] = (now, candles, source)


def get_history(asset, interval="5m", bars=3000):
    """More history for simulations: (candles, source). Real data only -
    returns ([], reason) when none is available."""
    if interval in RESAMPLE:
        base, k = RESAMPLE[interval]
        c, src = get_history(asset, base, bars * k)
        return _resample(c, k, _IV_SEC[base])[-bars:], src
    if interval in LONG:
        out, src = _long(asset, interval, bars)
        return ([], "no real history available") if src == "SIMULATED" else (out, src)
    key = f"hist:{asset['symbol']}:{interval}:{bars}"
    with _cache_lock:
        hit = _cache.get(key)
        if hit and time.time() - hit[0] < HISTORY_TTL:
            return [dict(c) for c in hit[1]], hit[2]
    out, src = _history(asset, interval, bars)
    if interval == "1d":
        out = daily(out)
    if not out:                       # other exchanges give one page only
        out, src = get_candles(asset, interval, min(bars, 300))
        if src == "SIMULATED":
            return [], "no real history available"
    out = out[-bars:]
    _remember(key, out, src)
    return [dict(c) for c in out], src


def _history(asset, interval, bars):
    """A long history straight from the source, or ([], "none")."""
    out, src = [], "none"
    if asset["type"] == "crypto":
        for name, host in (("binance", "https://api.binance.com"),
                           ("binance.vision", "https://data-api.binance.vision")):
            try:
                out = _watched(name, lambda: _binance_pages(asset["symbol"], interval,
                                                            bars, host), timed=False)
                src = name
                break
            except Exception:
                continue
    if not out and asset.get("yahoo"):
        try:
            rng = {"1m": "7d", "1h": "2y", "1d": "10y"}.get(interval, "60d")
            out = _watched("yahoo", lambda: _yahoo(asset["yahoo"], interval, bars, rng),
                           timed=False)
            src = "yahoo"
        except Exception:
            pass
    return out, src


def get_price(asset):
    candles, source = get_candles(asset, "5m", 60)
    return candles[-1]["c"], source
