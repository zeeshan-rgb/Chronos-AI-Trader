"""
The pipeline: finds setups, confirms them, prepares tickets, watches
positions and learns from results. It owns the store, the alerts, the gateway
and the council statistics; the trading engine owns prices and the paper
broker.
"""
import threading
import time
from concurrent.futures import ThreadPoolExecutor

from .. import config, council, feeds, india, market_hours, net, news
from . import decline, entry, health, marketdata, scanner, skeptic, timemachine as tm
from .alerts import Alerts
from .contracts import TargetCheck, TradeCandidate, TradePerformance, new_id
from .gateway import AUTO, Gateway, Refused, news_block
from .instruments import asset_of, spec_for
from .intelligence import Intelligence
from .marketdata import STEP
from .store import get_store

ACTIVE = ("potential", "confirmed")
AUTO_MIN_SCORE = 60
FETCHERS = 6            # markets loaded at the same time
ALERT_SCORE = 80        # weaker setups are listed but ring only once confirmed


class Pipeline:
    def __init__(self, engine, store=None):
        self.engine = engine
        self.store = store or get_store()
        self.alerts = Alerts(self.store)
        self.gateway = Gateway(engine, self.store, self.alerts)
        self.intelligence = Intelligence(self.store)
        self.lock = threading.RLock()
        self._target_lock = threading.Lock()
        self.sims = {}                      # running simulations by key
        self.last_scan = {"ts": None, "checked": 0, "skipped": {}, "found": 0}
        self.threads = []
        self.checked_decline = 0.0
        self.alerts.sinks.append(
            lambda a: engine.act("skip" if a["severity"] == "warn" else "signal",
                                 f"ALERT {a['kind']}: {a['message']}"))

    # ------------------------------------------------------------- threads
    def start(self):
        for order in self.gateway.recover():
            self._done(order)
        self.gateway.reconcile()
        for fn, every, pace in ((self.scan_once, 30, 40), (self.watch, 5, 0), (self.learn, 60, 0)):
            t = threading.Thread(target=self._loop, args=(fn, every, pace), daemon=True)
            t.start()
            self.threads.append(t)

    def _loop(self, fn, every, pace=0):
        while self.engine.running:
            error, started = None, time.monotonic()
            try:
                fn()
            except Exception as e:
                error = f"{type(e).__name__}: {e}"
                self.engine.log(f"{fn.__name__} error: {error}")
            health.BEATS.beat(fn.__name__, error)
            time.sleep(net.pause(every, pace, started))

    # ---------------------------------------------------------- candidates
    def active(self):
        with self.store.read() as c:
            rows = c.execute("SELECT body FROM objects WHERE kind='candidate' AND status IN "
                             "('potential','confirmed')").fetchall()
        return [TradeCandidate.model_validate_json(r["body"]) for r in rows]

    def candidate(self, cid):
        body = self.store.get(cid)
        return TradeCandidate(**body) if body and cid.startswith("cand_") else None

    def _save(self, c):
        self.store.put(c, "candidate", c.status, c.symbol)

    def _seen(self, cand):
        """Was there already a setup on this candle? A claim is forgotten after a
        day, but the same week or month is scanned for much longer."""
        with self.store.read() as c:
            return c.execute(
                "SELECT 1 FROM objects WHERE kind='candidate' AND symbol=? AND "
                "json_extract(body,'$.interval')=? AND json_extract(body,'$.direction')=? AND "
                "json_extract(body,'$.strategy')!='council' AND "
                "abs(json_extract(body,'$.bar_time')-?)<1",
                (cand.symbol, cand.interval, cand.direction, cand.bar_time)).fetchone() \
                is not None and cand.strategy != "council"

    def add(self, cand, note=""):
        """Store a new candidate unless the same idea is already being followed."""
        with self.lock:
            for a in self.active():
                if (a.symbol, a.direction, a.interval) == (
                        cand.symbol, cand.direction, cand.interval) \
                        and (a.strategy == "council") == (cand.strategy == "council"):
                    return a, False
            if cand.interval in feeds.LONG and self._seen(cand):
                return cand, False
            if not self.store.claim(f"cand:{cand.symbol}:{cand.interval}:{cand.direction}:"
                                    f"{cand.strategy}:{cand.bar_time:.0f}"):
                return cand, False
            self._save(cand)
        self.store.event(cand.trace_id, "candidate",
                         f"{cand.direction} {cand.symbol} {cand.strategy}: "
                         f"{'; '.join(cand.reasons)[:300]}",
                         {"candidate": cand.id, "score": cand.setup_score,
                          "source": cand.data_source, "note": note})
        if cand.strategy != "council" and cand.setup_score >= ALERT_SCORE:
            self.alerts.ring("candidate", cand.id, f"{cand.symbol}: possible {cand.direction} "
                             f"({cand.strategy.replace('_', ' ')}), not confirmed yet",
                             "info", cand.symbol, cand.trace_id)
        return cand, True

    @staticmethod
    def _load_all(wanted):
        """{(symbol, interval): snapshot}. A few markets at a time: one by one, a
        pass over every market would take longer than a candle."""
        def one(w):
            asset, iv, limit = w
            return (asset["symbol"], iv), marketdata.load(asset, iv, limit)
        unique = list({(a["symbol"], iv): (a, iv, n) for a, iv, n in wanted}.values())
        with ThreadPoolExecutor(FETCHERS) as pool:
            return dict(pool.map(one, unique))

    def scan_once(self):
        """One pass over every selected, open market."""
        e, iv = self.engine, self.engine.interval
        checked, found, skipped = 0, 0, {}
        self.confirm_all()
        todo = []
        for asset in config.WATCHLIST:
            if not e.is_selected(asset["symbol"]):
                continue
            if market_hours.market_status(asset)["open"]:
                todo.append(asset)
            else:
                skipped["market closed"] = skipped.get("market closed", 0) + 1
        if any(india.traded_in_india(a) for a in todo):
            india.refresh(todo)
        snaps = self._load_all((a, iv, 300) for a in todo)
        for asset in todo:
            sym = asset["symbol"]
            snap = snaps[sym, iv]
            if not snap.ok:
                why = snap.problems[0].split(":")[0].split("(")[0].strip()
                skipped[why] = skipped.get(why, 0) + 1
                continue
            checked += 1
            for cand in scanner.scan(asset, snap, self._micro(sym)):
                self._context(asset, cand)
                found += self.add(cand)[1]
        self.last_scan = {"ts": time.time(), "checked": checked, "found": found,
                          "skipped": skipped, "interval": iv}
        return self.last_scan

    @staticmethod
    def _micro(symbol):
        try:
            from ..micro import live
            return live.latest_features(symbol)
        except Exception:
            return None

    def _context(self, asset, cand):
        """News and the council's latest view: shown beside the setup."""
        score, n, titles = news.ENGINE.asset_sentiment(asset["symbol"])
        block = news_block(asset, time.time(), config.RISK_LIMITS["news_blackout_min"])
        cand.india = india.context(asset, cand.direction)
        cand.news = {"sentiment": score, "headlines": n, "top": titles[:2], "event": block}
        an = self.engine.last_analysis.get(asset["symbol"])
        if an and time.time() - an["ts"] < 1800 and an.get("interval") == cand.interval \
                and (an.get("data") or {}).get("ok"):
            v = an["verdict"]
            cand.council = {"direction": v["direction"], "confidence": v["confidence"],
                            "score": v["score"], "ts": an["ts"],
                            "agrees": (v["direction"] == "UP") == (cand.direction == "BUY")}

    def confirm_all(self):
        """Move every candidate along on the newest completed candles."""
        cands, wanted = self.active(), []
        for cand in cands:
            if cand.strategy != "council":
                asset, up = asset_of(cand.symbol), council.HTF_MAP.get(cand.interval)
                wanted.append((asset, cand.interval, 300))
                if up and up != cand.interval:
                    wanted.append((asset, up, 120))
        snaps = self._load_all(wanted)
        for cand in cands:
            if cand.strategy == "council":
                if time.time() >= cand.expires_at:
                    self._settle(cand, "expired", "the council's view is out of date")
                continue
            asset = asset_of(cand.symbol)
            snap, htf = snaps[cand.symbol, cand.interval], None
            h = snaps.get((cand.symbol, council.HTF_MAP.get(cand.interval)))
            if h and h.interval != cand.interval:
                htf = entry.higher_trend(h.bars) if h.ok else None
            plan = entry.evaluate(cand, snap, htf)
            if plan.state == "confirmed" and cand.interval in marketdata.OVERNIGHT \
                    and not marketdata.trading_now(asset, cand.interval):
                # a day, week or month ends when the market is shut: confirm at the next open,
                # on the price of that moment, or no order could follow
                plan.state, plan.reason = "potential", "held; waiting for the market to open"
            self.store.put(plan, "entry", plan.state, cand.symbol, oid=f"entry:{cand.id}")
            if plan.state in ("expired", "invalidated"):
                self._settle(cand, plan.state, plan.reason)
            elif plan.state == "confirmed" and cand.status == "potential":
                self._context(asset, cand)
                self._settle(cand, "confirmed", plan.reason)
                self._confirmed(cand)
            elif plan.state == "potential" and cand.status == "confirmed":
                # conditions slipped: no order may be prepared until they return
                self._settle(cand, "potential", plan.reason)

    def _settle(self, cand, status, why):
        cand.status = status
        self._save(cand)
        self.store.event(cand.trace_id, "entry", f"{status}: {why}", {"candidate": cand.id})
        if status == "confirmed":
            self.alerts.ring("entry_confirmed", f"{cand.id}", f"{cand.symbol} {cand.direction} "
                             f"confirmed ({cand.strategy.replace('_', ' ')})", "warn",
                             cand.symbol, cand.trace_id)
        elif status in ("expired", "invalidated"):
            self.alerts.ring("entry_expired", cand.id, f"{cand.symbol} {cand.direction} "
                             f"{status}: {why}", "info", cand.symbol, cand.trace_id)

    def _confirmed(self, cand):
        threading.Thread(target=self._quiet_sim, args=(cand,), daemon=True).start()
        # only setups on the current Bot TF: ones left over from before a
        # timeframe change wait for you instead
        if self.engine.auto_trade and cand.setup_score >= AUTO_MIN_SCORE \
                and cand.interval == self.engine.interval \
                and cand.council.get("agrees", True) and not cand.news.get("event"):
            self.auto(cand)

    def _quiet_sim(self, cand):
        try:
            self.simulate_plan(cand, runs=2000)
        except Exception as e:
            self.engine.log(f"simulation error {cand.symbol}: {type(e).__name__}: {e}")
        if config.TARGETS != "fixed":
            self.target_for(cand)

    def auto(self, cand, meta=None):
        """Automatic trade with pretend money, through the same ticket and checks:
        on paper, or on the MT5 demo account with AUTO_ACCOUNT=mt5."""
        try:
            t = self.gateway.propose(cand, "auto", config.AUTO_ACCOUNT, meta=meta)
            if t["state"] != "awaiting_approval":
                return {"ok": False, "error": t.get("reason") or t["state"], "ticket": t}
            return self._done(self.gateway.approve(t["id"], t["fingerprint"], AUTO))
        except Refused as e:
            self.engine.act("skip", f"{cand.symbol}: no auto trade - {e}")
            return {"ok": False, "error": str(e)}

    # ----------------------------------------------------- council signals
    def from_council(self, sig, bar_close, source):
        """A council signal as a candidate. The council already judged
        completed candles, so it is confirmed until it expires."""
        reg = (sig.get("regime") or {}).get("name", "RANGING")
        cand = TradeCandidate(
            trace_id=new_id("tr"), symbol=sig["symbol"], asset_type=sig["type"],
            interval=sig["interval"], direction=sig["side"], strategy="council",
            entry=sig["entry"], stop=sig["sl"], targets=[sig["tp"]], level=sig["entry"],
            detected_at=sig["updated"], bar_time=bar_close, expires_at=sig["expires"],
            data_source=source, regime=reg, reasons=sig.get("reasons") or [],
            council={"confidence": sig["confidence"], "score": sig["score"], "agrees": True},
            setup_score=max(0.0, min(100.0, sig["confidence"])), invalidation=sig["sl"],
            status="confirmed")
        with self.lock:
            for a in self.active():
                if a.symbol == cand.symbol and a.strategy == "council":
                    if a.direction == cand.direction:
                        if any(o["candidate_id"] == a.id for o in
                               self.gateway.orders(("awaiting_approval",))):
                            return a      # do not move a plan you are looking at
                        # same idea, newer numbers
                        for k in ("entry", "stop", "targets", "level", "expires_at",
                                  "invalidation", "setup_score", "reasons", "council",
                                  "regime", "bar_time"):
                            setattr(a, k, getattr(cand, k))
                        self._save(a)
                        return a
                    self._settle(a, "invalidated", "the council changed its mind")
        return self.add(cand)[0]

    # -------------------------------------------------------- your actions
    def prepare(self, cid, adapter=None, source="manual", meta=None, **plan):
        """You asked for a ticket on this candidate, for the account in use unless named."""
        cand = self.candidate(cid)
        if not cand:
            raise Refused("no such candidate")
        return self.gateway.propose(cand, source, adapter or config.AUTO_ACCOUNT, meta=meta, **plan)

    def approve(self, oid, fp):
        return self._done(self.gateway.approve(oid, fp, "user"))

    def _done(self, order):
        ok = order["state"] in ("filled", "queued")
        if ok:
            c = self.candidate(order["candidate_id"])
            if c and c.status in ACTIVE:
                c.status = "triggered"
                self._save(c)
                self.store.event(c.trace_id, "entry", "triggered", {"order": order["id"]})
                with self.engine.lock:
                    s = self.engine.signals.get(c.symbol)
                    if s and c.strategy == "council" and s["status"] == "waiting":
                        s["status"] = "placed"
                        s["position_id"] = (order.get("result") or {}).get("broker_ref")
        res = order.get("result") or {}
        return {"ok": ok, "error": "" if ok else order.get("reason", ""),
                "position_id": res.get("broker_ref"), "entry": res.get("fill_price"),
                "qty": res.get("fill_qty"), "tp": order["intent"]["targets"][-1],
                "sl": order["intent"]["stop"], "ticket": order}

    # --------------------------------------------------------- time machine
    def _history(self, cand):
        """(asset, completed candles, source): four weeks or more, because the
        simulation needs at least 20 days."""
        from .. import feeds
        asset = asset_of(cand.symbol)
        want = min(10_000, max(3000, 28 * 86400 // STEP[cand.interval]))
        bars, source = feeds.get_history(asset, cand.interval, want)
        now = time.time()
        return asset, [b for b in bars if b["t"] + STEP[cand.interval] <= now], source

    def target_for(self, cand):
        """The target the Time Machine would pick for this setup, in R. It is
        worked out once per version of the setup and never fails a trade: with
        a problem or too little data today's target stays."""
        from ..regime import REGIME_PARAMS
        same = {"entry": cand.entry, "stop": cand.stop, "target": cand.targets[-1]}
        with self._target_lock:
            old = self.store.get(f"target:{cand.id}")
            if old and {k: old[k] for k in same} == same:
                return old
            try:
                asset, bars, source = self._history(cand)
                d = 1 if cand.direction == "BUY" else -1
                fill = spec_for(asset).fill_price(cand.entry, d == 1)
                inv = cand.invalidation if (fill - cand.invalidation) * d > 0 \
                    and (cand.invalidation - cand.stop) * d > 0 else None
                least = config.RISK_LIMITS["min_reward_risk"]
                out = tm.compare_targets(
                    asset, bars, cand.interval, source, cand.direction, fill, cand.stop,
                    cand.targets[-1], REGIME_PARAMS.get(cand.regime) or REGIME_PARAMS["RANGING"],
                    time.time(), [m for m in tm.TARGET_GRID if m > least], 2000, invalidation=inv)
            except Exception as e:
                self.engine.log(f"target check failed {cand.symbol}: {type(e).__name__}: {e}")
                out = {"status": "error", "today": None, "best": None, "rows": [], "runs": 0,
                       "why": f"the check failed ({type(e).__name__})"}
            res = TargetCheck(trace_id=cand.trace_id, candidate_id=cand.id, **same, **out)
            self.store.put(res, "target", res.status, cand.symbol, oid=f"target:{cand.id}")
            out = res.model_dump()
        said = f"would pick {out['best']:g}R, today {out['today']:g}R: " \
            if out["status"] == "ok" else "no choice: "
        self.store.event(cand.trace_id, "target", said + out["why"],
                         {"candidate": cand.id, "best": out["best"], "today": out["today"]})
        return out

    def simulate_plan(self, cand, runs=10_000, seed=1, horizon=None):
        from ..regime import REGIME_PARAMS
        asset, bars, source = self._history(cand)
        now = time.time()
        res = tm.monte_carlo_path(
            asset, bars, cand.interval, source, cand.direction, cand.entry, cand.stop,
            cand.targets[-1], REGIME_PARAMS.get(cand.regime) or REGIME_PARAMS["RANGING"],
            now, runs, seed, horizon, trace_id=cand.trace_id)
        self.store.put(res, "simulation", res.status, cand.symbol, oid=f"sim:{cand.id}")
        self.store.event(cand.trace_id, "time machine", f"{res.status}, {res.runs} runs",
                         {"candidate": cand.id, "first_touch": res.metrics.get("first_touch")})
        return res

    def study(self, symbol, interval, bars=2500, runs=10_000, seed=1, risk_pct=1.0,
              miss_rate=0.0, extra_cost_r=0.0):
        """Replay, walk-forward and trade-order Monte Carlo for one market."""
        from .. import feeds
        asset = asset_of(symbol)
        rows, source = feeds.get_history(asset, interval, bars)
        rows = [b for b in rows if b["t"] + STEP[interval] <= time.time()]
        trace = new_id("tr")
        bad = tm._check(rows, source)
        trades = [] if bad else tm.find_trades(asset, rows, interval, source)
        rep = tm.replay(asset, rows, interval, source, trace, trades)
        wf = tm.walk_forward(asset, rows, interval, source, trace_id=trace, trades=trades)
        mc = tm.monte_carlo_trades([t["r"] for t in tm.one_at_a_time(trades)], runs, seed,
                                   risk_pct, miss_rate=miss_rate, extra_cost_r=extra_cost_r,
                                   trace_id=trace, symbol=symbol)
        out = {"symbol": symbol, "interval": interval, "ts": time.time(), "source": source}
        for k, r in (("replay", rep), ("walk_forward", wf), ("monte_carlo", mc)):
            self.store.put(r, "simulation", r.status, symbol)
            out[k] = r.model_dump()
        self.store.kv_set("last_study", out)
        return out

    # -------------------------------------------------- watching positions
    def watch(self):
        """Alerts about open positions, prices, limits and the calendar."""
        e, now = self.engine, time.time()
        with e.lock:
            quotes = {s: m["price"] for s, m in e.market.items()
                      if m.get("price") and not m.get("simulated") and m.get("market_open")}
            positions = [dict(p) for p in e.broker.positions.values()]
        self.alerts.check_prices(quotes)
        for p in positions:
            px, sym = quotes.get(p["symbol"]), p["symbol"]
            tr = p["meta"].get("trace_id", "")
            if not px:
                continue
            d, r = (1 if p["side"] == "BUY" else -1), abs(p["entry"] - p["initial_sl"])
            if r and 0 < (px - p["sl"]) * d <= 0.25 * r:
                self.alerts.ring("stop_near", f"{p['id']}:{p['sl']:.6g}", f"{sym} is close to "
                                 f"its stop {p['sl']:.6g} (now {px:.6g})", "warn", sym, tr)
            flat = (p.get("plan") or {}).get("flat_by")
            if flat and 0 < flat - now <= 900:
                self.alerts.ring("market_close", p["id"], f"{sym} will be closed before the "
                                 "session ends", "warn", sym, tr)
            asset = asset_of(sym)
            block = news_block(asset, now, 30) if asset else ""
            if block:
                self.alerts.ring("news", f"{p['id']}:{block.split(' in ')[0]}",
                                 f"{sym} is open and news is close: {block}", "warn", sym, tr)
        e.roll_day()
        limit = config.RISK_LIMITS["max_daily_loss_pct"]
        if config.AUTO_ACCOUNT == "mt5":
            a = self.gateway.adapters["mt5"]
            cap = self.gateway.capital("mt5", a.account()["equity"], True)
            lost = a.day_week()[0]
        else:
            cap = e.trade_capital or e.broker.equity
            lost = e.day_pnl + min(0.0, sum(p["pnl"] for p in positions))
        if cap > 0 and -100 * lost / cap >= limit:
            self.alerts.ring("daily_limit", e.day_stamp, f"The daily loss limit of {limit:g}% "
                             "is reached. No new trades today.", "critical")

    def on_moved(self, p, what, price):
        """The position manager moved a stop or banked a part."""
        kind = {"ladder-1": "breakeven", "ladder-2": "target_hit"}.get(what, "trailing")
        text = {"ladder-1": "first target reached: half is banked, stop moved to entry",
                "ladder-2": "second target reached: more is banked, stop moved to +1R"}
        tr = p["meta"].get("trace_id", "")
        msg = f"{p['symbol']} {text.get(what, f'stop moved to {price:.6g}')}"
        if self.alerts.ring(kind, f"{p['id']}:{what}", msg, "info", p["symbol"], tr):
            self.store.event(tr or "legacy", "management", msg, {"position": p["id"]})

    def on_closed(self, p, reason):
        meta = p.get("meta") or {}
        tr = meta.get("trace_id") or new_id("tr")
        perf = TradePerformance(
            trace_id=tr, order_id=meta.get("order_id") or p["id"], symbol=p["symbol"],
            side=p["side"], strategy=meta.get("strategy") or "council",
            regime=meta.get("regime") or "unknown", source=meta.get("placed_by") or "manual",
            pnl=p["pnl"], costs=p.get("fees", 0.0), r_multiple=p.get("r_multiple"),
            opened_at=p["opened"], closed_at=p["closed"], close_reason=reason,
            interval=meta.get("interval"))
        self.store.put(perf, "performance", "closed", p["symbol"], oid=f"perf:{p['id']}")
        self.gateway.closed(meta.get("order_id"), tr, f"{reason}, result {p['pnl']:+.2f}",
                            {"position": p["id"], "pnl": p["pnl"], "r": p.get("r_multiple")})
        kind = "stop_hit" if "stop" in reason.lower() or reason == "SL hit" \
            else "target_hit" if reason == "TP hit" else "position_closed"
        self.alerts.ring(kind, p["id"], f"{p['symbol']} closed: {reason}, {p['pnl']:+.2f}",
                         "warn" if p["pnl"] < 0 else "info", p["symbol"], tr)

    # ------------------------------------------------------------ learning
    def learn(self):
        health.look(self.alerts)
        for x in self.intelligence.resolve():
            ok = "right" if x["up"] == x["said_up"] else "wrong"
            self.engine.live_lessons += 1
            self.engine.act("chronos", f"{x['symbol']} moved {x['move_pct']:+.2f}%: the council "
                            f"was {ok}; the challenger model learned from it")
        if time.time() - self.checked_decline > 3600:
            self.checked_decline = time.time()
            decline.ring(self.alerts, self.intelligence.report()["models"], self.setups(),
                         time.time())

    def results(self, interval=None, account="paper"):
        """Closed trades of one account, oldest first, each with its timeframe. Older
        records do not hold it; their order does. "unknown" when neither says."""
        if account == "mt5":
            return [r for r in self.gateway.mt5_performance() if interval in (None, r["interval"])]
        rows = self.store.list("performance", limit=5000)
        with self.store.db() as c:
            asked = {r["id"]: r["iv"] for r in c.execute(
                "SELECT id, json_extract(body, '$.interval') AS iv FROM orders")}
        for r in rows:
            r["interval"] = r.get("interval") or asked.get(r["order_id"]) or "unknown"
        rows.sort(key=lambda r: r["closed_at"])
        return [r for r in rows if interval in (None, r["interval"])]

    def setups(self, interval=None, account=None):
        """Is a setup losing, getting worse, or doing worse than its saved study?
        Trades and studies of one timeframe; the current Bot TF unless given."""
        iv = interval or self.engine.interval
        return decline.setups(self.results(iv, account or config.AUTO_ACCOUNT), lambda s: skeptic.study_of(self.store, s, iv))

    def analytics(self, interval=None, account=None):
        """Closed trades of the account in use, or of the one named, by strategy, regime and source, and the curve; of
        one timeframe when `interval` is given. Timeframes are different tests."""
        account = account or config.AUTO_ACCOUNT
        everything = self.results(account=account)
        rows = [r for r in everything if interval in (None, r["interval"])]
        split = {}
        for r in everything:
            split.setdefault(r["interval"], []).append(r)
        rs = [r for r in rows if r["r_multiple"] is not None]
        total, curve = 0.0, []
        for r in rows:
            total += r["pnl"]
            curve.append({"t": r["closed_at"], "pnl": round(total, 2)})
        as_trades = [{**r, "r": r["r_multiple"]} for r in rs]
        return {"overall": tm.metrics([r["r"] for r in as_trades]),
                "by_strategy": tm.group(as_trades, "strategy"), "setups": self.setups(interval, account), "account": account,
                "interval": interval, "bot_interval": self.engine.interval,
                "by_interval": {k: {"trades": len(v), "won": sum(r["pnl"] > 0 for r in v),
                                    "pnl": round(sum(r["pnl"] for r in v), 2)}
                                for k, v in split.items()},
                "by_regime": tm.group(as_trades, "regime"),
                "by_source": tm.group(as_trades, "source"),
                "total_pnl": round(total, 2), "costs": round(sum(r["costs"] for r in rows), 2),
                "curve": curve[-500:], "min_trades": tm.MIN_TRADES}

    # ------------------------------------------------------------- webhook
    def from_webhook(self, b):
        """A TradingView alert becomes a candidate. It can never place an order."""
        asset = asset_of(b["symbol"])
        if not asset:
            raise Refused("unknown symbol")
        iv = b.get("interval") or self.engine.interval
        snap = marketdata.load(asset, iv)
        if not snap.ok:
            raise Refused("; ".join(snap.problems))
        v = scanner.View(asset, snap)
        d = 1 if b["side"] == "BUY" else -1
        price = v.last["c"]
        given = b.get("price")
        if given and abs(given / price - 1) > 0.02:
            raise Refused(f"the alert's price {given:g} is far from the market {price:g}")
        from .exits import structure_stop
        stop = b.get("stop") or structure_stop(d == 1, price, v.atr, v.swings, asset["type"])
        target = b.get("target") or price + d * v.reg["params"]["tp_r"] * abs(price - stop)
        try:
            cand = TradeCandidate(
                trace_id=new_id("tr"), symbol=asset["symbol"], asset_type=asset["type"],
                interval=iv, direction=b["side"], strategy="tradingview", entry=price,
                stop=stop, targets=[target], level=price - d * 0.25 * abs(price - stop),
                detected_at=time.time(), bar_time=snap.bar_close,
                expires_at=scanner.expiry(asset, iv, snap.bar_close),
                data_source=snap.source, regime=v.reg["regime"],
                indicators={"atr": v.atr}, reasons=["TradingView alert: "
                                                    + str(b.get("note") or "")[:120]],
                setup_score=50, invalidation=stop)
        except ValueError as e:
            raise Refused(str(e).splitlines()[-1]) from None
        self._context(asset, cand)
        return self.add(cand)

