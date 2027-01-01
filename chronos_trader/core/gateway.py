"""
The ONE way an order leaves Chronos.

candidate -> fresh data -> size -> risk PASS -> fingerprint -> ticket
  -> your approval -> everything checked again -> adapter -> journal

- An approval belongs to one fingerprint. Change the symbol, side, size,
  price band, stop, target, exit plan or adapter and it no longer fits.
- Every state change is a compare-and-set in the database, so a double click
  or a retry cannot send an order twice.
- Automatic approval exists for paper and, with AUTO_ACCOUNT=mt5, for an MT5 demo
  account (core/mt5_auto.py). Never for a real account.
"""
import hashlib
import json
import math
import threading
import time
from datetime import datetime

from .. import config, earnings, events, news
from . import exits, marketdata, mt5_auto, portfolio, risk as risk_mod, sizing, skeptic
from .contracts import (ApprovalRecord, ExecutionResult, ExitPlan, OrderIntent,
                        TradeCandidate, new_id)
from .instruments import ACCOUNT_CCY, asset_of, fx_to_account, spec_for

TICKET_TTL = 180            # seconds a ticket may wait for you
BAND_R = 0.25               # approved price band, as a share of the risk
MT5_SEND_WINDOW = 60        # an approved MT5 order not collected in time dies
MT5_FRESH = 60              # the bridge must have reported this recently
AUTO = "auto-paper-policy"
OPEN_STATES = ("awaiting_approval", "approved", "submitting", "queued", "sent",
               "unknown", "filled")


class Refused(Exception):
    """The order may not go ahead; the message says why."""


def fingerprint(intent, plan):
    body = intent.model_dump(include={
        "action", "symbol", "side", "qty", "price_low", "price_high", "stop",
        "targets", "adapter", "close_ref"})
    body["plan"] = plan.model_dump(exclude={"trace_id", "created"}) if plan else None
    text = json.dumps(body, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(text.encode()).hexdigest()[:32]


def news_block(asset, now, minutes):
    """Reason text when a high-impact event for this market is close."""
    report = earnings.ENGINE.block(asset, now)
    if report:
        return report
    if minutes <= 0:
        return ""
    s = spec_for(asset)
    ccys = {s.quote, s.base} if asset["type"] == "forex" else {s.quote}
    for e in news.ENGINE.high_impact_soon():
        if e.get("country") not in ccys:
            continue
        try:
            when = datetime.fromisoformat(str(e.get("date")).replace("Z", "+00:00"))
            gap = (when.timestamp() - now) / 60 if when.tzinfo else None
        except ValueError:
            continue
        if gap is not None and abs(gap) <= minutes:
            return (f"{e.get('country')} {str(e.get('title'))[:60]} "
                    + (f"in {gap:.0f} min" if gap >= 0 else f"{-gap:.0f} min ago"))
    return events.india_block(asset, now, minutes)


class PaperAdapter:
    """Fills against live prices with costs. No real money, ever."""
    name = "paper"

    def __init__(self, engine):
        self.engine = engine

    def account(self):
        b = self.engine.broker
        return {"equity": b.equity, "ready": True, "why": ""}

    def positions(self):
        return list(self.engine.broker.positions.values())

    def day_week(self):
        e = self.engine
        e.roll_day()
        floating = min(0.0, sum(p["pnl"] for p in self.positions()))
        return e.day_pnl + floating, e.week_pnl + floating

    def submit(self, order, snap):
        intent, plan = order["intent"], order["plan"]
        spec = spec_for(asset_of(intent["symbol"]))
        qty = intent["qty"]
        # no more than a tenth of a normal candle's volume: the rest is not filled
        vols = sorted(b["v"] for b in snap.bars[-20:])
        typical = vols[len(vols) // 2] if vols else 0
        if typical > 0 and qty > 0.1 * typical:
            qty = spec.round_qty(0.1 * typical)
            if qty <= 0:
                return ExecutionResult(trace_id=intent["trace_id"], order_id=intent["id"],
                                       ok=False, state="failed",
                                       error="too little volume to fill this order")
        px = spec.fill_price(snap.price, intent["side"] == "BUY")
        fx = order["size"]["fx"]
        pid = self.engine.broker.open(
            intent["symbol"], intent["side"], qty, px, intent["targets"][-1],
            intent["stop"], order["meta"] | {"order_id": intent["id"],
                                             "trace_id": intent["trace_id"]},
            fx=fx, fees=spec.commission(px, qty) * fx, plan=plan)
        self.engine.save()
        return ExecutionResult(trace_id=intent["trace_id"], order_id=intent["id"], ok=True,
                               state="filled", broker_ref=pid, fill_price=px, fill_qty=qty)


class MT5Adapter:
    """Orders the Chronos bridge EA collects. Off unless MT5_ENABLED=true, and
    demo accounts only unless both live switches are set."""
    name = "mt5"

    def __init__(self, store):
        self.store = store

    def sync_state(self):
        return self.store.kv_get("mt5_sync") or {}

    def account(self):
        s = self.sync_state()
        why = ""
        if not config.MT5_ENABLED:
            why = "MT5 is switched off (MT5_ENABLED=false)"
        elif time.time() - s.get("ts", 0) > MT5_FRESH:
            why = "the MT5 bridge has not reported in the last minute"
        elif s.get("currency") != "USD":
            why = f"the MT5 account must be in USD (it is {s.get('currency')})"
        elif not s.get("demo") and not config.live_allowed():
            why = ("this MT5 account is not a demo account, and live trading is "
                   "switched off")
        return {"equity": float(s.get("equity") or 0), "ready": not why, "why": why}

    def positions(self):
        return self.sync_state().get("positions", [])

    def day_week(self):
        s = self.sync_state()
        return float(s.get("day_pnl") or 0), float(s.get("week_pnl") or 0)

    def submit(self, order, snap):
        i = order["intent"]
        return ExecutionResult(trace_id=i["trace_id"], order_id=i["id"], ok=True,
                               state="queued")


class Gateway:
    def __init__(self, engine, store, alerts):
        self.engine, self.store, self.alerts = engine, store, alerts
        self.adapters = {"paper": PaperAdapter(engine), "mt5": MT5Adapter(store)}
        self.mt5_held = set()        # markets with an MT5 position, from the last report
        self._closes = {}            # how often MT5 was asked to close an order

    # ------------------------------------------------------- kill switch
    def killed(self):
        k = self.store.kv_get("kill") or {}
        return k.get("reason", "") if k.get("on") else ""

    def kill(self, reason, who="user"):
        """Stop everything that could open a trade. Open positions keep their stops."""
        reason = (reason or "stopped by you")[:200]
        with self.engine.lock:
            self.store.kv_set("kill", {"on": True, "reason": reason, "ts": time.time()})
            self.engine.auto_trade = False
            self.engine.pending_orders.clear()
            with self.store.db() as c:
                n = c.execute("UPDATE orders SET state='cancelled', updated=? WHERE state IN "
                              "('awaiting_approval','approved','queued')",
                              (time.time(),)).rowcount
                c.execute("UPDATE approvals SET voided_at=? WHERE used_at IS NULL "
                          "AND voided_at IS NULL", (time.time(),))
        self.store.event("system", "kill switch", f"ON by {who}: {reason}",
                         {"cancelled_orders": n})
        self.alerts.ring("emergency_halt", str(time.time()), f"Trading halted: {reason}",
                         "critical")
        self.engine.log(f"KILL SWITCH ON: {reason}")
        return n

    def resume(self, who="user"):
        self.store.kv_set("kill", {"on": False, "ts": time.time()})
        self.store.event("system", "kill switch", f"OFF by {who}")
        self.engine.log("Kill switch off (auto trading stays off until you turn it on)")

    # ------------------------------------------------------------ context
    def capital(self, adapter, equity, auto=False):
        """The money that sizes and limits are measured against."""
        if self.engine.trade_capital > 0:
            return min(self.engine.trade_capital, equity)
        # the size a paper trade would have, however large the demo account is
        return min(equity, config.PAPER_START_BALANCE) if auto and adapter == "mt5" else equity

    def context(self, adapter, asset, snap, now, auto=False):
        e, a = self.engine, self.adapters[adapter]
        acct, day_week = a.account(), a.day_week()
        equity = acct["equity"]
        capital = self.capital(adapter, equity, auto)
        positions = [dict(p) for p in a.positions()]
        used = 0.0
        for p in positions:
            pa = asset_of(p["symbol"])
            if pa:
                used += p["entry"] * p["qty"] * p.get("fx", 1.0) * spec_for(pa).margin_rate
        return risk_mod.Context(
            capital=capital, equity=equity, day_pnl=day_week[0], week_pnl=day_week[1],
            loss_streak=e.loss_streak, positions=positions, data_ok=snap.ok,
            data_problems=snap.problems, killed=self.killed(),
            market_open=marketdata.trading_now(asset, snap.interval, now),
            cooldown_until=e.symbol_cooldown.get(asset["symbol"], 0.0),
            news_block=news_block(asset, now, config.RISK_LIMITS["news_blackout_min"]),
            used_margin=used, now=now), acct

    # ---------------------------------------------------- similar trades
    def similar_prices(self, adapter, symbol):
        """Get the daily prices the rule needs. May be slow: call it before the
        engine lock is taken. Does nothing unless the rule can block."""
        if portfolio.mode() == "block":
            portfolio.DAILY.warm([symbol] + [
                p["symbol"] for p in self.adapters[adapter].positions()])

    def similar_rule(self, ctx, symbol, side):
        if portfolio.mode() == "block":
            ctx.similar = portfolio.check(symbol, side, ctx.positions,
                                          config.RISK_LIMITS["max_similarity"])

    def _note_similar(self, oid, trace, symbol, side, positions):
        """Report mode: write down what the rule would have said. It runs after
        the ticket exists and cannot change it."""
        try:
            portfolio.DAILY.warm([symbol] + [p["symbol"] for p in positions])
            r = portfolio.check(symbol, side, positions, config.RISK_LIMITS["max_similarity"])
            self.store.event(trace, "similar", ("would pass: " if r["ok"] else "would block: ")
                             + r["detail"] + " (report only)",
                             {"order": oid, "symbol": symbol, "side": side,
                              "would_block": not r["ok"], "rows": r["rows"]})
        except Exception as e:
            self.engine.log(f"similar-trades report failed: {type(e).__name__}")

    # ------------------------------------------------------- the skeptic
    def _doubt(self, cand, known, **trade):
        """Its review, or None when it is off. A fault never stops a ticket you
        asked for; for an automatic trade it counts as a refusal."""
        if skeptic.mode() == "off":
            return None
        try:
            if isinstance(known, Exception):
                raise known
            return skeptic.review(cand, known=known, **trade)
        except Exception as e:
            self.engine.log(f"skeptic failed: {type(e).__name__}")
            return skeptic.failed(e)

    def _facts(self, cand, asset, now):
        if skeptic.mode() == "off":
            return None
        try:
            return skeptic.facts(self.engine, self.store, cand, asset, now)
        except Exception as e:
            return e

    def _ai_doubt(self, oid, cand, rev, rr):
        try:
            said, err = skeptic.ask_ai(cand, rev, rr)
            self.store.event(cand.trace_id, "skeptic_ai",
                             "; ".join(said["objections"]) or "no objections" if said
                             else f"no comment: {err}", {"order": oid, "comment": said})
        except Exception as e:
            self.engine.log(f"AI skeptic failed: {type(e).__name__}")

    def _size_mult(self, cand):
        """Only ever makes a trade smaller."""
        from ..regime import REGIME_PARAMS
        m = min(1.0, REGIME_PARAMS.get(cand.regime, {}).get("size_mult", 1.0))
        if self.engine.loss_streak >= 2:
            m *= 0.5
        if self.engine.loss_streak >= 4:
            m *= 0.5
        if cand.setup_score < 60:
            m *= 0.5
        return m

    # ------------------------------------------------------------- ticket
    def propose(self, cand: TradeCandidate, source, adapter="paper", stop_rule=None,
                stop_value=None, target_r=None, max_hold_min=None, meta=None):
        """Build a ticket. Nothing is sent. A blocked ticket says why."""
        if adapter not in self.adapters:
            raise Refused(f"unknown adapter {adapter!r}")
        if adapter == "paper" and config.AUTO_ACCOUNT != "paper":
            raise Refused("the paper account is switched off; orders go to MT5")
        if cand.status != "confirmed":
            raise Refused(f"this setup is {cand.status}, not confirmed")
        now = time.time()
        if now >= cand.expires_at:
            raise Refused("this setup has expired; wait for a fresh one")
        self.similar_prices(adapter, cand.symbol)
        if adapter == "mt5" and source == "auto":
            self._mt5_auto_ok(cand.symbol)
        # your own stop or target always wins; an MT5 trade you approve has no partial
        # exits, so the simulation, which has them, does not describe it
        picked = self.engine.pipeline.target_for(cand) if config.TARGETS == "auto" \
            and (adapter == "paper" or source == "auto") and not (target_r or stop_rule) else None
        now = time.time()
        asset = asset_of(cand.symbol)
        spec = spec_for(asset)
        acct = self.adapters[adapter].account()
        if not acct["ready"]:
            raise Refused(acct["why"])
        snap = marketdata.load(asset, cand.interval, now=now)
        if not snap.price:
            raise Refused("no price for this market")
        d = 1 if cand.direction == "BUY" else -1
        price = spec.fill_price(snap.price, d == 1)
        stop, target = cand.stop, cand.targets[-1]
        rule = "structure"
        if stop_rule:
            from .. import indicators
            rule = stop_rule
            stop = exits.make_stop(stop_rule, cand.direction, price,
                                   atr=indicators.atr(snap.bars), value=stop_value)
        if target_r or stop_rule:
            r = target_r or abs(cand.targets[-1] - cand.entry) / abs(cand.entry - cand.stop)
            target = price + d * r * abs(price - stop)
        if picked and picked["best"] != picked["today"] and \
                (target - price) * d >= config.RISK_LIMITS["min_reward_risk"] * abs(price - stop):
            # a trade that the reward-to-risk rule would refuse stays refused
            target = price + d * picked["best"] * abs(price - stop)
        drift = (snap.price - cand.entry) * d / abs(cand.entry - cand.stop)
        if abs(drift) > 0.35:
            raise Refused(f"price has moved {drift:+.2f}R since the setup; wait for a new one")
        from ..regime import REGIME_PARAMS
        params = REGIME_PARAMS.get(cand.regime) or REGIME_PARAMS["RANGING"]
        inv = cand.invalidation if (price - cand.invalidation) * d > 0 \
            and (cand.invalidation - stop) * d > 0 else None
        try:
            plan = exits.build_plan(cand.trace_id, asset, cand.direction, price, stop, params,
                                    now, rule, target=target, invalidation=inv,
                                    flat=cand.interval not in marketdata.OVERNIGHT,
                                    max_hold_sec=max_hold_min * 60 if max_hold_min else None)
        except ValueError as e:
            raise Refused(str(e).splitlines()[-1]) from None
        fx = fx_to_account(spec.quote, now)
        known = self._facts(cand, asset, now)

        with self.engine.lock:
            ctx, _ = self.context(adapter, asset, snap, now, source == "auto")
            self.similar_rule(ctx, cand.symbol, cand.direction)
            L = config.RISK_LIMITS
            size = sizing.size(
                cand.trace_id, spec, price, stop, ctx.capital,
                min(self.engine.risk_pct, L["max_risk_per_trade_pct"]), fx,
                free_margin=ctx.equity - ctx.used_margin,
                max_notional=L["max_notional_x"] * ctx.capital
                - risk_mod.notional_of(ctx.positions),
                max_position=L["max_position_pct"] / 100 * ctx.capital,
                mult=self._size_mult(cand))
            verdict = risk_mod.evaluate(
                cand.trace_id, symbol=cand.symbol, asset_type=cand.asset_type,
                side=cand.direction, entry=price, stop=stop, target=target, size=size,
                ctx=ctx, limits=L)
            rr = abs(target - price) / abs(price - stop)
            doubt = self._doubt(cand, known, size=size, rules=verdict.rules, rr=rr,
                                drift=drift, flat_by=plan.flat_by, now=now)
            # it can only add a refusal, only to an automatic trade
            veto = bool(doubt and doubt["refuses"] and source == "auto"
                        and skeptic.mode() == "veto")
            oid = new_id("ord")
            band = BAND_R * abs(price - stop)
            order = {"id": oid, "candidate_id": cand.id, "source": source,
                     "plan": plan.model_dump(), "size": size.model_dump(),
                     "risk": verdict.model_dump(), "skeptic": doubt, "strategy": cand.strategy,
                     "interval": cand.interval, "data_source": snap.source,
                     "data_age": round(snap.age, 1), "expires": now + TICKET_TTL,
                     "meta": (meta or {}) | {
                         "asset_type": cand.asset_type, "regime": cand.regime,
                         "strategy": cand.strategy, "interval": cand.interval,
                         "placed_by": source, "confidence": cand.setup_score,
                         "partial_at_r": plan.partial_at_r}, "reason": "",
                     "target_check": picked and {
                         **{k: picked[k] for k in ("status", "today", "best", "why", "runs")},
                         "setup_target": cand.targets[-1],
                         "changed": target != cand.targets[-1]}}
            if verdict.verdict == "PASS" and not veto:
                intent = OrderIntent(
                    id=oid, trace_id=cand.trace_id, symbol=cand.symbol,
                    asset_type=cand.asset_type, side=cand.direction, qty=size.qty,
                    price=price, price_low=price - band, price_high=price + band,
                    stop=stop, targets=[target], adapter=adapter, source=source)
                order["intent"] = intent.model_dump()
                fp, state = fingerprint(intent, plan), "awaiting_approval"
                dedupe = f"open:{adapter}:{cand.id}"
            else:
                order["reason"] = "; ".join(verdict.reasons) or skeptic.reason(doubt)
                fp, state, dedupe = "", "blocked", oid
            self._expire()
            row = self._insert(oid, cand.trace_id, dedupe, fp, adapter, cand.symbol,
                               state, order)
        if row["id"] != oid:
            return row                       # the same setup already has a ticket
        self.store.event(cand.trace_id, "risk", f"{verdict.verdict}"
                         + (f": {'; '.join(verdict.reasons)}" if verdict.reasons else ""),
                         {"order": oid, "rules": verdict.rules})
        # a check that could not run says nothing about the trade: do not grade it
        if doubt and verdict.verdict == "PASS" and (veto or not doubt.get("broken")):
            n = f"{doubt['strong']} strong, {doubt['weak']} weak"
            did = "refused" if veto else "would refuse" if doubt["refuses"] else "no refusal"
            self.store.event(cand.trace_id, "skeptic", f"{did}: {n} objections", {
                "order": oid, "symbol": cand.symbol, "side": cand.direction, "source": source,
                "would_veto": doubt["refuses"], "objections": doubt["objections"]})
            if config.SKEPTIC_AI:
                threading.Thread(target=self._ai_doubt, daemon=True,
                                 args=(oid, cand, doubt, rr)).start()
        self.store.event(cand.trace_id, "ticket", f"{state} on {adapter}",
                         {"order": oid, "fingerprint": fp, "qty": size.qty})
        if state != "blocked" and ctx.positions and portfolio.mode() == "report":
            threading.Thread(target=self._note_similar, daemon=True, args=(
                oid, cand.trace_id, cand.symbol, cand.direction, ctx.positions)).start()
        if state == "blocked":
            self.alerts.ring("blocked", oid, f"{cand.symbol} {cand.direction} blocked: "
                             f"{order['reason'][:200]}", "warn", cand.symbol, cand.trace_id)
        return row

    def _insert(self, oid, trace, dedupe, fp, adapter, symbol, state, order):
        now = time.time()
        with self.store.db() as c:
            old = c.execute("SELECT * FROM orders WHERE dedupe=?", (dedupe,)).fetchone()
            if old and old["state"] in OPEN_STATES:
                return self._view(old)
            if old and old["state"] == "closed":
                raise Refused("this setup has already been traded")
            if old:                          # declined or expired: free the slot
                c.execute("UPDATE orders SET dedupe=? WHERE id=?",
                          (f"{dedupe}:{old['id']}", old["id"]))
            c.execute("INSERT INTO orders VALUES (?,?,?,?,?,?,?,?,?,?)",
                      (oid, trace, dedupe, fp, adapter, symbol, state, now, now,
                       json.dumps(order)))
            return self._view(c.execute("SELECT * FROM orders WHERE id=?", (oid,)).fetchone())

    @staticmethod
    def _view(row):
        out = {**json.loads(row["body"]), "id": row["id"], "state": row["state"],
               "fingerprint": row["fingerprint"], "adapter": row["adapter"],
               "symbol": row["symbol"], "trace_id": row["trace_id"],
               "created": row["created"], "updated": row["updated"]}
        return out

    def order(self, oid):
        with self.store.db() as c:
            r = c.execute("SELECT * FROM orders WHERE id=?", (oid,)).fetchone()
        return self._view(r) if r else None

    def orders(self, states=None, limit=100, adapter=None):
        self._expire()
        q, a = "SELECT * FROM orders WHERE 1=1", []
        if states:
            q += f" AND state IN ({','.join('?' * len(states))})"
            a += list(states)
        if adapter:
            q += " AND adapter=?"
            a.append(adapter)
        with self.store.db() as c:
            rows = c.execute(q + " ORDER BY updated DESC LIMIT ?", a + [limit]).fetchall()
        return [self._view(r) for r in rows]

    def _move(self, oid, frm, to, **changes):
        """Compare-and-set. True only for the one caller that made the change."""
        with self.store.db() as c:
            r = c.execute("SELECT state, body FROM orders WHERE id=?", (oid,)).fetchone()
            if not r or r["state"] not in frm:
                return False
            body = json.loads(r["body"]) | changes
            c.execute("UPDATE orders SET state=?, updated=?, body=? WHERE id=?",
                      (to, time.time(), json.dumps(body), oid))
            return True

    def _expire(self):
        now = time.time()
        with self.store.db() as c:
            for r in c.execute("SELECT id, body FROM orders WHERE state='awaiting_approval'"
                               ).fetchall():
                if json.loads(r["body"])["expires"] < now:
                    c.execute("UPDATE orders SET state='expired', updated=? WHERE id=?",
                              (now, r["id"]))

    # ----------------------------------------------------------- approval
    def approve(self, oid, given_fingerprint, approver="user"):
        """Approve exactly this ticket, check everything again and send it."""
        o = self.order(oid)
        if not o:
            raise Refused("no such order")
        if o["state"] != "awaiting_approval":
            raise Refused(f"this order is {o['state']}; it cannot be approved")
        if approver == AUTO:
            if not self.engine.auto_trade or o["adapter"] != "paper" and o["source"] != "auto":
                raise Refused("automatic approval is for paper trading only")
            if o["adapter"] != "paper":
                self._mt5_auto_ok(o["symbol"])
        intent, plan = OrderIntent(**o["intent"]), ExitPlan(**o["plan"])
        if not given_fingerprint or given_fingerprint != o["fingerprint"] \
                or fingerprint(intent, plan) != o["fingerprint"]:
            self.store.event(o["trace_id"], "approval", "refused: the order changed",
                             {"order": oid})
            raise Refused("this approval does not match the order; review it again")
        if time.time() > o["expires"]:
            self._move(oid, ("awaiting_approval",), "expired")
            raise Refused("the ticket has expired; prepare it again")
        if not self._move(oid, ("awaiting_approval",), "approved"):
            raise Refused("this order was already handled")
        rec = ApprovalRecord(trace_id=o["trace_id"], order_id=oid,
                             fingerprint=o["fingerprint"], approver=approver,
                             expires=o["expires"])
        with self.store.db() as c:
            c.execute("INSERT INTO approvals VALUES (?,?,?,?,?,?,NULL,NULL)",
                      (rec.id, oid, rec.fingerprint, approver, rec.created, rec.expires))
        self.store.event(o["trace_id"], "approval", f"approved by {approver}",
                         {"order": oid, "approval": rec.id, "fingerprint": rec.fingerprint})
        return self._submit(oid, rec)

    def decline(self, oid):
        ok = self._move(oid, ("awaiting_approval",), "declined")
        o = self.order(oid)
        if ok:
            self.store.event(o["trace_id"], "approval", "declined by user", {"order": oid})
        return ok

    def _submit(self, oid, rec):
        o = self.order(oid)
        intent, adapter = OrderIntent(**o["intent"]), self.adapters[o["adapter"]]
        asset = asset_of(intent.symbol)
        spec = spec_for(asset)
        self.similar_prices(o["adapter"], intent.symbol)
        now = time.time()
        snap = marketdata.load(asset, o["interval"], now=now)
        fx = fx_to_account(spec.quote, now)
        with self.engine.lock:
            problem = None
            price = spec.fill_price(snap.price, intent.side == "BUY") if snap.price else 0
            acct = adapter.account()
            if not acct["ready"]:
                problem = acct["why"]
            elif not intent.price_low <= price <= intent.price_high:
                problem = (f"price {price:.6g} left the approved band "
                           f"{intent.price_low:.6g} to {intent.price_high:.6g}")
            else:
                ctx, _ = self.context(o["adapter"], asset, snap, now, o["source"] == "auto")
                self.similar_rule(ctx, intent.symbol, intent.side)
                size = self._fixed_size(intent, spec, price, fx, ctx.capital)
                verdict = risk_mod.evaluate(
                    intent.trace_id, symbol=intent.symbol, asset_type=intent.asset_type,
                    side=intent.side, entry=price, stop=intent.stop,
                    target=intent.targets[-1], size=size, ctx=ctx,
                    limits=config.RISK_LIMITS | {
                        # a small move inside the approved band is allowed for
                        "max_risk_per_trade_pct":
                            config.RISK_LIMITS["max_risk_per_trade_pct"] * (1 + BAND_R),
                        "max_cost_pct_of_risk":
                            config.RISK_LIMITS["max_cost_pct_of_risk"] * (1 + BAND_R),
                        "min_reward_risk":
                            config.RISK_LIMITS["min_reward_risk"] * (1 - BAND_R)})
                if verdict.verdict == "BLOCK":
                    problem = "; ".join(verdict.reasons)
            if problem:
                self._move(oid, ("approved",), "blocked", reason=problem)
                self._void(rec.id)
                self.store.event(o["trace_id"], "risk", f"BLOCK at sending: {problem}",
                                 {"order": oid})
                self.alerts.ring("execution_failure", oid, f"{intent.symbol} not sent: "
                                 f"{problem[:200]}", "warn", intent.symbol, o["trace_id"])
                raise Refused(problem)
            # last gates: the kill switch cancels 'approved' orders, and an
            # approval can be used once
            with self.store.db() as c:
                used = c.execute("UPDATE approvals SET used_at=? WHERE id=? AND used_at IS NULL"
                                 " AND voided_at IS NULL", (time.time(), rec.id)).rowcount
            if used != 1 or not self._move(oid, ("approved",), "submitting"):
                raise Refused("this order was already handled")
            try:
                res = adapter.submit(o, snap)
            except Exception as e:
                res = ExecutionResult(trace_id=o["trace_id"], order_id=oid, ok=False,
                                      state="failed", error=f"{type(e).__name__}: {e}"[:200])
            self._move(oid, ("submitting",), res.state, result=res.model_dump(),
                       reason=res.error)
        self._record(o, res)
        return self.order(oid)

    @staticmethod
    def _fixed_size(intent, spec, price, fx, capital):
        """The approved quantity, measured at today's price."""
        from .contracts import PositionSize
        if not fx:
            return PositionSize(trace_id=intent.trace_id, qty=0, risk_amount=0, risk_pct=0,
                                notional=0, margin=0, est_costs=0, fx=1, limited_by="refused",
                                problems=[f"no real {spec.quote} exchange rate"])
        cost = price * spec.round_trip_bp / 1e4
        risk = intent.qty * (abs(price - intent.stop) + cost) * fx
        notional = intent.qty * price * fx
        return PositionSize(
            trace_id=intent.trace_id, qty=intent.qty, risk_amount=risk,
            risk_pct=100 * risk / max(capital, 1e-9), notional=notional,
            margin=notional * spec.margin_rate, est_costs=intent.qty * cost * fx, fx=fx,
            limited_by="approved size")

    def _void(self, approval_id):
        with self.store.db() as c:
            c.execute("UPDATE approvals SET voided_at=? WHERE id=?", (time.time(), approval_id))

    def _record(self, o, res):
        self.store.put(res, "execution", res.state, o["symbol"], oid=f"exec:{o['id']}")
        self.store.event(o["trace_id"], "execution",
                         f"{res.state}" + (f": {res.error}" if res.error else ""),
                         {"order": o["id"], "ref": res.broker_ref, "price": res.fill_price,
                          "qty": res.fill_qty})
        i = o["intent"]
        if res.ok:
            self.engine.log(f"ORDER {res.state.upper()} ({o['adapter']}, {o['source']}): "
                            f"{i['side']} {o['symbol']} qty={res.fill_qty or i['qty']:g} "
                            f"@ {res.fill_price or i['price']:.6g} SL={i['stop']:.6g} "
                            f"TP={i['targets'][-1]:.6g}")
            self.engine.act("trade", f"{res.state} on {o['adapter']}: {i['side']} "
                            f"{o['symbol']} SL {i['stop']:.6g} TP {i['targets'][-1]:.6g}")
        else:
            self.alerts.ring("execution_failure", o["id"], f"{o['symbol']} order failed: "
                             f"{res.error}", "critical", o["symbol"], o["trace_id"])

    # ------------------------------------------------------------ closing
    def closed(self, order_id, trace_id, message, data):
        """A position is gone: close its order and write it down."""
        if order_id:
            self._move(order_id, ("filled", "sent", "unknown", "closing"), "closed")
        self.store.event(trace_id or "legacy", "closed", message, data)

    def close_mt5(self, order_id):
        """Ask the bridge to close. Exits are never held back by entry limits."""
        o = self.order(order_id)
        if not o or o["adapter"] != "mt5" or o["state"] != "filled":
            raise Refused("no open MT5 position for this order")
        with self.engine.lock:
            self._move(order_id, ("filled",), "filled", close_requested=time.time())
        self.store.event(o["trace_id"], "exit", "close requested by user", {"order": order_id})

    # ------------------------------------------------ automatic MT5 trades
    def mt5_markets(self):
        rows = (self.store.kv_get("mt5_markets") or {}).get("rows") or {}
        return {s: r for s, r in rows.items() if (a := asset_of(s))
                and mt5_auto.same_product(a, spec_for(a).quote)}

    def mt5_set_markets(self, body):
        """The bridge says which of our markets the broker lets us trade."""
        rows = mt5_auto.read_markets(body.get("markets"), {a["symbol"] for a in config.WATCHLIST})
        self.store.kv_set("mt5_markets", {"ts": time.time(), "rows": rows})
        return len(rows)

    def _mt5_auto_ok(self, symbol):
        why = mt5_auto.refuse(self.adapters["mt5"].sync_state(), self.mt5_markets(), symbol)
        if why:
            raise Refused(why)

    def mt5_followed(self, symbol):
        """Open automatic MT5 trades in one market."""
        if symbol not in self.mt5_held:
            return []
        return [o for o in self.orders(("filled",), 500, "mt5")
                if o["symbol"] == symbol and o.get("track") and not o.get("close_requested")]

    def mt5_note(self, oid, atr=None, close=""):
        """What the long candles say about a followed trade."""
        with self.engine.lock:
            o = self.order(oid)
            if not o or o["state"] != "filled" or not o.get("track") or o.get("close_requested"):
                return
            if close:
                self._mt5_close_auto(o, close)
            elif atr and atr != o["track"].get("atr"):
                self._move(oid, ("filled",), "filled", track=o["track"] | {"atr": atr})

    def _mt5_close_auto(self, o, reason, **more):
        if self._move(o["id"], ("filled",), "filled", close_requested=time.time(),
                      close_reason=reason, **more):
            self.store.event(o["trace_id"], "exit", f"closing on MT5: {reason}", {"order": o["id"]})

    def _mt5_follow(self, oid, held, now):
        """The paper exit rules on the broker's own price. The price is only good
        while the market moves, so nothing happens without one."""
        with self.engine.lock:
            o = self.order(oid)
            if not o or o["state"] != "filled" or o["source"] != "auto" or o.get("close_requested"):
                return
            old = o.get("track") or mt5_auto.start(o, held)
            t, said, close = old, [], ""
            if held["price"]:
                t, said, close = mt5_auto.advance(old, held["price"],
                                                  self.mt5_markets().get(o["symbol"], {}), now)
            if close:
                return self._mt5_close_auto(o, close, track=t)
            if t != o.get("track"):
                self._move(oid, ("filled",), "filled", track=t)
            for s in said:
                self.store.event(o["trace_id"], "exit", f"MT5 {s}", {"order": oid})
                self.engine.act("trade", f"{o['symbol']} on MT5: {s}")

    def _mt5_changes(self, o, now):
        """Partial closes and stop moves the broker has not made yet."""
        ref = str((o.get("result") or {}).get("broker_ref") or "")
        held = next((p for p in self.adapters["mt5"].positions()
                     if p["id"] == o["id"] or p["ticket"] and p["ticket"] == ref), None)
        want = mt5_auto.changes(o, held, self.mt5_markets().get(o["symbol"], {})) if held else []
        asked = o.get("asked") or {}
        if not want or now - asked.get("ts", 0) < mt5_auto.AGAIN:
            return []
        what = json.dumps([[w["action"], w.get("qty"), w.get("sl")] for w in want])
        n = asked.get("n", 0) + 1 if asked.get("what") == what else 1
        with self.engine.lock:
            if not self._move(o["id"], ("filled",), "filled", asked={"ts": now, "what": what, "n": n}):
                return []
        if n == mt5_auto.TELL_AFTER:
            self.alerts.ring("reconcile", f"{o['id']}:{what}", f"{o['symbol']}: MT5 has not made a "
                             "change Chronos asked for. The stop at the broker still works; look "
                             "at MT5's Experts tab.", "critical", o["symbol"], o["trace_id"])
        return want

    def _ask_close(self, o, now):
        """Is it time to ask for this close (again)? Three quick tries, then once a minute
        until it is closed: a broker without prices refuses each one."""
        since, n, ts = self._closes.get(o["id"], (None, 0, 0.0))
        if since != o["close_requested"]:
            n, ts = 0, 0.0
        if n >= 3 and now - ts < mt5_auto.CLOSE_AGAIN:
            return False
        self._closes[o["id"]] = (o["close_requested"], n + 1, now)
        if n + 1 == mt5_auto.TELL_AFTER:
            self.alerts.ring("reconcile", f"{o['id']}:close:{o['close_requested']}",
                             f"{o['symbol']}: MT5 has not closed this trade yet. The market may be "
                             "shut; Chronos keeps asking once a minute.", "warn",
                             o["symbol"], o["trace_id"])
        return True

    def _mt5_lesson(self, o, pnl):
        """A finished automatic MT5 trade counts for the losing-streak rules."""
        e = self.engine
        with e.lock:
            if pnl < 0:
                e.loss_streak += 1
                e.symbol_cooldown[o["symbol"]] = time.time() + 45 * 60
            elif pnl > 0:
                e.loss_streak = 0
        e.save()

    # --------------------------------------------------------------- MT5
    def mt5_commands(self):
        """What the EA should do now. Each OPEN is handed out once."""
        acct = self.adapters["mt5"].account()
        out, now = [], time.time()
        if acct["ready"]:
            for o in self.orders(("filled",), adapter="mt5"):
                if o.get("close_requested"):
                    if not self._ask_close(o, now):
                        continue
                    out.append({"id": o["id"], "action": "CLOSE", "symbol": o["symbol"],
                                "ticket": str((o.get("result") or {}).get("broker_ref") or "")})
                elif o.get("track"):
                    out += self._mt5_changes(o, now)
        for o in self.orders(("queued",), adapter="mt5"):
            i = o["intent"]
            if now - o["updated"] > MT5_SEND_WINDOW:
                if self._move(o["id"], ("queued",), "expired",
                              reason="the bridge did not collect it in time"):
                    self.alerts.ring("execution_failure", o["id"], f"{o['symbol']}: MT5 did "
                                     "not collect the order in time, so it was dropped",
                                     "warn", o["symbol"], o["trace_id"])
            elif o["source"] == "auto" and self.adapters["mt5"].sync_state().get("demo") is not True:
                self._move(o["id"], ("queued",), "cancelled",
                           reason="automatic MT5 trades are for a demo account only")
            elif acct["ready"] and not self.killed() \
                    and self._move(o["id"], ("queued",), "sent", sent_at=now):
                self.store.event(o["trace_id"], "execution", "handed to the MT5 bridge",
                                 {"order": o["id"]})
                out.append({"id": o["id"], "action": "OPEN", "symbol": i["symbol"],
                            "side": i["side"], "qty": i["qty"], "entry": i["price"],
                            "price_low": i["price_low"], "price_high": i["price_high"],
                            "tp": i["targets"][-1], "sl": i["stop"],
                            "demo_only": "yes" if o["source"] == "auto" else "no",
                            "expires": int(now + MT5_SEND_WINDOW)})
        return out

    def mt5_ack(self, body):
        o = self.order(str(body.get("id", "")))
        if not o or o["adapter"] != "mt5":
            raise Refused("unknown order")
        ok = bool(body.get("ok"))
        price, lots = _num(body.get("price")), _num(body.get("qty"))
        res = ExecutionResult(trace_id=o["trace_id"], order_id=o["id"], ok=ok,
                              state="filled" if ok else "failed",
                              broker_ref=str(body.get("ticket", ""))[:40],
                              fill_price=price, fill_qty=lots,
                              error="" if ok else str(body.get("error", "rejected"))[:200])
        if self._move(o["id"], ("sent", "unknown"), res.state, result=res.model_dump(),
                      reason=res.error):
            self._record(o, res)
        return self.order(o["id"])["state"]

    def mt5_sync(self, body):
        """The EA's report of its account and positions; then compare notes."""
        def num(k):
            return _num(body.get(k)) or 0.0
        pos = []
        for p in (body.get("positions") or [])[:200]:
            sym, side = str(p.get("symbol", ""))[:20], str(p.get("side", ""))
            q, e = _num(p.get("qty")), _num(p.get("entry"))
            if side in ("BUY", "SELL") and q and e:
                a = asset_of(sym)
                pos.append({"id": str(p.get("id", ""))[:40], "symbol": sym, "side": side,
                            "ticket": str(p.get("ticket", ""))[:40],
                            "qty": q, "entry": e, "price": _num(p.get("price")) or 0.0,
                            # no stop at the broker: count the whole position as at risk
                            "sl": _num(p.get("sl")) or (0.0 if side == "BUY" else 2 * e),
                            "tp": _num(p.get("tp")) or 0.0, "pnl": _num(p.get("pnl")) or 0.0,
                            "fx": (fx_to_account(spec_for(a).quote) if a else None) or 1.0,
                            "meta": {"asset_type": a["type"] if a else ""}})
        known = _finished(body)
        self.store.kv_set("mt5_sync", {
            "ts": time.time(), "demo": body.get("demo") is True, "equity": num("equity"),
            "balance": num("balance"), "currency": str(body.get("currency", ""))[:8],
            "day_pnl": num("day_pnl"), "week_pnl": num("week_pnl"), "positions": pos,
            "bridge": int(num("bridge"))})
        self.mt5_held = {p["symbol"] for p in pos}
        # a broker may rewrite the comment that carries our id; the position
        # number it gave when the order filled still finds the position
        held, now = {p["id"] for p in pos}, time.time()
        self._mt5_late_results(known)
        tickets = {p["ticket"]: p for p in pos if p["ticket"]}
        by_id = {p["id"]: p for p in pos}
        for o in self.orders(("sent", "unknown", "filled"), adapter="mt5"):
            ref = str((o.get("result") or {}).get("broker_ref") or "")
            if o["state"] == "filled":
                mine = by_id.get(o["id"]) or tickets.get(ref)
                if mine and o["source"] == "auto":
                    self._mt5_follow(o["id"], mine, now)
                if not mine and now - o["updated"] > 20:
                    r = known.get(o["id"]) or known.get(ref)
                    self.closed(o["id"], o["trace_id"], "closed at the broker" + (
                        f", result {r['pnl']:+.2f}" if r else "; MT5 has not sent the result yet"),
                        {"order": o["id"], "pnl": r and r["pnl"]})
                    if r:
                        self._mt5_result(o, r)
                    self.alerts.ring("position_closed", o["id"], f"{o['symbol']} closed on MT5"
                                     + (f": {r['reason']}, {r['pnl']:+.2f}" if r else ""),
                                     "warn" if r and r["pnl"] < 0 else "info",
                                     o["symbol"], o["trace_id"])
            elif o["id"] in held:
                self.mt5_ack({"id": o["id"], "ok": True, "ticket": "from sync"})
            elif now - o.get("sent_at", now) > 120:
                if o["id"] in known:
                    self.closed(o["id"], o["trace_id"], "opened and closed at the broker",
                                {"order": o["id"], "pnl": known[o["id"]]["pnl"]})
                    self._mt5_result(o, known[o["id"]])
                elif self._move(o["id"], ("sent",), "unknown"):
                    self.alerts.ring("reconcile", o["id"], f"{o['symbol']}: MT5 never confirmed "
                                     "this order. Check it in MT5 before trading again.",
                                     "critical", o["symbol"], o["trace_id"])

    def _mt5_result(self, o, r):
        """Keep what a finished MT5 trade made, with its order. It stays apart from
        the paper results: they are two different tests."""
        res, fx = o.get("result") or {}, (o.get("size") or {}).get("fx") or 1.0
        price, qty = res.get("fill_price"), res.get("fill_qty")
        risk = abs(price - o["plan"]["stop"]) * qty * fx if price and qty else 0
        dollars = (self.store.kv_get("mt5_sync") or {}).get("currency") == ACCOUNT_CCY
        now = self.order(o["id"])
        if now.get("close_reason") and r["reason"] == "closed from Chronos":
            r = r | {"reason": now["close_reason"]}
        if now["source"] == "auto" and now["state"] == "closed" and not now.get("outcome"):
            self._mt5_lesson(o, r["pnl"])
        return self._move(o["id"], ("closed",), "closed", outcome=r | {
            "r": round(r["pnl"] / risk, 2) if risk > 0 and dollars else None})

    def _mt5_late_results(self, known):
        """Results that arrive after the trade was already marked closed, or that now
        come with the exit price (bridge 2.10) where only the profit was known."""
        if not known:
            return
        for o in self.orders(("closed",), 200, "mt5"):
            r = known.get(o["id"]) or known.get(str((o.get("result") or {}).get("broker_ref")))
            had = o.get("outcome")
            if not r or had and (had["price"] or not r["price"]):
                continue
            if self._mt5_result(o, r) and not (had and had["pnl"] == r["pnl"]):
                self.store.event(o["trace_id"], "closed", f"MT5 reported the result: {r['pnl']:+.2f}",
                                 {"order": o["id"], "pnl": r["pnl"]})

    def mt5_trades(self, limit=500):
        """The finished MT5 trades, newest first. pnl is None while it is not known."""
        return [{"order": o["id"], "trace_id": o["trace_id"], "symbol": o["symbol"],
                 "side": o["plan"]["side"], "strategy": (o.get("meta") or {}).get("strategy"),
                 "entry": (o.get("result") or {}).get("fill_price"),
                 "opened_at": (o.get("result") or {}).get("created"), "auto": o["source"] == "auto",
                 **(o.get("outcome") or {"pnl": None})}
                for o in self.orders(("closed",), limit, "mt5")]

    def mt5_performance(self):
        """Finished automatic MT5 trades in the shape of the paper results, oldest first.
        MT5's result already holds the costs, so they are not known apart."""
        out = []
        for o in self.orders(("closed",), 5000, "mt5"):
            r, meta = o.get("outcome") or {}, o.get("meta") or {}
            if o["source"] == "auto" and r.get("pnl") is not None:
                out.append({"trace_id": o["trace_id"], "order_id": o["id"], "symbol": o["symbol"],
                            "side": o["plan"]["side"], "strategy": meta.get("strategy") or "council",
                            "regime": meta.get("regime") or "unknown", "source": "auto",
                            "pnl": r["pnl"], "costs": 0.0, "r_multiple": r.get("r"),
                            "opened_at": (o.get("result") or {}).get("created"),
                            "closed_at": r.get("closed_at") or o["updated"],
                            "close_reason": r.get("reason"), "interval": o.get("interval") or "unknown"})
        return sorted(out, key=lambda t: t["closed_at"])

    def main(self):
        """The account that automatic trades use now, as the screens show it."""
        name = config.AUTO_ACCOUNT
        a, e = self.adapters[name], self.engine
        if name == "paper":
            return {"account": name, "ready": True, "why": "", "balance": round(e.broker.balance, 2),
                    "equity": round(e.broker.equity, 2), "positions": a.positions()}
        s, acct = a.sync_state(), a.account()
        orders = {o["id"]: o for o in self.orders(("filled",), 200, "mt5")}
        by_ref = {str((o.get("result") or {}).get("broker_ref")): o for o in orders.values()}
        rows = []
        for p in s.get("positions") or []:
            o = orders.get(p["id"]) or by_ref.get(p["ticket"]) or {}
            rows.append(p | {"order_id": o.get("id"), "auto": o.get("source") == "auto",
                             "opened": (o.get("result") or {}).get("created"),
                             "be_moved": bool((o.get("track") or {}).get("be_moved"))})
        return {"account": name, "ready": acct["ready"], "why": acct["why"],
                "balance": s.get("balance"), "equity": s.get("equity"), "positions": rows}

    def mt5_results(self):
        """The newest finished MT5 trades and what all of them made together."""
        trades = self.mt5_trades()
        told = [t["pnl"] for t in trades if t["pnl"] is not None]
        return {"closed": len(trades), "auto": sum(t["auto"] for t in trades),
                "unknown": len(trades) - len(told),
                "won": sum(x > 0 for x in told), "pnl": round(sum(told), 2), "trades": trades[:50]}

    # ---------------------------------------------------------- reconcile
    def recover(self):
        """At startup: finish the record of orders that a stop cut in half. Nothing
        is ever sent again. Returns the paper orders that turned out filled."""
        held = {(p.get("meta") or {}).get("order_id"): (pid, p)
                for pid, p in self.engine.broker.positions.items()}
        filled = []
        for o in self.orders(("approved", "submitting"), 500):
            pid, p = held.get(o["id"], (None, None))
            res = ExecutionResult(
                trace_id=o["trace_id"], order_id=o["id"], ok=bool(p),
                state="filled" if p else "failed", broker_ref=pid,
                fill_price=p["entry"] if p else None, fill_qty=p["qty"] if p else None,
                error="" if p else "Chronos stopped before this order was placed")
            if self._move(o["id"], (o["state"],), res.state, result=res.model_dump(),
                          reason=res.error):
                self._record(o, res)
                if p:
                    filled.append(self.order(o["id"]))
        return filled

    def reconcile(self):
        """Do the orders and the paper broker agree? Returns the differences."""
        issues = []
        held = self.engine.broker.positions
        by_ref = {(o.get("result") or {}).get("broker_ref"): o
                  for o in self.orders(("filled",), 500, "paper")}
        for ref, o in by_ref.items():
            if ref not in held:
                issues.append({"order": o["id"], "symbol": o["symbol"],
                               "problem": "filled, but the paper broker holds no position"})
        for pid, p in held.items():
            if pid not in by_ref:
                issues.append({"order": None, "symbol": p["symbol"],
                               "problem": "a position without an order"})
        for o in self.orders(("submitting", "unknown")):
            if time.time() - o["updated"] > 60:
                issues.append({"order": o["id"], "symbol": o["symbol"],
                               "problem": f"stuck in state {o['state']}"})
        for i in issues:
            self.alerts.ring("reconcile", f"{i['order']}:{i['symbol']}:{i['problem']}",
                             f"{i['symbol']}: {i['problem']}", "critical", i["symbol"])
        return issues


def _finished(body):
    """{order id and position number: result} from the bridge's report. Bridges before
    2.10 send only `done`: the order id with its profit, for this week."""
    out = {}
    if isinstance(body.get("done"), dict):
        for k, v in body["done"].items():
            if _num(v) is not None:
                out[str(k)[:40]] = {"pnl": _num(v), "price": None, "closed_at": None,
                                    "reason": "closed at the broker"}
    rows = body.get("closed")
    for c in rows[:200] if isinstance(rows, list) else ():
        if isinstance(c, dict) and _num(c.get("pnl")) is not None:
            r = {"pnl": _num(c["pnl"]), "price": _num(c.get("price")), "closed_at": _num(c.get("time")),
                 "reason": str(c.get("reason") or "closed at the broker")[:40]}
            out |= {str(c[k])[:40]: r for k in ("id", "ticket") if c.get(k)}
    return out


def _num(x):
    try:
        v = float(x)
        return v if math.isfinite(v) else None
    except (TypeError, ValueError):
        return None
