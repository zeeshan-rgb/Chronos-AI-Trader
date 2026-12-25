import time
import unittest

from tests.support import MARKET, config, reset, walk
from chronos_trader import backtest, council, memory
from chronos_trader.core import exits, timemachine as tm
from chronos_trader.core.instruments import asset_of, spec_for

PLAN = {"partial_at_r": 1.0}


def pos(side="BUY", **plan):
    d = 1 if side == "BUY" else -1
    return exits.new_state(side, 100.0, 100 - d, 100 + 3 * d, PLAN | plan, 0)


class Exits(unittest.TestCase):
    def test_stop_beats_target_in_one_candle(self):
        f = exits.step(pos(), 104, 98, 103, 1, 1)
        self.assertEqual((f[0]["reason"], f[0]["price"]), ("SL hit", 99))

    def test_gap_through_the_stop_fills_worse(self):
        f = exits.step(pos(), 97, 95, 96, 1, 1, open_=96.5)
        self.assertEqual(f[0]["price"], 96.5)
        f = exits.step(pos("SELL"), 105, 103, 104, 1, 1, open_=103.5)
        self.assertEqual(f[0]["price"], 103.5)

    def test_ladder_breakeven_and_target(self):
        for side, d in (("BUY", 1), ("SELL", -1)):
            p = pos(side)
            f = exits.step(p, 100 + 1.2, 100 - 0.2, 101.1, 1, 1) if d == 1 \
                else exits.step(p, 100.2, 98.8, 98.9, 1, 1)
            self.assertEqual([(x["reason"], x["fraction"]) for x in f], [("ladder-1", 0.5)])
            self.assertEqual(p["sl"], 100)
            f = exits.step(p, 103.5, 101, 103.2, 1, 2) if d == 1 \
                else exits.step(p, 99, 96.5, 96.8, 1, 2)
            self.assertEqual([x["reason"] for x in f], ["ladder-2", "TP hit"])
            self.assertEqual(f[-1]["price"], 100 + 3 * d)

    def test_the_stop_only_ever_tightens(self):
        p, last = pos(), 99
        for px in (101, 101.9, 102.4, 102.2, 102.8, 102.5):
            exits.step(p, px, px, px, 0.3, 1)
            self.assertGreaterEqual(p["sl"], last)
            last = p["sl"]
        self.assertGreater(last, 101)

    def test_time_session_and_invalidation_exits(self):
        self.assertEqual(exits.step(pos(flat_by=50), 100, 100, 100, 1, 50)[0]["reason"],
                         "Session close")
        self.assertEqual(exits.step(pos(max_hold_sec=60), 100, 100, 100, 1, 60)[0]["reason"],
                         "Time limit")
        p = pos(invalidation=99.5)
        self.assertEqual(exits.step(dict(p), 99.6, 99.3, 99.4, 1, 1), [])   # not closed yet
        self.assertEqual(exits.step(p, 99.6, 99.3, 99.4, 1, 1, bar_closed=True)[0]["reason"],
                         "Setup invalidated")

    def test_stop_rules(self):
        self.assertEqual(exits.make_stop("atr", "BUY", 100, atr=2, value=1.5), 97)
        self.assertEqual(exits.make_stop("percent", "SELL", 100, value=2), 102)
        with self.assertRaises(ValueError):
            exits.make_stop("percent", "BUY", 100, value=0)
        s = exits.make_stop("structure", "BUY", 100, atr=0.001, asset_type="crypto")
        self.assertAlmostEqual(s, 99.6)                      # never inside the noise

    def test_plan_refuses_a_stop_on_the_wrong_side(self):
        with self.assertRaises(ValueError):
            exits.build_plan("t", asset_of("BTCUSDT"), "BUY", 100, 101, {"tp_r": 2}, 0)

    def test_cash_markets_are_closed_before_the_bell(self):
        from datetime import datetime, timezone
        now = datetime(2026, 12, 21, 15, 0, tzinfo=timezone.utc).timestamp()
        p = exits.build_plan("t", asset_of("AAPL"), "BUY", 100, 99, {"tp_r": 2}, now)
        self.assertEqual(p.flat_by, datetime(2026, 12, 21, 20, 55,
                                             tzinfo=timezone.utc).timestamp())


class Metrics(unittest.TestCase):
    def test_known_numbers(self):
        m = tm.metrics([2, -1, -1, 2, -1])
        self.assertEqual(m["win_rate"], 0.4)
        self.assertEqual(m["expectancy_r"], 0.2)
        self.assertAlmostEqual(m["profit_factor"], 4 / 3, 3)
        self.assertEqual(m["max_drawdown_r"], 2)
        self.assertEqual(m["recovery_factor"], 0.5)
        self.assertEqual(m["max_consecutive_losses"], 2)
        self.assertEqual(tm.metrics([]), {"trades": 0})

    def test_costs_always_hurt(self):
        s = spec_for(asset_of("BTCUSDT"))
        self.assertLess(tm.trade_r("BUY", 100, 99, [(102, 1, False)], s), 2)
        self.assertLess(tm.trade_r("SELL", 100, 101, [(101, 1, True)], s), -1)


class Simulations(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        reset()
        cls.a = asset_of("BTCUSDT")
        cls.now = time.time()
        cls.bars = walk(100, 1200, "15m", seed=7, vol=0.003, now=cls.now)[:-1]
        cls.trades = tm.find_trades(cls.a, cls.bars, "15m", "binance")

    def mc(self, source="binance", bars=None, **kw):
        # 15-minute candles: 1199 of them are 12 days, so ask for hourly spacing
        rows = bars if bars is not None else walk(100, 900, "1h", seed=3, vol=0.004)
        return tm.monte_carlo_path(self.a, rows, "1h", source, "BUY", 100, 99, 102,
                                   {"tp_r": 2, "partial_at_r": 1}, self.now,
                                   **({"runs": 1000} | kw))

    def test_path_runs_can_be_repeated(self):
        a, b, c = self.mc(seed=5), self.mc(seed=5), self.mc(seed=6)
        self.assertEqual(a.status, "ok", a.warnings)
        self.assertEqual(a.metrics, b.metrics)
        self.assertNotEqual(a.metrics, c.metrics)

    def test_path_result_makes_sense(self):
        r = self.mc(runs=10_000, horizon=200)
        ft = r.metrics["first_touch"]
        self.assertAlmostEqual(sum(ft.values()), 1, 3)
        # with no drift, a 2R target is reached about one time in three
        self.assertTrue(0.25 < ft["target"] / (ft["target"] + ft["stop"]) < 0.42, ft)
        self.assertLess(r.metrics["expectancy_r"], 0)        # costs, and no edge
        self.assertEqual(r.runs, 10_000)
        self.assertTrue(r.assumptions)

    def test_a_five_minute_setup_has_enough_history(self):
        """The pipeline must ask for the 20 days that the simulation needs."""
        from tests.support import candidate
        e = reset()
        MARKET.set("BTCUSDT", walk(100, 12_000, "5m", seed=3))
        r = e.pipeline.simulate_plan(candidate(e), runs=1000)
        self.assertEqual(r.status, "ok", r.warnings)

    def targets(self, rows=None, target=102, **kw):
        rows = rows or walk(100, 900, "1h", seed=3, vol=0.004)
        return tm.compare_targets(self.a, rows, "1h", kw.pop("source", "binance"), "BUY", 100, 99,
                                  target, {"partial_at_r": 1}, self.now, **({"runs": 400} | kw))

    def test_target_choice_compares_only_the_target(self):
        a, b = self.targets(), self.targets()
        self.assertEqual(a, b)                               # same seed, same answer
        self.assertEqual((a["status"], a["today"]), ("ok", 2.0))
        rows = {r["r"]: r for r in a["rows"]}
        self.assertEqual(rows[2.0]["gain"], 0)
        reached = [r["reached"] for r in a["rows"]]
        self.assertEqual(reached, sorted(reached, reverse=True))   # further is reached less often
        best = rows[a["best"]]
        self.assertTrue(a["best"] == 2.0 or best["clear"] and best["gain"] > 0)

    def test_target_choice_goes_with_the_market(self):
        up = self.targets(walk(100, 900, "1h", seed=3, vol=0.003, drift=0.002), target=101.25)
        self.assertGreater(up["best"], 1.25)                 # a rising market: let it run
        only = self.targets(multiples=[])
        self.assertEqual((only["best"], len(only["rows"])), (2.0, 1))

    def test_target_choice_keeps_todays_target_without_data(self):
        for r in (self.targets(source="SIMULATED"), self.targets(walk(100, 200, "1h"))):
            self.assertEqual((r["status"], r["best"]), ("insufficient_data", 2.0))

    def test_refuses_thin_or_fake_history(self):
        self.assertEqual(self.mc("SIMULATED").status, "insufficient_data")
        self.assertEqual(self.mc(bars=walk(100, 200, "1h")).status, "insufficient_data")
        self.assertEqual(tm.replay(self.a, self.bars[:100], "15m", "binance").status,
                         "insufficient_data")
        self.assertEqual(tm.walk_forward(self.a, self.bars, "15m", "SIMULATED").status,
                         "insufficient_data")

    def test_cash_market_paths_stop_at_the_close(self):
        from datetime import datetime, timezone
        aapl = asset_of("AAPL")
        now = datetime(2026, 12, 18, 19, 0, tzinfo=timezone.utc).timestamp()
        from chronos_trader import market_hours as mh
        rows = [b for b in walk(100, 9000, "5m", seed=3, now=now)
                if mh.market_status(aapl, b["t"])["open"]]
        r = tm.monte_carlo_path(aapl, rows, "5m", "yahoo", "BUY", 100, 99.5, 101,
                                {"tp_r": 2, "partial_at_r": 1}, now, runs=1000)
        self.assertEqual(r.status, "ok", r.warnings)
        self.assertEqual(r.metrics["horizon_candles"], 24)   # 14:00 to 16:00

    def test_trade_order_runs(self):
        rs = [2, -1, -1, 1.5, -1] * 10
        a, b = tm.monte_carlo_trades(rs, 2000, 9), tm.monte_carlo_trades(rs, 2000, 9)
        self.assertEqual(a.metrics, b.metrics)
        worse = tm.monte_carlo_trades(rs, 2000, 9, miss_rate=0.3, extra_cost_r=0.1)
        self.assertLess(worse.metrics["expectancy_r"], a.metrics["expectancy_r"])
        self.assertEqual(tm.monte_carlo_trades([1] * 5).status, "insufficient_data")

    def test_replay_never_sees_the_future(self):
        """Changing later candles must not change earlier trades."""
        self.assertGreater(len(self.trades), 20)
        cut = 800
        changed = self.bars[:cut] + [dict(b, o=b["o"] * 3, h=b["h"] * 3, l=b["l"] * 3,
                                          c=b["c"] * 3) for b in self.bars[cut:]]
        again = tm.find_trades(self.a, changed, "15m", "binance")
        done = [t for t in self.trades if t["exit_i"] < cut]
        self.assertGreater(len(done), 10)
        self.assertEqual(done, [t for t in again if t["exit_i"] < cut])

    def test_entries_come_after_the_signal(self):
        for t in self.trades:
            self.assertEqual(t["entry_i"], t["signal_i"] + 1)

    def test_one_position_at_a_time(self):
        got = tm.one_at_a_time(self.trades)
        for a, b in zip(got, got[1:]):
            self.assertGreater(b["entry_i"], a["exit_i"])

    def test_walk_forward_trains_on_closed_trades_only(self):
        seen = tm.walk_forward(self.a, self.bars, "15m", "binance", trades=self.trades)
        first = tm.WARMUP + (len(self.bars) - tm.WARMUP) * 2 // 5
        n = sum(t["exit_i"] < first for t in self.trades)
        self.assertEqual(seen.metrics["folds"][0]["train_trades"], n)
        # wreck the results of trades still open at the first test: no effect on it
        bad = [dict(t, r=-50) if t["signal_i"] < first <= t["exit_i"] else t
               for t in self.trades]
        again = tm.walk_forward(self.a, self.bars, "15m", "binance", trades=bad)
        self.assertEqual(seen.metrics["folds"][0]["chosen"], again.metrics["folds"][0]["chosen"])


class Backtest(unittest.TestCase):
    def test_runs_and_keeps_live_weights(self):
        reset()
        MARKET.set("BTCUSDT", walk(100, 700, "5m", seed=11, vol=0.002))
        before = dict(council.WEIGHTS)
        s = backtest.run(["BTCUSDT"], limit=700, min_conf=20, log=lambda m: None)
        self.assertGreater(s["trades"], 0)
        self.assertEqual(council.WEIGHTS, before)
        self.assertEqual(memory.scoreboard("backtest")["total"], s["trades"])
        ok, _ = backtest.apply_tuned_weights(
            s | {"weight_evidence": {"passed": False, "why": "no"}})
        self.assertFalse(ok)
        self.assertEqual(council.WEIGHTS, before)

    def test_simulated_history_is_skipped(self):
        reset()
        MARKET.source = "SIMULATED"
        s = backtest.run(["BTCUSDT"], log=lambda m: None)
        self.assertEqual((s["trades"], list(s["skipped"])), (0, ["BTCUSDT"]))
        self.assertGreater(config.MIN_CONFIDENCE_TO_TRADE, 0)


if __name__ == "__main__":
    unittest.main()
