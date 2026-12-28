"""
Is this market data good enough to act on?

Every decision uses COMPLETED candles only. The unfinished candle is kept
apart as the live price. Anything simulated, stale, on the wrong timeframe or
damaged is marked, and the reasons travel with the data.
"""
import math
import time
from collections import Counter
from dataclasses import dataclass, field

from .. import feeds, market_hours
from .instruments import asset_of

STEP = {"1m": 60, "2m": 120, "5m": 300, "10m": 600, "15m": 900, "30m": 1800,
        "1h": 3600,
        "2h": 7200, "3h": 10800, "4h": 14400, "12h": 43200,     # see STUDY_HOURS
        "1d": 86400,
        # the longest month, so a month never counts as finished too early
        "1w": 7 * 86400, "1mo": 31 * 86400}
# Built from 1h candles, for studies only: live trading does not offer them
STUDY_HOURS = {"2h": 2, "3h": 3, "4h": 4, "12h": 12}
OVERNIGHT = {*STUDY_HOURS, "1d", *feeds.LONG}       # trades on these are held past the market's close
# Prices of open trades are followed on these candles instead, so that a stop
# inside a long candle is seen when it happens
FOLLOW = {"1d": "1h", "1w": "1h", "1mo": "1h"}
# sources known to serve the requested intraday timeframe
REAL_SOURCES = {"binance", "binance.vision", "okx", "kraken", "coinbase", "yahoo"}


@dataclass
class Snapshot:
    symbol: str
    interval: str
    source: str
    bars: list                     # completed candles only, oldest first
    price: float = 0.0             # latest price seen (may be the live candle)
    bar_close: float = 0.0         # when the last completed candle closed
    age: float = 1e9               # seconds since that close
    problems: list = field(default_factory=list)

    @property
    def simulated(self):
        return self.source not in REAL_SOURCES

    @property
    def ok(self):
        return not self.problems


def _sound(c):
    try:
        v = [float(c[k]) for k in ("t", "o", "h", "l", "c", "v")]
    except (KeyError, TypeError, ValueError):
        return False
    _, o, h, l, cl, vol = v
    return all(math.isfinite(x) for x in v) and l > 0 and vol >= 0 \
        and h >= max(o, cl) - 1e-9 * h and l <= min(o, cl) + 1e-9 * h


def max_age(interval):
    """A completed candle may be this old: one and a half candles plus a
    minute for free feeds that lag."""
    return STEP[interval] * 1.5 + 60


def _stale(symbol, interval, bar_t, age, now):
    if interval in feeds.LONG:       # one candle is always running
        return age > STEP[interval] + 86400
    if interval != "1d":
        return age > max_age(interval)
    asset = asset_of(symbol)
    known = asset and market_hours.market_status(asset, now)["holidays_known"]
    # without a holiday list a long weekend looks like missing days
    return market_hours.days_missed(asset, bar_t, now) > (0 if known else 2)


def build(symbol, interval, candles, source, now=None, need=60):
    now = time.time() if now is None else now
    step = STEP[interval]
    snap = Snapshot(symbol, interval, source, [])
    good = {}
    bad = 0
    for c in candles or []:
        if _sound(c):
            good[float(c["t"])] = c
        else:
            bad += 1
    rows = [good[t] for t in sorted(good)]
    if not rows:
        snap.problems.append("no usable candles")
        return snap
    # Yahoo's daily currency candles often close a hair outside their own range.
    # Those days are left out, as in the study; the rest is still a good series.
    if bad > max(2, (0.1 if interval == "1d" else 0.02) * len(candles)):
        snap.problems.append(f"{bad} damaged candles")
    if rows[-1]["t"] > now + step:
        snap.problems.append("candles dated in the future")
    snap.price = float(rows[-1]["c"])
    if not snap.simulated:
        # drop off-grid rows (a live tick posing as a candle)
        if interval != "1mo":           # months differ in length
            grid = Counter(int(r["t"]) % step for r in rows).most_common(1)[0][0]
            rows = [r for r in rows if int(r["t"]) % step == grid]
        gaps = sorted(b["t"] - a["t"] for a, b in zip(rows, rows[1:]))
        if gaps and gaps[len(gaps) // 2] not in (
                [d * 86400 for d in (28, 29, 30, 31)] if interval == "1mo" else [step]):
            snap.problems.append(
                f"wrong timeframe: candles are {gaps[len(gaps) // 2] / 60:g} min "
                f"apart, wanted {step / 60:g}")
    snap.bars = [dict(r) for r in rows if r["t"] + step <= now]
    if snap.simulated:
        snap.problems.append(f"simulated or unknown data source ({source})")
    if len(snap.bars) < need:
        snap.problems.append(f"only {len(snap.bars)} completed candles, need {need}")
    if snap.bars:
        snap.bar_close = snap.bars[-1]["t"] + step
        snap.age = now - snap.bar_close
        if _stale(symbol, interval, snap.bars[-1]["t"], snap.age, now):
            snap.problems.append(f"stale: last completed candle closed "
                                 f"{snap.age / 60:.0f} min ago")
    return snap


def trading_now(asset, interval, now=None):
    """Is the market open? A daily candle cannot show an unlisted holiday, so on
    1d a market without a holiday list must also have a fresh hourly price. On
    longer candles every market must."""
    now = time.time() if now is None else now
    st = market_hours.market_status(asset, now)
    if not st["open"] or interval not in FOLLOW \
            or (st["holidays_known"] and interval not in feeds.LONG):
        return st["open"]
    return load(asset, FOLLOW[interval], 60, now, need=2).ok


def load(asset, interval, limit=300, now=None, need=60):
    candles, source = feeds.get_candles(asset, interval, limit)
    return build(asset["symbol"], interval, candles, source, now, need)
