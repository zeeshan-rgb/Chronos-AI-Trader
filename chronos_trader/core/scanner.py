"""
Market scanner: thirteen setup families on completed candles.

It reuses Chronos's own indicators, swings, patterns and regime. A candidate
is a chart that matches a rule - it is not advice and never places an order.
`setup_score` ranks candidates against each other; it is not a probability.
"""
from .. import indicators as ind, market_hours, patterns, regime as regime_mod, strategies
from . import exits
from .contracts import TradeCandidate, new_id
from .marketdata import STEP

TTL_BARS = 4
OR_SECONDS = 15 * 60
REVERSAL = {"oversold_bounce", "support_resistance", "ma_reclaim", "vwap_reclaim"}
STRATEGIES = ["trend_continuation", "breakout", "opening_range_breakout", "pullback",
              "vwap_reclaim", "ma_reclaim", "momentum_continuation", "oversold_bounce",
              "flag", "volume_expansion", "support_resistance",
              "volatility_expansion", "order_flow"]


class View:
    """One market, measured once."""

    def __init__(self, asset, snap):
        self.asset, self.snap = asset, snap
        b = self.b = snap.bars
        self.c = [x["c"] for x in b]
        self.last, self.prev = b[-1], b[-2]
        self.ind = ind.snapshot(b)
        self.atr = self.ind["atr14"] or self.last["c"] * 0.005
        self.swings = strategies.find_swings(b)
        self.reg = regime_mod.detect(b, self.ind)
        self.e20, self.e50 = self.ind["ema20"], self.ind["ema50"]
        self.adx = (self.ind.get("adx") or {}).get("adx") or 0.0
        vols = [x["v"] for x in b[-21:-1]]
        avg = sum(vols) / len(vols)
        self.vol_x = b[-1]["v"] / avg if avg > 0 and b[-1]["v"] > 0 else None
        # bars since the session opened (UTC day for round-the-clock markets)
        t = self.last["t"]
        self.bounds = market_hours.session_bounds(asset, t)
        start = self.bounds[0] if self.bounds else t - t % 86400
        self.session = [x for x in b if x["t"] >= start]


def expiry(asset, interval, bar_close):
    """A setup lives for four candles; on 1d, four days that the market trades."""
    if interval == "1d":
        return market_hours.after_trading_days(asset, bar_close, TTL_BARS)
    return bar_close + TTL_BARS * STEP[interval]


def _vwap(bars):
    den = sum(x["v"] for x in bars)
    return sum((x["h"] + x["l"] + x["c"]) / 3 * x["v"] for x in bars) / den if den else None


def _band_width(closes):
    bb = ind.bollinger(closes[-20:])
    return (bb["upper"] - bb["lower"]) / closes[-1] if bb and closes[-1] else None


def _setups(v, micro=None):
    """Yield (strategy, direction +1/-1, level, reason)."""
    b, c, last, prev, atr = v.b, v.c, v.last, v.prev, v.atr
    rng = last["h"] - last["l"] or 1e-12
    body = last["c"] - last["o"]
    where = (last["c"] - last["l"]) / rng            # 1 = closed at its high
    rsi = v.ind["rsi14"] or 50
    r0 = ind.rsi(c[:-1]) or 50
    widths = [w for w in (_band_width(c[:len(c) - k]) for k in range(1, 41)) if w]

    for d in (1, -1):
        word = "above" if d == 1 else "below"
        ext = max if d == 1 else min
        far, near = ("h", "l") if d == 1 else ("l", "h")

        def gt(x, y, d=d):
            return (x - y) * d > 0
        trend = bool(v.e20 and v.e50 and gt(v.e20, v.e50))
        strong = where >= 0.6 if d == 1 else where <= 0.4
        up_body = body * d > 0

        hi10 = ext(c[-11:-1])
        if trend and v.adx >= 22 and gt(last["c"], v.e20) and gt(last["c"], hi10) \
                and not gt(prev["c"], ext(c[-12:-2])):
            yield "trend_continuation", d, hi10, \
                f"trend with ADX {v.adx:.0f}, first close {word} the last 10"

        level = ext(x[far] for x in b[-21:-1])
        if gt(last["c"], level) and not gt(prev["c"], ext(x[far] for x in b[-22:-2])):
            yield "breakout", d, level, \
                f"first close {word} the 20-candle extreme {level:.6g}"

        if v.bounds:
            cut = v.bounds[0] + OR_SECONDS
            opening = [x for x in v.session if x["t"] < cut]
            after = [x for x in v.session if x["t"] >= cut]
            step = STEP[v.snap.interval]
            if step <= OR_SECONDS and len(opening) == OR_SECONDS // step and after:
                lvl = ext(x[far] for x in opening)
                if gt(last["c"], lvl) and not any(gt(x["c"], lvl) for x in after[:-1]):
                    yield "opening_range_breakout", d, lvl, \
                        f"first close {word} the 15-minute opening range {lvl:.6g}"

        if trend and v.adx >= 18 and any(not gt(x[near], v.e20) for x in b[-4:-1]) \
                and gt(last["c"], v.e20) and up_body and gt(last["c"], prev["c"]):
            yield "pullback", d, v.e20, "pulled back to the 20 EMA in a trend and turned"

        if len(v.session) >= 6:
            w0, w1 = _vwap(v.session[:-1]), _vwap(v.session)
            if w0 and w1 and gt(w0, prev["c"]) and gt(last["c"], w1) and up_body:
                yield "vwap_reclaim", d, w1, f"closed back {word} the session VWAP {w1:.6g}"

        p50 = ind.ema(c[:-1], 50)
        if p50 and v.e50 and gt(p50, prev["c"]) and gt(last["c"], v.e50) and strong:
            yield "ma_reclaim", d, v.e50, f"closed back {word} the 50 EMA"

        if all(gt(c[-i], c[-i - 1]) for i in (1, 2, 3)) and strong \
                and (c[-1] - c[-4]) * d > 1.2 * atr \
                and 50 < (rsi if d == 1 else 100 - rsi) < 75:
            yield "momentum_continuation", d, c[-2], \
                "three closes in a row covering over 1.2 ATR"

        if (r0 < 30 if d == 1 else r0 > 70) and gt(last["c"], prev["c"]) and strong:
            yield "oversold_bounce", d, prev[near], f"RSI was {r0:.0f} and price turned"

        if v.vol_x and v.vol_x >= 2.0 and up_body and abs(body) >= 0.6 * rng \
                and abs(body) >= 0.8 * atr:
            yield "volume_expansion", d, last["o"], f"{v.vol_x:.1f} times normal volume"

        want = "L" if d == 1 else "H"
        for s in reversed([s for s in v.swings if s["type"] == want][-4:]):
            if abs(last[near] - s["price"]) <= 0.3 * atr:
                if gt(last["c"], s["price"]) and up_body and strong:
                    yield "support_resistance", d, s["price"], \
                        f"held {'support' if d == 1 else 'resistance'} at {s['price']:.6g}"
                break

        if len(widths) >= 30 and min(widths[:5]) <= sorted(widths)[len(widths) // 4] \
                and rng >= 1.6 * atr and up_body and strong:
            yield "volatility_expansion", d, last["o"], "wide candle out of a quiet range"

        # Real order-book data only. Candles cannot show order flow.
        if micro:
            imb = micro.get("imb_l5", micro.get("imb_l1"))
            if imb is not None and imb * d > 0.45:
                yield "order_flow", d, last["c"] - d * 0.5 * atr, \
                    f"live order book leans {imb:+.2f}"

    for p in patterns.scan(b, v.swings)["patterns"]:
        if ("Flag" in p["name"] or "Pennant" in p["name"]) and p["score"]:
            d = 1 if p["score"] > 0 else -1
            yield "flag", d, prev["c"], p["name"]


def score(v, d, strategy):
    """0-100 ranking from measured facts, with each part listed."""
    parts = {"rule matched": 40}
    trend = v.e20 and v.e50 and (v.e20 - v.e50) * d > 0
    parts["with the trend"] = (10 if strategy in REVERSAL else 20) if trend else 0
    parts["trend strength"] = round(min(15, max(0, v.adx - 15) * 0.75), 1)
    parts["volume"] = 0 if v.vol_x is None \
        else round(min(15, max(0, v.vol_x - 1) * 15), 1)
    stretch = (v.last["c"] - (v.e20 or v.last["c"])) * d / v.atr
    parts["not overextended"] = 10 if stretch < 2 else 5 if stretch < 3 else -15
    if v.reg["regime"] == "HIGH_VOL":
        parts["high volatility"] = -10
    return max(0.0, min(100.0, sum(parts.values()))), parts


def scan(asset, snap, micro=None):
    """Candidates for one market, best first. Bad data gives none."""
    if not snap.ok:
        return []
    v = View(asset, snap)
    price, prm = v.last["c"], v.reg["params"]
    best = {}
    for name, d, level, why in _setups(v, micro):
        side = "BUY" if d == 1 else "SELL"
        stop = exits.structure_stop(d == 1, price, v.atr, v.swings, asset["type"])
        risk = abs(price - stop)
        targets = [price + d * r * risk for r in
                   sorted({prm["partial_at_r"], min(2.0, prm["tp_r"]), prm["tp_r"]})]
        if min(targets + [stop]) <= 0 or level <= 0:
            continue
        s, parts = score(v, d, name)
        # a close half an ATR beyond the level kills the idea; never past the stop
        inv = level - d * 0.5 * v.atr
        if (price - inv) * d <= 0 or (inv - stop) * d < 0:
            inv = stop
        cand = TradeCandidate(
            trace_id=new_id("tr"), symbol=asset["symbol"], asset_type=asset["type"],
            interval=snap.interval, direction=side, strategy=name, entry=price,
            stop=stop, targets=targets, level=level, detected_at=snap.bar_close,
            bar_time=snap.bar_close, expires_at=expiry(asset, snap.interval, snap.bar_close),
            data_source=snap.source, simulated=snap.simulated, regime=v.reg["regime"],
            indicators={"rsi": _r(v.ind["rsi14"]), "adx": _r(v.adx), "atr": v.atr,
                        "ema20": v.e20, "ema50": v.e50, "volume_x": _r(v.vol_x),
                        "score_parts": parts, "also": []},
            reasons=[why], setup_score=s, invalidation=inv)
        old = best.get(side)
        if not old:
            best[side] = cand
            continue
        # several rules on one candle are one idea, not several candidates
        keep, other = (cand, old) if s > old.setup_score else (old, cand)
        keep.reasons += [r for r in other.reasons if r not in keep.reasons]
        keep.indicators["also"] = sorted(
            {*keep.indicators["also"], *other.indicators["also"], other.strategy}
            - {keep.strategy})
        keep.setup_score = min(100.0, keep.setup_score + 3)
        best[side] = keep
    return sorted(best.values(), key=lambda x: -x.setup_score)


def _r(x):
    return None if x is None else round(float(x), 2)
