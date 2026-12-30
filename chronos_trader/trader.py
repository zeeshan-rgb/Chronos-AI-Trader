"""
Trading engine: live prices, the AI council, signals and the paper broker.

- Tracks the watchlist and manages open paper positions (core/exits.py holds
  the rules, shared with the backtest and the Time Machine).
- A council setup becomes a signal. Placing it goes through the one order
  gateway (core/gateway.py): fresh data, size, risk check, your approval.
- Auto trading is off by default and can only ever place PAPER trades.
- The model that votes does not learn from single trades; see
  core/intelligence.py.
"""
import copy
import json
import os
import threading
import time
import uuid

from . import config, data_health, feeds, council, chronos_brain, llm, net, news, market_hours
from .core import exits, health, marketdata
from .core.instruments import asset_of, spec_for
from .core.pipeline import Pipeline

STATE_PATH = config.DATA_DIR / "trader_state.json"
JOURNAL_PATH = config.DATA_DIR / "trade_journal.json"


def _write_json(path, data):
    """Write beside the file, then swap: a crash never leaves half a file."""
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=1), encoding="utf-8")
    tmp.replace(path)


def _hf_status():
    try:
        from . import hf_models
        return hf_models.status()
    except Exception:
        return {"finbert": "module missing", "chronos": "module missing"}


class PaperBroker:
    def __init__(self, balance):
        self.balance = balance
        self.equity = balance
        self.positions = {}      # id -> position dict
        self.history = []        # closed trades

    def open(self, symbol, side, qty, entry, tp, sl, meta, fx=1.0, fees=0.0, plan=None):
        """fx turns the quote currency into account currency; fees are in
        account currency. `entry` is the filled price, costs included."""
        pid = uuid.uuid4().hex[:10]
        self.positions[pid] = {
            "id": pid, "symbol": symbol, "side": side, "qty": qty,
            "initial_qty": qty, "entry": entry, "tp": tp, "sl": sl, "initial_sl": sl,
            "opened": time.time(), "meta": meta, "be_moved": False,
            "pnl": 0.0, "fx": fx, "fees": fees, "plan": plan or {},
        }
        return pid

    @staticmethod
    def _gain(p, price, qty):
        d = 1 if p["side"] == "BUY" else -1
        return (price - p["entry"]) * d * qty * p.get("fx", 1.0)

    def refresh(self):
        self.equity = self.balance + sum(p["pnl"] for p in self.positions.values())

    def mark(self, symbol, price):
        """Open result: this price, plus what was banked, minus fees so far."""
        for p in self.positions.values():
            if p["symbol"] == symbol:
                p["pnl"] = (self._gain(p, price, p["qty"]) + p.get("banked_pnl", 0.0)
                            - p.get("fees", 0.0))
                p["last"] = price
        self.refresh()

    def close(self, pid, price, reason, fee=0.0):
        p = self.positions.pop(pid, None)
        if not p:
            return None
        p["fees"] = p.get("fees", 0.0) + fee
        pnl = self._gain(p, price, p["qty"]) + p.get("banked_pnl", 0.0) - p["fees"]
        self.balance += pnl
        risk = abs(p["entry"] - p["initial_sl"]) * p.get("initial_qty", p["qty"]) \
            * p.get("fx", 1.0)
        p.update({"exit": price, "pnl": round(pnl, 4), "closed": time.time(),
                  "reason": reason, "r_multiple": round(pnl / risk, 3) if risk else None})
        self.history.append(p)
        self.history = self.history[-300:]
        self.refresh()
        return p

    def partial_close(self, pid, price, fraction, fee=0.0):
        """Bank `fraction` of the position at `price`. Returns banked pnl."""
        p = self.positions.get(pid)
        if not p or fraction <= 0 or fraction >= 1:
            return 0.0
        qty_out = p["qty"] * fraction
        realized = self._gain(p, price, qty_out)
        p["qty"] -= qty_out
        p["banked_pnl"] = p.get("banked_pnl", 0.0) + realized
        p["fees"] = p.get("fees", 0.0) + fee
        return realized


class TradingEngine:
    def __init__(self):
        self.broker = PaperBroker(config.PAPER_START_BALANCE)
        self.auto_trade = config.AUTO_TRADE
        self.min_conf = config.MIN_CONFIDENCE_TO_TRADE
        self.risk_pct = config.RISK_PER_TRADE_PCT
        self.trade_capital = config.TRADE_CAPITAL   # 0 = use full balance
        self.market = {}                 # symbol -> latest quote/mini-analysis
        self.last_analysis = {}          # symbol -> latest full council verdict
        self.signals = {}                # symbol -> scanned trade setup awaiting YOUR click
        self.signals_scanned = 0         # total setups found since start
        self.journal = []                # full closed-trade journal (persisted)
        self.logs = []
        self.commands = []               # queue for MT5 / TradingView executors
        self.lock = threading.RLock()
        self.running = False
        self.scan_idx = 0
        self.chronos_bootstrapping = False
        self.live_lessons = 0
        self.activity = []               # live "what am I doing right now" feed
        self.counters = {"price_ticks": 0, "council_runs": 0, "news_refreshes": 0,
                         "patterns_seen": 0, "llm_calls": 0, "skipped_closed": 0}
        self.interval = "5m"             # selected analysis timeframe
        # ---- ASSET SELECTION: only ticked assets get analyzed/tracked ----
        # empty set = track everything. Persisted to data_store/selection.json
        self.selected = self._load_selection()
        # ---- AUTO accuracy gate: council total confidence must be >= this
        # (with LLM votes included) for the bot to place a trade itself
        self.auto_min_conf = float(os.getenv("AUTO_MIN_CONFIDENCE", "75"))
        self.final_setup = None          # the ONE best trade setup right now
        self.symbol_cooldown = {}        # symbol -> ts until which no re-entry
        self.confirm_count = {}          # symbol -> (side, consecutive confirmations)
        self.pending_orders = {}         # symbol -> pullback limit order dict
        self.loss_streak = 0             # consecutive losses (risk throttle)
        self.day_pnl = 0.0               # realized PnL today
        self.week_pnl = 0.0              # realized PnL this week
        self.day_stamp = time.strftime("%Y-%m-%d")
        self.week_stamp = time.strftime("%G-W%V")
        self.save_error = ""             # shown in the dashboard when saving fails
        self.pipeline = Pipeline(self)
        self._load()

    SELECTION_PATH = config.DATA_DIR / "selection.json"

    def _load_selection(self):
        try:
            data = json.loads(self.SELECTION_PATH.read_text(encoding="utf-8"))
            return set(data.get("selected", []))
        except Exception:
            return set()

    def set_selection(self, symbols):
        """Set which assets to analyze. Empty list = ALL assets."""
        valid = {a["symbol"] for a in config.WATCHLIST}
        sel = {s for s in symbols if s in valid}
        with self.lock:
            self.selected = sel
            # retire signals for now-unselected assets
            for sym, sig in list(self.signals.items()):
                if sel and sym not in sel and sig["status"] == "waiting":
                    sig["status"] = "expired"
            self.final_setup = None
        try:
            _write_json(self.SELECTION_PATH, {"selected": sorted(sel)})
        except Exception:
            pass
        if sel:
            self.log(f"Asset selection: tracking ONLY {len(sel)} assets: "
                     f"{', '.join(sorted(sel)[:10])}"
                     + ("..." if len(sel) > 10 else "")
                     + " - all others ignored (saves tokens/CPU)")
            self.act("analyze", f"selection changed: analyzing only "
                     f"{len(sel)} ticked assets")
        else:
            self.log("Asset selection cleared: tracking ALL assets")
        return sorted(sel)

    def is_selected(self, symbol):
        """True if this asset should be analyzed (empty selection = all)."""
        return not self.selected or symbol in self.selected

    def set_interval(self, interval):
        from . import feeds
        if interval not in feeds.VALID_INTERVALS:
            return False
        if interval != self.interval:
            self.interval = interval
            with self.lock:
                # timeframe changed -> stale signals/analysis no longer valid
                for s in self.signals.values():
                    if s["status"] == "waiting":
                        s["status"] = "expired"
                self.final_setup = None
            self.update_settings()          # remember it for the next start
            self.log(f"Timeframe switched to {interval} - re-analyzing all markets "
                     "on this timeframe only")
            self.act("analyze", f"timeframe set to {interval}: all analysis, signals "
                     "and TP/SL now computed on {0} candles".format(interval))
        return True

    @property
    def follow(self):
        """The candles that prices and open trades are followed on."""
        return marketdata.FOLLOW.get(self.interval, self.interval)

    def act(self, kind, msg):
        """Record a live activity event (the bot narrating what it's doing)."""
        with self.lock:
            self.activity.append({"ts": time.time(), "kind": kind, "msg": msg})
            self.activity = self.activity[-250:]

    # -------------------------------------------------------------- #
    def log(self, msg):
        with self.lock:
            self.logs.append({"ts": time.time(), "msg": msg})
            self.logs = self.logs[-400:]
        print(f"[chronos-trader] {msg}", flush=True)

    def _load(self):
        for path in (STATE_PATH, JOURNAL_PATH):
            if not path.exists():
                continue
            try:
                d = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError) as e:
                # keep the damaged file for repair instead of overwriting it
                keep = path.with_suffix(f".damaged-{int(time.time())}.json")
                path.replace(keep)
                self.log(f"{path.name} could not be read ({type(e).__name__}); "
                         f"kept as {keep.name}")
                continue
            if path == JOURNAL_PATH:
                self.journal = d
                continue
            self.broker.balance = d.get("balance", self.broker.balance)
            self.broker.history = d.get("history", [])
            self.loss_streak = d.get("loss_streak", 0)
            self.symbol_cooldown = d.get("cooldown", {})
            self.day_stamp = d.get("day_stamp", self.day_stamp)
            self.day_pnl = d.get("day_pnl", 0.0)
            self.week_stamp = d.get("week_stamp", self.week_stamp)
            self.week_pnl = d.get("week_pnl", 0.0)
        self.broker.positions = self.pipeline.store.load_positions()
        self.broker.refresh()
        self.roll_day()
        from . import feeds
        for k, v in (self.pipeline.store.kv_get("settings") or {}).items():
            if k in ("min_conf", "risk_pct", "trade_capital", "auto_min_conf"):
                setattr(self, k, v)
            elif k == "interval" and v in feeds.VALID_INTERVALS:
                self.interval = v           # Bot TF survives a restart
        data_health.HEALTH.load(self.pipeline.store)
        if self.broker.positions:
            self.log(f"{len(self.broker.positions)} open paper position(s) restored")

    def save(self):
        with self.lock:
            try:
                self.pipeline.store.save_positions(self.broker.positions)
                _write_json(STATE_PATH, {
                    "balance": self.broker.balance,
                    "history": self.broker.history[-200:],
                    "loss_streak": self.loss_streak, "cooldown": self.symbol_cooldown,
                    "day_stamp": self.day_stamp, "day_pnl": self.day_pnl,
                    "week_stamp": self.week_stamp, "week_pnl": self.week_pnl})
                _write_json(JOURNAL_PATH, self.journal[-500:])
                self.save_error = ""
            except Exception as e:
                self.save_error = f"{type(e).__name__}: {e}"
                self.log(f"SAVING FAILED: {self.save_error}")

    def roll_day(self):
        """New day or week: the loss counters start again."""
        with self.lock:
            today, week = time.strftime("%Y-%m-%d"), time.strftime("%G-W%V")
            if today != self.day_stamp:
                self.day_stamp, self.day_pnl = today, 0.0
            if week != self.week_stamp:
                self.week_stamp, self.week_pnl = week, 0.0

    def update_settings(self, **kw):
        """Checked settings. Kept in the database, not in .env."""
        with self.lock:
            for k, v in kw.items():
                setattr(self, k, v)
            self.pipeline.store.kv_set("settings", {
                k: getattr(self, k) for k in
                ("min_conf", "risk_pct", "trade_capital", "auto_min_conf", "interval")})
        self.pipeline.store.event("system", "settings", "changed by user", kw)

    # -------------------------------------------------------------- #
    def start(self):
        if self.running:
            return
        self.running = True
        threading.Thread(target=self._bootstrap_chronos, daemon=True).start()
        threading.Thread(target=self._price_loop, daemon=True).start()
        threading.Thread(target=self._council_loop, daemon=True).start()
        threading.Thread(target=self._news_loop, daemon=True).start()
        self.pipeline.start()
        # HF models (FinBERT sentiment + Chronos-Bolt forecaster) load in the
        # background if installed; the bot runs fine without them
        try:
            from . import hf_models
            hf_models.warmup_async()
            self.log("HF models warming up in background (FinBERT news "
                     "sentiment + Chronos-Bolt forecaster) - install with "
                     "'pip install -r requirements-ai.txt' if missing")
        except Exception:
            pass
        # The order book inside Chronos (MICRO_LIVE=true): feeds setups and the
        # council. Plain recording (MICRO_RECORD) is a separate program, see run.py.
        try:
            from .micro import live as micro_live
            micro_live.start_if_enabled(log=self.log)
        except Exception:
            pass
        self.log("Engine started: live tracking " +
                 f"{len(config.WATCHLIST)} assets across crypto/stocks/forex/futures/indices/funds")

    def _bootstrap_chronos(self):
        if chronos_brain.BRAIN.bootstrap_done and chronos_brain.BRAIN.samples_trained > 200:
            self.log(f"Chronos brain loaded: {chronos_brain.BRAIN.samples_trained} samples, "
                     f"live feedback={chronos_brain.BRAIN.live_feedback}, accuracy={chronos_brain.BRAIN.accuracy}%")
            return
        self.chronos_bootstrapping = True
        self.log("Chronos AUTO-TRAIN: bootstrapping on historical candles of all watchlist assets...")
        n = chronos_brain.BRAIN.bootstrap_train(feeds.get_candles, config.WATCHLIST, log=self.log)
        self.chronos_bootstrapping = False
        ch = self.pipeline.intelligence.challenger
        if n and not ch.samples_trained:         # start both models from the same place
            ch.w, ch.samples_trained = dict(chronos_brain.BRAIN.w), \
                chronos_brain.BRAIN.samples_trained
            ch.save()
        self.log(f"Chronos AUTO-TRAIN complete: learned from {n} historical samples "
                 f"(total {chronos_brain.BRAIN.samples_trained}) + built-in knowledge base")

    # -------------------------------------------------------------- #
    def _news_loop(self):
        while self.running:
            health.BEATS.beat("news")
            try:
                self.act("news", f"scraping {len(news.FEEDS)} news sources "
                         "(Yahoo, CNBC, Bloomberg, NSE, BSE, Investing, Nasdaq, "
                         "MarketWatch, Koyfin, StockAnalysis, ForexFactory...)")
                news.ENGINE.refresh(force=True)
                with self.lock:
                    self.counters["news_refreshes"] += 1
                ok = len(news.ENGINE.sources_ok)
                if ok:
                    self.log(f"News refreshed: {len(news.ENGINE.headlines)} headlines "
                             f"from {ok} sources")
                    self.act("news", f"got {len(news.ENGINE.headlines)} headlines "
                             f"from {ok}/{len(news.FEEDS)+1} sources")
                else:
                    self.act("news", "all news sources unreachable from this network "
                             "- sentiment neutral until they respond")
            except Exception as e:
                self.log(f"news error: {e}")
            time.sleep(config.PERF["news_every"])

    def _price_loop(self):
        """Fast loop: track every asset's live price + manage open positions."""
        cycle = 0
        while self.running:
            health.BEATS.beat("prices")
            cycle, started = cycle + 1, time.monotonic()
            fetched = 0
            for asset in config.WATCHLIST:
                try:
                    if not self.is_selected(asset["symbol"]):
                        # unselected: no fetch, no analysis - zero cost
                        with self.lock:
                            q = self.market.get(asset["symbol"])
                            if not q or q.get("source") != "-":
                                self.market[asset["symbol"]] = {
                                    "symbol": asset["symbol"], "name": asset["name"],
                                    "type": asset["type"], "price": None,
                                    "change_pct": 0.0, "tick": "down",
                                    "source": "-", "ts": time.time(),
                                    "market_open": None, "venue": "",
                                    "session": "not selected", "unselected": True,
                                }
                        continue
                    mh = market_hours.market_status(asset)
                    if not mh["open"]:
                        # CLOSED market: do NOT fetch/scan - keep last known quote
                        with self.lock:
                            q = self.market.get(asset["symbol"])
                            if q:
                                q["market_open"] = False
                                q["session"] = mh["session"]
                            else:
                                self.market[asset["symbol"]] = {
                                    "symbol": asset["symbol"], "name": asset["name"],
                                    "type": asset["type"], "price": None,
                                    "change_pct": 0.0, "tick": "down",
                                    "source": "-", "ts": time.time(),
                                    "market_open": False, "venue": mh["venue"],
                                    "session": mh["session"],
                                }
                        continue
                    candles, source = feeds.get_candles(asset, self.follow, 60)
                    fetched += 1
                    price = candles[-1]["c"]
                    prev = candles[-2]["c"] if len(candles) > 1 else price
                    day_open = candles[0]["c"]
                    with self.lock:
                        self.counters["price_ticks"] += 1
                        self.market[asset["symbol"]] = {
                            "symbol": asset["symbol"], "name": asset["name"],
                            "type": asset["type"], "price": price,
                            "change_pct": round((price / day_open - 1) * 100, 3),
                            "tick": "up" if price >= prev else "down",
                            "source": source, "ts": time.time(),
                            "candle_ts": candles[-1]["t"],
                            "simulated": source not in marketdata.REAL_SOURCES,
                            "market_open": mh["open"], "venue": mh["venue"],
                            "session": mh["session"],
                        }
                    if source not in marketdata.REAL_SOURCES:
                        # made-up prices must never touch a position or an order
                        if any(p["symbol"] == asset["symbol"]
                               for p in self.broker.positions.values()):
                            self.pipeline.alerts.ring(
                                "data", f"{asset['symbol']}:{int(time.time() // 3600)}",
                                f"{asset['symbol']} has no real prices right now; its "
                                "stop cannot be checked", "critical", asset["symbol"])
                    elif mh["open"]:
                        self._manage_positions(asset["symbol"], price, candles)
                        self._follow_mt5(asset["symbol"], price)
                        self._check_pending_order(asset["symbol"], price)
                except Exception as e:
                    self.log(f"price loop error {asset['symbol']}: {e}")
            with self.lock:
                self.broker.refresh()
            if cycle % 3 == 1:
                open_n = sum(1 for m in self.market.values() if m.get("market_open"))
                self.act("track", f"tick cycle #{cycle}: fetched {fetched} OPEN-market "
                         f"prices ({open_n}/{len(config.WATCHLIST)} markets open, "
                         f"closed markets not scanned), managing "
                         f"{len(self.broker.positions)} positions")
            try:
                data_health.HEALTH.save(self.pipeline.store)
            except Exception as e:
                self.log(f"data health not saved: {type(e).__name__}")
            rest = config.PERF["price_sleep"]
            time.sleep(net.pause(rest, 5 * rest, started))      # eco: once a minute

    def _manage_positions(self, symbol, price, candles):
        """Apply the shared exit rules (core/exits.py) to every candle since the
        last look, so a stop touched between two looks is not missed."""
        from . import indicators as ind
        step, long = marketdata.STEP[self.follow], None
        if self.follow != self.interval and any(
                p["symbol"] == symbol for p in list(self.broker.positions.values())):
            long = marketdata.load(asset_of(symbol), self.interval)
        with self.lock:
            self.broker.mark(symbol, price)
            # the trailing distance and "setup broken" belong to the long candles;
            # without good ones the stop stays where it is
            atr = (ind.atr(long.bars) if long.ok else None) if long \
                else ind.atr(candles) or price * 0.005
            changed = False
            for p in [p for p in self.broker.positions.values() if p["symbol"] == symbol]:
                old_sl = p["sl"]
                changed = True
                for hi, lo, close, first, done, t in self._unseen(p, price, candles, step):
                    fills = exits.step(p, hi, lo, close, atr, t, first, done and not long)
                    if self._fill(p, fills):
                        break
                else:
                    if long and long.ok and self._broken(p, long, price):
                        continue
                    if p["sl"] != old_sl and not p.pop("_told", False):
                        self.pipeline.on_moved(p, f"trail {p['sl']:.6g}", p["sl"])
                    self._council_exit(p, price)
            if changed:
                self.pipeline.store.save_positions(self.broker.positions)

    def _follow_mt5(self, symbol, price):
        """The part of the exit rules that needs candles, for automatic MT5 trades.
        The rest runs on the broker's own price (core/gateway.py, _mt5_follow)."""
        from . import indicators as ind
        g = self.pipeline.gateway
        for o in g.mt5_followed(symbol):
            snap = marketdata.load(asset_of(symbol), o["interval"])
            if not snap.ok:
                continue
            p = o["track"] | {"symbol": symbol}
            why = "Setup invalidated" if self._is_broken(p, snap) else \
                "Early exit (council flipped)" if self._council_against(p, price) else ""
            g.mt5_note(o["id"], ind.atr(snap.bars), why)

    @staticmethod
    def _is_broken(p, long):
        """A long candle that ended after the entry closed beyond the level that
        carried the setup."""
        inv, d = (p.get("plan") or {}).get("invalidation"), 1 if p["side"] == "BUY" else -1
        return bool(inv) and long.bar_close > p.get("opened", 0) \
            and (long.bars[-1]["c"] - inv) * d < 0

    def _broken(self, p, long, price):
        if not self._is_broken(p, long):
            return False
        return self._fill(p, [{"price": price, "fraction": 1.0, "final": True,
                               "reason": "Setup invalidated"}])

    def _unseen(self, p, price, candles, step):
        """(high, low, close, open, completed, time) for the part of each candle
        this position has not been checked against yet."""
        now, w, out = time.time(), p.get("watch") or {}, []
        last = candles[-1]
        if w.get("iv") == step:
            for c in candles:
                newest, done = c is last, c["t"] + step <= now
                close = price if newest else c["c"]
                if c["t"] == w["t"]:
                    # only what is NEW beyond the last look counts
                    hi = c["h"] if c["h"] > w["h"] else max(close, price if newest else close)
                    lo = c["l"] if c["l"] < w["l"] else min(close, price if newest else close)
                    out.append((hi, lo, close, None, done, min(now, c["t"] + step)))
                elif c["t"] > w["t"]:
                    out.append((c["h"], c["l"], close, c["o"], done,
                                min(now, c["t"] + step)))
        else:
            # first look (or a new timeframe): this candle began before us
            out.append((price, price, price, None, False, now))
        p["watch"] = {"t": last["t"], "h": last["h"], "l": last["l"], "iv": step}
        return out

    def _fill(self, p, fills):
        """Execute fills from the exit rules. True when the position is gone."""
        spec = spec_for(asset_of(p["symbol"]))
        for f in fills:
            limit = f["reason"] in ("TP hit", "ladder-1", "ladder-2")
            px = f["price"] if limit else spec.fill_price(f["price"], p["side"] == "SELL")
            qty = p["qty"] * f["fraction"]
            fee = spec.commission(px, qty) * p.get("fx", 1.0)
            if f["final"]:
                self._close_and_learn(p["id"], px, f["reason"], fee)
                return True
            banked = self.broker.partial_close(p["id"], px, f["fraction"], fee)
            p["_told"] = True
            self.log(f"{p['symbol']} {p['side']} {f['reason'].upper()}: banked "
                     f"{banked:+.2f}, stop now {p['sl']:.6g}")
            self.pipeline.on_moved(p, f["reason"], p["sl"])
        return False

    def _council_against(self, p, price):
        """Has the council turned strongly against a losing trade? The council may
        close a trade; it can never open one alone."""
        d = 1 if p["side"] == "BUY" else -1
        move = (price - p["entry"]) * d
        an = self.last_analysis.get(p["symbol"])
        if not an or time.time() - an["ts"] >= 240 or not (an.get("data") or {}).get("ok"):
            return False
        v = an["verdict"]
        opposite = (v["direction"] == "DOWN") == (d == 1)
        return opposite and v["confidence"] >= 55 \
            and move <= -0.25 * abs(p["entry"] - p["initial_sl"])

    def _council_exit(self, p, price):
        if self._council_against(p, price):
            self._fill(p, [{"price": price, "fraction": 1.0, "final": True,
                            "reason": "Early exit (council flipped)"}])

    def _close_and_learn(self, pid, price, reason, fee=0.0):
        with self.lock:
            p = self.broker.close(pid, price, reason, fee)
            if not p:
                return None
            self.roll_day()
            self.day_pnl += p["pnl"]
            self.week_pnl += p["pnl"]
            if p["pnl"] < 0:
                self.loss_streak += 1
                # do NOT re-enter this symbol for 45 min after a loss
                self.symbol_cooldown[p["symbol"]] = time.time() + 45 * 60
                self.act("skip", f"{p['symbol']} on 45min cooldown after loss "
                         f"(streak {self.loss_streak})")
            elif p["pnl"] > 0:
                self.loss_streak = 0
            self.log(f"CLOSED {p['symbol']} {p['side']} @ {price:.5g} | {reason} | "
                     f"PnL {p['pnl']:+.2f} | balance {self.broker.balance:.2f}")
            self.act("trade", f"CLOSED {p['symbol']} {p['side']}: {reason}, "
                     f"PnL {p['pnl']:+.2f} -> journaled")
            self._journal_trade(p, price, reason)
            self.save()
        self.pipeline.on_closed(p, reason)
        return p

    def _journal_trade(self, p, exit_price, reason):
        """Write the complete story of a closed trade into the journal."""
        meta = p.get("meta", {})
        r_multiple = p.get("r_multiple")       # the whole trade, partials and costs in
        held = p["closed"] - p["opened"]
        outcome = "WIN" if p["pnl"] > 0 else ("LOSS" if p["pnl"] < 0 else "FLAT")
        why_closed = {
            "TP hit": "Price reached the take-profit target",
            "SL hit": "Price hit the stop-loss - setup failed",
            "Breakeven stop hit": "Trade went 1R in profit, stop moved to entry, "
                                  "then price came back - closed at ~breakeven",
            "manual close": "You closed it manually from the dashboard",
            "Early exit (council flipped)": "The AI council flipped strongly "
                "against this trade while it was losing - cut at ~-0.3R instead "
                "of donating the full -1R",
            "Partial TP + stop": "Part of the profit was banked, then price came "
                "back to the raised stop",
            "Setup invalidated": "A candle closed beyond the level the setup "
                "depended on, before the stop was reached",
            "Session close": "Closed before the market shut, so nothing is held "
                "overnight",
            "Time limit": "The longest holding time you set was reached",
        }.get(reason, reason)
        entry = {
            "id": p["id"],
            "signal_id": meta.get("signal_id"),
            "symbol": p["symbol"], "side": p["side"],
            "outcome": outcome, "pnl": round(p["pnl"], 2),
            "r_multiple": r_multiple,
            "entry_price": round(p["entry"], 6),
            "exit_price": round(exit_price, 6),
            "tp": round(p["tp"], 6), "sl": round(p["sl"], 6),
            "initial_sl": round(p["initial_sl"], 6),
            "sl_moved_to_breakeven": p.get("be_moved", False),
            "qty": round(p.get("initial_qty", p["qty"]), 6),
            "costs": round(p.get("fees", 0.0), 4),
            "strategy": meta.get("strategy") or "council",
            "trace_id": meta.get("trace_id"), "order_id": meta.get("order_id"),
            "close_reason": reason,
            "close_explanation": why_closed,
            "opened_at": p["opened"], "closed_at": p["closed"],
            "held_seconds": int(held),
            "held_human": f"{int(held//3600)}h {int(held%3600//60)}m" if held >= 3600
                          else f"{int(held//60)}m {int(held%60)}s",
            "placed_by": meta.get("placed_by", "auto"),
            "regime_at_entry": meta.get("regime"),
            "size_mult_used": meta.get("size_mult_used"),
            "confidence_at_entry": meta.get("confidence"),
            "council_score_at_entry": meta.get("score"),
            "member_votes_at_entry": meta.get("members"),
            "why_entered": meta.get("reasons", []),
        }
        with self.lock:
            self.journal.append(entry)
            self.journal = self.journal[-500:]
        # persist to SQLite trade memory (scalable analytics + training data)
        try:
            from . import memory
            entry2 = dict(entry)
            entry2["asset_type"] = meta.get("asset_type", "")
            entry2["interval"] = meta.get("interval") or self.interval
            memory.record_trade(entry2, source="live")
        except Exception as e:
            self.log(f"trade memory error: {type(e).__name__}: {e}")

    # -------------------------------------------------------------- #
    def _council_loop(self):
        """Slow loop: run full AI-council analysis asset-by-asset, auto trade."""
        time.sleep(8)
        while self.running:
            health.BEATS.beat("council")
            asset = config.WATCHLIST[self.scan_idx % len(config.WATCHLIST)]
            self.scan_idx += 1
            try:
                if not self.is_selected(asset["symbol"]):
                    time.sleep(0.05)   # avoid busy-spin over unselected assets
                    continue           # unselected: never analyzed, zero tokens
                # market timing check: skip analysis when the market is CLOSED
                mh = market_hours.market_status(asset)
                if not mh["open"]:
                    with self.lock:
                        self.counters["skipped_closed"] += 1
                        # retire any waiting signal on a closed market
                        sig = self.signals.get(asset["symbol"])
                        if sig and sig["status"] == "waiting":
                            sig["status"] = "expired"
                    # throttled narration (avoid spamming with ~90 assets)
                    if self.counters["skipped_closed"] % 25 == 1:
                        self.act("skip", f"{asset['symbol']} and other CLOSED markets "
                                 "skipped - scanning OPEN markets only")
                    continue
                self.act("analyze", f"{asset['symbol']} [{self.interval}]: running AI "
                         "council (indicators + 8 strategies + patterns + news + Chronos)")
                verdict = council.analyze(asset, use_llms=False, interval=self.interval)
                # the online AIs allow few requests, so the scanner only asks
                # them about markets that are close to an automatic paper trade
                if (llm.configured() and verdict["data"]["ok"] and
                        verdict["verdict"]["confidence"] >= self.auto_min_conf - 15):
                    verdict = council.analyze(asset, use_llms="auto", interval=self.interval)
                asked = sum(1 for k in llm.MODELS
                            if "model" in (verdict["members"].get(k) or {}).get("detail", {})
                            and not verdict["members"][k]["detail"]["reused"])
                with self.lock:
                    self.counters["council_runs"] += 1
                    self.counters["llm_calls"] += asked
                    pats = verdict["members"].get("patterns", {}).get("detail", {})
                    self.counters["patterns_seen"] += len(pats.get("found", []))
                    self.last_analysis[asset["symbol"]] = verdict
                v = verdict["verdict"]
                self.log(f"Council {asset['symbol']} [{self.interval}]: {v['direction']} "
                         f"score={v['score']} conf={v['confidence']}")
                self.pipeline.intelligence.record(verdict)
                self._maybe_signal(asset, verdict)
                self._update_final_setup()
                time.sleep(config.PERF["council_sleep"])
            except Exception as e:
                self.log(f"council error {asset['symbol']}: {e}")
                time.sleep(1)

    def _maybe_signal(self, asset, verdict):
        """Council found a setup -> publish it as a clickable SIGNAL.
        If auto_trade is ON it is also placed immediately."""
        v = verdict["verdict"]
        sym = asset["symbol"]
        data = verdict.get("data") or {}
        if not data.get("ok"):
            with self.lock:
                self.signals.pop(sym, None)
            self.act("skip", f"{sym}: no signal, the data is not good enough "
                     f"({'; '.join(data.get('problems') or ['unknown'])[:120]})")
            return
        if v["confidence"] < self.min_conf:
            with self.lock:
                # confidence dropped below threshold -> retire stale signal
                if sym in self.signals and self.signals[sym]["status"] == "waiting":
                    if v["confidence"] < self.min_conf * 0.7:
                        self.signals.pop(sym, None)
            return
        plan = verdict["plan"]
        side = "BUY" if v["direction"] == "UP" else "SELL"
        top_reasons = self._signal_reasons(verdict)
        with self.lock:
            existing = self.signals.get(sym)
            fresh = (existing is None or existing["status"] != "waiting"
                     or existing["side"] != side)
            self.signals[sym] = {
                "id": uuid.uuid4().hex[:8] if fresh else existing["id"],
                "symbol": sym, "name": asset["name"], "type": asset["type"],
                "side": side, "entry": plan["entry"], "tp": plan["tp"],
                "sl": plan["sl"], "rr": plan.get("rr"), "tp_source": plan.get("tp_source"),
                "confidence": v["confidence"], "score": v["score"],
                "regime": v.get("regime"), "interval": verdict["interval"],
                "bar_close": data.get("bar_close"), "source": verdict["data_source"],
                "reasons": top_reasons,
                "members": {k: m["score"] for k, m in verdict["members"].items()},
                "features": verdict.get("features"),
                "ts": time.time() if fresh else existing["ts"],
                "updated": time.time(),
                "expires": time.time() + config.SIGNAL_TTL_SEC,
                "status": "waiting",           # waiting -> placed / expired
            }
            if fresh:
                self.signals_scanned += 1
            sig = copy.deepcopy(self.signals[sym])
        if fresh:
            self.log(f"SIGNAL #{self.signals_scanned} scanned: {side} {sym} "
                     f"@ {plan['entry']:.6g} TP={plan['tp']:.6g} SL={plan['sl']:.6g} "
                     f"(conf {v['confidence']}%) - waiting for your click"
                     + (" [auto_trade ON -> placing]" if self.auto_trade else ""))
            self.act("signal", f"TRADE FOUND: {side} {sym} conf {v['confidence']}% "
                     f"entry {plan['entry']:.6g} TP {plan['tp']:.6g} SL {plan['sl']:.6g}"
                     + ("" if self.auto_trade else " - waiting for YOUR click"))
        cand = self.pipeline.from_council(sig, sig["bar_close"], sig["source"])
        with self.lock:
            self.signals[sym]["candidate_id"] = cand.id
        # persistence tracking: same-direction signal on consecutive scans?
        prev_side, streak = self.confirm_count.get(sym, (None, 0))
        streak = streak + 1 if prev_side == side else 1
        self.confirm_count[sym] = (side, streak)

        if self.auto_trade:
            # AUTO trades demand the FULL accuracy check:
            #   1. HTF alignment (with the higher timeframe trend)
            #   2. 2 consecutive confirmation scans (no one-scan flickers)
            #   3. FULL-COUNCIL ACCURACY >= auto_min_conf (default 75%):
            #      the scan has already asked the online AIs (llm.py) about a
            #      market this strong, if keys are set and requests are left.
            # Manual clicks can still take any deck signal.
            htf = v.get("htf") or {}
            if htf.get("bias") and not htf.get("aligned"):
                if fresh:
                    self.act("skip", f"{sym}: AUTO skipped - counter-trend vs "
                             f"{htf.get('tf')} (you can still place it manually)")
            elif streak < 2:
                self.act("skip", f"{sym}: waiting for confirmation scan "
                         f"({streak}/2) before AUTO entry")
            elif v["confidence"] < self.auto_min_conf - 15 :
                if fresh:
                    self.act("skip", f"{sym}: {v['confidence']:.0f}% - far below "
                             f"the {self.auto_min_conf:.0f}% accuracy gate")
            else:
                fv = v
                llm_votes = {k: (verdict["members"].get(k) or {}).get("score")
                             for k in llm.MODELS}
                gate_ok = False
                if fv["confidence"] < self.auto_min_conf:
                    self.act("skip", f"{sym}: total accuracy {fv['confidence']:.0f}% "
                             f"< {self.auto_min_conf:.0f}% gate "
                             f"({', '.join(f'{k}={x}' for k, x in llm_votes.items())}) "
                             "- signal stays in deck for manual")
                else:
                    self.act("signal", f"{sym}: ACCURACY GATE PASSED "
                             f"{fv['confidence']:.0f}% >= {self.auto_min_conf:.0f}% "
                             f"(council says "
                             f"{fv['direction']})")
                    # refresh signal plan with the full verdict
                    with self.lock:
                        s2 = self.signals.get(sym)
                        if s2 and s2["status"] == "waiting":
                            s2["confidence"] = fv["confidence"]
                            s2["members"] = {k: m["score"] for k, m
                                             in verdict["members"].items()}
                    plan = verdict["plan"]
                    gate_ok = True
                if gate_ok:
                    # PULLBACK ENTRY: instead of chasing at market, queue a
                    # limit order at a 0.35*ATR retracement. Better entry =
                    # SL further from noise + TP closer = both rates improve.
                    atr_p = abs(plan["entry"] - plan["sl"]) / 2.2
                    pull = 0.35 * atr_p
                    limit_px = plan["entry"] - pull if side == "BUY" \
                        else plan["entry"] + pull
                    with self.lock:
                        self.pending_orders[sym] = {
                            "symbol": sym, "side": side, "limit": limit_px,
                            "created": time.time(),
                            "expires": time.time() + 600,
                            "signal_id": self.signals[sym]["id"],
                        }
                    self.act("signal", f"{sym}: pullback limit {side} @ "
                             f"{limit_px:.6g} queued (entry improves by "
                             f"{pull:.6g}); fills if price retraces within "
                             "10min, else market entry")

    def _check_pending_order(self, symbol, price):
        """Fill pullback limit orders; on expiry take market entry if the
        signal is still valid."""
        with self.lock:
            po = self.pending_orders.get(symbol)
        if not po:
            return
        filled = (price <= po["limit"]) if po["side"] == "BUY" \
            else (price >= po["limit"])
        expired = time.time() > po["expires"]
        if not filled and not expired:
            return
        with self.lock:
            self.pending_orders.pop(symbol, None)
            sig = self.signals.get(symbol)
            if not sig or sig["status"] != "waiting" or sig["id"] != po["signal_id"]:
                return   # signal gone/placed/changed - drop the pending order
        if filled:
            self.act("trade", f"{symbol}: pullback limit FILLED @ {price:.6g} "
                     "- better entry than chasing")
            self.place_trade(symbol, source="auto")
        elif expired:
            # no pullback came: enter only if price is still near the plan
            # (the gateway refuses once it has run more than 0.35R away)
            self.act("trade", f"{symbol}: no pullback in 10min, trying a market entry")
            self.place_trade(symbol, source="auto")

    def _update_final_setup(self):
        """
        After collecting scores from EVERYTHING (indicators, strategies,
        patterns, news, Chronos, Gemini, Groq) across all OPEN markets,
        generate ONE final trade setup - the single best BUY or SELL
        right now on the selected timeframe, with its TP and SL.
        """
        with self.lock:
            waiting = [s for s in self.signals.values() if s["status"] == "waiting"]
            if not waiting:
                # fall back to the strongest fresh analysis even below threshold
                fresh = [a for a in self.last_analysis.values()
                         if time.time() - a["ts"] < 300
                         and a.get("interval") == self.interval]
                if not fresh:
                    self.final_setup = None
                    return
                best_a = max(fresh, key=lambda a: a["verdict"]["confidence"])
                v = best_a["verdict"]
                p = best_a["plan"]
                self.final_setup = {
                    "grade": "WATCH",       # not strong enough to arm
                    "symbol": best_a["symbol"], "name": best_a["name"],
                    "side": "BUY" if v["direction"] == "UP" else "SELL",
                    "confidence": v["confidence"], "score": v["score"],
                    "entry": p["entry"], "tp": p["tp"], "sl": p["sl"],
                    "rr": p["rr"], "tp_source": p.get("tp_source"),
                    "interval": self.interval,
                    "members": {k: m["score"] for k, m in best_a["members"].items()},
                    "reasons": self._signal_reasons(best_a),
                    "ts": time.time(),
                }
                return
            best = max(waiting, key=lambda s: s["confidence"])
            prev = self.final_setup
            self.final_setup = {
                "grade": "READY",           # armed - one click places it
                "symbol": best["symbol"], "name": best.get("name", best["symbol"]),
                "side": best["side"], "confidence": best["confidence"],
                "score": best["score"], "entry": best["entry"], "tp": best["tp"],
                "sl": best["sl"], "rr": best.get("rr"),
                "tp_source": best.get("tp_source"), "interval": self.interval,
                "members": best.get("members"), "reasons": best.get("reasons"),
                "signal_id": best["id"], "ts": time.time(),
            }
            announce = (not prev or prev.get("signal_id") != best["id"])
        if announce:
            self.act("signal", f"FINAL SETUP [{self.interval}]: {best['side']} "
                     f"{best['symbol']} conf {best['confidence']:.0f}% - "
                     f"entry {best['entry']:.6g} TP {best['tp']:.6g} "
                     f"SL {best['sl']:.6g}")

    @staticmethod
    def _signal_reasons(verdict):
        """Human-readable 'why this trade' bullets from council members."""
        reasons = []
        m = verdict.get("members", {})
        v = verdict["verdict"]
        d = v["direction"]
        htf = v.get("htf") or {}
        if htf.get("bias"):
            if htf.get("aligned"):
                reasons.append(f"HTF {htf['tf']} trend CONFIRMS {d} "
                               f"(strength {htf.get('strength', 0):.1f})")
            else:
                reasons.append(f"⚠ counter-trend vs {htf['tf']} - reduced confidence")
        for name in ("chronos", *llm.MODELS, "patterns", "strategies",
                     "indicators", "news"):
            mem = m.get(name)
            if not mem or mem.get("score") is None:
                continue
            sc = mem["score"]
            agrees = (sc > 0) == (d == "UP")
            det = mem.get("detail") or {}
            if name in llm.MODELS and det.get("reason"):
                reasons.append(f"{name.title()}: {det['reason'][:110]}")
            elif name == "patterns" and det.get("found"):
                top = det["found"][0]
                reasons.append(f"Pattern: {top['name']} ({top['dir']}, {top['score']:+.0f})")
            elif name == "chronos":
                reasons.append(f"Chronos ML: {'agrees' if agrees else 'disagrees'} "
                               f"({sc:+.0f}, prob_up {det.get('prob_up', '?')})")
            elif name == "news" and det.get("titles"):
                reasons.append(f"News: {det['titles'][0][:100]}")
            elif name in ("strategies", "indicators"):
                reasons.append(f"{name.title()}: {sc:+.0f}")
        return reasons[:6]

    # -------------------------------------------------------------- #
    def place_trade(self, symbol, source="manual"):
        """Prepare the signal for `symbol` as an order ticket.

        manual: returns {"ok": True, "needs_approval": True, "ticket": ...}; the
        trade happens when that exact ticket is approved.
        auto:   paper only, approved by the auto-paper policy.
        """
        with self.lock:
            sig = copy.deepcopy(self.signals.get(symbol))
        if not sig or sig["status"] != "waiting":
            return {"ok": False, "error": "no waiting signal for this symbol"}
        if time.time() > sig["expires"]:
            with self.lock:
                self.signals[symbol]["status"] = "expired"
            return {"ok": False, "error": "signal expired - wait for a fresh scan"}
        meta = {"confidence": sig["confidence"], "score": sig["score"],
                "members": sig.get("members"), "reasons": sig.get("reasons"),
                "signal_id": sig["id"], "signal_ts": sig["ts"]}
        pipe = self.pipeline
        cand = pipe.candidate(sig.get("candidate_id") or "")
        if not cand:
            return {"ok": False, "error": "this signal has no candidate yet"}
        if source == "auto":
            if not self.auto_trade:
                return {"ok": False, "error": "auto trading is off"}
            return pipe.auto(cand, meta)
        try:
            t = pipe.prepare(cand.id, source=source, meta=meta)
        except Exception as e:
            return {"ok": False, "error": str(e)}
        if t["state"] != "awaiting_approval":
            return {"ok": False, "error": t.get("reason") or t["state"], "ticket": t}
        return {"ok": True, "needs_approval": True, "ticket": t}

    # -------------------------------------------------------------- #
    def manual_close(self, pid):
        """Closing is always allowed: no entry limit applies to an exit."""
        p = self.broker.positions.get(pid)
        if not p:
            return None
        candles, source = feeds.get_candles(asset_of(p["symbol"]), self.follow, 60)
        with self.lock:
            p = self.broker.positions.get(pid)
            if not p:
                return None
            # a real price now, else the last real one we saw
            price = candles[-1]["c"] if source in marketdata.REAL_SOURCES \
                else p.get("last") or p["entry"]
            self._fill(p, [{"price": price, "fraction": 1.0, "final": True,
                            "reason": "manual close"}])
        return True

    def pending_commands(self):
        """Orders for the MT5 bridge: only ones you approved for MT5."""
        return self.pipeline.gateway.mt5_commands()

    def get_signals(self):
        """All scanned setups: waiting (clickable), placed, expired."""
        now = time.time()
        with self.lock:
            for s in self.signals.values():
                if s["status"] == "waiting" and now > s["expires"]:
                    s["status"] = "expired"
            sigs = sorted((copy.deepcopy(s) for s in self.signals.values()),
                          key=lambda s: (-abs(s["confidence"]), s["symbol"]))
            return {"signals": sigs, "total_scanned": self.signals_scanned,
                    "auto_trade": self.auto_trade}

    def get_journal(self, limit=100):
        with self.lock:
            entries = copy.deepcopy(self.journal[-limit:][::-1])
            wins = [j for j in self.journal if j["outcome"] == "WIN"]
            losses = [j for j in self.journal if j["outcome"] == "LOSS"]
            stats = {
                "total": len(self.journal),
                "wins": len(wins), "losses": len(losses),
                "win_rate": round(100 * len(wins) / len(self.journal), 1)
                            if self.journal else None,
                "total_pnl": round(sum(j["pnl"] for j in self.journal), 2),
                "by_reason": {},
            }
            for j in self.journal:
                stats["by_reason"][j["close_reason"]] = \
                    stats["by_reason"].get(j["close_reason"], 0) + 1
        return {"journal": entries, "stats": stats}

    def get_activity(self):
        with self.lock:
            return {"activity": copy.deepcopy(self.activity[-120:][::-1]),
                    "counters": dict(self.counters),
                    "markets": {s: {"open": m.get("market_open"),
                                    "venue": m.get("venue"),
                                    "session": m.get("session")}
                                for s, m in self.market.items()}}

    def _waiting_predictions(self):
        with self.pipeline.store.db() as c:
            return c.execute("SELECT COUNT(DISTINCT group_id) FROM predictions WHERE "
                             "resolved IS NULL").fetchone()[0]

    def status(self):
        with self.lock:
            waiting = [s for s in self.signals.values() if s["status"] == "waiting"]
            return {
                "running": self.running,
                "interval": self.interval,
                "final_setup": copy.deepcopy(self.final_setup),
                "signals_waiting": len(waiting),
                "signals_scanned": self.signals_scanned,
                "counters": dict(self.counters),
                "auto_trade": self.auto_trade, "auto_account": config.AUTO_ACCOUNT,
                "main": copy.deepcopy(self.pipeline.gateway.main()),
                "mode": "LIVE" if config.live_allowed() else "PAPER",
                "killed": self.pipeline.gateway.killed(),
                "day_pnl": round(self.day_pnl, 2), "week_pnl": round(self.week_pnl, 2),
                "loss_streak": self.loss_streak, "save_error": self.save_error,
                "min_confidence": self.min_conf,
                "risk_pct": self.risk_pct,
                "trade_capital": self.trade_capital,
                "auto_min_conf": self.auto_min_conf,
                "selected_assets": sorted(self.selected),
                "tracking_all": not self.selected,
                "balance": round(self.broker.balance, 2),
                "equity": round(self.broker.equity, 2),
                "open_positions": copy.deepcopy(list(self.broker.positions.values())),
                "closed_trades": copy.deepcopy(self.broker.history[-40:][::-1]),
                "chronos": {
                    "samples_trained": chronos_brain.BRAIN.samples_trained,
                    "live_feedback": chronos_brain.BRAIN.live_feedback,
                    "live_lessons": self.live_lessons,
                    "pending_predictions": self._waiting_predictions(),
                    "accuracy": chronos_brain.BRAIN.accuracy,
                    "bootstrapping": self.chronos_bootstrapping,
                },
                "llm_status": llm.status(),
                "hf_status": _hf_status(),
                "news_sources_ok": news.ENGINE.sources_ok,
                "news_sources_fail": news.ENGINE.sources_fail,
            }


ENGINE = TradingEngine()
