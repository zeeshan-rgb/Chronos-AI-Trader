import gzip
import json
import re
import sys
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from tests.support import config, reset
from chronos_trader import news
from chronos_trader.core import health, research, security
from tests.test_security import client

GB = health.GB


def mem(left, used=2 * GB):
    return {"chronos": used, "left": left, "limit": 32 * GB, "ram_free": GB, "ram": 16 * GB}


def src(name, fails=0):
    return {"source": name, "failures_in_a_row": fails}


class System(unittest.TestCase):
    def setUp(self):
        self.e = reset()
        self.e.running = True
        self.addCleanup(setattr, self.e, "running", False)
        health.BEATS.__init__()
        for j in health.JOBS:
            health.BEATS.beat(j)
        disk = [{"drive": "C:\\", "free": 50 * GB, "total": 200 * GB}]
        for name, value in (("memory", mem(8 * GB)), ("disks", disk), ("crashes", [])):
            p = patch.object(health, name, return_value=value)
            setattr(self, name, p.start())
            self.addCleanup(p.stop)

    def states(self, **k):
        k.setdefault("sources", [src("binance")])
        return {c["name"]: c["state"] for c in health.report(self.e, **k)["checks"]}

    def test_all_well(self):
        self.assertEqual(set(self.states().values()), {"ok"})

    def test_memory_levels(self):
        for left, want in ((3 * GB, "ok"), (2 * GB, "warn"), (GB // 2, "bad")):
            self.memory.return_value = mem(left)
            self.assertEqual(self.states()["Memory left on this PC"], want)

    def test_what_cannot_be_measured_is_unknown_not_ok(self):
        self.memory.return_value = None
        s = self.states(sources=[])
        self.assertEqual((s["Memory left on this PC"], s["Price sources"]), ("unknown", "unknown"))
        self.assertIsNone(health.report(self.e)["memory"])

    def test_a_silent_job_is_stuck(self):
        late = health.JOBS["watch"][1] + 5
        r = health.report(self.e, now=time.time() + late, up=health.awake() + late)
        self.assertEqual([j["job"] for j in r["jobs"] if j["state"] == "stuck"], ["watch"])
        self.assertEqual(r["checks"][0]["name"], "Background jobs", "the worst comes first")
        self.e.running = False
        self.assertEqual(self.states()["Background jobs"], "bad")

    def test_a_sleeping_pc_is_not_a_stuck_job(self):
        r = health.report(self.e, now=time.time() + 12 * 3600)      # awake time stood still
        self.assertEqual({j["state"] for j in r["jobs"]}, {"ok"})
        c = next(c for c in r["checks"] if c["name"] == "PC awake since Chronos started")
        self.assertEqual((c["state"], c["text"][:13]), ("warn", "it slept for "))
        self.assertAlmostEqual(r["slept"], 12 * 3600, delta=60)

    def test_disk_sources_calendar_and_crashes(self):
        self.disks.return_value = [{"drive": "C:\\", "free": GB, "total": 200 * GB}]
        self.crashes.return_value = [{"ts": time.time() - 60, "kind": "crash", "text": "x"}]
        s = self.states(sources=[src("a", 3), src("b")],
                        calendar={"ok": False, "error": "", "events": 0})
        self.assertEqual((s["Free space on C:\\"], s["Price sources"], s["Economic calendar"],
                          s["Crashes in the last 24 hours"]), ("bad", "warn", "warn", "warn"))
        self.assertEqual(self.states(sources=[src("a", 3)])["Price sources"], "bad")

    def test_altered_history_is_a_problem(self):
        self.e.pipeline.store.event("t", "x", "first")
        with self.e.pipeline.store.db() as c:
            c.execute("UPDATE events SET message='other'")
        self.assertEqual(self.states()["History"], "bad")

    def test_a_job_reports_its_errors(self):
        p, n = self.e.pipeline, []

        def watch():
            n.append(1)
            self.e.running = len(n) < 2
            raise ValueError("no price")
        with patch("chronos_trader.core.pipeline.time.sleep"):
            p._loop(watch, 5)
        j = next(j for j in health.BEATS.report(health.awake()) if j["job"] == "watch")
        self.assertEqual((j["errors"], j["last_error"]), (2, "ValueError: no price"))

    def test_low_memory_rings_once_a_day_and_changes_nothing(self):
        a = self.e.pipeline.alerts
        self.assertFalse(health.look(a))
        self.memory.return_value = mem(GB // 2)
        auto = self.e.auto_trade
        self.assertEqual([bool(health.look(a)) for _ in range(3)], [True, False, False])
        self.assertEqual(self.e.auto_trade, auto)
        self.assertEqual(len(health.BEATS.memory), 4)


class Measuring(unittest.TestCase):
    @unittest.skipUnless(sys.platform == "win32", "only Windows is measured")
    def test_real_numbers_make_sense(self):
        m = health.memory()
        self.assertTrue(5 * health.MB < m["chronos"] < 20 * GB)
        self.assertTrue(0 < m["left"] <= m["limit"])
        self.assertTrue(0 < m["ram_free"] <= m["ram"] <= m["limit"])

    def test_awake_time_runs_with_the_clock(self):
        a, b = health.awake(), time.time()
        time.sleep(0.3)
        self.assertAlmostEqual(health.awake() - a, time.time() - b, delta=0.1)

    def test_other_systems_say_nothing(self):
        with patch.object(health.sys, "platform", "linux"):
            self.assertIsNone(health.memory())

    def test_crash_log_gives_dated_lines_only(self):
        f = config.DATA_DIR / "crash_health.log"
        f.write_text("[2026-12-23 02:02:09] Chronos started, process 5\n"
                     "Windows fatal exception\n  File \"C:\\Users\\someone\\x.py\"\n"
                     "[2026-12-23 02:40:05] Chronos stopped unexpectedly (exit code 0xc0000005)\n"
                     "[2026-12-23 02:41:00] error in thread w:\nsecret\n", encoding="utf-8")
        got = health.crashes(f)
        self.assertEqual([c["kind"] for c in got], ["error", "crash", "started"])
        for hidden in ("someone", "secret"):
            self.assertNotIn(hidden, json.dumps(got))
        self.assertEqual(got[1]["ts"] - got[2]["ts"], 2276)
        self.assertEqual(health.crashes(config.DATA_DIR / "none.log"), [])


def study(eid, sha="s1", rerun_of=None, **more):
    one = {"trades": 40, "expectancy_r": -0.1, "expectancy_ci95": [-0.2, 0.1], "win_rate": 0.4}
    hyp = lambda name, r: {
        "interval": "1h", "strategy": name, "trades": 40, "older": one,
        "newest": one | {"expectancy_r": r}, "newest_ci95_days": None, "p_value": 1.0, "p_holm": 1.0,
        "deflated_sharpe": None, "decay_r": 0.0, "checks": {"older_positive": False}, "passes": False}
    return {"id": eid, "kind": "study", "name": "test", "created": time.time(), "code_version": "abc",
            "rules_hash": "old", "seed": 1, "verdict": "none of 2 setups passed", "rerun_of": rerun_of,
            "results_sha256": sha, "trades_file": f"{eid}.trades.json.gz", "seconds": 5,
            "pass_marks": {"older_share": 0.6}, "assumptions": ["costs in"], "parameters": {},
            "skipped": [], "datasets": [{"symbol": "BTCUSDT", "interval": "1h", "source": "binance",
                                         "candles": 500, "start": 1, "end": 2, "id": "ds",
                                         "costs": {"round_trip_bp": 26}}],
            "results": {"by_interval": {"1h": one}, "hypotheses": [hyp("flag", -1), hyp("gap", 1)],
                        "passing": []}} | more


class Lab(unittest.TestCase):
    def setUp(self):
        self.s = reset().pipeline.store

    def trades(self, folder, eid, rows):
        d = Path(folder) / "research" / "experiments"
        d.mkdir(parents=True, exist_ok=True)
        with gzip.open(d / f"{eid}.trades.json.gz", "wt") as f:
            json.dump(rows, f)

    def test_list_and_repeats(self):
        self.assertEqual(research.catalogue(self.s), [])
        for r in (study("a"), study("b", rerun_of="a"), study("c", "s2", "a"), study("d", rerun_of="gone")):
            self.s.add_experiment(r)
        got = {r["id"]: r["repeat_matches"] for r in research.catalogue(self.s)}
        self.assertEqual(got, {"a": None, "b": True, "c": False, "d": None})

    def test_details_come_from_the_record(self):
        self.s.add_experiment(study("a"))
        d = research.details("a", self.s)
        self.assertEqual([h["strategy"] for h in d["setups"]], ["gap", "flag"])
        self.assertEqual((d["same_rules_now"], d["curve"], d["from"]), (False, [], 1))
        self.assertIsNone(research.details("zzz", self.s))

    def test_curve_adds_up_in_closing_order(self):
        self.trades(config.DATA_DIR, "a", [{"closed": 3, "r": -2.0}, {"closed": 1, "r": 1.0}, {"closed": 2, "r": 0.5}])
        self.assertEqual(research.curve(study("a")), [{"t": 1, "r": 1.0}, {"t": 2, "r": 1.5}, {"t": 3, "r": -0.5}])
        self.trades(config.DATA_DIR, "b", [{"closed": k, "r": 1.0} for k in range(5000)])
        got = research.curve(study("b"))
        self.assertEqual((len(got), got[-1]["r"]), (240, 5000.0))

    def test_files_outside_the_data_folder_are_not_read(self):
        out = Path(config.DATA_DIR).resolve().parent / "chronos_outside"
        self.trades(out, "x", [{"closed": 1, "r": 1.0}])
        self.assertEqual(research.curve(study("x", imported_from=str(out))), [])
        inside = config.DATA_DIR / "studies" / "one"
        self.trades(inside, "x", [{"closed": 1, "r": 1.0}])
        self.assertEqual(len(research.curve(study("x", imported_from=str(inside)))), 1)
        self.assertEqual(research.curve(study("x", trades_file="../../x.gz")), [])

    def test_a_damaged_file_gives_no_chart(self):
        self.trades(config.DATA_DIR, "bad", [{"closed": 1}])
        self.assertEqual(research.curve(study("bad")), [])


class NewsModel(unittest.TestCase):
    def test_headlines_go_in_small_groups_and_keep_their_order(self):
        import torch
        from types import SimpleNamespace
        from chronos_trader import hf_models
        sizes = []

        def tok(texts, **k):
            sizes.append(len(texts))
            return {"x": torch.tensor([[float(t), 0.0, 0.0] for t in texts])}
        texts = [str(k / 10) for k in range(37)]
        with patch.object(hf_models, "_finbert", (tok, lambda x: SimpleNamespace(logits=x))):
            got = hf_models.finbert_sentiment(texts)
            self.assertEqual(hf_models.finbert_sentiment([]), [])
        self.assertEqual((sizes, len(got)), ([16, 16, 5], 37))
        self.assertEqual(got, sorted(got))

    def test_models_run_in_one_thread_and_read_a_headline_once(self):
        # torch keeps memory for every thread that ran a model
        import threading
        import torch
        from types import SimpleNamespace
        from chronos_trader import hf_models
        ran, read = set(), []

        def tok(texts, **k):
            ran.add(threading.get_ident())
            read.extend(texts)
            return {"x": torch.tensor([[float(len(t)), 0.0, 0.0] for t in texts])}

        class Bolt:
            def predict_quantiles(self, x, prediction_length=None, quantile_levels=()):
                ran.add(threading.get_ident())
                return torch.ones(1, prediction_length, 5), None

        def both():
            got.append(hf_models.finbert_sentiment(["a", "bb", "a"]))
            hf_models.chronos_forecast([1.0] * 40)
        got = []
        model = (tok, lambda x: SimpleNamespace(logits=x))
        with patch.object(hf_models, "_finbert", model), patch.object(hf_models, "_chronos", Bolt()), \
                patch.object(hf_models, "KEEP_SCORES", 3):
            for _ in range(4):
                t = threading.Thread(target=both)
                t.start()
                t.join()
            self.assertEqual((len(ran), read), (1, ["a", "bb"]))
            self.assertNotIn(threading.get_ident(), ran)
            self.assertTrue(all(g == got[0] and g[0] == g[2] != g[1] for g in got) and len(got) == 4)
            hf_models.finbert_sentiment(["c", "d"])
            self.assertEqual(len(hf_models._scores), 3)
            with patch.object(hf_models, "_finbert", (tok, model[1])):       # another model: read again
                hf_models.finbert_sentiment(["d"])
        self.assertEqual(read, ["a", "bb", "c", "d", "d"])


class Api(unittest.TestCase):
    def test_routes(self):
        e = reset()
        news.ENGINE.__init__()
        for path in ("system", "research", "research/a"):
            self.assertEqual(client().get("/api/v2/" + path).status_code, 401)
        c = client(authorization=f"Bearer {security.api_token()}")
        self.assertEqual(c.get("/api/v2/research").json()["studies"], [])
        self.assertEqual(c.get("/api/v2/research/a").status_code, 404)
        e.pipeline.store.add_experiment(study("a"))
        self.assertEqual(c.get("/api/v2/research/a").json()["verdict"], "none of 2 setups passed")
        s = c.get("/api/v2/system").json()
        self.assertEqual({j["job"] for j in s["jobs"]}, set(health.JOBS))
        self.assertNotIn(security.api_token(), json.dumps(s))

    def test_the_two_accounts_are_shown_apart(self):
        js = (Path(health.__file__).parent.parent / "webui" / "desk.js").read_text(encoding="utf-8")
        screen = js[js.index("  portfolio: { name:"):js.index("  money: { name:")]
        self.assertIn("mt5Account(", screen)
        self.assertIn("paper()", screen)                  # each on its own, whichever comes first
        paper = js[js.index("const paperAccount"):js.index("const cash0")]
        self.assertIn("'close'", paper)
        self.assertNotIn("closemt5", paper)
        mt5 = js[js.index("const mt5Account"):js.index("const paperJournal")]
        self.assertIn("'closemt5'", mt5)                  # asks first, and goes to the broker
        self.assertNotIn("'close'", mt5)
        self.assertIn("MT5 is not answering", mt5)
        for table in (paper, mt5):                       # where the price is now, next to where it began
            self.assertLess(table.index("'Entry'"), table.index("'Current'"))
            self.assertLess(table.index("'Current'"), table.index("'Stop'"))

    def test_every_chart_button_opens_a_chart(self):
        html = (Path(health.__file__).parent.parent / "webui" / "index.html").read_text(encoding="utf-8")
        tags = re.findall(r"<([^<>]*)>\N{CHART WITH UPWARDS TREND} CHART<", html)
        self.assertGreaterEqual(len(tags), 2)
        for tag in tags:
            self.assertTrue(tag.startswith("button"), tag)
            self.assertIn("openViewer(", tag)

    def test_every_screen_says_what_it_shows(self):
        ui = Path(health.__file__).parent.parent / "webui"
        js = (ui / "desk.js").read_text(encoding="utf-8")
        main = re.findall(r"'(\w+)'", re.search(r"const MAIN = \[(.*?)\]", js).group(1))
        screens = re.findall(r"(?m)^  (\w+): \{ name:", js)
        self.assertEqual(len(main), len(set(main)))
        self.assertLessEqual(set(main), set(screens))                # the menu names real screens
        self.assertIn("filter(k => !MAIN.includes(k))", js)          # and the rest stay reachable
        screens = re.findall(r"^  (\w+): \{ name: '([^']+)'", js, re.M)
        about = js[js.index("const ABOUT = {"):js.index("let loaded = 0")]
        guide = (ui / "guide.html").read_text(encoding="utf-8")
        self.assertGreaterEqual(len(screens), 20)
        for key, name in screens:
            self.assertRegex(about, rf"\b{key}: \[\[")
            self.assertIn(f'<h3 id="{key}">', guide, name)


if __name__ == "__main__":
    unittest.main()
