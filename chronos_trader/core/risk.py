"""
The risk manager. Plain rules, one answer: PASS or BLOCK.

- Every rule is listed with its limit and the actual value.
- Anything unknown counts as a failure.
- No confidence, score or AI opinion is an input here, so none can change the
  answer.
"""
from collections import Counter
from dataclasses import dataclass, field

from .contracts import RiskDecision
from .instruments import asset_of, spec_for


@dataclass
class Context:
    capital: float                  # what sizing uses
    equity: float
    day_pnl: float                  # realised today plus open losses
    week_pnl: float
    loss_streak: int
    positions: list = field(default_factory=list)    # open positions
    data_ok: bool = False
    data_problems: list = field(default_factory=list)
    market_open: bool = False
    killed: str = ""                # reason when the kill switch is on
    cooldown_until: float = 0.0
    news_block: str = ""
    used_margin: float = 0.0
    now: float = 0.0
    similar: dict | None = None     # portfolio.check(); None unless it may block


def currency_bias(positions, extra=None):
    """Net direction per currency over open forex positions: +2 means two
    positions gain when that currency rises."""
    net = Counter()
    for sym, side in [(p["symbol"], p["side"]) for p in positions] + (extra or []):
        a = asset_of(sym)
        if a and a["type"] == "forex":
            s, d = spec_for(a), 1 if side == "BUY" else -1
            net[s.base] += d
            net[s.quote] -= d
    return net


def open_risk(positions):
    """Account currency still at risk if every stop is hit now."""
    total = 0.0
    for p in positions:
        d = 1 if p["side"] == "BUY" else -1
        total += max(0.0, (p["entry"] - p["sl"]) * d) * p["qty"] * p.get("fx", 1.0)
    return total


def notional_of(positions):
    return sum(p["entry"] * p["qty"] * p.get("fx", 1.0) for p in positions)


def evaluate(trace_id, *, symbol, asset_type, side, entry, stop, target, size,
             ctx, limits):
    rules = []

    def rule(name, ok, detail, limit=None, actual=None):
        rules.append({"rule": name, "ok": bool(ok), "detail": detail,
                      "limit": limit, "actual": actual})

    L, cap = limits, max(ctx.capital, 1e-9)
    d = 1 if side == "BUY" else -1

    rule("kill switch", not ctx.killed, ctx.killed or "off")
    rule("market open", ctx.market_open,
         "open" if ctx.market_open else "the market is closed")
    rule("market data", ctx.data_ok,
         "real, complete and fresh" if ctx.data_ok
         else "; ".join(ctx.data_problems) or "no market data")
    rule("news", not ctx.news_block, ctx.news_block or "no high-impact event close by")
    rule("account", ctx.capital > 0 and ctx.equity > 0,
         f"equity {ctx.equity:.2f}, trading capital {ctx.capital:.2f}")

    stop_ok = stop > 0 and (entry - stop) * d > 0
    rule("stop", stop_ok, "on the losing side of the entry" if stop_ok
         else "the stop must be on the losing side of the entry")
    rr = (target - entry) * d / abs(entry - stop) if stop_ok else 0.0
    rule("reward to risk", rr >= L["min_reward_risk"] - 1e-6,
         f"{rr:.2f} to 1", L["min_reward_risk"], round(rr, 3))

    rule("position size", size.qty > 0 and not size.problems,
         "; ".join(size.problems) or f"{size.qty:g} units, limited by {size.limited_by}")
    rule("risk per trade", 0 < size.risk_pct <= L["max_risk_per_trade_pct"] + 1e-6,
         f"{size.risk_pct:.2f}% of capital with costs",
         L["max_risk_per_trade_pct"], round(size.risk_pct, 3))

    day = max(0.0, -100 * ctx.day_pnl / cap)
    week = max(0.0, -100 * ctx.week_pnl / cap)
    rule("daily loss", day + size.risk_pct <= L["max_daily_loss_pct"] + 1e-6,
         f"{day:.2f}% lost today plus {size.risk_pct:.2f}% at risk here",
         L["max_daily_loss_pct"], round(day + size.risk_pct, 3))
    rule("weekly loss", week + size.risk_pct <= L["max_weekly_loss_pct"] + 1e-6,
         f"{week:.2f}% lost this week plus {size.risk_pct:.2f}% at risk here",
         L["max_weekly_loss_pct"], round(week + size.risk_pct, 3))
    exposure = 100 * open_risk(ctx.positions) / cap + size.risk_pct
    rule("open risk", exposure <= L["max_open_risk_pct"] + 1e-6,
         f"{exposure:.2f}% if every stop is hit",
         L["max_open_risk_pct"], round(exposure, 3))
    notional = notional_of(ctx.positions) + size.notional
    rule("total exposure", notional <= L["max_notional_x"] * cap * 1.0001,
         f"{notional / cap:.2f} times capital", L["max_notional_x"],
         round(notional / cap, 3))
    # the size was cut to this limit when the ticket was made; 2% room lets the
    # price move a little before the order is sent
    share = 100 * size.notional / cap
    rule("size of one trade", share <= L["max_position_pct"] * 1.02,
         f"{share:.1f}% of capital", L["max_position_pct"], round(share, 2))
    # costs against the entry-to-stop distance; both scale with the quantity
    at_stop = size.risk_amount - size.est_costs
    cost = 100 * size.est_costs / at_stop if at_stop > 0 else 0.0
    rule("trading costs", cost <= L["max_cost_pct_of_risk"] + 1e-6,
         f"{cost:.1f}% of the risk", L["max_cost_pct_of_risk"], round(cost, 2))
    # a size of zero is already refused, with its reason, under "position size"
    least = L["min_position_value"]
    rule("smallest trade", size.qty <= 0 or size.notional >= least - 1e-9,
         f"worth {size.notional:.4f}, the least is {least:.2f}", least,
         round(size.notional, 4))
    margin = size.margin + ctx.used_margin
    rule("margin", margin <= ctx.equity + 1e-6,
         f"{margin:.2f} needed of {ctx.equity:.2f}")

    n = len(ctx.positions)
    rule("open positions", n < L["max_open_positions"], f"{n} open",
         L["max_open_positions"], n)
    dup = any(p["symbol"] == symbol for p in ctx.positions)
    rule("one position per symbol", not dup,
         f"{symbol} is already open" if dup else "none open on this symbol")
    if asset_type == "forex":
        net = currency_bias(ctx.positions, [(symbol, side)])
        s = spec_for(asset_of(symbol) or {"symbol": symbol, "type": "forex"})
        worst = max(abs(net[s.base]), abs(net[s.quote]))
        what = "positions leaning the same way on one currency"
    else:
        worst = 1 + sum(1 for p in ctx.positions if p["side"] == side
                        and (p.get("meta") or {}).get("asset_type") == asset_type)
        what = f"{side} {asset_type} positions"
    rule("correlation", worst <= L["max_correlated"], f"{worst} {what}",
         L["max_correlated"], worst)
    if ctx.similar is not None:      # an extra rule; the one above always applies
        rule("similar trades", ctx.similar["ok"], ctx.similar["detail"],
             ctx.similar["limit"], ctx.similar["actual"])
    streak = L["max_consecutive_losses"]
    rule("losing streak", ctx.loss_streak < streak,
         f"{ctx.loss_streak} losses in a row"
         + ("; trading rests until you reset it" if ctx.loss_streak >= streak else ""),
         streak, ctx.loss_streak)
    left = (ctx.cooldown_until - ctx.now) / 60
    rule("cooldown", left <= 0,
         f"{left:.0f} min left after the last loss on {symbol}" if left > 0 else "none")

    bad = [f"{r['rule']}: {r['detail']}" for r in rules if not r["ok"]]
    return RiskDecision(trace_id=trace_id, verdict="BLOCK" if bad else "PASS",
                        rules=rules, reasons=bad)
