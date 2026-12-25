import random
import sqlite3
import threading
import time
import unittest

from tests.support import MARKET, buy, candidate, config, reopen, reset, walk
from chronos_trader import chronos_brain, council
from chronos_trader.core import store as store_mod
from chronos_trader.core.instruments import asset_of
from chronos_trader.core.store import Store


def verdict(conf=60, up=True, prob=0.7, price=100.0, ok=True, feats=None):
    return {"symbol": "BTCUSDT", "interval": "5m", "price": price, "data": {"ok": ok},
            "features": feats if feats is not None else {"ema_trend": 1.0 if up else -1.0},
            "verdict": {"direction": "UP" if up else "DOWN", "confidence": conf,
                        "regime": {"name": "RANGING"}},
            "members": {"chronos": {"score": 40, "detail": {"prob_up": prob}},
                        "news": {"score": -20}, "gemini": {"score": None}}}


class Learning(unittest.TestCase):
    def setUp(self):
        self.e = reset()
        self.i = self.e.pipeline.intelligence

    def fill(self, n, champ, chall, seed=1):
        """n resolved predictions; champ/chall say prob_up given the outcome."""
        rnd = random.Random(seed)
        with self.i.store.db() as c:
            for k in range(n):
                up = rnd.random() < 0.5
                for m, p in (("chronos", champ(up, rnd)), ("chronos_challenger", chall(up, rnd)),
                             ("council", champ(up, rnd))):
                    c.execute("INSERT INTO predictions(ts,symbol,interval,regime,model,score,prob,"
                              "price,horizon,group_id,resolved,went_up,move_pct) VALUES "
                              "(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                              (k * 1800, "BTCUSDT", "5m", "RANGING", m, 0, p, 100, 1800, f"g{k}",
                               k * 1800 + 1, int(up), 0.1))

    def test_votes_are_recorded_then_scored(self):
        self.assertTrue(self.i.record(verdict()))
        self.assertFalse(self.i.record(verdict()), "one open question per market")
        self.assertEqual(self.i.resolve(), [])               # not due yet
        due = time.time() + 2200
        MARKET.set("BTCUSDT", walk(103.0, now=due))
        before = dict(chronos_brain.BRAIN.w)
        got = self.i.resolve(due)
        self.assertEqual(len(got), 1)
        r = self.i.report()
        self.assertEqual(set(r["models"]), {"chronos", "chronos_challenger", "council", "news"})
        self.assertEqual(r["models"]["chronos"]["n"], 1)
        self.assertFalse(r["models"]["chronos"]["enough_data"])
        # the champion is untouched; only the challenger learned
        self.assertEqual(chronos_brain.BRAIN.w, before)
        self.assertEqual(self.i.challenger.live_feedback, 1)

    def test_simulated_data_teaches_nothing(self):
        self.assertFalse(self.i.record(verdict(ok=False)))
        self.i.record(verdict())
        MARKET.source = "SIMULATED"
        self.assertEqual(self.i.resolve(time.time() + 2200), [])
        self.assertEqual(self.i.challenger.live_feedback, 0)

    def test_trade_results_do_not_change_the_champion(self):
        before = dict(chronos_brain.BRAIN.w)
        pos, _ = buy(self.e)
        self.e._manage_positions("BTCUSDT", 98.0, walk(98.0))
        self.assertEqual(self.e.broker.positions, {})
        self.assertEqual(chronos_brain.BRAIN.w, before)

    def test_brier_and_calibration(self):
        self.fill(400, lambda up, r: 0.5, lambda up, r: 0.9 if up else 0.1)
        m = self.i.report()["models"]
        self.assertAlmostEqual(m["chronos"]["brier"], 0.25, 3)
        self.assertAlmostEqual(m["chronos_challenger"]["brier"], 0.01, 3)
        self.assertGreater(m["chronos_challenger"]["skill"], 0.9)
        self.assertEqual(m["chronos_challenger"]["accuracy"], 1.0)
        self.assertLess(m["chronos"]["calibration_error"], 0.06)

    def test_promotion_needs_evidence(self):
        self.assertFalse(self.i.promote()[0])
        self.fill(100, lambda up, r: 0.5, lambda up, r: 0.9 if up else 0.1)
        self.assertFalse(self.i.promote()[0], "too few predictions")

    def test_no_promotion_without_a_clear_gain(self):
        self.fill(400, lambda up, r: r.uniform(.4, .6), lambda up, r: r.uniform(.4, .6))
        self.assertFalse(self.i.compare()["can_promote"])

    def test_better_but_worse_than_guessing(self):
        self.fill(400, lambda up, r: 0.05 if up else 0.95, lambda up, r: 0.3 if up else 0.7)
        c = self.i.compare()
        self.assertFalse(c["can_promote"])
        self.assertIn("guessing", c["why"])

    def test_promotion_copies_and_keeps_a_backup(self):
        chronos_brain.BRAIN.save()
        self.i.challenger.w["rsi_norm"] = 1.234
        self.fill(400, lambda up, r: 0.5, lambda up, r: 0.8 if up else 0.2)
        old = dict(chronos_brain.BRAIN.w)
        self.addCleanup(chronos_brain.BRAIN.w.update, old)
        ok, why = self.i.promote()
        self.assertTrue(ok, why)
        self.assertEqual(chronos_brain.BRAIN.w["rsi_norm"], 1.234)
        self.assertTrue(list(config.DATA_DIR.glob("*.bak.json")))
        # the evidence starts again for the new champion
        self.assertEqual(self.i.compare()["n"], 0)

    def test_a_council_run_can_be_recorded(self):
        MARKET.set("BTCUSDT", walk(100, 300))
        v = council.analyze(asset_of("BTCUSDT"), use_llms=False)
        self.assertTrue(v["data"]["ok"], v["data"])
        self.assertTrue(self.i.record(v))

    def test_the_forecaster_is_scored_but_does_not_vote(self):
        import torch
        from chronos_trader import hf_models

        class Bolt:                          # chronos-forecasting 2.x signature
            def predict_quantiles(self, inputs, prediction_length=None,
                                  quantile_levels=()):
                last = float(inputs[-1])
                q = torch.tensor([[[last * (1 + k / 50) for k in (1, 2, 3, 4, 5)]]
                                  * prediction_length])
                return q, q[..., 2]
        MARKET.set("BTCUSDT", walk(100, 300))
        before = council.analyze(asset_of("BTCUSDT"), use_llms=False)["verdict"]
        hf_models._chronos = Bolt()
        self.addCleanup(setattr, hf_models, "_chronos", None)
        v = council.analyze(asset_of("BTCUSDT"), use_llms=False)
        self.assertGreater(v["members"]["forecaster"]["score"], 0)
        for k in ("direction", "confidence", "score"):
            self.assertEqual(v["verdict"].get(k), before.get(k), k)
        self.assertTrue(self.i.record(v))
        with self.i.store.db() as c:
            self.assertEqual(c.execute("SELECT COUNT(*) FROM predictions WHERE "
                                       "model='forecaster'").fetchone()[0], 1)

    def test_bot_timeframe_survives_a_restart(self):
        from tests.support import reopen
        e = reset()
        self.assertTrue(e.set_interval("1h"))
        self.assertEqual(reopen().interval, "1h")


class Alerts(unittest.TestCase):
    def setUp(self):
        self.e = reset()
        self.a = self.e.pipeline.alerts

    def kinds(self):
        return [x["kind"] for x in self.a.list()]

    def test_rings_once_per_key(self):
        self.assertTrue(self.a.ring("news", "k", "m"))
        self.assertFalse(self.a.ring("news", "k", "m"))
        self.assertTrue(self.a.ring("news", "k2", "m"))
        with self.assertRaises(ValueError):
            self.a.ring("nonsense", "k", "m")

    def test_a_broken_channel_is_harmless(self):
        self.a.sinks.append(lambda a: 1 / 0)
        self.assertTrue(self.a.ring("news", "k", "m"))

    def test_price_rule_rings_once(self):
        self.a.add_rule("BTCUSDT", "above", 101)
        for px in (100, 102, 103):
            self.a.check_prices({"BTCUSDT": px})
        self.assertEqual(self.kinds().count("price"), 1)
        self.assertEqual(self.a.rules(), [])

    def test_position_life(self):
        pos, _ = buy(self.e, rr=4.0)
        self.e.market["BTCUSDT"] = {"symbol": "BTCUSDT", "price": 99.2, "market_open": True}
        p = self.e.pipeline
        p.watch()
        p.watch()
        self.assertEqual(self.kinds().count("stop_near"), 1)
        self.e._manage_positions("BTCUSDT", 101.3, walk(101.3))
        self.assertIn("breakeven", self.kinds())
        self.e._manage_positions("BTCUSDT", 99.0, walk(99.0))
        self.assertIn("stop_hit", self.kinds())
        self.e.day_pnl = -400
        p.watch()
        self.assertIn("daily_limit", self.kinds())

    def test_simulated_quotes_ring_nothing(self):
        self.a.add_rule("BTCUSDT", "above", 1)
        self.e.market["BTCUSDT"] = {"symbol": "BTCUSDT", "price": 99.2, "market_open": True,
                                    "simulated": True}
        self.e.pipeline.watch()
        self.assertNotIn("price", self.kinds())


class Storage(unittest.TestCase):
    def test_audit_detects_changes(self):
        s = reset().pipeline.store
        for i in range(5):
            s.event("t", "x", f"m{i}")
        self.assertEqual(s.verify_audit(), (True, None))
        with s.db() as c:
            c.execute("UPDATE events SET message='other' WHERE seq=3")
        self.assertEqual(s.verify_audit(), (False, 3))

    def test_a_recent_audit_is_only_continued(self):
        s = reset().pipeline.store
        for i in range(3):
            s.event("t", "x", f"m{i}")
        self.assertEqual(s.verify_audit(max_age=60), (True, None))
        s.event("t", "x", "new")
        with s.db() as c:
            c.execute("UPDATE events SET message='other' WHERE seq=4")
        self.assertEqual(s.verify_audit(max_age=60), (False, 4))     # a new row is always checked
        with s.db() as c:
            c.execute("UPDATE events SET message='new' WHERE seq=4")
            c.execute("UPDATE events SET message='other' WHERE seq=2")
        self.assertEqual(s.verify_audit(max_age=60), (False, 2))     # a failure is not remembered as good
        with s.db() as c:
            c.execute("UPDATE events SET message='m1' WHERE seq=2")
        self.assertEqual(s.verify_audit(max_age=60), (True, None))
        with s.db() as c:
            c.execute("UPDATE events SET message='other' WHERE seq=2")
        self.assertEqual(s.verify_audit(max_age=0), (False, 2))      # and a full check finds an old change

    def test_reading_does_not_wait_for_a_writer(self):
        s = reset().pipeline.store
        s.kv_set("a", 1)
        got = []
        with s.db() as c:
            c.execute("UPDATE kv SET v='2' WHERE k='a'")
            t = threading.Thread(target=lambda: got.append(s.kv_get("a")))
            t.start()
            t.join(5)
            self.assertEqual(got, [1])          # answered, with what was saved last
        self.assertEqual(s.kv_get("a"), 2)
        with self.assertRaises(sqlite3.OperationalError), s.read() as c:
            c.execute("DELETE FROM kv")

    def test_many_at_once(self):
        s = reset().pipeline.store
        self.assertEqual(s.get_many([]), {})
        self.assertEqual(s.get_many(str(i) for i in range(1200)), {})

    def test_migration_keeps_data_and_makes_a_backup(self):
        reset()
        path = config.DATA_DIR / "m.db"
        s = Store(path)
        s.kv_set("a", 1)
        real = store_mod.MIGRATIONS
        self.addCleanup(setattr, store_mod, "MIGRATIONS", real)
        store_mod.MIGRATIONS = real + ["ALTER TABLE kv ADD COLUMN note TEXT;"]
        s2 = Store(path)
        self.assertEqual(s2.kv_get("a"), 1)
        bak = config.DATA_DIR / f"m.db.v{len(real)}.bak"
        self.assertTrue(bak.exists())
        old = sqlite3.connect(bak)
        self.assertEqual(old.execute("SELECT v FROM kv WHERE k='a'").fetchone()[0], "1")
        old.close()
        store_mod.MIGRATIONS = real
        with self.assertRaisesRegex(RuntimeError, "newer"):
            Store(path)

    def test_a_failed_write_leaves_nothing(self):
        s = reset().pipeline.store
        with self.assertRaises(sqlite3.Error):
            with s.db() as c:
                c.execute("INSERT INTO kv VALUES ('x','1',0)")
                c.execute("INSERT INTO nowhere VALUES (1)")
        self.assertIsNone(s.kv_get("x"))

    def test_old_paper_state_still_loads(self):
        """trader_state.json as the version before 2.0 wrote it."""
        import json
        from chronos_trader import trader
        reset()
        trader.STATE_PATH.write_text(json.dumps({"balance": 9500, "history": []}))
        trader.JOURNAL_PATH.write_text(json.dumps([{"outcome": "WIN", "pnl": 5,
                                                    "close_reason": "TP hit"}]))
        e = reopen()
        self.assertEqual(e.broker.balance, 9500)
        self.assertEqual(e.get_journal()["stats"]["wins"], 1)


class Api(unittest.TestCase):
    """The dashboard's endpoints answer, with nothing invented when empty."""

    def setUp(self):
        from tests.test_security import client
        from chronos_trader.core import security
        self.e = reset()
        self.c = client(authorization=f"Bearer {security.api_token()}")

    def test_each_timeframe_is_counted_separately(self):
        for symbol, iv in (("BTCUSDT", "5m"), ("ETHUSDT", "1h")):
            pos, _ = buy(self.e, symbol, interval=iv)
            self.e.manual_close(pos["id"])
        store, self.e.interval = self.e.pipeline.store, "1h"
        self.assertEqual({r["symbol"]: r["interval"] for r in store.list("performance")},
                         {"BTCUSDT": "5m", "ETHUSDT": "1h"})
        # as written before the timeframe was kept: the order still says it
        with store.db() as c:
            c.execute("UPDATE objects SET body = json_remove(body, '$.interval') "
                      "WHERE kind = 'performance'")
        get = lambda q="": self.c.get("/api/v2/analytics" + q).json()
        self.assertEqual(get()["overall"]["trades"], 2)
        d = get("?interval=1h")
        self.assertEqual((d["overall"]["trades"], d["interval"], d["bot_interval"]), (1, "1h", "1h"))
        self.assertEqual({k: v["trades"] for k, v in d["by_interval"].items()}, {"5m": 1, "1h": 1})
        self.assertEqual([s["trades"] for s in d["setups"]], [1])
        self.assertEqual(get("?interval=4h")["overall"], {"trades": 0})
        # neither the trade nor its order says it: not guessed
        with store.db() as c:
            c.execute("UPDATE objects SET body = json_set(body, '$.order_id', 'gone') "
                      "WHERE kind = 'performance'")
        self.assertEqual(set(get()["by_interval"]), {"unknown"})

    def test_money_made_and_lost(self):
        from datetime import datetime
        from chronos_trader.core import money
        now = datetime(2026, 12, 25, 12).timestamp()               # a Friday
        t = lambda pnl, d, s="A": {"symbol": s, "pnl": pnl, "closed_at": now - d * 86400}
        r = money.account([t(10, 0), t(-4, 0, "B"), t(-3, 2), t(5, 10), t(-20, 40, "B"), t(0, 0),
                           t(None, 0)], now)
        self.assertEqual((r["all"]["profit"], r["all"]["loss"], r["all"]["net"]), (15, -27, -12))
        self.assertEqual((r["all"]["trades"], r["all"]["won"], r["all"]["lost"], r["unknown"]),
                         (6, 2, 3, 1))
        self.assertEqual([(p["name"], p["profit"], p["loss"]) for p in r["periods"]],
                         [("today", 10, -4), ("this week", 10, -7), ("this month", 15, -7),
                          ("all time", 15, -27)])
        self.assertEqual([(m["symbol"], m["net"]) for m in r["markets"]], [("B", -24), ("A", 12)])

    def test_money_screen_agrees_with_the_balance(self):
        for symbol in ("BTCUSDT", "ETHUSDT"):
            pos, _ = buy(self.e, symbol)
            self.e.manual_close(pos["id"])
        buy(self.e, "SOLUSDT")
        d = self.c.get("/api/v2/money").json()
        p = d["paper"]
        self.assertEqual((p["all"]["trades"], p["open_trades"], p["not_listed"]), (2, 1, 0))
        self.assertAlmostEqual(p["balance"] - p["start_balance"], p["all"]["net"], delta=0.02)
        self.assertEqual(d["mt5"]["all"]["trades"], 0)              # never mixed

    def test_empty_state(self):
        for path in ("overview", "candidates", "orders", "risk", "study", "alerts",
                     "intelligence", "analytics", "reconcile", "markets", "money"):
            r = self.c.get(f"/api/v2/{path}")
            self.assertEqual(r.status_code, 200, f"{path}: {r.text}")
        self.assertEqual(self.c.get("/api/v2/analytics").json()["overall"], {"trades": 0})
        for path in ("status", "market", "analysis", "signals", "journal", "activity", "perf",
                     "selection", "scoreboard", "logs", "final", "watchlist", "vault",
                     "backtest", "micro", "reference", "candles/BTCUSDT"):
            self.assertEqual(self.c.get(f"/api/{path}").status_code, 200, path)

    def test_ticket_and_approval_over_http(self):
        cid = candidate(self.e).id
        t = self.c.post(f"/api/v2/candidates/{cid}/ticket", json={}).json()
        bad = self.c.post(f"/api/v2/orders/{t['id']}/approve", json={"fingerprint": "0" * 32})
        self.assertEqual(bad.status_code, 409)
        ok = self.c.post(f"/api/v2/orders/{t['id']}/approve",
                         json={"fingerprint": t["fingerprint"]})
        self.assertTrue(ok.json()["ok"], ok.text)
        self.assertEqual(len(self.c.get("/api/status").json()["open_positions"]), 1)
        h = self.c.get(f"/api/v2/trace/{t['trace_id']}").json()
        self.assertGreater(len(h["events"]), 3)

    def test_calculator_never_trades(self):
        r = self.c.post("/api/v2/size", json={"symbol": "BTCUSDT", "side": "BUY",
                                              "entry": 100, "stop": 99}).json()
        self.assertGreater(r["size"]["qty"], 0)
        self.assertEqual(r["risk"]["verdict"], "PASS", r["risk"]["reasons"])
        self.assertEqual(self.c.get("/api/v2/orders").json()["orders"], [])

    def test_study_over_http(self):
        MARKET.set("BTCUSDT", walk(100, 700, "15m", vol=0.003), "15m")
        r = self.c.post("/api/v2/study", json={"symbol": "BTCUSDT", "bars": 700, "runs": 1000})
        self.assertEqual(r.status_code, 200, r.text)
        for _ in range(120):
            s = self.c.get("/api/v2/study").json()
            if not s["running"]:
                break
            time.sleep(0.25)
        self.assertEqual(s["error"], "")
        self.assertIn("expectancy_r", s["result"]["replay"]["metrics"])


if __name__ == "__main__":
    unittest.main()
