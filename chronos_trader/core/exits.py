"""
Stops, targets and position management - ONE set of rules.

`step()` is used by the live paper engine, the backtest and the Time Machine,
so a test result describes what live management really does. Inside one candle
the stop is always checked first: a candle that touches both counts as a loss.
"""
from .. import market_hours
from .contracts import ExitPlan

# Smallest stop distance as a share of price: anything closer sits in noise.
MIN_SL_PCT = {"crypto": 0.0040, "forex": 0.0015, "stock": 0.0045,
              "index": 0.0030, "futures": 0.0035, "fund": 0.0040}
FLAT_BEFORE_CLOSE = 5 * 60


def structure_stop(up, price, atr, swings, asset_type):
    """Behind recent swing structure, 1.6 to 3 ATR away, never inside noise."""
    d = 1 if up else -1
    pts = [s["price"] for s in swings if s["type"] == ("L" if up else "H")][-2:]
    if pts:
        struct = (min(pts) if up else max(pts)) - d * 0.25 * atr
    else:
        struct = price - d * 2.2 * atr
    dist = min(max((price - struct) * d, 1.6 * atr), 3.0 * atr)
    return price - d * max(dist, price * MIN_SL_PCT.get(asset_type, 0.0035))


def make_stop(rule, side, price, atr=None, swings=(), asset_type="stock", value=None):
    """rule: structure | atr (value = multiple) | percent (value = %) | price."""
    d = 1 if side == "BUY" else -1
    if rule == "structure":
        return structure_stop(d == 1, price, atr, swings, asset_type)
    if not value or value <= 0:
        raise ValueError(f"a {rule} stop needs a value above 0")
    if rule == "atr":
        return price - d * value * atr
    if rule == "percent":
        return price * (1 - d * value / 100)
    if rule == "price":
        return float(value)
    raise ValueError(f"unknown stop rule {rule!r}")


def build_plan(trace_id, asset, side, entry, stop, params, now,
               stop_rule="structure", target=None, target_r=None,
               max_hold_sec=None, invalidation=None, flat=True):
    """An ExitPlan from the regime's parameters, or your own target."""
    d = 1 if side == "BUY" else -1
    risk = abs(entry - stop)
    if target is None:
        target = entry + d * (target_r or params["tp_r"]) * risk
    flat_by = None
    bounds = market_hours.session_bounds(asset, now) if flat else None
    if bounds and now < bounds[1]:
        flat_by = bounds[1] - FLAT_BEFORE_CLOSE
    return ExitPlan(trace_id=trace_id, side=side, entry=entry, stop=stop,
                    stop_rule=stop_rule, target=target,
                    partial_at_r=params.get("partial_at_r", 1.0),
                    max_hold_sec=max_hold_sec, flat_by=flat_by,
                    invalidation=invalidation)


def new_state(side, entry, stop, target, plan=None, opened=0.0):
    return {"side": side, "entry": entry, "sl": stop, "initial_sl": stop,
            "tp": target, "opened": opened, "be_moved": False, "plan": plan or {}}


def _tighten(p, d, level):
    if (level - p["sl"]) * d > 0:
        p["sl"] = level


def _fill(price, fraction, reason, final):
    return {"price": price, "fraction": fraction, "reason": reason, "final": final}


def step(p, hi, lo, close, atr, now, open_=None, bar_closed=False):
    """Advance one position by one candle (or one tick: hi = lo = close).

    Changes the stop inside `p` and returns the fills to execute, in order:
    [{"price", "fraction" (of what is left), "reason", "final"}].
    """
    d = 1 if p["side"] == "BUY" else -1
    plan = p.get("plan") or {}
    r = abs(p["entry"] - p["initial_sl"])
    if r <= 0:
        return [_fill(close, 1.0, "Invalid stop", True)]
    first = open_ if open_ is not None else close
    worst, best = (lo, hi) if d == 1 else (hi, lo)

    # 1. the stop. A gap through it fills at the worse price.
    if (worst - p["sl"]) * d <= 0:
        px = first if (first - p["sl"]) * d < 0 else p["sl"]
        why = ("Partial TP + stop" if p.get("partial_done")
               else "Breakeven stop hit" if p.get("be_moved") else "SL hit")
        return [_fill(px, 1.0, why, True)]

    fills = []
    reached = (best - p["entry"]) * d
    # 2. profit ladder
    at1 = plan.get("partial_at_r", 1.0)
    if not p.get("partial_done") and reached >= at1 * r:
        f = plan.get("partial_fraction", 0.5)
        if f > 0:
            fills.append(_fill(p["entry"] + d * at1 * r, f, "ladder-1", False))
        p["partial_done"] = True
        if plan.get("breakeven", True):
            _tighten(p, d, p["entry"])
            p["be_moved"] = True
    at2 = plan.get("partial2_at_r", 2.0)
    if p.get("partial_done") and not p.get("partial2_done") and reached >= at2 * r:
        f = plan.get("partial2_fraction", 0.5)
        if f > 0 and (p["tp"] - p["entry"]) * d > at2 * r:
            fills.append(_fill(p["entry"] + d * at2 * r, f, "ladder-2", False))
        p["partial2_done"] = True
        _tighten(p, d, p["entry"] + d * r)
    # 3. final target
    if (best - p["tp"]) * d >= 0:
        fills.append(_fill(p["tp"], 1.0, "TP hit", True))
        return fills
    # 4. trail from the close
    moved = (close - p["entry"]) * d
    if p.get("partial_done") and moved >= 1.6 * r:
        _tighten(p, d, p["entry"] + d * 0.6 * r)
    if moved >= plan.get("trail_start_r", 1.8) * r and atr:
        _tighten(p, d, close - d * plan.get("trail_atr", 1.8) * atr)
    # 5. rules that close at the current price
    inv = plan.get("invalidation")
    if bar_closed and inv and (close - inv) * d < 0:
        fills.append(_fill(close, 1.0, "Setup invalidated", True))
    elif plan.get("flat_by") and now >= plan["flat_by"]:
        fills.append(_fill(close, 1.0, "Session close", True))
    elif plan.get("max_hold_sec") and now - p["opened"] >= plan["max_hold_sec"]:
        fills.append(_fill(close, 1.0, "Time limit", True))
    return fills
