"""
Automatic trades on the MT5 DEMO account (AUTO_ACCOUNT=mt5 in .env).

They pass the same ticket, checks and risk rules as paper trades, and are followed
with the same exit rules (core/exits.py). The broker holds the stop and the target
the whole time; Chronos only closes a part, moves the stop closer or closes early.

Never on a real account: that is checked here before the approval, again when the
order is handed out, and once more inside the bridge.
"""
import math
import time

from .. import config
from . import exits

MIN_BRIDGE = 220            # the first bridge that can close a part and move a stop
AGAIN = 15                  # seconds before a change that did not happen is asked again
CLOSE_AGAIN = 60     # a close the broker refuses, as in a shut market: ask once a minute after the first tries
TELL_AFTER = 5              # tries before you are told


def refuse(state, markets, symbol):
    """Why an automatic order may not go to MT5, or an empty text."""
    if config.AUTO_ACCOUNT != "mt5":
        return "automatic approval is for paper trading only"
    if state.get("demo") is not True:
        return "automatic MT5 trades are for a demo account only"
    if (state.get("bridge") or 0) < MIN_BRIDGE:
        return "the MT5 bridge is too old for automatic trades; update ChronosBridge"
    if not markets:
        return "the MT5 bridge has not said yet which markets the broker offers"
    if symbol not in markets:
        return f"your MT5 broker does not offer {symbol}"
    return ""


def same_product(asset, quote):
    """Can the broker's market with this name be the one Chronos follows? INFY at an
    American broker is the share in New York, not the one in Mumbai, and an index name
    may be a fund. Those have other prices, so they are never traded."""
    return asset["type"] != "index" and (asset["type"] == "forex" or quote == "USD")


def read_markets(rows, known):
    """The bridge's list as {symbol: {"step", "min"}} in units. Anything odd is left out."""
    out = {}
    for r in rows[:500] if isinstance(rows, list) else ():
        if not isinstance(r, dict) or r.get("symbol") not in known:
            continue
        try:
            step, least = float(r["step"]), float(r["min"])
        except (KeyError, TypeError, ValueError):
            continue
        if math.isfinite(step) and math.isfinite(least) and step > 0 and least > 0:
            out[r["symbol"]] = {"step": step, "min": least}
    return out


def start(order, held):
    """What Chronos remembers about a trade it follows, from what the broker holds."""
    plan = order["plan"]
    return exits.new_state(held["side"], held["entry"], plan["stop"], plan["target"], plan,
                           (order.get("result") or {}).get("created") or time.time()) | {
        "keep": held["qty"], "atr": None}


def advance(track, price, market, now):
    """One look at the broker's price. Returns (new track, [what happened], close reason)."""
    t, said = dict(track), []
    fills = exits.step(t, price, price, price, t.get("atr"), now)
    for f in fills:
        if f["final"]:
            return t, said, f["reason"]
        step, least = market.get("step", 0), market.get("min", 0)
        out = math.floor(t["keep"] * f["fraction"] / step + 1e-9) * step if step else 0
        if out > 0 and t["keep"] - out >= least - 1e-9:
            t["keep"] = round(t["keep"] - out, 8)
            said.append(f"{f['reason']}: close {out:g}, keep {t['keep']:g}")
        else:
            said.append(f"{f['reason']}: too small to close a part")
    if t["sl"] != track["sl"]:
        said.append(f"stop to {t['sl']:.6g}")
    return t, said, ""


def changes(order, held, market):
    """What the broker still has to do to match the plan. Asking twice does no harm:
    each says how things should END, and the bridge only ever tightens a stop."""
    t, out = order["track"], []
    base = {"id": order["id"], "ticket": held["ticket"], "symbol": order["symbol"]}
    if held["qty"] > t["keep"] + market.get("step", 0) / 2 and market.get("step"):
        out.append(base | {"action": "REDUCE", "qty": t["keep"]})
    d = 1 if held["side"] == "BUY" else -1
    if (t["sl"] - held["sl"]) * d > 1e-4 * held["entry"]:
        out.append(base | {"action": "STOP", "sl": t["sl"]})
    return out
