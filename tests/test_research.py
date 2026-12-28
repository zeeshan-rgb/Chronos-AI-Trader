import gzip
import json
import random
import sqlite3
import time
import unittest
from unittest import mock

from tests.support import MARKET, config, reset, walk
from chronos_trader import market_hours
from chronos_trader.core import research, scanner, store as store_mod, timemachine as tm
from chronos_trader.core.instruments import asset_of

DAY = 86400


def stock_days(days=36, seed=8):       # this seed sets off every replayable setup
    """Invented 15-minute candles inside real NYSE sessions, with busy candles."""
    rnd, a, out, c = random.Random(seed), asset_of("AAPL"), [], 200.0
    t = 1_788_800_000                                       # autumn 2026
    seen = set()
    while len(seen) < days:
        t += DAY
        b = market_hours.session_bounds(a, t)
        if not b or b[0] in seen:
            continue
        seen.add(b[0])
        for x in range(int(b[0]), int(b[1]), 900):
            busy = rnd.random() < 0.06
            o, c = c, c * (1 + rnd.gauss(0, 0.009 if busy else 0.002))
            out.append({"t": x, "o": o, "c": c, "h": max(o, c) * (1 + abs(rnd.gauss(0, 4e-4))),
                        "l": min(o, c) * (1 - abs(rnd.gauss(0, 4e-4))),
                        "v": 1e6 * (4 if busy else 1) * (1 + 0.2 * rnd.random())})
    return out


def made_up(mean, n=300, seed=1, strategy="x"):
    """n invented trades, three a day, with a known average result."""
    rnd = random.Random(seed)
    return [{"opened": (i // 3) * DAY + i % 3 * 3600, "closed": (i // 3) * DAY + i % 3 * 3600 + 60,
             "r": rnd.gauss(mean, 1.0), "strategy": strategy} for i in range(n)]


class Scores(unittest.TestCase):
    def test_known_ratios(self):
        m = tm.metrics([1.0, -1.0, 1.0, 1.0])
        self.assertAlmostEqual(m["sharpe_per_trade"], 0.5, places=4)      # 0.5 / 1.0
        self.assertAlmostEqual(m["sortino_per_trade"], 1.0, places=4)     # 0.5 / 0.5

    def test_no_spread_gives_no_ratio(self):
        self.assertIsNone(tm.metrics([1.0, 1.0])["sharpe_per_trade"])
        self.assertIsNone(tm.metrics([1.0])["sharpe_per_trade"])

    def test_calmar(self):
        ts = [{"opened": 0, "closed": 10, "r": 2.0}, {"opened": DAY, "closed": DAY + 10, "r": -1.0},
              {"opened": 364 * DAY, "closed": 365.25 * DAY, "r": 1.0}]
        d = tm.time_metrics(ts)
        self.assertEqual(d["days"], 3)
        self.assertAlmostEqual(d["calmar"], 2.0, places=3)                # 2R a year, 1R drop
        self.assertIsNone(tm.time_metrics(ts[:2])["calmar"])              # under 30 days
        self.assertEqual(tm.time_metrics([]), {"days": 0})


class Luck(unittest.TestCase):
    def test_holm_by_hand(self):
        got = research.holm([0.01, 0.04, 0.03])
        for a, b in zip(got, [0.03, 0.06, 0.06]):
            self.assertAlmostEqual(a, b)
        self.assertEqual(research.holm([]), [])

    def test_the_best_of_many_random_setups_is_not_an_edge(self):
        tries = [made_up(0.0, 200, seed=s) for s in range(40)]
        sharpes = [tm.metrics([t["r"] for t in ts])["sharpe_per_trade"] for ts in tries]
        best = max(range(40), key=lambda i: sharpes[i])
        d = research.deflated_sharpe([t["r"] for t in tries[best]], sharpes)
        self.assertLess(d["dsr"], 0.95)
        ps = [research.judge(ts)["p_value"] for ts in tries]
        self.assertGreater(min(research.holm(ps)), 0.05)

    def test_a_real_edge_is_seen(self):
        j = research.judge(made_up(0.5))
        self.assertGreater(j["newest_ci95_days"][0], 0)
        self.assertLess(j["p_value"], 0.01)
        self.assertGreater(research.deflated_sharpe([t["r"] for t in made_up(0.5)],
                                                    [0.0, 0.05, -0.05, 0.5])["dsr"], 0.5)

    def test_trades_of_one_day_count_as_one_observation(self):
        ts = made_up(0.5, 60)
        for t in ts:
            t["opened"] = 5.0
        j = research.judge(ts)
        self.assertEqual((j["newest_ci95_days"], j["p_value"]), (None, 1.0))


class Studies(unittest.TestCase):
    def setUp(self):
        self.store = reset().pipeline.store
        now = time.time()
        for s, seed in (("BTCUSDT", 7), ("ETHUSDT", 8)):
            MARKET.set(s, walk(100, 1000, "15m", seed=seed, vol=0.003, now=now), "15m")

    def study(self, **kw):
        return research.run_study(["BTCUSDT", "ETHUSDT"], ["15m"], 1000,
                                  store=self.store, progress=lambda *_: None, **kw)

    def test_a_study_repeats_exactly_from_its_saved_candles(self):
        a = self.study(name="first")
        self.assertEqual(len(a["datasets"]), 2)
        self.assertGreater(a["results"]["by_interval"]["15m"]["trades"], 20)
        MARKET.set("BTCUSDT", walk(500, 1000, "15m", seed=99), "15m")     # the feed moved on
        b = research.rerun(a["id"], self.store, lambda *_: None, workers=2)   # same, faster
        self.assertEqual(b["comparison"], {"identical": True, "same_rules": True})
        self.assertEqual((b["rerun_of"], b["results"]), (a["id"], a["results"]))
        self.assertEqual(len(self.store.experiments()), 2)

    def test_the_record_holds_what_a_repeat_needs(self):
        a = self.store.experiment(self.study(seed=5)["id"])
        for k in ("code_version", "rules_hash", "seed", "pass_marks", "assumptions",
                  "parameters", "datasets", "skipped", "results", "created", "verdict"):
            self.assertIn(k, a)
        self.assertEqual(a["seed"], 5)
        d = a["datasets"][0]
        self.assertEqual(len(d["sha256"]), 64)
        self.assertGreater(d["costs"]["round_trip_bp"], 0)
        self.assertLess(d["start"], d["end"])

    def test_random_prices_pass_nothing(self):
        self.assertEqual(self.study()["results"]["passing"], [])

    def test_simulated_or_unknown_markets_are_left_out(self):
        MARKET.source = "SIM"
        a = research.run_study(["BTCUSDT", "NOPE"], ["15m"], 1000, store=self.store,
                               progress=lambda *_: None)
        self.assertEqual((a["datasets"], len(a["skipped"])), ([], 2))

    def test_changed_candles_are_noticed(self):
        did = self.study()["datasets"][0]["id"]
        path = config.DATA_DIR / "research" / "datasets" / f"{did}.json.gz"
        with gzip.open(path, "rt", encoding="utf-8") as f:
            d = json.load(f)
        d["bars"][10][4] *= 1.01
        with gzip.open(path, "wt", encoding="utf-8") as f:
            json.dump(d, f)
        with self.assertRaises(ValueError):
            research.load_dataset(did)


class LongCandles(unittest.TestCase):
    """4h and 1d: trades are held for days, stocks included."""

    @staticmethod
    def stock(n=900, seed=3, step=86400):
        rnd, a, out, c, t = random.Random(seed), asset_of("AAPL"), [], 200.0, 1_600_000_000
        while len(out) < n:
            t += DAY
            b = market_hours.session_bounds(a, t)
            if b and (not out or b[0] > out[-1]["t"]):
                o, c = c, c * (1 + rnd.gauss(0, 0.03 if rnd.random() < 0.08 else 0.012))
                out.append({"t": b[0], "o": o, "c": c, "h": max(o, c) * 1.004,
                            "l": min(o, c) * 0.996, "v": 1e6 * (1 + 2 * rnd.random())})
        return out

    def test_stock_trades_last_for_days_and_start_after_weekends(self):
        bars = self.stock()
        ts = tm.find_trades(asset_of("AAPL"), bars, "1d", "yahoo")
        self.assertGreater(len(ts), 30)
        self.assertFalse([t for t in ts if t["reason"] == "Session close"])
        self.assertGreater(max(t["exit_i"] - t["entry_i"] for t in ts), 2)
        gaps = {round((bars[t["entry_i"]]["t"] - bars[t["entry_i"] - 1]["t"]) / DAY) for t in ts}
        self.assertTrue(gaps & {3, 4}, gaps)

    def test_no_setup_sees_the_future(self):
        r = research.lookahead_check(asset_of("AAPL"), self.stock(), "1d", "yahoo", spots=6)
        self.assertTrue(r["ok"], r)
        self.assertGreater(r["decisions_compared"], 10)

    def test_overlapping_trades_are_judged_in_blocks(self):
        # good and bad weeks: every trade of one week ends the same way
        rnd, ts = random.Random(4), []
        for w in range(60):
            r = rnd.choice((1.2, -1.0))
            ts += [{"opened": (7 * w + d) * DAY, "r": r} for d in range(7)]
        wide = [max(b) - min(b) for b in (research.day_bootstrap(ts, block=1),
                                          research.day_bootstrap(ts, block=7))]
        self.assertGreater(wide[1], 1.8 * wide[0])

    def test_where_long_candles_come_from(self):
        from chronos_trader import feeds
        hours = [{"t": 3600.0 * k, "o": 1, "h": 2, "l": 1, "c": 1, "v": 1} for k in range(4000, 4080)]
        with mock.patch.object(feeds, "get_history", return_value=(hours, "yahoo")):
            rows, src = research._fetch(asset_of("EURUSD"), "4h", 50)
        self.assertEqual((len(rows), src, rows[1]["t"] - rows[0]["t"], rows[0]["v"]),
                         (20, "yahoo", 14400, 4))
        with mock.patch.object(feeds, "get_history", return_value=(hours, "yahoo")):
            # the same hours, each used once, whatever the length
            for iv, k in (("2h", 2), ("3h", 3), ("12h", 12)):
                got, _ = research._fetch(asset_of("EURUSD"), iv, 50)
                self.assertEqual({b["t"] % (k * 3600) for b in got}, {0})
                self.assertEqual({b["v"] for b in got[:-1]}, {k})
                self.assertIn(iv, tm.SWING)
            # Binance has no 3h candles, so those of crypto are built as well
            with mock.patch.object(feeds, "_binance_pages", return_value=hours) as pages:
                self.assertEqual(research._fetch(asset_of("BTCUSDT"), "3h", 50)[1], "yahoo")
                pages.assert_not_called()
                research._fetch(asset_of("BTCUSDT"), "12h", 50)
                self.assertEqual(pages.call_args.args[1], "12h")
        broken = dict(hours[5], l=1.5)                      # a low above the open
        with mock.patch.object(feeds, "_yahoo", return_value=hours[:5] + [broken]) as y:
            self.assertEqual(len(research._fetch(asset_of("AAPL"), "1d", 50)[0]), 5)
        self.assertEqual(y.call_args.args[1:], ("1d", 50, "10y"))

    def test_live_trading_can_use_1d_and_longer_but_not_the_study_hours(self):
        from chronos_trader import feeds
        self.assertEqual(tm.SWING & set(feeds.VALID_INTERVALS), {"1d", "1w", "1mo"})


class Migration(unittest.TestCase):
    def test_an_older_database_is_kept_and_backed_up(self):
        reset()
        path = config.DATA_DIR / "old.db"
        with mock.patch.object(store_mod, "MIGRATIONS", store_mod.MIGRATIONS[:1]):
            store_mod.Store(path).kv_set("settings", {"interval": "1h"})
        s = store_mod.Store(path)
        self.assertEqual(s.kv_get("settings"), {"interval": "1h"})
        self.assertEqual(s.experiments(), [])
        old = sqlite3.connect(f"{path}.v1.bak")
        self.assertEqual(old.execute("PRAGMA user_version").fetchone()[0], 1)
        old.close()


class LookAhead(unittest.TestCase):
    """No setup may use a price from after its decision."""
    @classmethod
    def setUpClass(cls):
        reset()
        cls.a = asset_of("BTCUSDT")
        cls.bars = walk(100, 900, "15m", seed=7, vol=0.003, now=time.time())[:-1]

    def test_no_setup_sees_the_future(self):
        seen = set()
        for asset, bars in ((self.a, self.bars), (asset_of("AAPL"), stock_days())):
            r = research.lookahead_check(asset, bars, "15m", "binance")
            self.assertTrue(r["ok"], r)
            self.assertGreater(r["decisions_compared"], 20)
            seen |= set(r["strategies_seen"])
        # order_flow needs a live order book, so a replay can never produce it
        self.assertEqual(set(scanner.STRATEGIES) - seen, {"order_flow"})

    def test_a_setup_that_peeks_is_caught(self):
        real, bars = scanner.scan, self.bars
        ahead = {}

        def index(rows):
            ahead.clear()
            ahead.update({a["t"]: b["c"] for a, b in zip(rows, rows[3:])})

        def leaky(asset, snap, micro=None):
            out = real(asset, snap, micro)
            nxt = ahead.get(snap.bars[-1]["t"])
            return [c for c in out if nxt is None
                    or (nxt > c.entry) == (c.direction == "BUY")]

        find = tm.find_trades

        def with_future(asset, rows, *a, **k):
            index(rows)
            return find(asset, rows, *a, **k)

        with mock.patch.object(scanner, "scan", leaky), \
                mock.patch.object(tm, "find_trades", with_future):
            r = research.lookahead_check(self.a, bars, "15m", "binance")
        self.assertFalse(r["ok"])
        self.assertTrue(r["mismatches_by_strategy"])


if __name__ == "__main__":
    unittest.main()
