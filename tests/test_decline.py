import json
import random
import time
import unittest

from tests.support import config, reset
from chronos_trader import chronos_brain
from chronos_trader.core import decline

DAY = 86400


def forecasts(n, prob, seed=1, each=1, start=0):
    """n forecasts, `each` of them made at the same time with the same outcome."""
    rnd, out = random.Random(seed), []
    for k in range(n // each):
        up = rnd.random() < 0.5
        out += [{"ts": start + k * 1800, "horizon": 1800, "prob": prob(up, rnd), "went_up": int(up)}
                for _ in range(each)]
    return out


def trades(rs, name="flag", start=0, per_day=2):
    return [{"strategy": name, "r_multiple": r, "closed_at": start + i * DAY / per_day}
            for i, r in enumerate(rs)]


good = lambda up, r: 0.7 if up else 0.3
bad = lambda up, r: 0.3 if up else 0.7
mixed = lambda up, r: r.uniform(0.3, 0.7)


class Forecasts(unittest.TestCase):
    def test_a_clear_decline_is_found(self):
        d = decline.drift(forecasts(300, good) + forecasts(100, bad, 2, start=300 * 1800))
        self.assertTrue(d["worse"] and d["alert"])
        self.assertGreater(d["now"], d["before"])

    def test_getting_better_is_not_a_decline(self):
        d = decline.drift(forecasts(300, bad) + forecasts(100, good, 2, start=300 * 1800))
        self.assertFalse(d["worse"])

    def test_no_change_rarely_raises_an_alarm(self):
        got = [decline.drift(forecasts(400, mixed, s)) for s in range(200)]
        self.assertLess(sum(d["worse"] for d in got), 14)          # about 1 in 40 expected
        self.assertLessEqual(sum(d["alert"] for d in got), 3)

    def test_forecasts_made_together_count_once(self):
        """Twenty markets moving as one: the old method cried wolf."""
        got = [decline.drift(forecasts(1200, lambda up, r: 0.7, s, each=20)) for s in range(200)]
        self.assertLess(sum(d["worse"] for d in got), 24)

    def test_too_little_says_nothing(self):
        self.assertIsNone(decline.drift(forecasts(199, mixed)))
        self.assertIsNone(decline.drift(forecasts(400, mixed, each=100)))      # four moments

    def test_shifted_inputs(self):
        rnd = random.Random(3)
        rows = [{"rsi": rnd.gauss(0, 1), "adx": rnd.gauss(2 if k >= 300 else 0, 1), "flat": 0.0,
                 "bias": 1.0} for k in range(400)]
        got = decline.shifted_inputs(rows, range(400))
        self.assertEqual(([s["input"] for s in got["shifted"]], got["checked"]), (["adx"], 3))
        self.assertIsNone(decline.shifted_inputs(rows[:150], range(150)))
        self.assertIsNone(decline.shifted_inputs(rows, [k // 100 for k in range(400)]))


class Setups(unittest.TestCase):
    def one(self, ts, **study):
        return decline.setups(ts, lambda s: study.get(s))[0]

    def rs(self, mean, n, seed=1):
        rnd = random.Random(seed)
        return [rnd.gauss(mean, 0.5) for _ in range(n)]

    def test_states(self):
        self.assertEqual(self.one(trades(self.rs(-1, 19)))["state"], "too few")
        self.assertEqual(self.one(trades(self.rs(-1, 40), per_day=20))["state"], "too few")
        r = self.one(trades(self.rs(-1, 30)))
        self.assertEqual((r["state"], r["alert"]), ("losing", True))
        self.assertEqual(self.one(trades(self.rs(0.3, 30)))["state"], "ok")
        r = self.one(trades(self.rs(1.5, 40) + self.rs(0.3, 20, 2)))
        self.assertEqual((r["state"], r["alert"]), ("getting worse", True))
        r = self.one(trades(self.rs(0.1, 40)), flag={"expectancy_r": 0.8, "expectancy_ci95": [0.7, 0.9]})
        self.assertEqual(r["state"], "below study")

    def test_equal_results_and_missing_results(self):
        ts = trades([0.5] * 30) + [{"strategy": "flag", "r_multiple": None, "closed_at": 1}]
        self.assertEqual((self.one(ts)["trades"], self.one(ts)["state"]), (30, "ok"))
        self.assertEqual(decline.setups([]), [])


class InTheApp(unittest.TestCase):
    def setUp(self):
        self.e = reset()
        self.p, self.i = self.e.pipeline, self.e.pipeline.intelligence
        old = {k: getattr(chronos_brain.BRAIN, k) for k in
               ("samples_trained", "live_feedback", "correct", "total_scored")}
        w = dict(chronos_brain.BRAIN.w)
        self.addCleanup(lambda: ([setattr(chronos_brain.BRAIN, k, v) for k, v in old.items()],
                                 chronos_brain.BRAIN.w.update(w)))

    def fill(self, n, start=0, **models):
        rnd = random.Random(5)
        with self.p.store.db() as c:
            for k in range(n):
                up = rnd.random() < 0.5
                for m, p in models.items():
                    t = start + k * 1800
                    c.execute("INSERT INTO predictions(ts,symbol,interval,regime,model,score,prob,"
                              "price,horizon,group_id,resolved,went_up,move_pct) VALUES "
                              "(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                              (t, "BTCUSDT", "5m", "RANGING", m, 0, p(up, rnd), 100, 1800,
                               f"g{start}-{k}", t + 1, int(up), 0.1))

    def promote(self, weight):
        self.i.challenger.w["rsi_norm"] = weight
        self.fill(400, start=time.time(), chronos=mixed, chronos_challenger=good)
        ok, why = self.i.promote()
        self.assertTrue(ok, why)

    def test_rollback_restores_exactly_what_voted(self):
        b = chronos_brain.BRAIN
        b.w["rsi_norm"], b.live_feedback, b.correct = 0.111, 7, 5
        before = dict(b.w)
        self.promote(1.234)
        self.assertEqual(b.w["rsi_norm"], 1.234)
        ok, why = self.i.rollback()
        self.assertTrue(ok, why)
        self.assertEqual((b.w, b.live_feedback, b.correct), (before, 7, 5))
        self.assertEqual(json.loads(chronos_brain.BRAIN_PATH.read_text())["w"], before)
        self.assertEqual(self.p.store.events_of("learning")[0]["data"]["restored"][-9:], ".bak.json")
        self.assertEqual(self.i.rollback()[0], False)              # nothing left to undo
        self.assertEqual(len(list(config.DATA_DIR.glob("*.bak.json"))), 2)

    def test_two_promotions_are_undone_in_order(self):
        b = chronos_brain.BRAIN
        b.w["rsi_norm"] = 0.1
        self.promote(0.2)
        with self.p.store.db() as c:
            c.execute("DELETE FROM predictions")
        self.promote(0.3)
        seen = [b.w["rsi_norm"]]
        for _ in range(2):
            self.assertTrue(self.i.rollback()[0])
            seen.append(b.w["rsi_norm"])
        self.assertEqual(seen, [0.3, 0.2, 0.1])

    def test_a_damaged_backup_changes_nothing(self):
        self.promote(1.234)
        f = config.DATA_DIR / self.p.store.kv_get("promotions")[-1]["previous"]
        for text in ("{", json.dumps({"features": ["old"], "w": {}}),
                     f.read_text().replace('"bias": ', '"bias": NaN, "x": ')):
            f.write_text(text)
            self.assertFalse(self.i.rollback()[0])
            self.assertEqual(chronos_brain.BRAIN.w["rsi_norm"], 1.234)
        self.assertFalse(self.i.report()["rollback"]["possible"])

    def test_the_old_model_is_compared_without_voting(self):
        from tests.test_learning import verdict
        self.promote(1.234)
        self.assertTrue(self.i.record(verdict()))
        with self.p.store.db() as c:
            self.assertEqual(c.execute("SELECT COUNT(*) FROM predictions WHERE model="
                                       "'chronos_previous'").fetchone()[0], 1)
            c.execute("DELETE FROM predictions")
        self.fill(150, start=time.time() + 10, chronos=bad, chronos_previous=good, council=bad)
        r = self.i.report()
        self.assertLess(r["rollback"]["z"], -2)
        self.assertEqual(r["rollback"]["n"], 150)

    def test_the_same_hours_do_not_allow_a_promotion(self):
        self.fill(400, chronos=mixed, chronos_challenger=good)
        self.assertTrue(self.i.compare()["can_promote"])
        with self.p.store.db() as c:
            c.execute("UPDATE predictions SET ts = 0")
        c = self.i.compare()
        self.assertEqual((c["can_promote"], c["why"]), (False, "all shared forecasts come from the same few hours"))

    def test_an_alert_rings_once_and_changes_nothing(self):
        self.fill(300, chronos=good)
        self.fill(100, start=300 * 1800, chronos=bad)
        w = dict(chronos_brain.BRAIN.w)
        rows = decline.setups(trades([-1.0, -0.8] * 20))
        models = self.i.report()["models"]
        self.assertEqual(decline.ring(self.p.alerts, models, rows, 1000), 2)
        self.assertEqual(decline.ring(self.p.alerts, models, rows, 2000), 0)
        self.assertEqual(decline.ring(self.p.alerts, models, rows, 9 * DAY), 2)
        self.assertEqual(chronos_brain.BRAIN.w, w)

    def test_the_api(self):
        from tests.test_security import client
        from chronos_trader.core import security
        self.assertEqual(client().post("/api/v2/intelligence/rollback", json={"confirm": True}).status_code, 401)
        c = client(authorization=f"Bearer {security.api_token()}")
        self.assertEqual(c.post("/api/v2/intelligence/rollback", json={"confirm": True}).status_code, 409)
        self.assertEqual(c.post("/api/v2/intelligence/rollback", json={}).status_code, 422)
        self.assertFalse(c.get("/api/v2/intelligence").json()["rollback"]["possible"])
        self.assertEqual(c.get("/api/v2/analytics").json()["setups"], [])


if __name__ == "__main__":
    unittest.main()
