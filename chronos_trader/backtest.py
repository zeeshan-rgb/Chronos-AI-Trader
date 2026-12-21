"""
BACKTESTER - replays real history through the analysis stack (indicators, 8
strategies, patterns, regime; no LLMs, no news) with the same exit rules,
costs and next-candle entries as paper trading (core/timemachine.py).

It also proposes new council weights - learned on the older 70 % of the
candles and judged on the newer 30 %. They are offered only when they do
better on that unseen part.

Run via /api/backtest or:
    python -m chronos_trader.backtest BTCUSDT ETHUSDT
"""
import time
import uuid

from . import (config, feeds, indicators, strategies, patterns,
               regime as regime_mod, chronos_brain, memory, council)
from .core import exits, timemachine as tm
from .core.instruments import spec_for
from .core.marketdata import REAL_SOURCES, STEP

TRAIN_SHARE = 0.7
MIN_UNSEEN = 30


def _analyze_bar(asset, window, interval, weights=None, include_brain=False):
    """Council-lite verdict on a historical window (no LLMs, no news).

    The ML brain is left out by default: it has already trained on recent
    candles, so its votes on them would be a memory test."""
    snap = indicators.snapshot(window)
    strat = strategies.run_all(window, snap)
    swings = strategies.find_swings(window)
    pat = patterns.scan(window, swings)
    reg = regime_mod.detect(window, snap)

    bias = reg["params"]["bias"]
    for s in strat["strategies"]:
        mult = bias.get(s["name"])
        if mult:
            s["score"] = int(max(-100, min(100, s["score"] * mult)))
    strat["strategy_score"] = round(
        sum(s["score"] for s in strat["strategies"]) /
        max(len(strat["strategies"]), 1), 1)

    members = {"indicators": snap["indicator_score"],
               "strategies": strat["strategy_score"],
               "patterns": pat["pattern_score"]}
    if include_brain:
        f = chronos_brain.build_features(snap, strat, 0.0, pat)
        chronos_brain.add_price_features(f, window)
        members["chronos"] = chronos_brain.BRAIN.predict(f)[0]
    num = den = 0.0
    votes = []
    for name, sc in members.items():
        w = (weights or council.WEIGHTS).get(name, 1.0)
        num += w * sc
        den += w
        votes.append(sc)
    final = num / den if den else 0.0
    direction = "UP" if final >= 0 else "DOWN"
    base = abs(final)
    same = [v for v in votes if (v >= 0) == (final >= 0) and abs(v) >= 5]
    agree = len(same) / len(votes) if votes else 0
    strongest = max((abs(v) for v in same), default=0)
    confidence = min(96.0, base * 0.55 + agree * 32 + strongest * 0.22)

    return {"direction": direction, "confidence": confidence,
            "score": final, "members": members, "snap": snap, "reg": reg,
            "swings": swings}


def _trades(asset, candles, interval, min_conf, a, b, weights=None,
            include_brain=False, log=None):
    """Trades entered on candles a..b, one at a time."""
    spec, step, out, i = spec_for(asset), STEP[interval], [], a
    while i < b - 1:
        window = candles[max(0, i - 299):i + 1]
        v = _analyze_bar(asset, window, interval, weights, include_brain)
        if v["confidence"] < min_conf + 10 \
                or candles[i + 1]["t"] - candles[i]["t"] > 2 * step:
            i += 3                                   # council cadence
            continue
        up, price = v["direction"] == "UP", candles[i]["c"]
        atr = v["snap"].get("atr14") or price * 0.005
        stop = exits.structure_stop(up, price, atr, v["swings"], asset["type"])
        prm = v["reg"]["params"]
        target = price + (1 if up else -1) * prm["tp_r"] * abs(price - stop)
        t = tm.simulate_trade(asset, candles[:b], i + 1, "BUY" if up else "SELL", stop,
                              target, prm, spec, step)
        if not t:
            i += 3
            continue
        out.append(t | {"symbol": asset["symbol"], "asset_type": asset["type"],
                        "regime": v["reg"]["regime"], "members": v["members"],
                        "confidence": round(v["confidence"], 1),
                        "score": round(v["score"], 1)})
        i = t["exit_i"] + 1
    return out


def run(symbols=None, interval="5m", limit=1500, min_conf=None,
        risk_pct=1.0, capital=10000.0, run_id=None, log=print, include_brain=False):
    """Backtest on real history. Returns the summary; trades go into SQLite."""
    min_conf = min_conf if min_conf is not None else config.MIN_CONFIDENCE_TO_TRADE
    run_id = run_id or uuid.uuid4().hex[:8]
    assets = [a for a in config.WATCHLIST if not symbols or a["symbol"] in symbols]
    risk_amt = capital * risk_pct / 100
    train, test, history, skipped = [], [], [], {}
    for asset in assets:
        candles, src = feeds.get_history(asset, interval, limit)
        candles = [c for c in candles if c["t"] + STEP[interval] <= time.time()]
        if src not in REAL_SOURCES or len(candles) < 300:
            skipped[asset["symbol"]] = "no real history" if src not in REAL_SOURCES \
                else f"only {len(candles)} candles"
            continue
        cut = int(len(candles) * TRAIN_SHARE)
        log(f"[backtest {run_id}] {asset['symbol']}: {len(candles)} bars ({src})")
        train += _trades(asset, candles, interval, min_conf, 100, cut,
                         include_brain=include_brain)
        test += _trades(asset, candles, interval, min_conf, cut, len(candles),
                        include_brain=include_brain)
        history.append((asset, candles, cut))

    for part, rows in (("train", train), ("test", test)):
        for t in rows:
            pnl = t["r"] * risk_amt
            memory.record_trade({
                "id": uuid.uuid4().hex[:10], "symbol": t["symbol"],
                "asset_type": t["asset_type"], "side": t["side"], "interval": interval,
                "outcome": "WIN" if pnl > 0 else "LOSS" if pnl < 0 else "FLAT",
                "pnl": round(pnl, 4), "r_multiple": t["r"], "entry_price": t["entry"],
                "exit_price": None, "tp": t["target"], "sl": t["stop"],
                "close_reason": t["reason"], "regime": t["regime"],
                "confidence": t["confidence"], "council_score": t["score"],
                "member_votes": t["members"], "opened_at": t["opened"],
                "closed_at": t["closed"], "held_seconds": int(t["closed"] - t["opened"]),
                "placed_by": "backtest"}, source="backtest", run_id=f"{run_id}-{part}")

    everything = sorted(train + test, key=lambda t: t["closed"])
    m = tm.metrics([t["r"] for t in everything])
    unseen = tm.metrics([t["r"] for t in sorted(test, key=lambda t: t["closed"])])
    wins = [t["r"] for t in everything if t["r"] > 0]
    losses = [t["r"] for t in everything if t["r"] < 0]

    def money(x):
        return round(x * risk_amt, 2) if x is not None else None
    summary = {
        "run_id": run_id, "interval": interval, "assets": [a["symbol"] for a, _, _ in history],
        "skipped": skipped, "trades": len(everything), "wins": len(wins),
        "losses": len(losses),
        "win_rate": round(100 * m["win_rate"], 1) if everything else None,
        "total_pnl": money(m.get("total_r")) or 0.0, "profit_factor": m.get("profit_factor"),
        "avg_win": money(m.get("avg_win_r")), "avg_loss": money(m.get("avg_loss_r")),
        "expectancy": money(m.get("expectancy_r")), "metrics": m, "unseen": unseen,
        "assumptions": tm.ASSUMPTIONS}

    # weights: learned on the older part, judged on the newer part
    tuned, notes = memory.tuned_weights(council.WEIGHTS, source="backtest",
                                        run_id=f"{run_id}-train")
    evidence = {"passed": False, "why": "too few trades to learn new weights"}
    if notes:
        redo = []
        for asset, candles, cut in history:
            redo += _trades(asset, candles, interval, min_conf, cut, len(candles), tuned,
                            include_brain)
        after = tm.metrics([t["r"] for t in redo])
        a, b = unseen.get("expectancy_r"), after.get("expectancy_r")
        ci = after.get("expectancy_ci95") or [None]
        if min(len(test), len(redo)) < MIN_UNSEEN:
            why = f"only {min(len(test), len(redo))} unseen trades; {MIN_UNSEEN} are needed"
        elif b <= a:
            why = "the new weights did no better on unseen candles"
        elif ci[0] <= 0:
            why = "better, but not clearly above zero on unseen candles"
        else:
            why = ""
        evidence = {"passed": not why, "why": why or "better on unseen candles",
                    "before": a, "after": b, "unseen_trades": len(redo)}
    summary.update(tuned_weights=tuned, tuning_notes=notes, weight_evidence=evidence)
    memory.save_tuning(tuned, run_id=run_id,
                       reason=f"backtest {run_id}: {summary['trades']} trades; "
                              f"{evidence['why']}")
    log(f"[backtest {run_id}] DONE: {summary['trades']} trades, "
        f"win rate {summary['win_rate']}%, average {m.get('expectancy_r')}R after costs")
    return summary


def apply_tuned_weights(summary):
    """Use a backtest's weights - only when they passed on unseen candles."""
    ev = summary.get("weight_evidence") or {}
    if not ev.get("passed"):
        return False, ev.get("why") or "no evidence from unseen candles"
    for k, v in summary["tuned_weights"].items():
        if k in council.WEIGHTS:
            council.WEIGHTS[k] = float(v)
    return True, dict(council.WEIGHTS)


if __name__ == "__main__":
    import sys
    syms = [s for s in sys.argv[1:] if not s.startswith("-")] or None
    print(run(symbols=syms))
