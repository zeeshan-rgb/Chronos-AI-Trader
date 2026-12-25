import json
import threading
import time
import unittest
from unittest import mock
from datetime import datetime, timezone

from tests.support import MARKET, buy, candidate, config, reopen, reset, walk
from chronos_trader import news
from chronos_trader.core import risk, sizing
from chronos_trader.core.gateway import AUTO, Refused, fingerprint
from chronos_trader.core.contracts import ExitPlan, OrderIntent
from chronos_trader.core.instruments import asset_of, spec_for

L = config.RISK_LIMITS


def sized(symbol="BTCUSDT", entry=100.0, stop=99.0, capital=10_000, pct=1.0, fx=1.0,
          margin=1e9, notional=1e9, position=1e9, mult=1.0):
    return sizing.size("t", spec_for(asset_of(symbol)), entry, stop, capital, pct, fx,
                       free_margin=margin, max_notional=notional, max_position=position,
                       mult=mult)


class Sizing(unittest.TestCase):
    def test_costs_are_inside_the_risk_budget(self):
        s = sized()
        self.assertAlmostEqual(s.risk_amount, 100, 2)
        self.assertLess(s.qty, 100)
        self.assertGreater(s.est_costs, 0)

    def test_the_smallest_limit_wins(self):
        self.assertEqual(sized(notional=500).limited_by, "exposure limit")
        self.assertEqual(sized(margin=300).limited_by, "free margin")
        self.assertEqual(sized(position=3300).limited_by, "limit for one trade")

    def test_quote_currency_is_converted(self):
        spec = spec_for(asset_of("USDJPY"))
        self.assertEqual((spec.base, spec.quote), ("USD", "JPY"))
        s = sized("USDJPY", 150.0, 149.0, fx=1 / 150)
        self.assertAlmostEqual(s.qty * 1.0 / 150, 100, delta=8)
        self.assertEqual(s.qty % 1000, 0)

    def test_no_rate_no_trade(self):
        s = sized("USDJPY", 150.0, 149.0, fx=None)
        self.assertEqual(s.qty, 0)
        self.assertIn("exchange rate", s.problems[0])

    def test_whole_shares_and_too_small(self):
        self.assertEqual(sized("AAPL", 230.0, 225.0).qty % 1, 0)
        s = sized("AAPL", 230.0, 225.0, capital=100)
        self.assertEqual(s.qty, 0)
        self.assertIn("smallest order", s.problems[0])

    def test_multiplier_can_only_shrink(self):
        self.assertEqual(sized(mult=5).qty, sized().qty)
        self.assertLess(sized(mult=0.5).qty, sized().qty)


def judge(side="BUY", entry=100, stop=99, target=102, size=None, symbol="BTCUSDT",
          typ="crypto", limits=None, **ctx):
    c = risk.Context(**({"capital": 10_000, "equity": 10_000, "day_pnl": 0, "week_pnl": 0,
                         "loss_streak": 0, "data_ok": True, "market_open": True,
                         "now": 1000.0} | ctx))
    return risk.evaluate("t", symbol=symbol, asset_type=typ, side=side, entry=entry, stop=stop,
                         target=target, size=size or sized(position=3300), ctx=c, limits=limits or L)


def _pass(r):
    return next(x["ok"] for x in r.rules if x["rule"] == "size of one trade")


def held(symbol="ETHUSDT", side="BUY", typ="crypto", qty=1.0, sl=99.0):
    return {"symbol": symbol, "side": side, "entry": 100.0, "sl": sl, "qty": qty,
            "meta": {"asset_type": typ}}


class Risk(unittest.TestCase):
    def test_one_trade_cannot_take_the_whole_account(self):
        self.assertTrue(_pass(judge()))
        r = judge(size=sized(position=1e9))
        self.assertEqual((r.verdict, _pass(r)), ("BLOCK", False))
        # a small move between ticket and order does not block it
        self.assertTrue(_pass(judge(size=sized(position=3340))))
        self.assertFalse(_pass(judge(size=sized(position=3400))))

    def test_a_trade_under_ten_cents_is_skipped(self):
        def ok(value):
            r = judge(size=sized(position=value))
            return r.verdict, next(x["ok"] for x in r.rules if x["rule"] == "smallest trade")
        self.assertEqual(ok(0.09), ("BLOCK", False))
        self.assertEqual(ok(0.10), ("PASS", True))
        self.assertEqual(ok(0.11), ("PASS", True))
        # no size at all is reported once, not twice
        r = judge(size=sized(position=0))
        self.assertEqual(r.verdict, "BLOCK")
        self.assertNotIn("smallest trade", "; ".join(r.reasons))

    def test_costs_over_a_tenth_of_the_risk_are_skipped(self):
        from tests.support import COST_LIMIT
        self.assertEqual(COST_LIMIT, 10.0)
        lim = L | {"max_cost_pct_of_risk": COST_LIMIT}
        def cost(stop):
            r = judge(entry=100, stop=stop, target=100 + 3 * (100 - stop),
                      size=sized(stop=stop, position=3300), limits=lim)
            x = next(x for x in r.rules if x["rule"] == "trading costs")
            return r.verdict, x["ok"], x["actual"]
        # crypto costs 0.26% of the price both ways
        self.assertEqual(cost(99)[:2], ("BLOCK", False))      # 1% stop: 26%
        self.assertAlmostEqual(cost(99)[2], 26, delta=1)
        self.assertEqual(cost(97)[:2], ("PASS", True))        # 3% stop: 8.7%
        self.assertEqual(cost(97.5)[:2], ("BLOCK", False))    # 2.5% stop: 10.4%

    def test_a_real_ticket_is_blocked_when_costs_are_high(self):
        from tests.support import COST_LIMIT
        e = reset()
        with mock.patch.dict(L, max_cost_pct_of_risk=COST_LIMIT):
            t = e.pipeline.prepare(candidate(e, risk=1.0).id)
            self.assertEqual(t["state"], "blocked")
            self.assertIn("trading costs", t["reason"])
            t = e.pipeline.prepare(candidate(e, risk=4.0).id)
            self.assertEqual(t["state"], "awaiting_approval", t["reason"])

    def test_pass(self):
        r = judge()
        self.assertEqual((r.verdict, r.reasons), ("PASS", []))
        self.assertGreater(len(r.rules), 15)

    def test_each_rule_blocks_on_its_own(self):
        cases = {
            "kill switch": dict(killed="x"), "market open": dict(market_open=False),
            "market data": dict(data_ok=False, data_problems=["stale"]),
            "news": dict(news_block="USD CPI in 5 min"),
            "account": dict(equity=0), "stop": dict(stop=101),
            "reward to risk": dict(target=100.5),
            "position size": dict(size=sized("AAPL", 230.0, 225.0, capital=100)),
            "risk per trade": dict(size=sized(pct=3)),
            "daily loss": dict(day_pnl=-270), "weekly loss": dict(week_pnl=-570),
            "open risk": dict(positions=[held(qty=470)]),
            "total exposure": dict(positions=[held(qty=199, sl=100)]),
            "margin": dict(used_margin=9_900),
            "open positions": dict(positions=[held(f"X{i}", typ="stock") for i in range(6)]),
            "one position per symbol": dict(positions=[held("BTCUSDT", "SELL")]),
            "correlation": dict(positions=[held(), held("SOLUSDT")]),
            "losing streak": dict(loss_streak=5), "cooldown": dict(cooldown_until=5000)}
        for name, kw in cases.items():
            r = judge(**kw)
            self.assertEqual(r.verdict, "BLOCK", name)
            self.assertIn(name, [x["rule"] for x in r.rules if not x["ok"]], name)

    def test_currency_correlation_looks_through_pairs(self):
        """Buying EURUSD and selling USDJPY are the same bet against the dollar."""
        eur, jpy = held("EURUSD", "BUY", "forex"), held("USDJPY", "SELL", "forex")
        kw = dict(symbol="GBPUSD", typ="forex", positions=[eur, jpy])
        r = judge(side="BUY", **kw)
        self.assertIn("correlation", " ".join(r.reasons))
        r = judge(side="SELL", stop=101, target=98, **kw)
        self.assertNotIn("correlation", " ".join(r.reasons))

    def test_no_score_is_an_input(self):
        import inspect
        names = set(inspect.signature(risk.evaluate).parameters) | \
            set(risk.Context.__dataclass_fields__)
        for word in ("confidence", "score", "council", "ai"):
            self.assertFalse([n for n in names if word in n.split("_")], word)


class Gateway(unittest.TestCase):
    def setUp(self):
        self.e = reset()
        self.p, self.g = self.e.pipeline, self.e.pipeline.gateway

    def ticket(self, symbol="BTCUSDT", **kw):
        t = self.p.prepare(candidate(self.e, symbol, **kw).id)
        self.assertEqual(t["state"], "awaiting_approval", t["reason"])
        return t

    def refused(self, fn, *a, word=""):
        with self.assertRaises(Refused) as r:
            fn(*a)
        self.assertIn(word, str(r.exception))

    def test_nothing_trades_before_approval(self):
        self.ticket()
        self.assertEqual(self.e.broker.positions, {})

    def test_full_path_is_traceable(self):
        pos, t = buy(self.e)
        self.assertGreater(pos["entry"], 100)                # spread and slippage
        self.e.manual_close(pos["id"])
        o = self.g.order(t["id"])
        self.assertEqual(o["state"], "closed")
        h = self.p.store.history(t["trace_id"])
        stages = [x["stage"] for x in h["events"]]
        for s in ("risk", "ticket", "approval", "execution", "closed"):
            self.assertIn(s, stages)
        kinds = {x["kind"] for x in h["objects"]}
        self.assertLessEqual({"candidate", "execution", "performance"}, kinds)
        self.assertEqual(self.p.store.verify_audit(), (True, None))

    def test_wrong_fingerprint(self):
        t = self.ticket()
        for fp in ("", "0" * 32, None):
            self.refused(self.p.approve, t["id"], fp, word="does not match")
        self.assertEqual(self.e.broker.positions, {})

    def test_every_material_change_changes_the_fingerprint(self):
        t = self.ticket()
        i, plan = OrderIntent(**t["intent"]), ExitPlan(**t["plan"])
        base = fingerprint(i, plan)
        self.assertEqual(base, t["fingerprint"])
        for k, v in {"symbol": "ETHUSDT", "qty": i.qty * 1.01, "stop": i.stop * 0.999,
                     "targets": [i.targets[0] * 1.01], "price_high": i.price_high * 1.001,
                     "price_low": i.price_low * .99, "adapter": "mt5", "side": "SELL",
                     "action": "CLOSE"}.items():
            self.assertNotEqual(base, fingerprint(i.model_copy(update={k: v}), plan), k)
        self.assertNotEqual(base, fingerprint(i, plan.model_copy(update={"trail_atr": 9})))

    def test_a_tampered_order_is_refused(self):
        t = self.ticket()
        with self.p.store.db() as c:
            body = json.loads(c.execute("SELECT body FROM orders").fetchone()[0])
            body["intent"]["qty"] *= 5
            c.execute("UPDATE orders SET body=?", (json.dumps(body),))
        self.refused(self.p.approve, t["id"], t["fingerprint"], word="does not match")

    def test_ticket_expires(self):
        t = self.ticket()
        with self.p.store.db() as c:
            body = json.loads(c.execute("SELECT body FROM orders").fetchone()[0])
            body["expires"] = time.time() - 1
            c.execute("UPDATE orders SET body=?", (json.dumps(body),))
        self.refused(self.p.approve, t["id"], t["fingerprint"], word="expired")

    def test_double_click_and_race_give_one_position(self):
        t = self.ticket()
        results = []

        def go():
            try:
                results.append(self.p.approve(t["id"], t["fingerprint"])["ok"])
            except Refused:
                results.append(False)
        ts = [threading.Thread(target=go) for _ in range(8)]
        [x.start() for x in ts]
        [x.join() for x in ts]
        self.assertEqual(sum(results), 1)
        self.assertEqual(len(self.e.broker.positions), 1)

    def test_same_setup_has_one_ticket_and_one_trade(self):
        c = candidate(self.e)
        a, b = self.p.prepare(c.id), self.p.prepare(c.id)
        self.assertEqual(a["id"], b["id"])
        self.p.approve(a["id"], a["fingerprint"])
        self.refused(self.p.prepare, c.id, word="triggered")

    def test_two_tickets_cannot_beat_the_position_limit(self):
        a, b = self.ticket(), self.ticket()                  # two ideas, one symbol
        self.p.approve(a["id"], a["fingerprint"])
        self.refused(self.p.approve, b["id"], b["fingerprint"], word="already open")
        self.assertEqual(len(self.e.broker.positions), 1)

    def test_price_outside_the_band(self):
        t = self.ticket()
        MARKET.set("BTCUSDT", walk(100.6))
        self.refused(self.p.approve, t["id"], t["fingerprint"], word="band")
        self.assertEqual(self.g.order(t["id"])["state"], "blocked")

    def test_data_is_checked_again_at_sending(self):
        for source, now in (("SIMULATED", None), ("binance", time.time() - 3600)):
            self.setUp()
            t = self.ticket()
            MARKET.source = source
            MARKET.set("BTCUSDT", walk(100.0, now=now))
            self.refused(self.p.approve, t["id"], t["fingerprint"], word="market data")
            self.assertEqual(self.e.broker.positions, {})

    def test_simulated_data_blocks_the_ticket(self):
        MARKET.source = "SIMULATED"
        t = self.p.prepare(candidate(self.e).id)
        self.assertEqual(t["state"], "blocked")
        self.refused(self.p.approve, t["id"], t["fingerprint"], word="blocked")

    def test_a_block_cannot_be_approved_whatever_the_score(self):
        self.e.day_pnl = -290
        t = self.p.prepare(candidate(self.e, setup_score=100).id)
        self.assertEqual(t["state"], "blocked")
        self.assertIn("daily loss", t["reason"])
        self.refused(self.p.approve, t["id"], "0" * 32)

    def test_unconfirmed_and_expired_setups(self):
        self.refused(self.p.prepare, candidate(self.e, status="potential").id, word="not confirmed")
        self.refused(self.p.prepare, candidate(self.e, expires_at=time.time() - 1).id,
                     word="expired")

    def test_news_blackout(self):
        when = datetime.fromtimestamp(time.time() + 300, timezone.utc).isoformat()
        news.ENGINE.calendar = [{"title": "CPI", "country": "USD", "impact": "High",
                                 "date": when}]
        t = self.p.prepare(candidate(self.e).id)
        self.assertIn("CPI", t["reason"])
        news.ENGINE.calendar[0]["country"] = "JPY"
        self.ticket("ETHUSDT")

    def test_a_real_ticket_uses_at_most_a_third(self):
        t = self.ticket()
        self.assertEqual(t["size"]["limited_by"], "limit for one trade")
        self.assertLessEqual(t["size"]["notional"], 3300.01)
        self.assertGreater(t["size"]["notional"], 3000)

    def test_auto_is_paper_only_and_needs_the_switch(self):
        t = self.ticket()
        self.refused(self.g.approve, t["id"], t["fingerprint"], AUTO, word="paper")
        self.e.auto_trade = True
        self.assertEqual(self.g.approve(t["id"], t["fingerprint"], AUTO)["state"], "filled")

    def test_your_own_exit_plan(self):
        c = candidate(self.e)
        t = self.p.prepare(c.id, stop_rule="percent", stop_value=2.0, target_r=3.0,
                           max_hold_min=30)
        i = t["intent"]
        self.assertAlmostEqual(i["price"] - i["stop"], i["price"] * 0.02, 6)
        self.assertAlmostEqual((i["targets"][0] - i["price"]) / (i["price"] - i["stop"]), 3, 6)
        self.assertEqual(t["plan"]["max_hold_sec"], 1800)

    def choose(self, best=3.0, mode="auto"):
        """The Time Machine says `best`; returns how often it was asked."""
        from unittest import mock
        from chronos_trader.core import timemachine as tm
        self.addCleanup(setattr, config, "TARGETS", config.TARGETS)
        config.TARGETS = mode
        said = {"status": "ok", "today": 2.0, "best": best, "why": "test", "rows": [],
                "runs": 1, "seed": 1, "days": 30, "candles": 48}
        m = mock.patch.object(tm, "compare_targets", return_value=said)
        self.addCleanup(m.stop)
        return m.start()

    def test_auto_target_moves_the_target_and_nothing_else(self):
        self.choose(mode="report")
        old = self.p.prepare(candidate(self.e).id)
        config.TARGETS = "auto"
        new = self.p.prepare(candidate(self.e).id)
        rr = lambda t: (t["plan"]["target"] - t["plan"]["entry"]) / (t["plan"]["entry"] - t["plan"]["stop"])
        self.assertAlmostEqual(rr(new), 3, 6)
        self.assertLess(rr(old), 2.01)
        self.assertIsNone(old["target_check"])
        self.assertTrue(new["target_check"]["changed"])
        same = lambda t: {k: v for k, v in t["plan"].items() if k not in ("target", "trace_id", "created")}
        self.assertEqual(same(old), same(new))                    # the stop above all
        self.assertEqual(old["size"]["qty"], new["size"]["qty"])
        r = self.p.approve(new["id"], new["fingerprint"])
        p = self.e.broker.positions[r["position_id"]]
        self.assertEqual((p["tp"], p["sl"]), (new["plan"]["target"], old["plan"]["stop"]))

    def test_your_own_target_beats_the_time_machine(self):
        asked = self.choose()
        t = self.p.prepare(candidate(self.e).id, target_r=2.5)
        self.assertAlmostEqual((t["plan"]["target"] - t["plan"]["entry"])
                               / (t["plan"]["entry"] - t["plan"]["stop"]), 2.5, 6)
        asked.assert_not_called()

    def test_auto_target_cannot_rescue_a_refused_trade(self):
        self.choose(best=5.0)
        t = self.p.prepare(candidate(self.e, rr=0.8).id)
        self.assertEqual(t["state"], "blocked")
        self.assertIn("reward to risk", t["reason"])

    def test_a_failed_target_check_keeps_the_usual_target(self):
        self.choose().side_effect = RuntimeError("boom")
        c = candidate(self.e)
        t = self.p.prepare(c.id)
        self.assertEqual((t["state"], t["plan"]["target"]), ("awaiting_approval", c.targets[-1]))
        self.assertEqual(t["target_check"]["status"], "error")

    def test_target_is_worked_out_once_per_version_of_a_setup(self):
        asked, c = self.choose(), candidate(self.e)
        self.p.target_for(c), self.p.target_for(c)
        self.assertEqual(asked.call_count, 1)
        c.stop -= 0.1
        self.p.target_for(c)
        self.assertEqual(asked.call_count, 2)

    def test_declined_setup_can_be_prepared_again(self):
        c = candidate(self.e)
        t = self.p.prepare(c.id)
        self.assertTrue(self.g.decline(t["id"]))
        self.assertNotEqual(self.p.prepare(c.id)["id"], t["id"])

    def test_adapter_failure_is_recorded(self):
        t = self.ticket()

        def boom(*a):
            raise OSError("down")
        self.g.adapters["paper"].submit = boom
        r = self.p.approve(t["id"], t["fingerprint"])
        self.assertFalse(r["ok"])
        self.assertEqual(self.g.order(t["id"])["state"], "failed")
        self.assertIn("execution_failure", [a["kind"] for a in self.p.alerts.list()])

    def test_thin_market_fills_in_part(self):
        MARKET.set("BTCUSDT", [dict(c, v=50.0) for c in walk(100.0)])
        pos, t = buy(self.e)
        self.assertAlmostEqual(pos["qty"], 5.0)
        self.assertLess(pos["qty"], t["intent"]["qty"])


class Broker(unittest.TestCase):
    def setUp(self):
        self.e = reset()
        self.e.interval = "5m"

    def tick(self, symbol, price, rows=None):
        self.e._manage_positions(symbol, price, rows or walk(price))

    def test_stop_and_target(self):
        for px, reason in ((98.5, "SL hit"), (103, "TP hit")):
            self.setUp()
            pos, _ = buy(self.e)
            start = self.e.broker.balance
            self.tick("BTCUSDT", px)
            self.assertEqual(self.e.broker.positions, {})
            j = self.e.journal[-1]
            self.assertEqual(j["close_reason"], reason)
            self.assertAlmostEqual(self.e.broker.balance - start, j["pnl"], 1)
            self.assertGreater(j["costs"], 0)

    def test_r_counts_partials_and_costs(self):
        pos, _ = buy(self.e, rr=4.0)
        qty = pos["qty"]
        self.tick("BTCUSDT", 101.2)
        self.assertAlmostEqual(pos["qty"], qty / 2)
        self.tick("BTCUSDT", 99.9)
        j = self.e.journal[-1]
        self.assertGreater(j["r_multiple"], 0.2)
        self.assertLess(j["r_multiple"], 0.5)

    def test_a_stop_touched_between_looks_is_not_missed(self):
        pos, _ = buy(self.e)
        rows = walk(100.0, now=time.time())
        self.tick("BTCUSDT", 100.0, rows)
        later = [dict(r) for r in rows]
        later[-1]["l"] = 98.0                                # dipped, then came back
        self.tick("BTCUSDT", 100.1, later)
        self.assertEqual(self.e.journal[-1]["close_reason"], "SL hit")

    def test_a_dip_before_the_entry_does_not_count(self):
        pos, _ = buy(self.e)
        rows = walk(100.0)
        rows[-1]["l"] = 95.0
        self.tick("BTCUSDT", 100.0, rows)
        self.tick("BTCUSDT", 100.0, rows)
        self.assertIn(pos["id"], self.e.broker.positions)

    def test_changing_the_timeframe_does_not_replay_old_candles(self):
        pos, _ = buy(self.e)
        self.tick("BTCUSDT", 100.0)
        self.e.interval = "1m"
        rows = walk(100.0, interval="1m")
        for r in rows[:-1]:
            r["l"] = 90.0
        self.tick("BTCUSDT", 100.0, rows)
        self.assertIn(pos["id"], self.e.broker.positions)

    def test_yen_profit_is_in_dollars(self):
        spec = spec_for(asset_of("USDJPY"))
        b = self.e.broker
        pid = b.open("USDJPY", "BUY", 10_000, 150.0, 152.0, 149.0, {}, fx=1 / 150)
        b.mark("USDJPY", 151.0)
        self.assertAlmostEqual(b.positions[pid]["pnl"], 10_000 / 150, 2)
        self.assertEqual(spec.quote, "JPY")

    def test_everything_survives_a_restart(self):
        pos, _ = buy(self.e)
        self.e.day_pnl, self.e.loss_streak = -42.0, 3
        self.e.save()
        e2 = reopen()
        self.assertEqual(list(e2.broker.positions), [pos["id"]])
        self.assertEqual((e2.day_pnl, e2.loss_streak), (-42.0, 3))
        self.assertEqual(e2.pipeline.gateway.reconcile(), [])
        e2._manage_positions("BTCUSDT", 98.0, walk(98.0))
        self.assertEqual(e2.broker.positions, {})

    def test_a_stop_in_the_middle_of_an_order(self):
        """Found live: Chronos stopped between the fill and writing it down."""
        pos, t = buy(self.e)
        other = self.e.pipeline.prepare(candidate(self.e, "ETHUSDT").id)
        with self.e.pipeline.store.db() as c:
            c.execute("UPDATE orders SET state='submitting' WHERE id=?", (t["id"],))
            c.execute("UPDATE orders SET state='approved' WHERE id=?", (other["id"],))
            c.execute("UPDATE objects SET body=json_set(body,'$.status','confirmed') "
                      "WHERE id=?", (t["candidate_id"],))
        self.e.save()
        e2 = reopen()
        e2.running = False                                   # start() runs no loops
        e2.pipeline.start()
        g = e2.pipeline.gateway
        self.assertEqual(g.order(t["id"])["state"], "filled")
        self.assertEqual(g.order(t["id"])["result"]["broker_ref"], pos["id"])
        self.assertEqual(e2.pipeline.candidate(t["candidate_id"]).status, "triggered")
        self.assertEqual(g.order(other["id"])["state"], "failed")
        self.assertEqual(len(e2.broker.positions), 1)        # nothing was sent again
        self.assertEqual(g.reconcile(), [])

    def test_damaged_state_file_is_kept(self):
        from chronos_trader import trader
        trader.STATE_PATH.write_text("{broken", encoding="utf-8")
        reopen()
        self.assertTrue(list(trader.STATE_PATH.parent.glob("*.damaged-*.json")))

    def test_loss_starts_the_cooldown_for_manual_trades_too(self):
        buy(self.e)
        self.tick("BTCUSDT", 98.5)
        t = self.e.pipeline.prepare(candidate(self.e).id)
        self.assertIn("cooldown", t["reason"])

    def test_day_and_week_roll_over(self):
        self.e.day_pnl = self.e.week_pnl = -100
        self.e.day_stamp = "2000-01-01"
        self.e.roll_day()
        self.assertEqual((self.e.day_pnl, self.e.week_pnl), (0.0, -100))

    def test_reconcile_finds_a_lost_position(self):
        buy(self.e)
        self.e.broker.positions.clear()
        issues = self.e.pipeline.gateway.reconcile()
        self.assertEqual(len(issues), 1)


class MT5(unittest.TestCase):
    def setUp(self):
        self.e = reset()
        self.p, self.g = self.e.pipeline, self.e.pipeline.gateway

    def sync(self, demo=True, **kw):
        self.g.mt5_sync({"demo": demo, "currency": "USD", "equity": 10_000,
                         "balance": 10_000, "positions": [], "done": {}} | kw)

    def ticket(self):
        return self.p.prepare(candidate(self.e).id, "mt5")

    def test_paper_trades_never_reach_mt5(self):
        config.MT5_ENABLED = True
        self.sync()
        buy(self.e)
        self.assertEqual(self.g.mt5_commands(), [])

    def test_off_by_default(self):
        self.sync()
        with self.assertRaisesRegex(Refused, "switched off"):
            self.ticket()

    def test_needs_a_recent_report_and_a_demo_account(self):
        config.MT5_ENABLED = True
        with self.assertRaisesRegex(Refused, "not reported"):
            self.ticket()
        self.sync(demo=False)
        with self.assertRaisesRegex(Refused, "not a demo"):
            self.ticket()
        config.LIVE_TRADING_ENABLED = True                   # one switch is not enough
        with self.assertRaisesRegex(Refused, "not a demo"):
            self.ticket()

    def test_demo_flag_must_be_exactly_true(self):
        config.MT5_ENABLED = True
        self.sync(demo="false")
        with self.assertRaisesRegex(Refused, "not a demo"):
            self.ticket()

    def test_delivered_once_then_confirmed(self):
        config.MT5_ENABLED = True
        self.sync()
        t = self.ticket()
        self.assertEqual(self.g.mt5_commands(), [])          # not approved yet
        self.p.approve(t["id"], t["fingerprint"])
        cmd = self.g.mt5_commands()
        self.assertEqual([(c["action"], c["id"]) for c in cmd], [("OPEN", t["id"])])
        self.assertEqual(self.g.mt5_commands(), [])
        self.assertEqual(self.g.mt5_ack({"id": t["id"], "ok": True, "price": 100.1,
                                         "qty": 5, "ticket": "77"}), "filled")
        self.g.mt5_ack({"id": t["id"], "ok": False})         # a late repeat changes nothing
        self.assertEqual(self.g.order(t["id"])["state"], "filled")
        self.g.close_mt5(t["id"])
        self.assertEqual(self.g.mt5_commands()[0]["action"], "CLOSE")

    def test_a_rewritten_comment_does_not_close_the_trade(self):
        config.MT5_ENABLED = True
        self.sync()
        t = self.ticket()
        self.p.approve(t["id"], t["fingerprint"])
        self.g.mt5_commands()
        self.g.mt5_ack({"id": t["id"], "ok": True, "price": 100.1, "qty": 5, "ticket": "77"})
        with self.p.store.db() as c:
            c.execute("UPDATE orders SET updated=updated-60")
        held = {"symbol": "BTCUSDT", "side": "BUY", "qty": 5, "entry": 100.1, "sl": 99}
        self.sync(positions=[held | {"id": "manual-77", "ticket": "77"}])
        self.assertEqual(self.g.order(t["id"])["state"], "filled")
        self.sync(positions=[])                              # gone at the broker
        self.assertEqual(self.g.order(t["id"])["state"], "closed")

    def filled(self):
        config.MT5_ENABLED = True
        self.sync()
        t = self.ticket()
        self.p.approve(t["id"], t["fingerprint"])
        self.g.mt5_commands()
        self.g.mt5_ack({"id": t["id"], "ok": True, "price": 100.0, "qty": 5, "ticket": "77"})
        with self.p.store.db() as c:
            c.execute("UPDATE orders SET updated=updated-60")
        return self.g.order(t["id"])

    def test_the_result_is_kept_and_shown(self):
        o = self.filled()
        lost = -5 * (100.0 - o["plan"]["stop"])
        self.sync(closed=[{"id": "", "ticket": "77", "pnl": lost, "price": o["plan"]["stop"],
                           "time": 1798063381, "reason": "stop hit"}])      # the comment was rewritten
        got = self.g.mt5_results()
        self.assertEqual((got["closed"], got["won"], got["unknown"], got["pnl"]), (1, 0, 0, round(lost, 2)))
        t = got["trades"][0]
        self.assertEqual((t["r"], t["reason"], t["closed_at"], t["entry"]), (-1.0, "stop hit", 1798063381, 100.0))
        rung = next(a for a in self.p.alerts.list() if a["kind"] == "position_closed")
        self.assertIn("stop hit", rung["message"])
        self.assertEqual(self.p.results(), [])                              # not a paper trade
        self.assertEqual(self.p.analytics()["overall"]["trades"], 0)

    def test_a_result_that_comes_late_is_written_once(self):
        o = self.filled()
        self.sync()
        self.assertEqual((self.g.mt5_results()["unknown"], self.g.mt5_results()["pnl"]), (1, 0))
        for _ in range(3):
            self.sync(done={o["id"]: 12.5})                                 # an older bridge
        self.assertEqual((self.g.mt5_results()["won"], self.g.mt5_results()["pnl"]), (1, 12.5))
        said = [e for e in self.p.store.events_of("closed", 50) if "MT5 reported" in e["message"]]
        self.assertEqual(len(said), 1)
        self.sync(closed=[{"id": o["id"], "pnl": 12.5, "price": 102.5, "time": 5, "reason": "target hit"}])
        self.sync(done={o["id"]: 12.5})                                     # does not take it away again
        t = self.g.mt5_results()["trades"][0]
        self.assertEqual((t["price"], t["reason"]), (102.5, "target hit"))
        said = [e for e in self.p.store.events_of("closed", 50) if "MT5 reported" in e["message"]]
        self.assertEqual(len(said), 1)

    def test_a_result_does_not_close_an_open_trade(self):
        o = self.filled()
        self.sync(positions=[{"id": o["id"], "ticket": "77", "symbol": "BTCUSDT", "side": "BUY", "qty": 5,
                              "entry": 100, "sl": 99}], closed=[{"id": o["id"], "pnl": 3}])
        self.assertEqual(self.g.order(o["id"])["state"], "filled")
        self.assertEqual(self.g.mt5_results()["closed"], 0)

    def test_broken_results_are_left_out(self):
        o = self.filled()
        for bad in ("x", [1, None, {"id": o["id"]}, {"id": o["id"], "pnl": "nan"}], {"id": 1}):
            self.sync(closed=bad, done=bad)
        self.assertEqual(self.g.mt5_results()["unknown"], 1)

    def test_no_r_in_another_currency(self):
        o = self.filled()
        self.sync(currency="EUR", closed=[{"id": o["id"], "pnl": -5}])
        self.assertIsNone(self.g.mt5_results()["trades"][0]["r"])

    def test_auto_never_reaches_mt5(self):
        config.MT5_ENABLED = self.e.auto_trade = True
        self.sync()
        t = self.ticket()
        with self.assertRaisesRegex(Refused, "paper"):
            self.g.approve(t["id"], t["fingerprint"], AUTO)

    def test_kill_stops_a_queued_order(self):
        config.MT5_ENABLED = True
        self.sync()
        t = self.ticket()
        self.p.approve(t["id"], t["fingerprint"])
        self.g.kill("stop")
        self.assertEqual(self.g.mt5_commands(), [])

    def test_uncollected_order_dies(self):
        config.MT5_ENABLED = True
        self.sync()
        t = self.ticket()
        self.p.approve(t["id"], t["fingerprint"])
        with self.p.store.db() as c:
            c.execute("UPDATE orders SET updated=updated-600")
        self.assertEqual(self.g.mt5_commands(), [])
        self.assertEqual(self.g.order(t["id"])["state"], "expired")

    def test_unconfirmed_order_is_flagged_and_found_again(self):
        config.MT5_ENABLED = True
        self.sync()
        t = self.ticket()
        self.p.approve(t["id"], t["fingerprint"])
        self.g.mt5_commands()
        with self.p.store.db() as c:
            body = json.loads(c.execute("SELECT body FROM orders").fetchone()[0])
            body["sent_at"] -= 600
            c.execute("UPDATE orders SET body=?", (json.dumps(body),))
        self.sync()
        self.assertEqual(self.g.order(t["id"])["state"], "unknown")
        self.assertIn("reconcile", [a["kind"] for a in self.p.alerts.list()])
        self.sync(positions=[{"id": t["id"], "symbol": "BTCUSDT", "side": "BUY", "qty": 1,
                              "entry": 100, "sl": 99, "tp": 102, "pnl": 0}])
        self.assertEqual(self.g.order(t["id"])["state"], "filled")

    def test_bridge_token(self):
        from tests.test_security import client
        from chronos_trader.core import security
        self.assertEqual(client().get("/mt5/commands").status_code, 401)
        # the dashboard token does not open the bridge, nor the other way round
        self.assertEqual(client(authorization=f"Bearer {security.api_token()}")
                         .get("/mt5/commands").status_code, 401)
        c = client(**{"x-bridge-token": security.bridge_token()})
        self.assertEqual(c.get("/mt5/commands").status_code, 200)
        self.assertEqual(c.get("/api/status").status_code, 401)
        self.assertEqual(c.post("/mt5/ack", json={"id": "nope"}).status_code, 404)


if __name__ == "__main__":
    unittest.main()
