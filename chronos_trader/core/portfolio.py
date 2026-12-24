"""
The open trades seen as one portfolio.

  similarity   how alike two markets have moved, day by day, over the last year
  exposure     how much is held by currency, by type of market and by group
  stress       what sudden bad moves would do to all open trades at once

Daily candles are used because markets keep different hours; a day is long
enough for gold futures and a gold fund to look as alike as they are. Prices
are real or absent: a market without real daily prices is "unknown", never
guessed.

Similarity can stop a trade only when SIMILAR_TRADES=block (config.py). Then
it is one more rule in core/risk.py; the older correlation rule always applies
as well, so this can only make Chronos stricter.
"""
import threading
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor

import numpy as np

from .. import config, feeds
from .instruments import asset_of, spec_for
from .marketdata import REAL_SOURCES

DAYS = 250                 # about one year of trading days
MIN_DAYS = 60              # fewer shared days say too little
FRESH = 6 * 3600           # download daily prices again after this
RETRY = 600                # and after a failure

GROUPS = {
    "Technology": "AAPL MSFT GOOGL NVDA META AMD INTC PLTR NFLX TCS INFY",
    "Shops and cars": "AMZN TSLA TMPV TMCV MARUTI TITAN UBER",
    "Banks and finance": "JPM V COIN HDFCBANK ICICIBANK SBIN KOTAKBANK AXISBANK BAJFINANCE",
    "Food, media, industry": ("KO DIS BA RELIANCE ADANIENT BHARTIARTL LT ITC HINDUNILVR "
                              "SUNPHARMA NTPC TATASTEEL"),
    "US share indices": "SPX NDX DJI SPY QQQ",
    "Indian share indices": "NIFTY50 BANKNIFTY",
    "European share indices": "DAX FTSE",
    "Japanese share index": "N225",
    "Gold and silver": "XAUUSD XAGUSD GLD",
    "Oil and gas": "CL=F NG=F",
}
_GROUP = {s: g for g, names in GROUPS.items() for s in names.split()}


def group_of(symbol):
    a = asset_of(symbol)
    if symbol in _GROUP:
        return _GROUP[symbol]
    return {"crypto": "Crypto", "forex": "Currencies"}.get(a["type"], "Other") if a else "Other"


def _d(p):
    return 1 if p["side"] == "BUY" else -1


def value_of(p):
    """Size in account money at the latest price known for the position."""
    return (p.get("price") or p["entry"]) * p["qty"] * p.get("fx", 1.0)


# ------------------------------------------------------------- daily prices
class Daily:
    """One year of daily closes per market, {day number: close}."""

    def __init__(self):
        self.lock = threading.Lock()
        self.data, self.busy = {}, set()

    def reset(self):
        with self.lock:
            self.data, self.busy = {}, set()

    def _due(self, symbol, now):
        hit = self.data.get(symbol)
        return not hit or now - hit[0] > (FRESH if hit[1] else RETRY)

    def closes(self, symbol):
        """What is already here; never downloads."""
        with self.lock:
            hit = self.data.get(symbol)
            return dict(hit[1]) if hit else {}

    def waiting(self, symbols):
        with self.lock:
            return sorted(s for s in set(symbols) if s not in self.data)

    def _fetch(self, symbol):
        out = {}
        try:
            asset, today = asset_of(symbol), int(time.time() // 86400)
            rows, source = feeds.get_candles(asset, "1d", DAYS + 30) if asset else ([], "none")
            if source in REAL_SOURCES:
                # today's candle is not finished
                out = {int(b["t"] // 86400): float(b["c"]) for b in rows
                       if int(b["t"] // 86400) < today and b["c"] > 0}
        except Exception:
            pass
        with self.lock:
            old = self.data.get(symbol)
            # a failed download keeps yesterday's prices, but is tried again soon
            self.data[symbol] = (time.time() if out or not old else time.time() - FRESH + RETRY,
                                 out or (old[1] if old else {}))
            self.busy.discard(symbol)

    def warm(self, symbols, wait=True):
        """Download what is missing or old. Slow: never call with a lock held."""
        now = time.time()
        with self.lock:
            todo = [s for s in dict.fromkeys(symbols) if self._due(s, now) and s not in self.busy]
            self.busy.update(todo)
        if not todo:
            return
        if wait:
            with ThreadPoolExecutor(4) as ex:
                list(ex.map(self._fetch, todo))
        else:
            threading.Thread(target=lambda: [self._fetch(s) for s in todo], daemon=True).start()


DAILY = Daily()


def similarity(a, b):
    """(correlation of daily moves, shared days), or (None, days) if unknown."""
    if a == b:
        return 1.0, DAYS
    x, y = DAILY.closes(a), DAILY.closes(b)
    days = sorted(set(x) & set(y))[-(DAYS + 1):]
    if len(days) <= MIN_DAYS:
        return None, len(days)
    rx, ry = (np.diff(np.log([s[d] for d in days])) for s in (x, y))
    if rx.std() < 1e-12 or ry.std() < 1e-12:
        return None, len(days)
    return round(float(np.corrcoef(rx, ry)[0, 1]), 3), len(days)


def check(symbol, side, positions, limit):
    """Would this trade repeat a bet that is already open? A sale of something
    that moves opposite counts as the same bet. An unknown counts as alike."""
    d, rows = 1 if side == "BUY" else -1, []
    for p in positions:
        if p["symbol"] == symbol:
            continue                     # "one position per symbol" covers it
        c, days = similarity(symbol, p["symbol"])
        rows.append({"symbol": p["symbol"], "side": p["side"], "days": days,
                     "same_bet": None if c is None else round(c * d * _d(p), 3)})
    bad = [r for r in rows if r["same_bet"] is None or r["same_bet"] >= limit]
    known = [r["same_bet"] for r in rows if r["same_bet"] is not None]
    if bad:
        text = "; ".join(
            f"not enough daily prices to compare with {r['symbol']}" if r["same_bet"] is None
            else f"{100 * r['same_bet']:.0f}% alike with the open {r['side']} {r['symbol']}"
            for r in bad)
    else:
        text = f"at most {100 * max(known + [0.0]):.0f}% alike with an open trade"
    return {"ok": not bad, "detail": text, "limit": limit,
            "actual": max(known) if known else None, "rows": rows}


# ------------------------------------------------------------- exposure
def exposure(positions, capital):
    cap = max(capital, 1e-9)
    ccy, types, groups = Counter(), {}, {}
    for p in positions:
        a = asset_of(p["symbol"])
        v = value_of(p) * _d(p)
        kind = a["type"] if a else "other"
        for box, key in ((types, kind), (groups, group_of(p["symbol"]))):
            row = box.setdefault(key, {"bought": 0.0, "sold": 0.0, "trades": 0})
            row["bought" if v > 0 else "sold"] += abs(v)
            row["trades"] += 1
        if kind == "forex":
            s = spec_for(a)
            ccy[s.base] += v
            ccy[s.quote] -= v

    def rows(box):
        return [{"name": k, "trades": r["trades"], "bought": round(r["bought"], 2),
                 "sold": round(r["sold"], 2),
                 "net_pct": round(100 * (r["bought"] - r["sold"]) / cap, 1)}
                for k, r in sorted(box.items(), key=lambda x: -(x[1]["bought"] + x[1]["sold"]))]
    return {"currencies": [{"name": k, "net": round(v, 2), "net_pct": round(100 * v / cap, 1)}
                           for k, v in sorted(ccy.items(), key=lambda x: -abs(x[1]))
                           if abs(v) > 0.005],
            "types": rows(types), "groups": rows(groups)}


# ------------------------------------------------------------- stress test
def _dollar(up):
    def move(a):
        if a["type"] != "forex":
            return 0.0
        s = spec_for(a)
        return up if s.base == "USD" else -up if s.quote == "USD" else 0.0
    return move


def _class(pct, *names):
    return lambda a: pct if a["type"] in names or group_of(a["symbol"]) in names else 0.0


# Round numbers of the size seen on very bad days. They are examples, not
# forecasts.
SCENARIOS = [
    ("US dollar jumps 3%", _dollar(0.03)), ("US dollar drops 3%", _dollar(-0.03)),
    ("All shares fall 7%", _class(-0.07, "stock", "index", "US share indices")),
    ("All shares rise 7%", _class(0.07, "stock", "index", "US share indices")),
    ("Crypto falls 20%", _class(-0.20, "crypto")), ("Crypto rises 20%", _class(0.20, "crypto")),
    ("Gold and silver fall 6%", _class(-0.06, "Gold and silver")),
    ("Gold and silver rise 6%", _class(0.06, "Gold and silver")),
    ("Oil and gas fall 15%", _class(-0.15, "Oil and gas")),
    ("Oil and gas rise 15%", _class(0.15, "Oil and gas")),
]


def _currency_shocks(positions):
    """A 3% move of each single currency (not the dollar) against all others."""
    names = sorted({c for p in positions if (a := asset_of(p["symbol"])) and a["type"] == "forex"
                    for c in (spec_for(a).base, spec_for(a).quote)} - {"USD"})
    out = []
    for c in names:
        for up in (0.03, -0.03):
            def move(a, c=c, up=up):
                if a["type"] != "forex":
                    return 0.0
                s = spec_for(a)
                return up if s.base == c else -up if s.quote == c else 0.0
            out.append((f"{c} {'jumps' if up > 0 else 'drops'} 3%", move))
    return out


def stress(positions, capital):
    """Losses in account money. Stops are ignored in the moves: prices can jump
    over a stop. `stops` is the loss if every stop works exactly."""
    from .risk import open_risk
    cap = max(capital, 1e-9)

    def row(name, pnl):
        return {"name": name, "pnl": round(pnl, 2), "pct": round(100 * pnl / cap, 2)}
    known = [(p, a) for p in positions if (a := asset_of(p["symbol"]))]
    moves = []
    for name, move in SCENARIOS + _currency_shocks(positions):
        pnl = sum(value_of(p) * _d(p) * move(a) for p, a in known)
        if pnl < -0.005:
            moves.append(row(name, pnl))
    moves.sort(key=lambda r: r["pnl"])
    return {"stops": row("Every stop is hit exactly", -open_risk(positions)),
            "moves": moves[:8], "past_year": _past_year(positions, cap)}


def _past_year(positions, cap):
    """Today's open trades, held through each day of the last year."""
    have = [(p, c) for p in positions if len(c := DAILY.closes(p["symbol"])) > MIN_DAYS]
    left_out = sorted({p["symbol"] for p in positions} - {p["symbol"] for p, _ in have})
    if not have:
        return {"days": 0, "left_out": left_out}
    start = max(min(sorted(c)[-(DAYS + 1):]) for _, c in have)
    end = min(max(c) for _, c in have)
    days = sorted({d for _, c in have for d in c if start <= d <= end})
    if len(days) <= MIN_DAYS:
        return {"days": len(days), "left_out": left_out}
    total = np.zeros(len(days) - 1)
    for p, c in have:
        last, prices = c[min(d for d in c if d >= start)], []
        for d in days:                   # a closed market keeps its last price
            last = c.get(d, last)
            prices.append(last)
        a = np.array(prices)
        total += value_of(p) * _d(p) * (a[1:] / a[:-1] - 1)
    worst = int(total.argmin())
    return {"days": len(total), "left_out": left_out,
            "worst_day": round(float(total[worst]), 2),
            "worst_day_pct": round(100 * float(total[worst]) / cap, 2),
            "worst_date": days[worst + 1] * 86400,
            "bad_day": round(float(np.percentile(total, 5)), 2),
            "bad_day_pct": round(100 * float(np.percentile(total, 5)) / cap, 2)}


def report(positions, capital, limit):
    """Everything above for one account. Uses only prices already downloaded."""
    pairs = []
    for i, p in enumerate(positions):
        for q in positions[i + 1:]:
            if p["symbol"] == q["symbol"]:
                continue
            c, days = similarity(p["symbol"], q["symbol"])
            pairs.append({"a": p["symbol"], "a_side": p["side"], "b": q["symbol"],
                          "b_side": q["side"], "days": days,
                          "same_bet": None if c is None else round(c * _d(p) * _d(q), 3)})
    pairs.sort(key=lambda r: -9 if r["same_bet"] is None else -r["same_bet"])
    return {"trades": len(positions), "capital": round(capital, 2), "pairs": pairs,
            "alike": sum(r["same_bet"] is not None and r["same_bet"] >= limit for r in pairs),
            "exposure": exposure(positions, capital), "stress": stress(positions, capital),
            "waiting": DAILY.waiting(p["symbol"] for p in positions)}


def mode():
    return config.SIMILAR_TRADES
