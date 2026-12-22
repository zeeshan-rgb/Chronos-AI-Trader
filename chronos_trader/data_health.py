"""
How good is the price data, and how well does each source work?

This only WATCHES. Nothing here can block, allow or change a trade; the checks
that do are in core/marketdata.py.

  inspect()  one downloaded series: repeated, missing, damaged, out-of-order
             and off-schedule candles, and whether it is late
  Health     per source: answers, failures, speed, last error; plus the latest
             inspection of every series. Daily totals are kept for a week.
"""
import math
import threading
import time
from collections import Counter, deque

from . import market_hours

KEEP_DAYS = 7
SAVE_EVERY = 60          # seconds
MAX_SLOTS = 20_000       # never walk further than this through one hole


def _num(c):
    try:
        v = [float(c[k]) for k in ("t", "o", "h", "l", "c", "v")]
    except (KeyError, TypeError, ValueError):
        return None
    _, o, h, l, cl, vol = v
    ok = all(math.isfinite(x) for x in v) and l > 0 and vol >= 0 \
        and h >= max(o, cl) - 1e-9 * h and l <= min(o, cl) + 1e-9 * h
    return v if ok else None


def inspect(asset, candles, step, now=None):
    """What is wrong with this series, as it arrived.

    A missing candle counts only when the market was open. `missing` is certain
    (crypto, and US markets in the years whose holidays are known);
    `maybe_missing` could also be a holiday or a quiet hour."""
    now = time.time() if now is None else now
    rows, damaged = [], 0
    for c in candles or []:
        v = _num(c)
        if v:
            rows.append(v)
        else:
            damaged += 1
    out = {"candles": len(candles or []), "damaged": damaged, "duplicates": 0,
           "conflicting": 0, "out_of_order": 0, "off_schedule": 0, "missing": 0,
           "maybe_missing": 0, "holes": [], "late_sec": None, "checked": now}
    if not rows:
        return out | {"status": "empty"}
    seen = {}
    for prev, r in zip([None] + rows, rows):
        if prev and r[0] < prev[0]:
            out["out_of_order"] += 1
        if r[0] in seen:
            out["duplicates"] += 1
            out["conflicting"] += seen[r[0]][1:5] != r[1:5]
        seen[r[0]] = r
    grid = Counter(int(t) % step for t in seen).most_common(1)[0][0]
    ts = sorted(t for t in seen if int(t) % step == grid)
    # the newest row is often the live price, stamped with the current second
    off = [t for t in seen if int(t) % step != grid]
    out["off_schedule"] = sum(1 for t in off if t < max(seen))

    holes = []
    for a, b in zip(ts, ts[1:]):
        sure = maybe = 0
        for k in range(1, min(int(round((b - a) / step)), MAX_SLOTS)):
            st = market_hours.market_status(asset, a + k * step)
            if st["open"]:
                sure += st["holidays_known"]
                maybe += not st["holidays_known"]
        if sure or maybe:
            holes.append({"after": a, "before": b, "missing": sure, "maybe_missing": maybe})
    out["missing"] = sum(h["missing"] for h in holes)
    out["maybe_missing"] = sum(h["maybe_missing"] for h in holes)
    out["holes"] = holes[-5:]

    # late: the market has been open for a while and the next candle is overdue
    allowed = step * 1.5 + 60
    done = [t for t in ts if t + step <= now]
    if done:
        age = now - (done[-1] + step)
        if age > allowed and all(market_hours.market_status(asset, t)["open"]
                                 for t in (now, now - allowed - step)):
            out["late_sec"] = round(age)
    wrong = out["damaged"] or out["conflicting"] or out["out_of_order"] or out["missing"] \
        or out["late_sec"]
    return out | {"status": "check" if wrong else "ok"}


def reason(e):
    """A short error text without the address that was called."""
    code = getattr(getattr(e, "response", None), "status_code", None)
    if code:
        return f"HTTP {code}" + (" (too many requests)" if code == 429 else "")
    return type(e).__name__


class Health:
    def __init__(self):
        self.lock = threading.Lock()
        self.reset()

    def reset(self):
        with self.lock:
            self.sources, self.series, self.saved = {}, {}, 0.0

    def _src(self, name):
        return self.sources.setdefault(name, {
            "ms": deque(maxlen=100), "days": {}, "last_ok": None, "last_error": None,
            "last_error_at": None, "failures_in_a_row": 0})

    def record(self, name, ok, ms=None, error="", now=None):
        now = time.time() if now is None else now
        with self.lock:
            s = self._src(name)
            day = s["days"].setdefault(time.strftime("%Y-%m-%d", time.gmtime(now)), [0, 0])
            day[0 if ok else 1] += 1
            for d in sorted(s["days"])[:-KEEP_DAYS]:
                del s["days"][d]
            if ok:
                s["last_ok"], s["failures_in_a_row"] = now, 0
                if ms is not None:
                    s["ms"].append(ms)
            else:
                s["last_error"], s["last_error_at"] = error, now
                s["failures_in_a_row"] += 1

    def inspected(self, symbol, interval, source, report):
        with self.lock:
            self.series[(symbol, interval)] = report | {
                "symbol": symbol, "interval": interval, "source": source}

    def latest(self, symbol, interval):
        """The last inspection of a series. 2m and 10m are built from 1m and 5m."""
        with self.lock:
            s = self.series.get((symbol, {"2m": "1m", "10m": "5m"}.get(interval, interval)))
            return dict(s) if s else None

    def report(self, max_age=86400, now=None):
        now = time.time() if now is None else now
        with self.lock:
            src = {k: v | {"ms": sorted(v["ms"]), "days": dict(v["days"])}
                   for k, v in self.sources.items()}
            series = [dict(s) for s in self.series.values() if now - s["checked"] <= max_age]
        rows = []
        for name, s in src.items():
            good, bad = (sum(d[i] for d in s["days"].values()) for i in (0, 1))
            ms = s["ms"]
            rows.append({
                "source": name, "answers": good, "failures": bad,
                "success": round(good / (good + bad), 4) if good + bad else None,
                "typical_ms": round(ms[len(ms) // 2]) if ms else None,
                "slow_ms": round(ms[math.ceil(0.95 * (len(ms) - 1))]) if ms else None,
                "last_ok": s["last_ok"], "last_error": s["last_error"],
                "last_error_at": s["last_error_at"],
                "failures_in_a_row": s["failures_in_a_row"], "days": len(s["days"])})
        series.sort(key=lambda s: (s["status"] == "ok", s["symbol"], s["interval"]))
        return {"ts": now, "sources": rows, "series": series,
                "to_check": sum(s["status"] != "ok" for s in series)}

    # ------------------------------------------------ kept across restarts
    def save(self, store, force=False):
        now = time.time()
        with self.lock:
            if not self.sources or (now - self.saved < SAVE_EVERY and not force):
                return False
            self.saved = now
            body = {k: v | {"ms": list(v["ms"])} for k, v in self.sources.items()}
        store.kv_set("feed_health", body)
        return True

    def load(self, store):
        """Fills in only sources not used yet since the start."""
        body = store.kv_get("feed_health") or {}
        with self.lock:
            for name, v in body.items():
                if name not in self.sources:
                    s = self._src(name)
                    s.update({k: v[k] for k in s if k in v and k != "ms"})
                    s["ms"].extend(v.get("ms", []))


HEALTH = Health()
