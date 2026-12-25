"""Money made and money lost, one account at a time. Report only.

Every sum is over finished trades, after costs. Paper money and MT5 demo money
are never added together: they are two accounts and can be in two currencies.
"""
import time
from datetime import datetime, timedelta


def starts(now=None):
    """When today, this week (Monday) and this month began, in local time."""
    day = datetime.fromtimestamp(now or time.time()).replace(hour=0, minute=0, second=0,
                                                             microsecond=0)
    return {"today": day.timestamp(),
            "this week": (day - timedelta(days=day.weekday())).timestamp(),
            "this month": day.replace(day=1).timestamp()}


def total(trades):
    """trades: [{"pnl", ...}]. A trade that made exactly nothing is neither won nor lost."""
    up = [t["pnl"] for t in trades if t["pnl"] > 0]
    down = [t["pnl"] for t in trades if t["pnl"] < 0]
    profit, loss = sum(up), sum(down)
    return {"trades": len(trades), "won": len(up), "lost": len(down), "profit": round(profit, 2),
            "loss": round(loss, 2), "net": round(profit + loss, 2),
            "best": round(max(up), 2) if up else None,
            "worst": round(min(down), 2) if down else None}


def account(trades, now=None):
    """One account. Trades without a known result are counted, never guessed."""
    known = [t for t in trades if t.get("pnl") is not None]
    markets = {}
    for t in known:
        markets.setdefault(t["symbol"], []).append(t)
    periods = [{"name": n, **total([t for t in known if (t.get("closed_at") or 0) >= since])}
               for n, since in starts(now).items()]
    return {"all": total(known), "unknown": len(trades) - len(known),
            "periods": periods + [{"name": "all time", **total(known)}],
            "markets": sorted(({"symbol": s, **total(v)} for s, v in markets.items()),
                              key=lambda m: m["net"])}
