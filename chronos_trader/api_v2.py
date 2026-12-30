"""
API of the trading pipeline, under /api/v2. Every number comes from the
engine, the store or a finished simulation; an empty list means there is no
data, and nothing is filled in to look better.
"""
import json
import threading
import time
from datetime import datetime
from typing import Literal, Optional

from fastapi import APIRouter, HTTPException
from fastapi.encoders import jsonable_encoder
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field

from . import config, data_health, events, feeds, hf_models, india as india_market, market_hours, news, nse, stories, trader
from .core import health, marketdata, money, portfolio, research, risk as risk_mod, scanner, sizing, skeptic
from .core.gateway import Refused
from .core.instruments import asset_of, fx_to_account, spec_for

router = APIRouter(prefix="/api/v2")
ENGINE = trader.ENGINE
_busy = {"scan": False, "study": False, "study_error": ""}
_busy_lock = threading.Lock()


class Fast(JSONResponse):
    """For big answers made of plain values: FastAPI's own conversion walks through
    every value first and takes several times longer than writing the answer."""

    def render(self, content):
        return json.dumps(content, ensure_ascii=False, allow_nan=False,
                          separators=(",", ":"), default=jsonable_encoder).encode()


class Body(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)


class TicketIn(Body):
    adapter: Optional[Literal["paper", "mt5"]] = None       # none: the account in use
    stop_rule: Optional[Literal["atr", "percent", "price"]] = None
    stop_value: Optional[float] = Field(None, gt=0)
    target_r: Optional[float] = Field(None, ge=0.5, le=20)
    max_hold_min: Optional[float] = Field(None, gt=0, le=60 * 24 * 14)


class ApproveIn(Body):
    fingerprint: str = Field(min_length=32, max_length=32)


class SimIn(Body):
    runs: int = Field(10_000, ge=1000, le=50_000)
    seed: int = Field(1, ge=0, le=2**31)
    horizon: Optional[int] = Field(None, ge=1, le=500)


class StudyIn(Body):
    symbol: str
    interval: Literal["5m", "15m", "30m", "1h", "1d", "1w"] = "15m"
    bars: int = Field(2500, ge=500, le=5000)
    runs: int = Field(10_000, ge=1000, le=50_000)
    seed: int = Field(1, ge=0, le=2**31)
    risk_pct: float = Field(1.0, gt=0, le=5)
    miss_rate: float = Field(0.0, ge=0, le=0.9)
    extra_cost_r: float = Field(0.0, ge=0, le=1)


class SizeIn(Body):
    symbol: str
    side: Literal["BUY", "SELL"]
    entry: float = Field(gt=0)
    stop: float = Field(gt=0)
    target: Optional[float] = Field(None, gt=0)
    risk_pct: Optional[float] = Field(None, gt=0, le=5)


class RuleIn(Body):
    symbol: str
    kind: Literal["above", "below"]
    level: float = Field(gt=0)


class KillIn(Body):
    reason: str = Field("stopped from the dashboard", max_length=200)


class ConfirmIn(Body):
    confirm: Literal[True]


def pipe():
    return ENGINE.pipeline


def _asset(symbol):
    a = asset_of(symbol)
    if not a:
        raise HTTPException(404, "unknown symbol")
    return a


def _try(fn, *a, **k):
    try:
        return fn(*a, **k)
    except (Refused, ValueError) as e:
        raise HTTPException(409, str(e)) from None


@router.get("/overview")
def overview():
    g = pipe().gateway
    ok, bad = pipe().store.verify_audit(max_age=60)
    active = [c.status for c in pipe().active()]
    mt5 = g.adapters["mt5"]
    sync = mt5.sync_state()
    acct = mt5.account()
    return {
        "ts": time.time(),
        "safety": {"paper_trading": config.PAPER_TRADING,
                   "live_trading_enabled": config.LIVE_TRADING_ENABLED,
                   "live_allowed": config.live_allowed(), "auto_trade": ENGINE.auto_trade,
                   "auto_account": config.AUTO_ACCOUNT,
                   "mt5_enabled": config.MT5_ENABLED, "killed": g.killed(),
                   "webhook_ready": bool(webhook_secret())},
        "scan": pipe().last_scan | {"running": _busy["scan"]},
        "candidates": {s: active.count(s) for s in ("potential", "confirmed")},
        "waiting_orders": len(g.orders(("awaiting_approval",))),
        "alerts_unread": len(pipe().alerts.list(500, unread=True)),
        "audit": {"intact": ok, "first_bad": bad},
        "save_error": ENGINE.save_error,
        "mt5": {"ready": acct["ready"], "why": acct["why"], "demo": sync.get("demo"),
                "last_report": sync.get("ts"), "positions": sync.get("positions", []),
                "equity": sync.get("equity"), "currency": sync.get("currency"),
                "bridge": sync.get("bridge"), "markets": sorted(g.mt5_markets()),
                "results": g.mt5_results()}}


def webhook_secret():
    import os
    s = os.getenv("TV_WEBHOOK_SECRET", "").strip()
    return s if len(s) >= 16 else ""


# --------------------------------------------------------------- scanner
@router.get("/candidates")
def candidates(limit: int = 60):
    p = pipe()
    rows = p.store.list("candidate", limit=max(1, min(limit, 300)))
    now = time.time()
    more = p.store.get_many(f"{k}:{r['id']}" for r in rows
                            for k in ("entry", "sim", "target"))
    for r in rows:
        r["entry_state"] = more.get(f"entry:{r['id']}")
        r["target_check"] = more.get(f"target:{r['id']}")
        sim = more.get(f"sim:{r['id']}")
        r["simulation"] = sim and {"status": sim["status"], "runs": sim["runs"],
                                   "seed": sim["seed"], "metrics": sim["metrics"],
                                   "assumptions": sim["assumptions"],
                                   "warnings": sim["warnings"]}
        r["age_sec"] = round(now - r["detected_at"])
        r["price_now"] = (ENGINE.market.get(r["symbol"]) or {}).get("price")
        if r["status"] in ("potential", "confirmed"):     # as it is now, not when found
            r["india"] = india_market.context(asset_of(r["symbol"]), r["direction"], now)
    return Fast({"candidates": rows, "india": india_market.market(now), "scan": p.last_scan,
                 "strategies": scanner.STRATEGIES, "targets": config.TARGETS, "ts": now})


@router.post("/scan")
def scan():
    with _busy_lock:
        if _busy["scan"]:
            raise HTTPException(409, "a scan is already running")
        _busy["scan"] = True

    def run():
        try:
            pipe().scan_once()
        except Exception as e:
            ENGINE.log(f"scan error: {type(e).__name__}: {e}")
        finally:
            _busy["scan"] = False
    threading.Thread(target=run, daemon=True).start()
    return {"ok": True}


@router.post("/candidates/{cid}/ticket")
def ticket(cid: str, body: TicketIn):
    return _try(pipe().prepare, cid, **body.model_dump())


@router.post("/candidates/{cid}/simulate")
def simulate(cid: str, body: SimIn):
    c = pipe().candidate(cid)
    if not c:
        raise HTTPException(404, "no such candidate")
    return _try(pipe().simulate_plan, c, body.runs, body.seed, body.horizon).model_dump()


# ---------------------------------------------------------------- orders
@router.get("/orders")
def orders(limit: int = 60):
    rows = pipe().gateway.orders(limit=max(1, min(limit, 300)))
    ai = {n["data"].get("order"): n for n in pipe().store.events_of("skeptic_ai", 300)} \
        if config.SKEPTIC_AI else {}
    for r in rows:
        if r["id"] in ai:
            r["skeptic_ai"] = {"message": ai[r["id"]]["message"],
                               "comment": ai[r["id"]]["data"].get("comment")}
        r["meta"].pop("features", None)
        if r["state"] == "awaiting_approval":
            r["india"] = india_market.context(asset_of(r["symbol"]), r["plan"]["side"])
    return Fast({"orders": rows, "ts": time.time()})


@router.post("/orders/{oid}/approve")
def approve(oid: str, body: ApproveIn):
    return _try(pipe().approve, oid, body.fingerprint)


@router.post("/orders/{oid}/decline")
def decline(oid: str):
    if not pipe().gateway.decline(oid):
        raise HTTPException(409, "this order is not waiting for approval")
    return {"ok": True}


@router.post("/orders/{oid}/close")
def close_mt5(oid: str):
    _try(pipe().gateway.close_mt5, oid)
    return {"ok": True}


@router.get("/reconcile")
def reconcile():
    return {"issues": pipe().gateway.reconcile(), "ts": time.time()}


@router.get("/skeptic")
def skeptic_report():
    """What the skeptic and the similar-trades check said, and how those trades
    turned out."""
    return skeptic.report(pipe().store)


@router.get("/trace/{trace_id}")
def trace(trace_id: str):
    return pipe().store.history(trace_id)


# ------------------------------------------------------- risk and sizing
@router.get("/risk")
def risk():
    e, L = ENGINE, config.RISK_LIMITS
    with e.lock:
        e.roll_day()
        g, name = pipe().gateway, config.AUTO_ACCOUNT          # the account that trades now
        a = g.adapters[name]
        pos, eq = [dict(p) for p in a.positions()], a.account()["equity"]
        cap = g.capital(name, eq, True)
        day, week = a.day_week()
        cool = {s: t for s, t in e.symbol_cooldown.items() if t > time.time()}
        streak = e.loss_streak
    c = max(cap, 1e-9)

    def row(name, used, limit, unit):
        return {"name": name, "used": round(used, 3), "limit": limit, "unit": unit}
    return {
        "account": name, "capital": round(cap, 2), "equity": round(eq, 2), "killed": pipe().gateway.killed(),
        "usage": [
            row("Lost today", max(0, -100 * day / c), L["max_daily_loss_pct"], "%"),
            row("Lost this week", max(0, -100 * week / c), L["max_weekly_loss_pct"], "%"),
            row("Open risk", 100 * risk_mod.open_risk(pos) / c, L["max_open_risk_pct"], "%"),
            row("Exposure", risk_mod.notional_of(pos) / c, L["max_notional_x"], "x"),
            row("Open positions", len(pos), L["max_open_positions"], ""),
            row("Losses in a row", streak, L["max_consecutive_losses"], "")],
        "risk_per_trade_pct": min(e.risk_pct, L["max_risk_per_trade_pct"]), "limits": L,
        "currency_lean": {k: v for k, v in risk_mod.currency_bias(pos).items() if v},
        "cooldowns": cool, "ts": time.time(),
        "blocked": [{"symbol": o["symbol"], "reason": o["reason"], "ts": o["updated"]}
                    for o in pipe().gateway.orders(("blocked",), 15)]}


@router.get("/portfolio")
def portfolio_report():
    """The open trades of each account as one portfolio. Missing daily prices
    are fetched in the background and appear at a later call."""
    limit, out, need = config.RISK_LIMITS["max_similarity"], {}, []
    for name, a in pipe().gateway.adapters.items():
        with ENGINE.lock:
            pos, equity = [dict(p) for p in a.positions()], a.account()["equity"] or 0.0
        if name != config.AUTO_ACCOUNT and not pos:
            continue
        cap = pipe().gateway.capital(name, equity, True)
        need += [p["symbol"] for p in pos]
        out[name] = portfolio.report(pos, cap, limit)
    portfolio.DAILY.warm(need, wait=False)
    notes = pipe().store.events_of("similar", 200)
    return {"ts": time.time(), "mode": portfolio.mode(), "limit": limit, "accounts": out,
            "tickets_checked": len(notes),
            "would_block": sum(bool(n["data"].get("would_block")) for n in notes),
            "notes": [{"ts": n["ts"], "symbol": n["data"].get("symbol"),
                       "side": n["data"].get("side"), "message": n["message"]}
                      for n in notes[:10]]}


@router.post("/size")
def size(body: SizeIn):
    """Calculator only: works out a size and what the risk check would say."""
    a = _asset(body.symbol)
    spec, now, L = spec_for(a), time.time(), config.RISK_LIMITS
    pipe().gateway.similar_prices(config.AUTO_ACCOUNT, a["symbol"])
    snap = marketdata.load(a, ENGINE.interval)
    fx = fx_to_account(spec.quote)
    with ENGINE.lock:
        ctx, _ = pipe().gateway.context(config.AUTO_ACCOUNT, a, snap, now, True)
        pipe().gateway.similar_rule(ctx, a["symbol"], body.side)
        s = sizing.size("calc", spec, body.entry, body.stop, ctx.capital,
                        body.risk_pct or min(ENGINE.risk_pct, L["max_risk_per_trade_pct"]), fx,
                        free_margin=ctx.equity - ctx.used_margin,
                        max_notional=L["max_notional_x"] * ctx.capital
                        - risk_mod.notional_of(ctx.positions),
                        max_position=L["max_position_pct"] / 100 * ctx.capital)
        d = 1 if body.side == "BUY" else -1
        target = body.target or body.entry + d * 2 * abs(body.entry - body.stop)
        v = risk_mod.evaluate("calc", symbol=a["symbol"], asset_type=a["type"], side=body.side,
                              entry=body.entry, stop=body.stop, target=target, size=s,
                              ctx=ctx, limits=L)
    return {"size": s.model_dump(), "risk": v.model_dump(), "target": target,
            "unit": {"quote": spec.quote, "step": spec.qty_step,
                     "round_trip_cost_bp": spec.round_trip_bp},
            "price_now": snap.price or None, "data_source": snap.source}


# ---------------------------------------------------------- time machine
@router.post("/study")
def study(body: StudyIn):
    _asset(body.symbol)
    with _busy_lock:
        if _busy["study"]:
            raise HTTPException(409, "a study is already running")
        _busy.update(study=True, study_error="")

    def run():
        try:
            pipe().study(**body.model_dump())
        except Exception as e:
            _busy["study_error"] = f"{type(e).__name__}: {e}"[:200]
        finally:
            _busy["study"] = False
    threading.Thread(target=run, daemon=True).start()
    return {"ok": True}


@router.get("/study")
def study_result():
    return {"running": _busy["study"], "error": _busy["study_error"],
            "result": pipe().store.kv_get("last_study")}


# ----------------------------------------------- alerts and intelligence
@router.get("/alerts")
def alerts(limit: int = 80):
    a = pipe().alerts
    return {"alerts": a.list(max(1, min(limit, 500))), "rules": a.rules()}


@router.post("/alerts/ack")
def ack():
    return {"ok": True, "count": pipe().alerts.ack()}


@router.post("/alerts/rules")
def add_rule(body: RuleIn):
    _asset(body.symbol)
    return _try(pipe().alerts.add_rule, body.symbol, body.kind, body.level)


@router.delete("/alerts/rules/{rule_id}")
def del_rule(rule_id: str):
    pipe().alerts.remove_rule(rule_id)
    return {"ok": True}


@router.get("/intelligence")
def intelligence():
    return pipe().intelligence.report()


@router.post("/intelligence/promote")
def promote(body: ConfirmIn):
    ok, why = pipe().intelligence.promote()
    if not ok:
        raise HTTPException(409, why)
    return {"ok": True, "message": why}


@router.post("/intelligence/rollback")
def rollback(body: ConfirmIn):
    ok, why = pipe().intelligence.rollback()
    if not ok:
        raise HTTPException(409, why)
    return {"ok": True, "message": why}


@router.get("/analytics")
def analytics(interval: Optional[str] = None,
              account: Optional[Literal["paper", "mt5"]] = None):
    return pipe().analytics(interval, account) | {"balance": round(ENGINE.broker.balance, 2),
                                 "equity": round(ENGINE.broker.equity, 2),
                                 "start_balance": config.PAPER_START_BALANCE}


@router.get("/money")
def money_report():
    """Total profit, total loss and the result of each account. Report only."""
    with ENGINE.lock:
        balance = ENGINE.broker.balance
        open_pnl = [p.get("pnl") or 0.0 for p in ENGINE.broker.positions.values()]
    paper = money.account(pipe().results())
    start = config.PAPER_START_BALANCE
    paper.update(currency="USD", start_balance=start, balance=round(balance, 2),
                 open_trades=len(open_pnl), open_pnl=round(sum(open_pnl), 2),
                 # what the balance says beyond the listed trades; 0 when they agree
                 not_listed=round(balance - start - paper["all"]["net"], 2))
    g = pipe().gateway
    sync = g.adapters["mt5"].sync_state()
    held = sync.get("positions") or []
    mt5 = money.account(g.mt5_trades(5000))
    mt5.update(currency=sync.get("currency"), open_trades=len(held),
               open_pnl=round(sum(p.get("pnl") or 0.0 for p in held), 2),
               last_report=sync.get("ts"))
    return {"ts": time.time(), "paper": paper, "mt5": mt5}


@router.get("/news")
def news_report():
    """Stories, coming events and how useful each news source is."""
    e, now = news.ENGINE, time.time()
    with e.lock:
        found, counts, useful = list(e.stories[:60]), dict(e.story_counts), dict(e.useful)
    src = e.health.report(now=now)["sources"]
    for s in src:
        good, total = useful.get(s["source"], (None, None))
        s["useful"], s["sent"] = good, total
    return {"ts": now, "counts": counts, "sources": sorted(src, key=lambda s: s["source"]),
            "stories": [s | {"markets": stories.markets(s["title"], config.WATCHLIST)}
                        for s in found],
            "events": events.upcoming(now), "calendar": e.calendar_state(now),
            "india": {"mode": config.INDIA_EVENTS, "until": events.india_until(),
                      "ends_soon": events.india_until() - now < 30 * 86400},
            "blackout_min": config.RISK_LIMITS["news_blackout_min"]}


@router.get("/data_health")
def data_health_report():
    """How each price source is doing and what is wrong with each series.
    For information: nothing here changes a trade."""
    return data_health.HEALTH.report()


def _india(fetch, *args):
    """{"records": [...]} or {"error": why}: one missing part never hides the rest."""
    try:
        r = fetch(*args)
    except nse.Unavailable as e:
        return {"records": [], "error": str(e)}
    return {"records": [x.as_dict() for x in (r if isinstance(r, list) else [r])], "error": None}


# NSE figures are for the screen only: nothing below may store them or pass them on
# (docs/NSE_USAGE_RESTRICTIONS.md).
@router.get("/india")
def india():
    now = time.time()
    status = market_hours.market_status(asset_of("NIFTY50"), now)
    out = {"ts": now, "on": config.NSE_VIEW, "market_open": status["open"],
           "holiday": market_hours.NSE_HOLIDAYS.get(
               datetime.fromtimestamp(now, nse.IST).date().isoformat()),
           "holidays_known": status["holidays_known"]}
    if config.NSE_VIEW:
        out |= {"indices": _india(nse.indices, "derivatives"), "market": _india(nse.overview),
                "sectors": _india(nse.indices, "sectoral")}
        out["sources"] = [s for s in data_health.HEALTH.report(now=now)["sources"]
                          if s["source"] in nse.URL]
    return out


@router.get("/india/watch")
def india_watch():
    """Chronos's own Indian stocks, as NSE shows them."""
    return {"stocks": {a["symbol"]: _india(nse.quote, a["symbol"]) for a in config.WATCHLIST
                       if a.get("yahoo", "").endswith(".NS")} if config.NSE_VIEW else {}}


@router.get("/india/stock/{symbol}")
def india_stock(symbol: str):
    return {"symbol": symbol.strip().upper()[:20], "quote": _india(nse.quote, symbol),
            "history": _india(nse.stock_history, symbol),
            "actions": _india(nse.corporate_actions, symbol),
            "against": _india(nse.against_index, symbol)}


@router.get("/research")
def research_list():
    """Saved studies, newest first."""
    return {"ts": time.time(), "studies": research.catalogue(pipe().store)}


@router.get("/research/{eid}")
def research_one(eid: str):
    rec = research.details(eid, pipe().store)
    if not rec:
        raise HTTPException(404, "unknown study")
    return rec


@router.get("/system")
def system_health():
    """Memory, disk, background jobs, crashes and storage of Chronos itself."""
    now = time.time()
    return health.report(ENGINE, data_health.HEALTH.report(now=now)["sources"],
                         news.ENGINE.calendar_state(now), hf_models.status(), now)


# ---------------------------------------------------------------- safety
@router.post("/kill")
def kill(body: KillIn):
    return {"ok": True, "cancelled": pipe().gateway.kill(body.reason)}


@router.post("/resume")
def resume(body: ConfirmIn):
    pipe().gateway.resume()
    return {"ok": True}


@router.post("/reset_streak")
def reset_streak(body: ConfirmIn):
    with ENGINE.lock:
        ENGINE.loss_streak = 0
    ENGINE.save()
    pipe().store.event("system", "risk", "losing streak reset by user")
    return {"ok": True}


@router.get("/markets")
def markets():
    return {"assets": [{"symbol": a["symbol"], "type": a["type"],
                        "open": market_hours.market_status(a)["open"]}
                       for a in config.WATCHLIST], "intervals": feeds.VALID_INTERVALS}
