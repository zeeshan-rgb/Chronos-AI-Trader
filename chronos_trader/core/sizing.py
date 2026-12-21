"""Position size: the smallest of several limits, costs included."""
from .contracts import PositionSize


def size(trace_id, spec, entry, stop, capital, risk_pct, fx, *, free_margin,
         max_notional, max_position=float("inf"), mult=1.0):
    """
    capital, free_margin, max_notional (what is left for all trades together)
    and max_position (the most for one trade) are in account currency.
    `mult` (regime, losing streak, weak setup) may only shrink the size.
    Zero size is a refusal and says why.
    """
    problems = []
    if fx is None or fx <= 0:
        problems.append(f"no real {spec.quote} exchange rate, so risk cannot be measured")
        fx = 1.0
    dist = abs(entry - stop)
    if dist <= 0:
        problems.append("the stop is at the entry")
    if capital <= 0:
        problems.append("no capital to risk")
    if problems:
        return _none(trace_id, fx, problems)
    budget = capital * risk_pct / 100 * max(0.0, min(1.0, mult))
    cost = entry * spec.round_trip_bp / 1e4            # per unit, quote currency
    limits = {
        "risk budget": budget / ((dist + cost) * fx),
        "exposure limit": max(0.0, max_notional) / (entry * fx),
        "limit for one trade": max(0.0, max_position) / (entry * fx),
        "free margin": max(0.0, free_margin) / (entry * fx * spec.margin_rate),
    }
    name = min(limits, key=limits.get)
    qty = spec.round_qty(limits[name])
    if qty <= 0:
        need = spec.qty_step * (dist + cost) * fx
        return _none(trace_id, fx, [
            f"the smallest order ({spec.qty_step:g}) is over the {name} "
            f"(it would risk {need:.2f}, the budget is {budget:.2f})"], name)
    risk = qty * (dist + cost) * fx
    notional = qty * entry * fx
    return PositionSize(
        trace_id=trace_id, qty=qty, risk_amount=risk, risk_pct=100 * risk / capital,
        notional=notional, margin=notional * spec.margin_rate,
        est_costs=qty * cost * fx, fx=fx, limited_by=name)


def _none(trace_id, fx, problems, by="refused"):
    return PositionSize(trace_id=trace_id, qty=0, risk_amount=0, risk_pct=0,
                        notional=0, margin=0, est_costs=0, fx=fx,
                        limited_by=by, problems=problems)
