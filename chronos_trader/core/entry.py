"""
Entry confirmation. A setup is only confirmed by a LATER completed candle that
still holds the level; the unfinished candle never counts.

potential -> confirmed -> triggered      (an order was filled)
          -> expired | invalidated
"""
from .. import indicators as ind
from .contracts import EntryPlan
from .marketdata import STEP
from .scanner import REVERSAL

MIN_VOLUME_X = 1.0
MAX_DRIFT_R = 0.35          # further than this from the plan is another trade


def higher_trend(bars):
    """+1 up, -1 down, 0 unclear, from completed higher-timeframe candles."""
    c = [b["c"] for b in bars]
    e20, e50 = ind.ema(c, 20), ind.ema(c, 50)
    if not (e20 and e50):
        return 0
    up = (e20 > e50) + (c[-1] > e20)
    return 1 if up == 2 else -1 if up == 0 else 0


def evaluate(cand, snap, htf=None, now=None):
    """The candidate's state on this data. Pure: nothing is stored."""
    d = 1 if cand.direction == "BUY" else -1
    now = snap.bar_close + snap.age if now is None else now
    step = STEP[cand.interval]

    def out(state, reason, checks=(), bar=None, price=None):
        return EntryPlan(trace_id=cand.trace_id, candidate_id=cand.id, state=state,
                         reason=reason, checks=list(checks), confirmed_bar=bar, price=price)

    if cand.status in ("triggered", "expired", "invalidated"):
        return out(cand.status, "already closed")
    if snap.simulated:
        return out("potential", "waiting for real market data")
    later = [b for b in snap.bars if b["t"] + step > cand.bar_time + 1]
    # price action first: a broken setup is invalidated even if it also expired
    for b in later:
        if (b["c"] - cand.invalidation) * d < 0:
            return out("invalidated", f"a candle closed beyond {cand.invalidation:.6g}")
        if ((b["l"] if d == 1 else b["h"]) - cand.stop) * d <= 0:
            return out("invalidated", "price reached the stop before entry")
    if now >= cand.expires_at:
        return out("expired", "no entry within four candles")
    if not snap.ok:
        return out("potential", "waiting for good data: " + "; ".join(snap.problems))
    if not later:
        return out("potential", "waiting for the next candle to close")

    b = later[-1]
    c = [x["c"] for x in snap.bars]
    e20, e50 = ind.ema(c, 20), ind.ema(c, 50)
    # volume on the setup candle or the confirming one, against the 20 before
    vols = [x["v"] for x in snap.bars if x["t"] + step <= cand.bar_time - step + 1][-20:]
    avg = sum(vols) / len(vols) if vols else 0
    top = max(x["v"] for x in snap.bars if x["t"] + step >= cand.bar_time - 1)
    checks = []

    def check(name, ok, detail):
        checks.append({"check": name, "ok": ok, "detail": detail})

    check("level held", (b["c"] - cand.level) * d > 0,
          f"close {b['c']:.6g} against {cand.level:.6g}")
    if avg > 0 and top > 0:
        check("volume", top >= MIN_VOLUME_X * avg, f"{top / avg:.2f} times normal")
    else:
        check("volume", None, "this feed has no volume for this market")
    if cand.strategy in REVERSAL:
        check("trend", None, "a reversal setup: trend is not required")
    else:
        check("trend", bool(e20 and e50 and (e20 - e50) * d > 0), "20 EMA against 50 EMA")
    if htf is None:
        check("higher timeframe", None, "not available")
    else:
        check("higher timeframe", htf * d >= 0, {1: "up", -1: "down", 0: "unclear"}[htf])
    drift = (snap.price - cand.entry) * d / abs(cand.entry - cand.stop)
    check("price", abs(drift) <= MAX_DRIFT_R, f"{drift:+.2f}R from the planned entry")
    failed = [x["check"] for x in checks if x["ok"] is False]
    if failed:
        return out("potential", "not yet: " + ", ".join(failed), checks)
    return out("confirmed", "held on a completed candle", checks, b["t"] + step, snap.price)
