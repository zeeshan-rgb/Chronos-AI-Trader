import time
import unittest
from types import SimpleNamespace
from unittest import mock

from tests.support import candidate, config, reset
from chronos_trader import council, data_health, llm
from chronos_trader.core import research, skeptic, timemachine as tm
from chronos_trader.core.contracts import TradePerformance
from chronos_trader.core.store import Store

NOW = 1_800_000_000.0


def cand(side="BUY", strategy="breakout", regime="BULL_TREND", **kw):
    return SimpleNamespace(direction=side, strategy=strategy, regime=regime, interval="1h",
                           symbol="BTCUSDT", council=kw.pop("council", {}), **kw)


def known(**kw):
    return {"event": "", "record": {"trades": 0}, "study": None, "data": None,
            "evidence": [], "loss_streak": 0} | kw


def look(c=None, risk=100.0, costs=5.0, rr=2.0, drift=0.0, flat_by=None, cost_pct=4.0, **kw):
    return skeptic.review(
        c or cand(), known=known(**kw), size=SimpleNamespace(risk_amount=risk, est_costs=costs),
        rules=[{"rule": "trading costs", "limit": 10.0, "actual": cost_pct}], rr=rr,
        drift=drift, flat_by=flat_by, now=NOW)


def about(r, *weights):
    return sorted(o["about"] for o in r["objections"] if o["weight"] in (weights or ("strong", "weak")))


def vote(side, weight=1.0, agrees=None):
    return {"member": "x", "side": side, "weight": weight, "votes": True, "agrees": agrees}


class Review(unittest.TestCase):
    def test_a_clean_trade_gets_only_a_note(self):
        r = look()
        self.assertEqual((r["refuses"], about(r), about(r, "note")), (False, [], ["track record"]))

    def test_each_reason_on_its_own(self):
        bad = {"trades": 20, "expectancy_r": -0.5, "expectancy_ci95": [-0.8, -0.2]}
        poor = bad | {"expectancy_ci95": [-1.1, 0.1]}
        late = {"late_sec": 7200, "holes": [], "damaged": 0, "conflicting": 0}
        hole = late | {"late_sec": None, "holes": [{"before": NOW - 3600, "missing": 1}]}
        split = [vote("UP", 1, True), vote("UP", 1, True), vote("DOWN", 2, False)]
        cases = [("trend", "strong", dict(c=cand(regime="BEAR_TREND"))),
                 ("trend", "strong", dict(c=cand("SELL", regime="STRONG_BULL"))),
                 ("trend", "weak", dict(c=cand(strategy="oversold_bounce", regime="BEAR_TREND"))),
                 ("trend", "weak", dict(c=cand(regime="HIGH_VOL"))),
                 ("events", "weak", dict(event="USD CPI in 90 min")),
                 ("costs", "weak", dict(cost_pct=7.0)), ("reward", "weak", dict(rr=1.05)),
                 ("track record", "strong", dict(record=bad)),
                 ("track record", "weak", dict(record=poor)),
                 ("study", "weak", dict(study=bad)), ("price data", "weak", dict(data=late)),
                 ("price data", "weak", dict(data=hole)),
                 ("council", "strong", dict(c=cand(council={"agrees": False, "confidence": 60}))),
                 ("council", "weak", dict(c=cand(council={"agrees": False, "confidence": 30}))),
                 ("council", "weak", dict(evidence=split)), ("timing", "weak", dict(drift=0.3)),
                 ("timing", "weak", dict(flat_by=NOW + 7200)), ("streak", "weak", dict(loss_streak=3))]
        for name, weight, kw in cases:
            r = look(**kw)
            self.assertEqual((about(r), about(r, weight)), ([name], [name]), (name, weight))
            self.assertEqual(r["refuses"], weight == "strong", name)

    def test_three_weak_reasons_refuse(self):
        two = dict(event="x", loss_streak=3)
        self.assertFalse(look(**two)["refuses"])
        self.assertTrue(look(**two, drift=0.3)["refuses"])

    def test_an_old_hole_does_not_matter(self):
        d = {"late_sec": None, "damaged": 0, "conflicting": 0,
             "holes": [{"before": NOW - 60 * 3600, "missing": 3}]}
        self.assertEqual(about(look(data=d)), [])


class Evidence(unittest.TestCase):
    def test_one_format_for_every_member(self):
        rows = council.evidence({
            "indicators": {"score": 40, "detail": {"RSI": 30, "MACD": -5, "EMA": 60}},
            "news": {"score": 0, "detail": {"relevant_headlines": 2}},
            "forecaster": {"score": 50, "detail": {"prob_up": 0.7}},
            "groq": {"score": -30, "detail": {"reason": "weak", "model": "m", "reused": True}},
            "gemini": {"score": None, "detail": {"error": "no API key"}}}, NOW)
        r = {x["member"]: x for x in rows}
        self.assertEqual({frozenset(x) for x in rows}, {frozenset(rows[0])})
        self.assertEqual((r["indicators"]["side"], r["indicators"]["why"]), ("UP", "EMA +60, RSI +30, MACD -5"))
        self.assertIsNone(r["news"]["side"])
        self.assertEqual((r["forecaster"]["votes"], r["forecaster"]["weight"]), (False, 0.0))
        self.assertEqual((r["groq"]["side"], r["groq"]["why"], r["groq"]["kind"]), ("DOWN", "weak", "AI opinion"))
        self.assertEqual((r["gemini"]["votes"], r["gemini"]["why"]), (False, "no API key"))


class InTheGateway(unittest.TestCase):
    def setUp(self):
        self.e = reset()
        self.p = self.e.pipeline
        self.e.auto_trade = True            # paper, on an empty test account
        data_health.HEALTH.reset()
        llm.reset()

    def set(self, **kw):
        for k, v in kw.items():
            patch = mock.patch.object(config, k, v)
            patch.start()
            self.addCleanup(patch.stop)

    def bad(self, symbol="BTCUSDT", **kw):
        return candidate(self.e, symbol, regime="BEAR_TREND", **kw)      # buys in a downtrend

    def notes(self, stage="skeptic", n=1):
        end = time.time() + 5
        while len(got := self.p.store.events_of(stage)) < n and time.time() < end:
            time.sleep(0.02)
        return got

    def test_report_mode_changes_nothing(self):
        self.set(SKEPTIC="report")
        r = self.p.auto(self.bad())
        self.assertTrue(r["ok"], r["error"])
        self.assertTrue(r["ticket"]["skeptic"]["refuses"])
        self.assertTrue(self.notes()[0]["data"]["would_veto"])
        self.assertIn("would refuse", self.notes()[0]["message"])

    def test_veto_stops_an_automatic_trade_but_not_yours(self):
        self.set(SKEPTIC="veto")
        r = self.p.auto(self.bad())
        self.assertFalse(r["ok"])
        self.assertEqual(r["ticket"]["state"], "blocked")
        self.assertIn("skeptic: it trades against", r["ticket"]["reason"])
        self.assertEqual(r["ticket"]["risk"]["verdict"], "PASS")
        self.assertEqual(self.e.broker.positions, {})
        t = self.p.prepare(self.bad("ETHUSDT").id)
        self.assertEqual((t["state"], t["skeptic"]["refuses"]), ("awaiting_approval", True))
        self.assertTrue(self.p.auto(candidate(self.e, "SOLUSDT"))["ok"])   # nothing against it

    def test_it_never_turns_a_block_into_a_pass(self):
        fine = {"refuses": False, "strong": 0, "weak": 0, "objections": [], "evidence": []}
        for mode in ("off", "report", "veto"):
            self.set(SKEPTIC=mode)
            self.p.gateway.kill("test")
            with mock.patch.object(skeptic, "review", return_value=fine):
                for source in ("manual", "auto"):
                    t = self.p.gateway.propose(candidate(self.e), source)
                    self.assertEqual((t["state"], t["risk"]["verdict"]), ("blocked", "BLOCK"))
                    self.assertIn("kill switch", t["reason"])

    def test_a_broken_skeptic(self):
        with mock.patch.object(skeptic, "review", side_effect=KeyError("x")):
            self.set(SKEPTIC="report")
            self.assertTrue(self.p.auto(candidate(self.e))["ok"])
            self.assertEqual(self.p.store.events_of("skeptic"), [])        # not graded
            self.set(SKEPTIC="veto")
            self.assertIn("could not run", self.p.auto(candidate(self.e, "ETHUSDT"))["error"])
            self.assertEqual(self.p.prepare(candidate(self.e, "SOLUSDT").id)["state"], "awaiting_approval")

    def test_the_ai_comment_cannot_refuse(self):
        self.set(SKEPTIC="veto", SKEPTIC_AI=True, GROQ_API_KEY="k")
        with mock.patch.object(llm, "_call", return_value={"objections": ["y" * 900, 2], "severity": 99}):
            self.assertTrue(self.p.auto(candidate(self.e))["ok"])
            c = self.notes("skeptic_ai")[0]["data"]["comment"]
        self.assertEqual((len(c["objections"][0]), c["objections"][1], c["severity"]), (200, "2", 10.0))

    def test_the_ai_failing_changes_nothing(self):
        self.set(SKEPTIC="veto", SKEPTIC_AI=True, GROQ_API_KEY="k")
        for symbol, answer in (("BTCUSDT", TimeoutError("slow")), ("ETHUSDT", [{"objections": "no"}])):
            llm.reset()
            with mock.patch.object(llm, "_call", side_effect=answer):
                self.assertTrue(self.p.auto(candidate(self.e, symbol))["ok"])
                seen = self.notes("skeptic_ai", 1 if symbol == "BTCUSDT" else 2)
            self.assertIn("no comment", seen[0]["message"])

    def test_the_grade(self):
        s = self.p.store
        for i, (would, r) in enumerate(((True, -1.0), (True, -0.5), (False, 1.0))):
            s.event(f"tr{i}", "skeptic", "", {"would_veto": would})
            s.put(TradePerformance(trace_id=f"tr{i}", order_id="o", symbol="BTCUSDT", side="BUY",
                                   strategy="flag", regime="RANGING", source="auto", pnl=r, costs=0,
                                   r_multiple=r, opened_at=1, closed_at=2, close_reason="x"),
                  "performance", "closed", oid=f"perf:{i}")
        t = skeptic.report(s)["skeptic"]
        self.assertEqual((t["checked"], t["objected"]), (3, 2))
        self.assertEqual((t["refused_trades"]["expectancy_r"], t["other_trades"]["expectancy_r"]), (-0.75, 1.0))
        self.assertEqual(skeptic.record_of(s, "flag")["trades"], 3)

    def test_the_api(self):
        from tests.test_security import client
        from chronos_trader.core import security
        self.set(SKEPTIC="report")
        self.p.prepare(self.bad().id)
        c = client(authorization=f"Bearer {security.api_token()}")
        d = c.get("/api/v2/skeptic").json()
        self.assertEqual((d["mode"], d["recent"][0]["refuses"]), ("report", True))
        self.assertTrue(c.get("/api/v2/orders").json()["orders"][0]["skeptic"]["objections"])


class Defaults(unittest.TestCase):
    def test_reporting_is_the_default(self):
        import os
        import subprocess
        import sys
        code = "from chronos_trader import config as c; print(c.SKEPTIC, c.SKEPTIC_AI)"
        env = {k: v for k, v in os.environ.items() if not k.startswith("SKEPTIC")}
        for given, want in (({}, "report False"), ({"SKEPTIC": "yes"}, "report False"),
                            ({"SKEPTIC": "veto"}, "veto False")):
            out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True,
                                 env=env | {"CHRONOS_ENV_FILE": "none"} | given, timeout=60)
            self.assertEqual(out.stdout.strip(), want, out.stderr[-300:])


class SavedStudies(unittest.TestCase):
    def test_import_and_use(self):
        s = reset().pipeline.store
        folder = config.DATA_DIR / "other"
        folder.mkdir()
        lost = tm.metrics([-1.0, -0.9, -1.1] * 20)
        Store(folder / "chronos_v2.db").add_experiment({
            "id": "exp_1", "created": 1.0, "kind": "study", "code_version": "x", "rules_hash": "y",
            "results": {"hypotheses": [{"strategy": "flag", "interval": "1h", "all": lost}]}})
        self.assertEqual(research.import_studies(folder, s), ["exp_1"])
        self.assertEqual(research.import_studies(folder, s), [])
        self.assertEqual(skeptic.study_of(s, "flag", "1h")["experiment"], "exp_1")
        self.assertIsNone(skeptic.study_of(s, "flag", "5m"))
        with self.assertRaises(FileNotFoundError):
            research.import_studies(folder / "none", s)


if __name__ == "__main__":
    unittest.main()
