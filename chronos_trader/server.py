"""
FastAPI server: dashboard, REST API, MT5 bridge and TradingView webhook.

Every request passes `core.security.check` first (Host, Origin, session or
token). The trading pipeline's endpoints are in api_v2.py.

  /mt5/*                MT5 bridge, with its own token
  /webhook/tradingview  TradingView alerts, with the shared secret; an alert
                        creates a candidate and can never place an order
"""
import os
import re
import time
from collections import deque
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Literal, Optional

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from starlette.exceptions import HTTPException as StarletteHTTPException

from . import api_v2, config, council, india, news, trader, feeds, vault
from .core import security
from .core.gateway import Refused
from .core.instruments import asset_of


@asynccontextmanager
async def _life(_app):
    if os.getenv("CHRONOS_NO_ENGINE") != "1":      # the tests start no loops
        ENGINE.start()
    yield


app = FastAPI(title="Chronos Trader", lifespan=_life)
app.include_router(api_v2.router)
ENGINE = trader.ENGINE
UI_DIR = Path(__file__).parent / "webui"
WEBUI = UI_DIR / "index.html"
_failures = deque(maxlen=50)            # times of wrong tokens and secrets

CSP = ("default-src 'self'; script-src 'self' 'unsafe-inline' https://unpkg.com; "
       "style-src 'self' 'unsafe-inline' https://fonts.googleapis.com; "
       "font-src 'self' https://fonts.gstatic.com; img-src 'self' data:; "
       "connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'")


def _too_many_failures():
    return sum(time.time() - t < 300 for t in _failures) >= 20


@app.middleware("http")
async def _guard(request: Request, call_next):
    if request.method in ("POST", "PUT", "PATCH", "DELETE") \
            and "transfer-encoding" in request.headers:
        bad = (411, "send a Content-Length")
    else:
        bad = security.check(request)
    if bad:
        if bad[0] == 401:
            if request.url.path.startswith("/mt5"):
                _failures.append(time.time())
        res = JSONResponse({"error": bad[1]}, status_code=bad[0])
    else:
        res = await call_next(request)
    res.headers["X-Content-Type-Options"] = "nosniff"
    res.headers["X-Frame-Options"] = "DENY"
    res.headers["Referrer-Policy"] = "no-referrer"
    res.headers["Content-Security-Policy"] = CSP
    if not request.url.path.startswith("/static/"):
        res.headers["Cache-Control"] = "no-store"
    return res


@app.exception_handler(StarletteHTTPException)
async def _http_error(_req, exc):
    return JSONResponse({"error": str(exc.detail)}, status_code=exc.status_code)


@app.exception_handler(RequestValidationError)
async def _bad_input(_req, exc):
    # field names and reasons only: never echo what was sent
    return JSONResponse({"error": "; ".join(
        f"{'.'.join(str(x) for x in e['loc'][1:]) or 'body'}: {e['msg']}"
        for e in exc.errors()[:5])}, status_code=422)


@app.exception_handler(Exception)
async def _crash(req, exc):
    ENGINE.log(security.redact(f"{req.url.path} failed: {type(exc).__name__}: {exc}")[:300])
    return JSONResponse({"error": "something went wrong; see the log"}, status_code=500)


class Body(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)


class SettingsIn(Body):
    auto_trade: Optional[bool] = None
    min_confidence: Optional[float] = Field(None, ge=0, le=96)
    risk_pct: Optional[float] = Field(None, gt=0, le=5)
    auto_min_conf: Optional[float] = Field(None, ge=0, le=96)
    trade_capital: Optional[float] = Field(None, ge=0, le=1e9)


class SelectionIn(Body):
    selected: list[str] = Field(default=[], max_length=500)


class BacktestIn(Body):
    symbols: Optional[list[str]] = Field(None, max_length=100)
    interval: Optional[Literal["1m", "2m", "5m", "10m", "15m", "30m", "1h", "1d", "1w", "1mo"]] = None
    apply_weights: bool = False


class WebhookIn(BaseModel):
    model_config = ConfigDict(extra="ignore", allow_inf_nan=False)
    secret: str
    symbol: str = Field(max_length=20)
    side: Literal["BUY", "SELL"]
    id: Optional[str] = Field(None, max_length=80)
    time: Optional[float | str] = None
    interval: Optional[Literal["1m", "2m", "5m", "10m", "15m", "30m", "1h", "1d", "1w", "1mo"]] = None
    price: Optional[float] = Field(None, gt=0)
    stop: Optional[float] = Field(None, gt=0)
    target: Optional[float] = Field(None, gt=0)
    note: str = Field("", max_length=200)


@app.get("/api/market")
def api_market():
    import copy
    with ENGINE.lock:
        market = copy.deepcopy(list(ENGINE.market.values()))
    return api_v2.Fast({"market": market, "ts": time.time()})


@app.get("/api/status")
def api_status():
    return api_v2.Fast(ENGINE.status())


@app.get("/api/analysis")
def api_analysis(brief: bool = False):
    """`brief`: only the direction and confidence, which is what the terminal shows."""
    with ENGINE.lock:
        an = dict(ENGINE.last_analysis)     # a finished verdict is replaced, never changed
    if brief:
        an = {s: {"verdict": {k: a["verdict"][k] for k in ("direction", "confidence")}}
              for s, a in an.items()}
    return api_v2.Fast({"analysis": an})


@app.post("/api/analyze/{symbol}")
def api_analyze(symbol: str):
    asset = next((a for a in config.WATCHLIST if a["symbol"] == symbol), None)
    if not asset:
        return JSONResponse({"error": "unknown symbol"}, status_code=404)
    verdict = council.analyze(asset, use_llms=True, interval=ENGINE.interval)
    ENGINE.pipeline.intelligence.record(verdict)
    with ENGINE.lock:
        ENGINE.last_analysis[symbol] = verdict
    return verdict


@app.get("/api/candles/{symbol}")
def api_candles(symbol: str, interval: str = "5m", limit: int = 300):
    """OHLCV for the chart panes. Any watchlist symbol, any timeframe."""
    asset = next((a for a in config.WATCHLIST if a["symbol"] == symbol), None)
    if not asset:
        return JSONResponse({"error": "unknown symbol"}, status_code=404)
    if interval not in feeds.VALID_INTERVALS:
        return JSONResponse({"error": "unknown interval"}, status_code=422)
    candles, src = feeds.get_candles(asset, interval, max(30, min(limit, 500)))
    return {"symbol": symbol, "interval": interval, "source": src,
            "simulated": src == "SIMULATED",
            "candles": candles}


@app.get("/api/watchlist")
def api_watchlist():
    return {"assets": [{"symbol": a["symbol"], "name": a["name"],
                        "type": a["type"], "india": india.is_indian(a)} for a in config.WATCHLIST],
            "intervals": feeds.VALID_INTERVALS}


@app.get("/api/vault")
def api_vault():
    env = vault.read_env()
    out = []
    for key, (section, label, secret, help_) in vault.FIELDS.items():
        val = env.get(key, "")
        out.append({"key": key, "section": section, "label": label,
                    "secret": secret, "help": help_,
                    "value": vault.masked(val) if secret else val,
                    "set": bool(val)})
    return {"fields": out}


@app.post("/api/vault")
def api_vault_save(body: dict[str, str]):
    updates = {k: v.strip() for k, v in body.items()
               if k in vault.FIELDS and vault.MASK not in v}
    try:
        if updates:
            vault.write_env(updates)
    except ValueError as e:
        return JSONResponse({"error": str(e)}, status_code=422)
    if updates:
        ENGINE.log(f"Vault: updated {', '.join(sorted(updates))}")
        ENGINE.pipeline.store.event("system", "vault", "changed by user",
                                    {"fields": sorted(updates)})
    return {"ok": True, "saved": len(updates)}


@app.get("/api/news")
def api_news():
    # refresh in the background; serve whatever we have instantly
    import threading as _t
    _t.Thread(target=news.ENGINE.refresh, daemon=True).start()
    import copy
    try:
        import feedparser as _fp
        fp_ok = True
    except ImportError:
        fp_ok = False
    with news.ENGINE.lock:
        return {"headlines": copy.deepcopy(news.ENGINE.headlines[:60]),
                "calendar_high_impact": copy.deepcopy(news.ENGINE.high_impact_soon()[:10]),
                "sources_ok": list(news.ENGINE.sources_ok),
                "sources_fail": list(news.ENGINE.sources_fail),
                "source_errors": dict(news.ENGINE.source_errors),
                "feedparser_installed": fp_ok}


@app.get("/api/signals")
def api_signals():
    """Every trade setup the bot scanned from the live market - click to place."""
    return ENGINE.get_signals()


@app.post("/api/place/{symbol}")
def api_place(symbol: str):
    """Prepare the signal as an order ticket. It trades only after you approve
    that ticket (POST /api/v2/orders/{id}/approve)."""
    res = ENGINE.place_trade(symbol, source="manual")
    code = 200 if res.get("ok") else 400
    return JSONResponse(res, status_code=code)


@app.get("/api/journal")
def api_journal():
    """Closed-trade journal: entry, TP, SL, exit, why it closed, stats."""
    return ENGINE.get_journal()


@app.get("/api/micro")
def api_micro():
    """Microstructure system status: recorder, dataset sizes, model, shadow."""
    from .micro import live as micro_live
    from .micro import predictor as micro_pred
    from .micro.recorder import MICRO_DIR, report
    out = {"recorder": report() or micro_live.status(), "symbols": {}}
    if MICRO_DIR.exists():
        for d in MICRO_DIR.iterdir():
            if d.is_dir():
                sym = d.name
                shards = list(d.glob("*.jsonl*"))
                size_mb = sum(f.stat().st_size for f in shards) / 1e6
                out["symbols"][sym] = {
                    "shards": len(shards),
                    "data_mb": round(size_mb, 1),
                    "model_trained": micro_pred.available(sym),
                }
    return out


@app.post("/api/micro/train/{symbol}")
def api_micro_train(symbol: str):
    """Build features -> label -> train the micro model for a symbol."""
    if not asset_of(symbol):               # also keeps odd paths out of the file system
        return JSONResponse({"error": "unknown symbol"}, status_code=404)
    from .micro import microfeatures, labeler, train_micro

    def _run():
        try:
            ENGINE.act("chronos", f"MICRO: building features for {symbol}...")
            microfeatures.build(symbol, log=ENGINE.log)
            ENGINE.act("chronos", f"MICRO: triple-barrier labeling {symbol}...")
            labeler.label(symbol, log=ENGINE.log)
            ENGINE.act("chronos", f"MICRO: training LightGBM for {symbol} "
                       "(walk-forward + hard examples)...")
            b = train_micro.train(symbol, log=ENGINE.log)
            if b:
                ENGINE.act("chronos", f"MICRO model trained for {symbol}: "
                           f"{b['n_rows']} rows - now voting in SHADOW mode")
        except Exception as e:
            ENGINE.log(f"MICRO train error {symbol}: {e}")

    _threading.Thread(target=_run, daemon=True).start()
    return {"ok": True, "started": True, "symbol": symbol}


@app.get("/api/selection")
def api_selection_get():
    """Current asset selection (empty = tracking all)."""
    with ENGINE.lock:
        return {"selected": sorted(ENGINE.selected),
                "tracking_all": not ENGINE.selected}


@app.post("/api/selection")
def api_selection_set(body: SelectionIn):
    """Set which assets to analyze. Empty list = track ALL assets."""
    sel = ENGINE.set_selection(body.selected)
    return {"ok": True, "selected": sel, "tracking_all": not sel}


@app.post("/api/perf/{mode}")
def api_perf(mode: str):
    """Switch performance mode: eco | balanced | max. Applies to loops+cache."""
    mode = mode.lower()
    presets = {
        "eco":      {"price_sleep": 12, "council_sleep": 8, "news_every": 600,
                     "cache_ttl": 15, "learn_sleep": 60, "torch_threads": 1},
        "balanced": {"price_sleep": 6, "council_sleep": 4, "news_every": 300,
                     "cache_ttl": 8, "learn_sleep": 30, "torch_threads": 2},
        "max":      {"price_sleep": 4, "council_sleep": 2, "news_every": 240,
                     "cache_ttl": 4, "learn_sleep": 20, "torch_threads": 0},
    }
    if mode not in presets:
        return JSONResponse({"error": "mode must be eco|balanced|max"},
                            status_code=400)
    config.PERF.update(presets[mode])
    import chronos_trader.config as _c
    _c.PERF_MODE = mode
    try:
        import chronos_trader.feeds as _f
        _f.CACHE_TTL = presets[mode]["cache_ttl"]
    except Exception:
        pass
    try:
        vault.write_env({"PERF_MODE": mode})
    except Exception:
        pass
    ENGINE.log(f"Performance mode -> {mode.upper()} "
               f"(price loop {presets[mode]['price_sleep']}s, council "
               f"{presets[mode]['council_sleep']}s/asset)")
    return {"ok": True, "mode": mode, "perf": presets[mode]}


@app.get("/api/perf")
def api_perf_get():
    import chronos_trader.config as _c
    return {"mode": _c.PERF_MODE, "perf": dict(config.PERF)}


@app.post("/api/interval/{interval}")
def api_interval(interval: str):
    """Switch the analysis timeframe: 1m 2m 5m 10m 15m 30m 1h."""
    ok = ENGINE.set_interval(interval)
    return {"ok": ok, "interval": ENGINE.interval}


@app.get("/api/final")
def api_final():
    """The ONE final trade setup generated from all scores."""
    import copy
    with ENGINE.lock:
        return {"final_setup": copy.deepcopy(ENGINE.final_setup),
                "interval": ENGINE.interval}


@app.get("/api/activity")
def api_activity():
    """Live feed of what the bot is doing right now + counters + market hours."""
    return ENGINE.get_activity()


import threading as _threading

_backtest_state = {"running": False, "last": None}
_backtest_lock = _threading.Lock()


@app.post("/api/backtest")
def api_backtest(body: BacktestIn):
    """Backtest on real history. New council weights are used only when asked
    for AND when they did better on candles they had not seen."""
    from . import backtest
    with _backtest_lock:
        if _backtest_state["running"]:
            return JSONResponse({"error": "backtest already running"}, status_code=409)
        _backtest_state["running"] = True
    symbols, interval = body.symbols or None, body.interval or ENGINE.interval

    def _run():
        try:
            ENGINE.act("analyze", f"BACKTEST started: {symbols or 'all assets'} "
                       f"on {interval} - replaying history through all engines")
            summary = backtest.run(symbols=symbols, interval=interval, log=ENGINE.log)
            if body.apply_weights:
                ok, why = backtest.apply_tuned_weights(summary)
                summary["weights_applied"] = ok
                ENGINE.log(f"Council weights {'updated' if ok else 'not changed'}: {why}")
            _backtest_state["last"] = summary
        except Exception as e:
            _backtest_state["last"] = {"error": str(e)[:200]}
        finally:
            _backtest_state["running"] = False

    _threading.Thread(target=_run, daemon=True).start()
    return {"ok": True, "started": True, "interval": interval,
            "symbols": symbols or "all assets"}


@app.get("/api/backtest")
def api_backtest_status():
    return {"running": _backtest_state["running"],
            "last": _backtest_state["last"]}


@app.get("/api/scoreboard")
def api_scoreboard(source: str = None):
    """Per-member/symbol/regime performance from SQLite trade memory."""
    from . import memory
    return memory.scoreboard(source=source or None)


@app.post("/api/apply_tuned_weights")
def api_apply_weights():
    """Use the last backtest's weights, if they passed on unseen candles."""
    from . import backtest
    last = _backtest_state["last"]
    if not last or "tuned_weights" not in last:
        return JSONResponse({"error": "run a backtest first"}, status_code=409)
    ok, res = backtest.apply_tuned_weights(last)
    if not ok:
        return JSONResponse({"error": f"weights not changed: {res}"}, status_code=409)
    ENGINE.log("Council weights updated from the last backtest")
    ENGINE.pipeline.store.event("system", "learning", "council weights updated", res)
    return {"ok": True, "weights": res, "notes": last["tuning_notes"]}


@app.get("/api/reference")
def api_reference():
    """Detailed description of every indicator and strategy engine."""
    from . import indicators, strategies, knowledge
    return {"indicators": indicators.INDICATOR_INFO,
            "strategies": indicators.STRATEGY_INFO,
            "strategy_count": len(strategies.ALL_STRATEGIES),
            "knowledge_sections": {k: len(v) for k, v in knowledge.KNOWLEDGE.items()}}


@app.get("/api/logs")
def api_logs():
    import copy
    with ENGINE.lock:
        return {"logs": copy.deepcopy(ENGINE.logs[-120:][::-1])}


@app.post("/api/close/{pid}")
def api_close(pid: str):
    ok = ENGINE.manual_close(pid)
    return {"closed": bool(ok)}


@app.post("/api/settings")
def api_settings(body: SettingsIn):
    """Checked settings. LIVE_TRADING_ENABLED and PAPER_TRADING are not here:
    they can only be changed in .env, followed by a restart."""
    cap = config.RISK_LIMITS["max_risk_per_trade_pct"]
    if body.risk_pct is not None and body.risk_pct > cap:
        return JSONResponse({"error": f"risk per trade is capped at {cap:g}% "
                             "(MAX_RISK_PER_TRADE_PCT in .env)"}, status_code=422)
    if body.auto_trade is not None:
        if body.auto_trade and ENGINE.pipeline.gateway.killed():
            return JSONResponse({"error": "trading is halted; resume it first"},
                                status_code=409)
        ENGINE.auto_trade = body.auto_trade
        ENGINE.pipeline.store.event("system", "settings",
                                    f"auto {config.AUTO_ACCOUNT} trading {'on' if body.auto_trade else 'off'}")
    names = {"min_confidence": "min_conf", "risk_pct": "risk_pct",
             "auto_min_conf": "auto_min_conf", "trade_capital": "trade_capital"}
    new = {names[k]: v for k, v in body.model_dump(exclude_none=True).items() if k in names}
    if new:
        ENGINE.update_settings(**new)
    ENGINE.log(f"Settings updated: auto_trade={ENGINE.auto_trade} ({config.AUTO_ACCOUNT}, pretend money) "
               f"min_conf={ENGINE.min_conf} risk={ENGINE.risk_pct}% "
               f"capital={ENGINE.trade_capital or 'full'}")
    return {"ok": True}


# ------------------------------------------------------------------ #
#  External bridges
# ------------------------------------------------------------------ #

@app.get("/mt5/commands")
def mt5_commands():
    """Orders you approved for MT5. Each one is handed out once."""
    return {"commands": ENGINE.pending_commands()}


@app.get("/mt5/watch")
def mt5_watch():
    """The markets Chronos follows; the bridge answers which ones the broker offers."""
    return {"symbols": ",".join(a["symbol"] for a in config.WATCHLIST)}


@app.post("/mt5/markets")
def mt5_markets(body: dict):
    return {"ok": True, "known": ENGINE.pipeline.gateway.mt5_set_markets(body)}


@app.post("/mt5/ack")
def mt5_ack(body: dict):
    try:
        return {"ok": True, "state": ENGINE.pipeline.gateway.mt5_ack(body)}
    except Refused as e:
        return JSONResponse({"error": str(e)}, status_code=404)


@app.post("/mt5/sync")
def mt5_sync(body: dict):
    """The bridge's report: account, demo or not, positions, finished orders."""
    ENGINE.pipeline.gateway.mt5_sync(body)
    return {"ok": True}


def _alert_time(value):
    """Unix seconds, milliseconds or ISO text -> unix seconds."""
    if isinstance(value, str) and not re.fullmatch(r"\d+(\.\d+)?", value):
        from datetime import datetime
        return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()
    v = float(value)
    return v / 1000 if v > 1e11 else v


@app.post("/webhook/tradingview")
async def tradingview_webhook(req: Request):
    """Alert message to use in TradingView:
    {"secret":"...","id":"{{timenow}}-{{ticker}}","time":"{{timenow}}",
     "symbol":"BTCUSDT","side":"BUY","interval":"5m","price":{{close}}}"""
    secret = api_v2.webhook_secret()
    if not secret:
        return JSONResponse({"error": "the webhook is off: set TV_WEBHOOK_SECRET "
                             "(16 characters or more)"}, status_code=503)
    if _too_many_failures():
        return JSONResponse({"error": "too many wrong secrets; try later"}, status_code=429)
    raw = await req.body()
    if len(raw) > 4096:
        return JSONResponse({"error": "message too large"}, status_code=413)
    try:
        body = WebhookIn.model_validate_json(raw)
    except ValidationError as e:
        return JSONResponse({"error": "; ".join(
            f"{'.'.join(map(str, x['loc']))}: {x['msg']}" for x in e.errors()[:5])
            or "not valid JSON"}, status_code=422)
    if not security.same(body.secret, secret):
        _failures.append(time.time())
        return JSONResponse({"error": "wrong secret"}, status_code=401)
    if body.time is not None:
        try:
            age = time.time() - _alert_time(body.time)
        except ValueError:
            return JSONResponse({"error": "time: not a time"}, status_code=422)
        if not -30 <= age <= 120:
            return JSONResponse({"error": "this alert is too old"}, status_code=409)
    # the same alert twice in a minute is the same alert
    key = body.id or f"{body.symbol}:{body.side}:{body.interval}:{int(time.time() // 60)}"
    store = ENGINE.pipeline.store
    if not store.claim(f"tv:{key}"):
        return {"ok": True, "duplicate": True}
    try:
        from starlette.concurrency import run_in_threadpool
        cand, new = await run_in_threadpool(ENGINE.pipeline.from_webhook,
                                            body.model_dump(exclude={"secret"}))
    except Refused as e:
        ENGINE.log(f"TradingView alert not used ({body.symbol[:20]}): {e}")
        return JSONResponse({"error": str(e)}, status_code=409)
    ENGINE.log(f"TradingView alert: {body.side} {cand.symbol} -> candidate"
               + ("" if new else " (already followed)"))
    return {"ok": True, "candidate": cand.id, "new": new}


# ------------------------------------------------------------------ #
#  Dashboard
# ------------------------------------------------------------------ #

def _with_session(res, request):
    res.set_cookie(security.COOKIE, security.session_value(), httponly=True,
                   samesite="strict", secure=request.url.scheme == "https",
                   max_age=30 * 86400, path="/")
    return res


@app.get("/", response_class=HTMLResponse)
def dashboard(request: Request):
    if security.has_session(request):
        return FileResponse(WEBUI, media_type="text/html")
    if security.may_auto_login(request):
        return _with_session(FileResponse(WEBUI, media_type="text/html"), request)
    return RedirectResponse("/login", status_code=303)


@app.get("/static/{name}")
def static(name: str):
    if not re.fullmatch(r"[a-z_]+\.(js|css)|guide\.html", name) or not (UI_DIR / name).is_file():
        return JSONResponse({"error": "not found"}, status_code=404)
    return FileResponse(UI_DIR / name, headers={"Cache-Control": "no-cache"})


@app.get("/login", response_class=HTMLResponse)
def login_page():
    return LOGIN_HTML


@app.post("/login")
async def login(request: Request):
    from urllib.parse import parse_qs
    if _too_many_failures():
        return JSONResponse({"error": "too many wrong tokens; wait five minutes"},
                            status_code=429)
    form = parse_qs((await request.body()).decode("utf-8", "replace"))
    if not security.same((form.get("token") or [""])[0].strip(), security.api_token()):
        _failures.append(time.time())
        return HTMLResponse(LOGIN_HTML.replace("<!--error-->", "<p>Wrong token.</p>"),
                            status_code=401)
    return _with_session(RedirectResponse("/", status_code=303), request)


LOGIN_HTML = """<!doctype html><meta charset="utf-8"><title>Chronos - sign in</title>
<style>body{background:#05080d;color:#cfe;font:15px monospace;display:grid;place-items:center;
height:100vh;margin:0}form{width:340px}input,button{width:100%;padding:10px;margin-top:10px;
background:#0b121b;color:#cfe;border:1px solid #234;font:inherit;box-sizing:border-box}
p{color:#ff6b6b}</style><form method="post" action="/login"><b>CHRONOS</b>
<div>Token (in data_store/api_token.txt on the computer that runs Chronos)</div>
<!--error--><input name="token" type="password" autocomplete="current-password" autofocus
aria-label="Token"><button>Sign in</button></form>"""
