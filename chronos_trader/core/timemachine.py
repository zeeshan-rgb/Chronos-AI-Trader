"""
Time Machine: what WOULD these rules have done, and how widely could the
result have varied? Three tools:

  replay        walks through real past candles, one at a time, with the live
                scanner, entry, exit and cost rules
  walk_forward  chooses strategies on older data, judges them on newer data
  monte_carlo   re-samples past price moves around ONE trade plan (paths), or
                re-orders past trade results (sequences)

Results describe the past and the stated assumptions. They are frequencies,
not probabilities of what will happen next.
"""
import math
import random

import numpy as np

from .. import indicators as ind, market_hours, strategies
from . import entry as entry_mod, exits, scanner
from .contracts import SimulationResult, new_id
from .instruments import spec_for
from .marketdata import OVERNIGHT, REAL_SOURCES, STEP, Snapshot

WARMUP = 220
MIN_TRADES = 30
MIN_SESSIONS = 20
MAX_RUNS = 50_000
TARGET_GRID = (1.25, 1.5, 2.0, 2.5, 3.0, 4.0, 5.0)     # in R
SWING = OVERNIGHT              # trades that are held overnight and over weekends
SWING_GAP = 5 * 86400          # the next candle may be this far off (long weekend)

ASSUMPTIONS = [
    "Only completed candles are used; an entry fills at the next candle's open.",
    "A candle that touches both stop and target counts as a stop.",
    "A gap through the stop fills at the worse price.",
    "Costs per trade: spread, slippage and commission from core/instruments.py "
    "(cautious estimates, not your broker's).",
    "No news filter, AI Council vote or higher-timeframe check in replays.",
]

SWING_ASSUMPTIONS = [
    "Trades on 2h and longer candles are held overnight and over weekends; stocks are "
    "not closed before the market closes.",
    "Overnight fees (swap, borrowing for a SELL) and dividends are not included.",
    "An idea expires after four candles of that market, not four times the clock time.",
]


# ------------------------------------------------------------------ metrics
def trade_r(side, entry, stop, fills, spec):
    """Net result in R from [(price, fraction of original, is_market)]."""
    d = 1 if side == "BUY" else -1
    risk = abs(entry - stop)
    net = -spec.commission(entry, 1.0)
    for price, frac, market in fills:
        px = spec.fill_price(price, is_buy=d < 0) if market else price
        net += frac * (px - entry) * d - spec.commission(px, frac)
    return net / risk


def is_market_exit(reason):
    """Targets are limit orders; every other exit is a market order."""
    return reason not in ("TP hit", "ladder-1", "ladder-2")


def wilson(k, n, z=1.96):
    if not n:
        return None
    p = k / n
    den = 1 + z * z / n
    mid = (p + z * z / (2 * n)) / den
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / den
    return [round(max(0.0, mid - half), 4), round(min(1.0, mid + half), 4)]


def metrics(rs, seed=0):
    """Statistics of a list of net R results, in the order they happened."""
    n = len(rs)
    if not n:
        return {"trades": 0}
    a = np.asarray(rs, float)
    wins, losses = a[a > 0], a[a < 0]
    curve = np.concatenate([[0.0], a.cumsum()])
    dd = float((np.maximum.accumulate(curve) - curve).max())
    streak = worst = 0
    for x in a:
        streak = streak + 1 if x < 0 else 0
        worst = max(worst, streak)
    rng = np.random.default_rng(seed)
    boot = rng.choice(a, (2000, n)).mean(axis=1) if n > 1 else a
    gl = float(-losses.sum())
    return {
        "trades": n,
        "win_rate": round(len(wins) / n, 4),
        "win_rate_ci95": wilson(len(wins), n),
        "avg_win_r": _r(wins.mean()) if len(wins) else None,
        "avg_loss_r": _r(losses.mean()) if len(losses) else None,
        "expectancy_r": _r(a.mean()),
        "expectancy_ci95": [_r(np.percentile(boot, 2.5)), _r(np.percentile(boot, 97.5))]
        if n > 1 else None,
        "total_r": _r(a.sum()),
        "profit_factor": _r(wins.sum() / gl) if gl else None,
        "max_drawdown_r": _r(dd),
        "recovery_factor": _r(a.sum() / dd) if dd else None,
        "max_consecutive_losses": worst,
        "distribution_r": {f"p{q}": _r(np.percentile(a, q)) for q in (5, 25, 50, 75, 95)},
        # per trade, not annualised: average R over its spread (Sharpe) or
        # over the spread of losses only (Sortino)
        "sharpe_per_trade": _ratio(a.mean(), a.std(ddof=1)) if n > 1 else None,
        "sortino_per_trade": _ratio(a.mean(), math.sqrt(float((np.minimum(a, 0) ** 2).mean())))
        if n > 1 else None,
    }


def _ratio(top, bottom):
    return _r(top / bottom) if bottom and bottom > 1e-12 else None


def time_metrics(trades):
    """Results by calendar day (UTC, by closing time) and Calmar. Needs the
    'closed' time and 'r' of each trade. Nothing is annualised except Calmar,
    which is total R per year over the deepest drop in R."""
    if not trades:
        return {"days": 0}
    by = {}
    for t in sorted(trades, key=lambda t: t["closed"]):
        by.setdefault(int(t["closed"] // 86400), []).append(t["r"])
    days = np.array([sum(v) for v in by.values()], float)
    span = (max(t["closed"] for t in trades) - min(t["opened"] for t in trades)) / 86400
    curve = np.concatenate([[0.0], np.cumsum([t["r"] for t in
                                              sorted(trades, key=lambda t: t["closed"])])])
    dd = float((np.maximum.accumulate(curve) - curve).max())
    years = span / 365.25
    out = {
        "days": len(days), "span_days": _r(span),
        "avg_r_per_active_day": _r(days.mean()),
        "positive_days": round(float((days > 0).mean()), 4),
        "sharpe_per_active_day": _ratio(days.mean(), days.std(ddof=1)) if len(days) > 1 else None,
        "sortino_per_active_day": _ratio(days.mean(), math.sqrt(float(
            (np.minimum(days, 0) ** 2).mean()))) if len(days) > 1 else None,
        "calmar": _ratio(curve[-1] / years, dd) if span >= 30 else None,
    }
    if span < 30:
        out["note"] = "Calmar needs at least 30 days of trades"
    return out


def _r(x):
    return round(float(x), 4)


# ------------------------------------------------------------------- replay
def _window(symbol, interval, source, bars, i):
    """What was known when candle i had just closed."""
    w = bars[max(0, i - 299):i + 1]
    s = Snapshot(symbol, interval, source, w)
    s.price = w[-1]["c"]
    s.bar_close = w[-1]["t"] + STEP[interval]
    s.age = 0.0
    return s


def simulate_trade(asset, bars, i, side, stop, target, params, spec, step, invalidation=None,
                   flat=True):
    """Enter at the open of candle i and manage it with the live rules."""
    d = 1 if side == "BUY" else -1
    fill = spec.fill_price(bars[i]["o"], d == 1)
    if (fill - stop) * d <= 0 or (target - fill) * d <= 0:
        return None
    plan = exits.build_plan("sim", asset, side, fill, stop, params, bars[i]["t"],
                            target=target, invalidation=invalidation, flat=flat)
    p = exits.new_state(side, fill, stop, target, plan.model_dump(), bars[i]["t"])
    left, fills, reason = 1.0, [], "End of data"
    a = ind.atr(bars[max(0, i - 60):i]) or abs(fill - stop) / 2
    for j in range(i, len(bars)):
        b = bars[j]
        a += (max(b["h"] - b["l"], abs(b["h"] - bars[j - 1]["c"]),
                  abs(b["l"] - bars[j - 1]["c"])) - a) / 14 if j > i else 0
        out = exits.step(p, b["h"], b["l"], b["c"], a, b["t"] + step, b["o"], True)
        for f in out:
            part = left * f["fraction"]
            fills.append((f["price"], part, is_market_exit(f["reason"])))
            left -= part
            if f["final"]:
                reason = f["reason"]
        if out and out[-1]["final"]:
            break
    else:
        fills.append((bars[-1]["c"], left, True))
        j = len(bars) - 1
    return {"entry_i": i, "exit_i": j, "opened": bars[i]["t"], "closed": bars[j]["t"] + step,
            "side": side, "entry": fill, "stop": stop, "target": target,
            "reason": reason, "r": round(trade_r(side, fill, stop, fills, spec), 4),
            "touched_target": reason == "TP hit",
            "full_stop": reason == "SL hit"}


def find_trades(asset, bars, interval, source, progress=None):
    """Every trade the scanner and entry rules would have taken, each on its
    own (they may overlap). Nothing after candle i is visible at candle i."""
    spec, step, swing = spec_for(asset), STEP[interval], interval in SWING
    waiting, out = [], []
    for i in range(WARMUP, len(bars) - 1):
        now = bars[i]["t"] + step
        if progress and i % 200 == 0:
            progress(i / len(bars))
        # long candles start on the clock, not at the market's opening bell
        if not swing and not market_hours.market_status(asset, bars[i]["t"])["open"]:
            continue
        snap = _window(asset["symbol"], interval, source, bars, i)
        keep = []
        for c in waiting:
            plan = entry_mod.evaluate(c, snap, None, now)
            if plan.state == "confirmed":
                # the next candle must belong to the same session
                if bars[i + 1]["t"] - bars[i]["t"] <= (max(SWING_GAP, step) if swing else 2 * step):
                    t = simulate_trade(asset, bars, i + 1, c.direction, c.stop,
                                       c.targets[-1], _params(c), spec, step,
                                       c.invalidation, flat=not swing)
                    if t:
                        out.append(t | {"strategy": c.strategy, "regime": c.regime,
                                        "signal_i": i, "score": c.setup_score})
            elif plan.state == "potential":
                keep.append(c)
        waiting = keep
        for c in scanner.scan(asset, snap):
            if not any(w.direction == c.direction for w in waiting):
                if swing:        # only candle times are looked up, never prices
                    ahead = bars[min(i + scanner.TTL_BARS, len(bars) - 1)]["t"] + step
                    c = c.model_copy(update={"expires_at": max(c.expires_at, ahead)})
                waiting.append(c)
    return out


def _params(c):
    from ..regime import REGIME_PARAMS
    return REGIME_PARAMS.get(c.regime) or REGIME_PARAMS["RANGING"]


def one_at_a_time(trades, allowed=None):
    """Trades in time order, skipping any that start while one is open."""
    out, free = [], -1
    for t in sorted(trades, key=lambda t: (t["entry_i"], -t["score"])):
        if t["entry_i"] > free and (allowed is None or t["strategy"] in allowed):
            out.append(t)
            free = t["exit_i"]
    return out


def _check(bars, source):
    if source not in REAL_SOURCES:
        return f"needs real history (source: {source})"
    if len(bars) < WARMUP + 200:
        return f"only {len(bars)} candles; at least {WARMUP + 200} are needed"
    return ""


def replay(asset, bars, interval, source, trace_id=None, trades=None):
    trace_id = trace_id or new_id("tr")
    bad = _check(bars, source)
    if bad:
        return SimulationResult(trace_id=trace_id, kind="replay", symbol=asset["symbol"],
                                status="insufficient_data", warnings=[bad])
    trades = find_trades(asset, bars, interval, source) if trades is None else trades
    taken = one_at_a_time(trades)
    m = metrics([t["r"] for t in taken])
    m.update(candles=len(bars), start=bars[0]["t"], end=bars[-1]["t"], interval=interval,
             source=source, by_day=time_metrics(taken), by_strategy=group(taken, "strategy"),
             by_regime=group(taken, "regime"), exits=count(taken, "reason"),
             curve=[_r(x) for x in np.cumsum([t["r"] for t in taken])][-400:])
    warn = []
    if len(taken) < MIN_TRADES:
        warn.append(f"only {len(taken)} trades; {MIN_TRADES} are needed before the "
                    "averages mean much")
    ci = m.get("expectancy_ci95")
    if ci and ci[1] < 0:
        warn.append("these rules lost money on this history, beyond what chance explains")
    elif ci and ci[0] <= 0:
        warn.append("the 95% range of the average result includes zero: no edge is shown")
    return SimulationResult(
        trace_id=trace_id, kind="replay", symbol=asset["symbol"],
        status="ok" if len(taken) >= MIN_TRADES else "insufficient_data",
        metrics=m, assumptions=ASSUMPTIONS, warnings=warn)


def group(trades, key):
    out = {}
    for t in trades:
        out.setdefault(t[key], []).append(t["r"])
    return {k: {"trades": len(v), "win_rate": round(sum(x > 0 for x in v) / len(v), 3),
                "expectancy_r": _r(np.mean(v)), "total_r": _r(sum(v))}
            for k, v in sorted(out.items(), key=lambda kv: -len(kv[1]))}


def count(trades, key):
    out = {}
    for t in trades:
        out[t[key]] = out.get(t[key], 0) + 1
    return out


# ------------------------------------------------------------- walk-forward
def walk_forward(asset, bars, interval, source, folds=4, min_train=8, trace_id=None,
                 trades=None):
    """Pick strategies with a positive average on the past, then judge them on
    the next stretch. A training trade must have CLOSED before the test starts."""
    trace_id = trace_id or new_id("tr")
    bad = _check(bars, source)
    if bad:
        return SimulationResult(trace_id=trace_id, kind="walk_forward",
                                symbol=asset["symbol"], status="insufficient_data",
                                warnings=[bad])
    trades = find_trades(asset, bars, interval, source) if trades is None else trades
    first = WARMUP + (len(bars) - WARMUP) * 2 // 5
    size = max(1, (len(bars) - first) // folds)
    rows, oos, base = [], [], []
    for f in range(folds):
        a = first + f * size
        b = len(bars) if f == folds - 1 else a + size
        train = [t for t in trades if t["exit_i"] < a]
        by = {}
        for t in train:
            by.setdefault(t["strategy"], []).append(t["r"])
        chosen = sorted(s for s, v in by.items() if len(v) >= min_train and np.mean(v) > 0)
        test = [t for t in trades if a <= t["signal_i"] < b and t["entry_i"] < b]
        got = one_at_a_time(test, set(chosen))
        oos += got
        base += one_at_a_time(test)
        rows.append({"test_from": bars[a]["t"], "test_to": bars[b - 1]["t"],
                     "train_trades": len(train), "chosen": chosen, "test_trades": len(got),
                     "train_expectancy_r": _r(np.mean([x for s in chosen for x in by[s]]))
                     if chosen else None,
                     "test_expectancy_r": _r(np.mean([t["r"] for t in got])) if got else None})
    m = metrics([t["r"] for t in oos])
    m.update(folds=rows, all_strategies=metrics([t["r"] for t in base]), interval=interval,
             source=source, candles=len(bars))
    ok = len(oos) >= MIN_TRADES
    warn = [] if ok else [f"only {len(oos)} unseen-data trades; {MIN_TRADES} are needed"]
    ci = m.get("expectancy_ci95")
    m["holds_up"] = bool(ok and ci and ci[0] > 0)
    if ok and not m["holds_up"]:
        warn.append("the chosen strategies do not show an edge on unseen data")
    return SimulationResult(trace_id=trace_id, kind="walk_forward", symbol=asset["symbol"],
                            status="ok" if ok else "insufficient_data", metrics=m,
                            assumptions=ASSUMPTIONS, warnings=warn)


# -------------------------------------------------------------- monte carlo
def monte_carlo_trades(rs, runs=10_000, seed=1, risk_pct=1.0, horizon=None,
                       miss_rate=0.0, extra_cost_r=0.0, trace_id=None, symbol="*"):
    """Draw past trade results in random order, with replacement.

    miss_rate     share of WINNING trades that never fill (adverse selection)
    extra_cost_r  extra cost on every trade, in R (worse spread or slippage)
    """
    trace_id = trace_id or new_id("tr")
    runs = max(1000, min(MAX_RUNS, int(runs)))
    if len(rs) < MIN_TRADES:
        return SimulationResult(
            trace_id=trace_id, kind="monte_carlo_trades", symbol=symbol, seed=seed,
            status="insufficient_data",
            warnings=[f"{len(rs)} past trades; at least {MIN_TRADES} are needed"])
    rng = np.random.default_rng(seed)
    n = min(int(horizon or len(rs)), 1000)
    pick = rng.choice(np.asarray(rs, float), (runs, n)) - extra_cost_r
    if miss_rate > 0:
        pick = np.where((pick > 0) & (rng.random((runs, n)) < miss_rate), 0.0, pick)
    eq = np.cumprod(1 + np.clip(pick * risk_pct / 100, -0.99, None), axis=1)
    peak = np.maximum.accumulate(np.concatenate([np.ones((runs, 1)), eq], axis=1), axis=1)[:, 1:]
    dd = ((peak - eq) / peak).max(axis=1) * 100
    end = (eq[:, -1] - 1) * 100
    run_len, longest = np.zeros(runs, int), np.zeros(runs, int)
    for k in range(n):
        run_len = np.where(pick[:, k] < 0, run_len + 1, 0)
        longest = np.maximum(longest, run_len)

    def band(x):
        return {f"p{q}": round(float(np.percentile(x, q)), 2) for q in (5, 25, 50, 75, 95)}
    m = {"trades_per_run": n, "risk_pct": risk_pct, "return_pct": band(end),
         "max_drawdown_pct": band(dd), "max_consecutive_losses": band(longest),
         "share_of_runs_ending_down": round(float((end < 0).mean()), 4),
         "share_of_runs_drawdown_over_20pct": round(float((dd > 20).mean()), 4),
         "expectancy_r": _r(pick.mean()), "miss_rate": miss_rate, "extra_cost_r": extra_cost_r,
         "bands": [{f"p{q}": round(float(np.percentile(eq[:, k], q)) * 100 - 100, 2)
                    for q in (5, 50, 95)}
                   for k in np.unique(np.linspace(0, n - 1, min(n, 60)).astype(int))]}
    return SimulationResult(
        trace_id=trace_id, kind="monte_carlo_trades", symbol=symbol, status="ok",
        seed=seed, runs=runs, metrics=m,
        assumptions=["Past results are drawn independently, so losing streaks caused by a "
                     "changing market are understated.",
                     f"{risk_pct:g}% of the current balance is risked on every trade."],
        warnings=["the results drawn from have a negative average"] if np.mean(rs) < 0 else [])


def _past_moves(asset, bars, step, now, horizon=None):
    """What the futures of a path simulation are drawn from: each candle as
    ratios to the close before it, overnight gaps left out."""
    moves, slots, days = [], {}, set()
    swing = step >= STEP["2h"]           # held overnight: gaps are part of the risk
    for p, b in zip(bars, bars[1:]):
        if b["t"] - p["t"] > (max(SWING_GAP, step) if swing else 1.5 * step):
            continue
        opened = None if swing else market_hours.session_bounds(asset, b["t"])
        if opened:                       # time since the open, so daylight saving
            slots.setdefault(int(b["t"] - opened[0]) // step, []).append(len(moves))
        moves.append((b["o"] / p["c"], b["h"] / p["c"], b["l"] / p["c"], b["c"] / p["c"]))
        days.add(int(b["t"]) // 86400)
    out = {"moves": moves, "pools": None, "n": 0, "days": len(days), "bad": ""}
    if len(days) < MIN_SESSIONS or len(moves) < 300:
        return out | {"bad": f"{len(moves)} candles on {len(days)} days of history; at least "
                             f"300 and {MIN_SESSIONS} are needed"}

    bounds = None if swing else market_hours.session_bounds(asset, now)
    left = int((bounds[1] - now) // step) if bounds and now < bounds[1] else 10_000
    n = out["n"] = max(1, min(int(horizon or 48), left, 500))
    if bounds:
        start = int(now - bounds[0]) // step
        pools = out["pools"] = [[x for q in range(-2, 3) for x in slots.get(start + k + q, [])]
                                for k in range(n)]
        if min(map(len, pools)) < 20:
            return out | {"bad": "too few past candles for this time of day"}
    return out


def compare_targets(asset, bars, interval, source, side, entry, stop, target, params, now,
                    multiples=TARGET_GRID, runs=1000, seed=1, invalidation=None):
    """The same futures played out once per target; only the target differs.

    `entry` is the fill, costs in. The highest average after costs is chosen,
    but today's target stays unless the other one wins by more than chance
    (two standard errors, both measured on the same futures).
    """
    step, spec, d = STEP[interval], spec_for(asset), 1 if side == "BUY" else -1
    risk = abs(entry - stop)
    if (entry - stop) * d <= 0 or (target - entry) * d <= 0:
        raise ValueError("the stop and target must be on opposite sides of the entry")
    base = round(abs(target - entry) / risk, 4)
    out = {"status": "insufficient_data", "today": base, "best": base, "why": "", "rows": [],
           "runs": 0, "seed": seed}
    if source not in REAL_SOURCES:
        return out | {"why": f"needs real history (source: {source})"}
    past = _past_moves(asset, bars, step, now)
    if past["bad"]:
        return out | {"why": past["bad"]}
    moves, pools, n = past["moves"], past["pools"], past["n"]
    grid = [base] + [m for m in multiples if abs(m - base) > 0.1 and entry + d * m * risk > 0]
    targets = [entry + d * m * risk for m in grid]
    plans = [exits.build_plan("sim", asset, side, entry, stop, params, now, target=t,
                              invalidation=invalidation,
                              flat=interval not in SWING).model_dump() for t in targets]
    atr, rnd = ind.atr(bars) or risk / 2, random.Random(seed)
    rs, hits = np.zeros((runs, len(grid))), [0] * len(grid)
    for run in range(runs):
        px, off, block = entry, 12, 0
        play = {q: (exits.new_state(side, entry, stop, t, plans[q], now), [1.0], [])
                for q, t in enumerate(targets)}
        for k in range(n):
            if pools:
                o, h, l, c = moves[rnd.choice(pools[k])]
            else:
                if off == 12:
                    block, off = rnd.randrange(len(moves) - 12), 0
                o, h, l, c = moves[block + off]
                off += 1
            o, h, l, c = px * o, px * h, px * l, px * c
            for q, (state, left, fills) in list(play.items()):
                for f in exits.step(state, h, l, c, atr, now + (k + 1) * step, o, True):
                    part = left[0] * f["fraction"]
                    fills.append((f["price"], part, is_market_exit(f["reason"])))
                    left[0] -= part
                    if f["final"]:
                        hits[q] += f["reason"] == "TP hit"
                        rs[run, q] = trade_r(side, entry, stop, fills, spec)
                        play.pop(q, None)
            px = c
            if not play:
                break
        for q, (state, left, fills) in play.items():
            rs[run, q] = trade_r(side, entry, stop, fills + [(px, left[0], True)], spec)
    gain = rs - rs[:, :1]
    err = gain.std(axis=0) / math.sqrt(runs)
    rows = [{"r": m, "average": round(float(rs[:, q].mean()), 4), "reached": round(hits[q] / runs, 4),
             "gain": round(float(gain[:, q].mean()), 4), "clear": bool(
                 gain[:, q].mean() > 2 * err[q])} for q, m in enumerate(grid)]
    better = max((r for r in rows if r["clear"]), key=lambda r: r["average"], default=None)
    return out | {"status": "ok", "runs": runs, "rows": sorted(rows, key=lambda r: r["r"]),
                  "days": past["days"], "candles": n, "best": better["r"] if better else base,
                  "why": f"{better['gain']:+.3f}R a trade more than {base:g}R in the simulation"
                  if better else "no other target was clearly better"}


def monte_carlo_path(asset, bars, interval, source, side, entry, stop, target, params,
                     now, runs=10_000, seed=1, horizon=None, qty=None, trace_id=None):
    """Thousands of possible futures for one plan, built from past candles.

    Cash markets draw each step from the same time of day (plus or minus two
    candles) on past days. Round-the-clock markets draw blocks of twelve
    candles, which keeps quiet and wild stretches together.
    """
    trace_id = trace_id or new_id("tr")
    runs = max(1000, min(MAX_RUNS, int(runs)))
    step, spec = STEP[interval], spec_for(asset)
    base = dict(trace_id=trace_id, kind="monte_carlo_path", symbol=asset["symbol"], seed=seed)
    if source not in REAL_SOURCES:
        return SimulationResult(status="insufficient_data", warnings=[
            f"needs real history (source: {source})"], **base)
    d = 1 if side == "BUY" else -1
    if (entry - stop) * d <= 0 or (target - entry) * d <= 0:
        raise ValueError("the stop and target must be on opposite sides of the entry")

    past = _past_moves(asset, bars, step, now, horizon)
    if past["bad"]:
        return SimulationResult(status="insufficient_data", warnings=[past["bad"]], **base)
    moves, pools, n, days = past["moves"], past["pools"], past["n"], past["days"]

    rnd = random.Random(seed)
    fill = spec.fill_price(entry, d == 1)
    if (target - fill) * d <= 0:
        raise ValueError("costs use up the whole target")
    plan = exits.build_plan(trace_id, asset, side, fill, stop, params, now,
                            target=target, flat=interval not in SWING).model_dump()
    atr = ind.atr(bars) or abs(entry - stop) / 2
    rs, first = [], {"target": 0, "stop": 0, "neither": 0}
    total = len(moves)
    for _ in range(runs):
        px, left_q, fills, touched = entry, 1.0, [], None
        state = exits.new_state(side, fill, stop, target, plan, now)
        done, k, block, off = False, 0, 0, 12
        while k < n and not (done and touched):
            if pools:
                o, h, l, c = moves[rnd.choice(pools[k])]
            else:
                if off == 12:
                    block, off = rnd.randrange(total - 12), 0
                o, h, l, c = moves[block + off]
                off += 1
            o, h, l, c = px * o, px * h, px * l, px * c
            if touched is None:
                if ((l if d == 1 else h) - stop) * d <= 0:
                    touched = "stop"
                elif ((h if d == 1 else l) - target) * d >= 0:
                    touched = "target"
            if not done:
                for f in exits.step(state, h, l, c, atr, now + (k + 1) * step, o, True):
                    part = left_q * f["fraction"]
                    fills.append((f["price"], part, is_market_exit(f["reason"])))
                    left_q -= part
                    done = done or f["final"]
            px, k = c, k + 1
        if not done:
            fills.append((px, left_q, True))
        first[touched or "neither"] += 1
        rs.append(trade_r(side, fill, stop, fills, spec))

    m = metrics(rs, seed)
    for k in ("max_drawdown_r", "recovery_factor", "max_consecutive_losses", "total_r"):
        m.pop(k)                         # meaningless across parallel futures
    rr = abs(target - entry) / abs(entry - stop)
    cost_r = entry * spec.round_trip_bp / 1e4 / abs(entry - stop)
    m.update(first_touch={k: round(v / runs, 4) for k, v in first.items()},
             horizon_candles=n, reward_risk=round(rr, 3), cost_r=round(cost_r, 4),
             break_even_target_share=round((1 + cost_r) / (1 + rr), 4),
             days_of_history=days)
    warn = []
    if m["expectancy_r"] <= 0:
        warn.append("after costs the average simulated result is not positive")
    if qty:
        vol = float(np.median([b["v"] for b in bars[-200:]]))
        if vol > 0:
            m["share_of_candle_volume"] = round(qty / vol, 4)
            if qty > 0.05 * vol:
                warn.append("the order is large for this market's volume; expect worse fills")
    return SimulationResult(status="ok", runs=runs, metrics=m, warnings=warn, assumptions=[
        "Futures are built from past candles, so a move that never happened in the "
        "sample cannot appear.",
        "The setup's own signal is not used: this shows the plan's shape against "
        "typical movement, not the signal's skill.",
        *ASSUMPTIONS[1:4]], **base)
