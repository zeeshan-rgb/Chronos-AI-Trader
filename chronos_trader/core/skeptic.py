"""
The skeptic: looks for reasons NOT to take a trade.

Fixed rules on facts Chronos already has. It never says a trade is good, it
only objects, and it can never change a risk decision: a BLOCK stays a BLOCK.

  strong objection   one is enough to refuse
  weak objection     three together are enough to refuse
  note               worth knowing, never counts

SKEPTIC (config.py) decides what a refusal does: "report" writes it down,
"veto" also stops AUTOMATIC trades. Your own trades are never stopped here;
you see the objections on the ticket and decide.

The optional AI skeptic (SKEPTIC_AI) only adds a comment afterwards. It cannot
refuse, and nothing waits for it.
"""
import json
import time

from .. import config, data_health, events, news
from . import timemachine as tm
from .marketdata import STEP
from .scanner import REVERSAL

WEAK_LIMIT = 3
EVENT_MIN = 120            # news further away than the risk rule looks
MIN_RECORD = 10            # closed trades before a setup's record counts
UP, DOWN = {"STRONG_BULL", "BULL_TREND"}, {"STRONG_BEAR", "BEAR_TREND"}


def mode():
    return config.SKEPTIC


# ------------------------------------------------------------- facts
def record_of(store, strategy, trades=None):
    """This setup's own closed trades: the ones given, else those of the paper account."""
    rs = [r["r_multiple"] for r in (store.list("performance", limit=5000) if trades is None else trades)
          if r["strategy"] == strategy and r["r_multiple"] is not None]
    return tm.metrics(rs) if rs else {"trades": 0}


def study_of(store, strategy, interval):
    """The newest saved study of this setup on this timeframe, or None."""
    for e in store.experiments(10):
        if e["kind"] != "study":
            continue
        for h in (store.experiment(e["id"]) or {}).get("results", {}).get("hypotheses", []):
            if (h["strategy"], h["interval"]) == (strategy, interval):
                return h["all"] | {"experiment": e["id"]}
    return None


def facts(engine, store, cand, asset, now):
    """Everything looked up outside the trade itself. No network."""
    from .gateway import news_block
    an = engine.last_analysis.get(cand.symbol) or {}
    fresh = an.get("interval") == cand.interval and now - an.get("ts", 0) < 1800 \
        and (an.get("data") or {}).get("ok")
    d = "UP" if cand.direction == "BUY" else "DOWN"
    evidence = [e | {"agrees": e["side"] == d if e["votes"] and e["side"] else None}
                for e in (an.get("evidence") or [])] if fresh else []
    return {"event": news_block(asset, now, EVENT_MIN) or events.near(asset, now, EVENT_MIN),
            "calendar_ok": news.ENGINE.calendar_state(now)["ok"], "record": record_of(
                store, cand.strategy, engine.pipeline.results(account="mt5")
                if config.AUTO_ACCOUNT == "mt5" else None),
            "study": study_of(store, cand.strategy, cand.interval),
            "data": data_health.HEALTH.latest(cand.symbol, cand.interval),
            "evidence": evidence, "loss_streak": engine.loss_streak}


# ------------------------------------------------------------- the review
def review(cand, *, known, size, rules, rr, drift, flat_by, now):
    found = []

    def say(weight, about, text):
        found.append({"weight": weight, "about": about, "text": text})

    buy, name = cand.direction == "BUY", cand.strategy.replace("_", " ")
    if cand.regime in (DOWN if buy else UP):
        way = "down" if buy else "up"
        if cand.strategy in REVERSAL:
            say("weak", "trend", f"the market is trending {way}; this setup bets on a turn")
        else:
            say("strong", "trend", f"it trades against a market that is trending {way}")
    elif cand.regime == "HIGH_VOL":
        say("weak", "trend", "the market is unusually jumpy, so stops are hit more easily")

    if known["event"]:
        say("weak", "events", f"important news is near: {known['event']}")

    if known.get("calendar_ok") is False:
        say("note", "events", "the economic calendar is missing or a day old, so news may be missed")

    rule = {r["rule"]: r for r in rules}
    cost = rule.get("trading costs") or {}
    if cost.get("limit") and (cost.get("actual") or 0) > 0.6 * cost["limit"]:
        say("weak", "costs", f"costs use {cost['actual']:.1f}% of the risk "
            f"(the most allowed is {cost['limit']:g}%)")
    if size.risk_amount > 0 and size.est_costs >= 0:
        net = (rr * (size.risk_amount - size.est_costs) - size.est_costs) / size.risk_amount
        if net < 1.0:
            say("weak", "reward", f"after costs it can win only {net:.2f} for each 1 it risks")

    rec = known["record"]
    n, mean, ci = rec.get("trades", 0), rec.get("expectancy_r"), rec.get("expectancy_ci95")
    if n < MIN_RECORD:
        say("note", "track record", f"{n or 'no'} closed trade{'' if n == 1 else 's'} of "
            f"{name} so far; at least {MIN_RECORD} are needed to judge")
    elif ci and ci[1] < 0:
        say("strong", "track record", f"{name} has lost {-mean:.2f}R a trade over {n} paper "
            "trades, more than bad luck explains")
    elif mean < 0:
        say("weak", "track record", f"{name} has lost {-mean:.2f}R a trade over {n} paper trades")
    st = known["study"]
    if st and st.get("expectancy_ci95") and st["expectancy_ci95"][1] < 0:
        say("weak", "study", f"in the saved study {name} on {cand.interval} lost "
            f"{-st['expectancy_r']:.2f}R a trade over {st['trades']} simulated trades")

    dq = known["data"]
    if dq:
        recent = [h for h in dq["holes"] if h["missing"]
                  and h["before"] > now - 50 * STEP.get(cand.interval, 3600)]
        bad = [t for ok, t in (
            (dq["late_sec"], f"the newest candle is {(dq['late_sec'] or 0) / 60:.0f} min late"),
            (recent, "candles are missing in the last 50"),
            (dq["damaged"], f"{dq['damaged']} damaged candles"),
            (dq["conflicting"], "the same candle came with different prices")) if ok]
        if bad:
            say("weak", "price data", "; ".join(bad))

    c, votes = cand.council or {}, [e for e in known["evidence"] if e["agrees"] is not None]
    against = sum(e["weight"] for e in votes if not e["agrees"])
    total = sum(e["weight"] for e in votes)
    if c.get("agrees") is False:
        sure = c.get("confidence") or 0
        say("strong" if sure >= 50 else "weak", "council",
            f"the AI council expects the opposite, {sure:.0f} out of 100 sure")
    elif len(votes) >= 3 and against >= 0.4 * total:
        say("weak", "council", f"the council is split: {100 * against / total:.0f}% of its "
            "weight points the other way")

    if drift > 0.2:
        say("weak", "timing", f"the price has already run {drift:.2f}R since the setup")
    if flat_by and 0 < flat_by - now < 3 * STEP.get(cand.interval, 3600):
        say("weak", "timing", "the market closes within three candles")
    if known["loss_streak"] >= 3:
        say("weak", "streak", f"{known['loss_streak']} losses in a row before this trade")

    strong = sum(f["weight"] == "strong" for f in found)
    weak = sum(f["weight"] == "weak" for f in found)
    found.sort(key=lambda f: ("strong", "weak", "note").index(f["weight"]))
    return {"refuses": strong > 0 or weak >= WEAK_LIMIT, "strong": strong, "weak": weak,
            "objections": found, "evidence": known["evidence"], "mode": mode()}


def failed(e):
    """The skeptic itself broke. An automatic trade is not waved through."""
    return {"refuses": True, "broken": True, "strong": 1, "weak": 0, "evidence": [],
            "mode": mode(),
            "objections": [{"weight": "strong", "about": "skeptic",
                            "text": f"the check could not run ({type(e).__name__})"}]}


def reason(r):
    return "skeptic: " + "; ".join(o["text"] for o in r["objections"] if o["weight"] != "note")


# ------------------------------------------------------------- AI comment
def ask_ai(cand, rev, rr):
    """(comment dict, error). One request at most, within the scanner's share."""
    from .. import llm
    known = "\n".join(f"- {o['text']}" for o in rev["objections"]) or "- none"
    setup = json.dumps({"market": cand.symbol, "type": cand.asset_type, "side": cand.direction,
                        "candles": cand.interval, "setup": cand.strategy, "regime": cand.regime,
                        "reward_to_risk": round(rr, 2)})
    prompt = f"""You review trades and argue against them. Find the best reasons this trade could fail.
Use only the facts below. Do not invent prices, news or numbers.

TRADE: {setup}
ALREADY FOUND BY FIXED RULES:
{known}

Respond with ONLY a JSON object, no markdown:
{{"objections": ["<short reason>", "<short reason>"], "severity": <0 = harmless to 10 = do not trade>}}"""
    js, err, model, _ = llm.ask("groq", prompt, f"skeptic:{cand.id}", auto=True)
    if err or not js:
        return None, err or "no usable answer"
    said = js.get("objections")
    if not isinstance(said, list):
        return None, "no usable answer"
    try:
        severity = max(0.0, min(10.0, float(js.get("severity"))))
    except (TypeError, ValueError):
        severity = None
    if severity != severity:
        severity = None
    return {"objections": [str(x)[:200] for x in said[:3]], "severity": severity,
            "model": model}, None


# ------------------------------------------------------------- was it right?
def trial(store, stage, flag):
    """Closed trades split by what a check said at the time. This is how to
    decide whether a check deserves to block."""
    said = {}
    for n in store.events_of(stage, 5000):
        said.setdefault(n["trace_id"], bool(n["data"].get(flag)))     # newest first
    done = {True: [], False: []}
    for p in store.list("performance", limit=5000):
        if p["trace_id"] in said and p["r_multiple"] is not None:
            done[said[p["trace_id"]]].append(p["r_multiple"])
    return {"checked": len(said), "objected": sum(said.values()),
            "refused_trades": tm.metrics(done[True]) if done[True] else {"trades": 0},
            "other_trades": tm.metrics(done[False]) if done[False] else {"trades": 0},
            "needed": tm.MIN_TRADES}


def report(store):
    return {"ts": time.time(), "mode": mode(), "ai": config.SKEPTIC_AI,
            "skeptic": trial(store, "skeptic", "would_veto"),
            "similar": trial(store, "similar", "would_block"),
            "recent": [{"ts": n["ts"], "trace_id": n["trace_id"], "message": n["message"],
                        "symbol": n["data"].get("symbol"), "side": n["data"].get("side"),
                        "source": n["data"].get("source"),
                        "refuses": bool(n["data"].get("would_veto")),
                        "objections": n["data"].get("objections") or []}
                       for n in store.events_of("skeptic", 20)]}
