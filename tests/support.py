"""
Shared test setup: a temporary data folder, a fake market and no network.
Import this before anything from chronos_trader.
"""
import os
import random
import sys
import tempfile
import time
from pathlib import Path

TMP = tempfile.mkdtemp(prefix="chronos_test_")
os.environ.update(CHRONOS_DATA_DIR=TMP, CHRONOS_ENV_FILE=str(Path(TMP) / "test.env"),
                  CHRONOS_NO_ENGINE="1")
for k in ("AUTO_TRADE", "PAPER_TRADING", "LIVE_TRADING_ENABLED", "MT5_ENABLED",
          "TV_WEBHOOK_SECRET", "GEMINI_API_KEY", "GROQ_API_KEY",
          "GROQ_MODEL", "QWEN_MODEL", "GEMINI_MODEL", "ALPHA_VANTAGE_KEY",
          "CHRONOS_API_TOKEN", "MICRO_RECORD", "MICRO_LIVE", "MICRO_SYMBOLS",
          "CHRONOS_BRIDGE_TOKEN", "AUTO_ACCOUNT", "CHRONOS_ALLOWED_HOSTS", "RISK_PER_TRADE_PCT"):
    os.environ.pop(k, None)
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import requests  # noqa: E402

# the optional AI models are large and come from the internet: not in tests
sys.modules["transformers"] = sys.modules["chronos"] = None


def _no_network(*a, **k):
    raise RuntimeError("tests must not use the network")


requests.sessions.Session.request = _no_network

from chronos_trader import chronos_brain, config, feeds, memory, trader  # noqa: E402
from chronos_trader.core import intelligence, store as store_mod  # noqa: E402
from chronos_trader.core.contracts import TradeCandidate, new_id  # noqa: E402
from chronos_trader.core.marketdata import STEP  # noqa: E402

# the made-up trades here have tight stops; the cost rule has its own tests
COST_LIMIT = config.RISK_LIMITS["max_cost_pct_of_risk"]
config.RISK_LIMITS["max_cost_pct_of_risk"] = 1e9
# writes audit rows from a thread; tests/test_portfolio.py turns it on
config.SIMILAR_TRADES = "off"
# has its own tests in tests/test_skeptic.py
config.SKEPTIC, config.SKEPTIC_AI = "off", False
# asks Yahoo from a thread; has its own tests in tests/test_india.py
config.INDIA_REPORT = False

FX = {"USDJPY": 150.0, "USDINR": 85.0, "EURUSD": 1.1, "GBPUSD": 1.27}


class Market:
    """Fake feed. set(symbol, candles) or let it make a quiet random walk."""

    def __init__(self):
        self.data, self.source, self.price = {}, "binance", {}

    def set(self, symbol, candles, interval="5m"):
        self.data[(symbol, interval)] = candles

    def get(self, asset, interval="5m", limit=200):
        sym = asset["symbol"]
        rows = self.data.get((sym, interval))
        if rows is None:
            rows = walk(self.price.get(sym, FX.get(sym, 100.0)), 300, interval)
        return [dict(c) for c in rows[-limit:]], self.source


def walk(price=100.0, n=300, interval="5m", seed=1, vol=0.001, now=None, drift=0.0):
    """n candles ending in the live one, whose close is exactly `price`."""
    rnd, step = random.Random(seed), STEP[interval]
    now = time.time() if now is None else now
    last = int(now // step) * step
    c, rows = price, []
    for i in range(n):
        o = c * (1 - drift + rnd.gauss(0, vol))
        rows.append({"t": last - i * step, "o": o, "c": c,
                     "h": max(o, c) * (1 + abs(rnd.gauss(0, vol / 2))),
                     "l": min(o, c) * (1 - abs(rnd.gauss(0, vol / 2))), "v": 1e6})
        c = o
    return rows[::-1]


MARKET = Market()


def reset():
    """A new engine on an empty data folder."""
    d = Path(tempfile.mkdtemp(dir=TMP))
    config.DATA_DIR = d
    trader.STATE_PATH = d / "trader_state.json"
    trader.JOURNAL_PATH = d / "trade_journal.json"
    trader.TradingEngine.SELECTION_PATH = d / "selection.json"
    memory.DB_PATH = d / "chronos_memory.db"
    chronos_brain.BRAIN_PATH = chronos_brain.BRAIN.path = d / "chronos_brain.json"
    intelligence.CHALLENGER_PATH = d / "chronos_challenger.json"
    global MARKET
    MARKET.__init__()
    feeds.get_candles = MARKET.get
    feeds.get_history = lambda a, iv="5m", bars=3000: MARKET.get(a, iv, bars)
    from chronos_trader import earnings, news
    news.ENGINE.__init__()
    earnings.ENGINE.reset()
    config.MT5_ENABLED = config.LIVE_TRADING_ENABLED = False
    config.PAPER_TRADING = True
    return reopen()


def reopen():
    """The same data folder after a restart."""
    store_mod._store = None
    e = trader.TradingEngine()
    e.log = lambda m: e.logs.append({"ts": time.time(), "msg": m})
    from chronos_trader import api_v2, server
    server.ENGINE = api_v2.ENGINE = trader.ENGINE = e
    server._failures.clear()
    return e


def candidate(engine, symbol="BTCUSDT", side="BUY", entry=100.0, risk=1.0, rr=2.0,
              asset_type="crypto", status="confirmed", **kw):
    d, now = 1 if side == "BUY" else -1, time.time()
    c = TradeCandidate(**({
        "trace_id": new_id("tr"), "symbol": symbol, "asset_type": asset_type,
        "interval": "5m", "direction": side, "strategy": "breakout", "entry": entry,
        "stop": entry - d * risk, "targets": [entry + d * rr * risk],
        "level": entry - d * 0.2 * risk, "detected_at": now, "bar_time": now,
        "expires_at": now + 1200, "data_source": "binance", "regime": "BULL_TREND",
        "setup_score": 80, "invalidation": entry - d * risk, "status": status} | kw))
    engine.pipeline._save(c)
    return c


def buy(engine, symbol="BTCUSDT", **kw):
    """Candidate -> ticket -> approval -> filled paper position."""
    c = candidate(engine, symbol, **kw)
    t = engine.pipeline.prepare(c.id)
    assert t["state"] == "awaiting_approval", t["reason"]
    r = engine.pipeline.approve(t["id"], t["fingerprint"])
    return engine.broker.positions[r["position_id"]], t
