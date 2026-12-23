import time
import unittest
from datetime import datetime, timezone

from tests.support import MARKET, candidate, config, reset, walk
from chronos_trader import council, feeds, market_hours as mh
from chronos_trader.core import entry, marketdata as md, scanner
from chronos_trader.core.instruments import asset_of

REAL_GET = feeds.get_candles.__globals__["get_candles"]


def ts(text):
    return datetime.fromisoformat(text).replace(tzinfo=timezone.utc).timestamp()


def is_open(symbol, when):
    return mh.market_status(asset_of(symbol), ts(when))["open"]


class Hours(unittest.TestCase):
    def test_us_hours_follow_daylight_saving(self):
        self.assertTrue(is_open("AAPL", "2026-07-06T13:45"))       # 09:45 summer
        self.assertFalse(is_open("AAPL", "2026-12-21T13:45"))      # 08:45 winter
        self.assertTrue(is_open("AAPL", "2026-12-21T20:45"))

    def test_us_holidays_and_early_close(self):
        self.assertFalse(is_open("AAPL", "2026-12-25T16:00"))
        self.assertTrue(is_open("AAPL", "2026-12-24T17:30"))
        self.assertFalse(is_open("AAPL", "2026-12-24T18:30"))

    def test_other_markets(self):
        self.assertTrue(is_open("BTCUSDT", "2026-12-26T03:00"))
        self.assertFalse(is_open("EURUSD", "2026-12-26T03:00"))
        self.assertTrue(is_open("EURUSD", "2026-12-27T22:30"))
        self.assertFalse(is_open("CL=F", "2026-12-21T22:30"))      # daily break
        self.assertTrue(is_open("RELIANCE", "2026-12-21T05:00"))
        self.assertFalse(is_open("N225", "2026-12-21T03:00"))      # lunch
        self.assertFalse(mh.market_status(asset_of("DAX"), ts("2026-12-21T10:00"))
                         ["holidays_known"])

    def test_nse_holidays(self):
        for day in mh.NSE_HOLIDAYS:
            self.assertLess(mh.date.fromisoformat(day).weekday(), 5, day)
        self.assertEqual([sum(d.startswith(y) for d in mh.NSE_HOLIDAYS) for y in ("2026", "2027")],
                         [16, 10])
        for sym in ("NIFTY50", "RELIANCE"):
            self.assertFalse(is_open(sym, "2026-12-25T05:00"))
            self.assertTrue(is_open(sym, "2026-12-24T05:00"))
            self.assertTrue(is_open(sym, "2026-12-28T05:00"))
        s = mh.market_status(asset_of("TCS"), ts("2027-03-22T05:00"))
        self.assertEqual((s["open"], s["session"], s["holidays_known"]), (False, "holiday", True))
        self.assertFalse(mh.market_status(asset_of("TCS"), ts("2028-03-22T05:00"))["holidays_known"])
        self.assertIsNone(mh.session_bounds(asset_of("TCS"), ts("2027-03-22T05:00")))

    def test_session_bounds(self):
        a, b = mh.session_bounds(asset_of("AAPL"), ts("2026-12-24T15:00"))
        self.assertEqual(b - a, 3.5 * 3600)
        self.assertIsNone(mh.session_bounds(asset_of("BTCUSDT")))


class Data(unittest.TestCase):
    def test_unfinished_candle_is_left_out(self):
        rows = walk(100, 100)
        s = md.build("BTCUSDT", "5m", rows, "binance")
        self.assertEqual(len(s.bars), 99)
        self.assertEqual(s.price, 100)
        self.assertTrue(s.ok, s.problems)

    def test_refuses_bad_data(self):
        now = time.time()
        cases = {
            "simulated": (walk(), "SIMULATED"), "stale": (walk(now=now - 3600), "binance"),
            "wrong timeframe": (walk(interval="1h"), "yahoo"), "only": (walk(n=20), "binance"),
            "no usable": ([], "binance"),
            "damaged": ([dict(c, h=float("nan")) if i % 5 == 0 else c
                         for i, c in enumerate(walk())], "binance")}
        for word, (rows, src) in cases.items():
            s = md.build("BTCUSDT", "5m", rows, src)
            self.assertFalse(s.ok)
            self.assertIn(word, "; ".join(s.problems))

    def test_unknown_source_counts_as_simulated(self):
        self.assertTrue(md.build("X", "5m", walk(), "mystery").simulated)

    def test_resample_is_aligned_to_the_clock(self):
        rows = [{"t": 60.0 * i, "o": i, "h": i + 1, "l": i - 1, "c": i + .5, "v": 1}
                for i in range(3, 13)]
        out = feeds._resample(rows, 2, 60)
        self.assertEqual([r["t"] for r in out], [240, 360, 480, 600, 720])
        self.assertEqual((out[0]["o"], out[0]["c"], out[0]["v"]), (4, 5.5, 2))

    def test_simulated_council_result_is_marked(self):
        reset()
        MARKET.source = "SIMULATED"
        v = council.analyze(asset_of("BTCUSDT"), use_llms=False)
        self.assertFalse(v["data"]["ok"])
        self.assertTrue(v["data"]["simulated"])


def breakout_rows(now=None, extra=()):
    """A quiet range, then one strong close above it, then `extra` closes."""
    rows = walk(100, 200, vol=0.0006, seed=4, now=now, drift=0.0001)[:-1]
    top = max(r["h"] for r in rows[-25:])
    step = 300

    def add(c, vol=3e6):
        p = rows[-1]
        rows.append({"t": p["t"] + step, "o": p["c"], "c": c, "h": max(p["c"], c) * 1.0002,
                     "l": min(p["c"], c) * 0.9998, "v": vol})
    add(top * 1.004)
    for c in extra:
        add(top * c, 1.5e6)
    # shift so the last completed candle closed just now
    now = time.time() if now is None else now
    shift = int(now // step) * step - step - rows[-1]["t"]
    for r in rows:
        r["t"] += shift
    live = dict(rows[-1], t=rows[-1]["t"] + step, o=rows[-1]["c"],
                h=rows[-1]["c"], l=rows[-1]["c"])
    return rows + [live], top


class Scan(unittest.TestCase):
    def setUp(self):
        self.e = reset()
        self.btc = asset_of("BTCUSDT")

    def scan(self, rows, source="binance", now=None):
        return scanner.scan(self.btc, md.build("BTCUSDT", "5m", rows, source, now))

    def test_finds_a_breakout(self):
        rows, top = breakout_rows()
        c = self.scan(rows)[0]
        self.assertEqual(c.direction, "BUY")
        self.assertIn("breakout", [c.strategy, *c.indicators["also"]])
        self.assertLess(c.stop, c.entry)
        self.assertGreater(c.targets[-1], c.entry)
        self.assertTrue(0 <= c.setup_score <= 100)
        self.assertEqual(c.data_source, "binance")
        self.assertGreater(c.expires_at, time.time())

    def test_mirror_image_gives_a_sell(self):
        rows, _ = breakout_rows()
        flip = [dict(r, o=200 - r["o"], c=200 - r["c"], h=200 - r["l"], l=200 - r["h"])
                for r in rows]
        self.assertEqual(self.scan(flip)[0].direction, "SELL")

    def test_same_candles_give_the_same_result(self):
        rows, _ = breakout_rows()
        a, b = self.scan(rows)[0], self.scan(rows)[0]
        drop = {"id", "trace_id", "created"}
        self.assertEqual(a.model_dump(exclude=drop), b.model_dump(exclude=drop))

    def test_no_candidates_from_bad_data(self):
        rows, _ = breakout_rows()
        self.assertEqual(self.scan(rows, "SIMULATED"), [])
        self.assertEqual(self.scan(rows, now=time.time() + 7200), [])

    def test_a_spike_in_the_live_candle_is_ignored(self):
        rows = walk(100, 200, vol=0.0006, seed=4)
        before = self.scan(rows)
        rows[-1] = dict(rows[-1], c=130, h=130)
        self.assertEqual(len(self.scan(rows)), len(before))

    def test_order_flow_needs_a_real_order_book(self):
        rows = walk(100, 200)
        s = md.build("BTCUSDT", "5m", rows, "binance")
        v = scanner.View(self.btc, s)
        self.assertNotIn("order_flow", [x[0] for x in scanner._setups(v)])
        self.assertIn("order_flow", [x[0] for x in scanner._setups(v, {"imb_l5": 0.8})])

    def test_opening_range_breakout(self):
        a = asset_of("AAPL")
        now = ts("2026-12-21T15:06")                        # 10:06 New York
        rows = [r for r in walk(100, 300, vol=0.0003, now=now, seed=2)][:-1]
        start = ts("2026-12-21T14:30")
        hi = max(r["h"] for r in rows if start <= r["t"] < start + 900)
        for r in rows:
            if r["t"] >= start + 900:
                r.update(o=hi * .999, c=hi * .999, h=hi * .9995, l=hi * .998)
        rows[-1].update(c=hi * 1.003, h=hi * 1.0032)
        v = scanner.View(a, md.build("AAPL", "5m", rows, "yahoo", now))
        self.assertIn(("opening_range_breakout", 1), [x[:2] for x in scanner._setups(v)])

    def test_pipeline_stores_each_idea_once(self):
        rows, _ = breakout_rows()
        MARKET.set("BTCUSDT", rows)
        self.e.set_selection(["BTCUSDT"])
        p = self.e.pipeline
        first = p.scan_once()
        self.assertGreater(first["found"], 0)
        self.assertEqual(p.scan_once()["found"], 0)
        self.assertEqual(self.e.broker.positions, {})       # scanning never trades


class Confirm(unittest.TestCase):
    def setUp(self):
        self.e = reset()

    def run_case(self, extra, htf=None, later=0):
        """Scan the breakout candle, then judge it with `extra` candles added."""
        now = time.time()
        first, top = breakout_rows(now - 300 * len(extra))
        c = scanner.scan(asset_of("BTCUSDT"), md.build(
            "BTCUSDT", "5m", first, "binance", now - 300 * len(extra)))[0]
        rows, _ = breakout_rows(now, extra)
        s = md.build("BTCUSDT", "5m", rows, "binance", now)
        return c, entry.evaluate(c, s, htf, now + later)

    def test_waits_for_the_next_candle(self):
        self.assertEqual(self.run_case([])[1].state, "potential")

    def test_confirmed_when_the_level_holds(self):
        c, p = self.run_case([1.0042], htf=1)
        self.assertEqual(p.state, "confirmed", p.reason)
        self.assertGreater(p.confirmed_bar, c.bar_time)

    def test_higher_timeframe_against_it(self):
        _, p = self.run_case([1.0042], htf=-1)
        self.assertEqual(p.state, "potential")
        self.assertIn("higher timeframe", p.reason)

    def test_invalidated_by_a_close_back_inside(self):
        self.assertEqual(self.run_case([0.98])[1].state, "invalidated")

    def test_price_that_ran_away_is_not_confirmed(self):
        _, p = self.run_case([1.02])
        self.assertEqual(p.state, "potential")
        self.assertIn("price", p.reason)

    def test_expires(self):
        _, p = self.run_case([1.0042], later=3600)
        self.assertEqual(p.state, "expired")

    def test_simulated_data_never_confirms(self):
        c = candidate(self.e, status="potential")
        s = md.build("BTCUSDT", "5m", walk(), "SIMULATED")
        self.assertEqual(entry.evaluate(c, s).state, "potential")

    def test_a_finished_candidate_stays_finished(self):
        for state in ("triggered", "expired", "invalidated"):
            c = candidate(self.e, status=state)
            self.assertEqual(entry.evaluate(c, md.build(
                "BTCUSDT", "5m", walk(), "binance")).state, state)


class Automatic(unittest.TestCase):
    """Scan, confirm on the next candle, then trade on paper by itself or not."""

    def one_pass(self, auto, **changes):
        e = reset()
        now = time.time()
        rows, _ = breakout_rows(now - 300)
        c = scanner.scan(asset_of("BTCUSDT"), md.build(
            "BTCUSDT", "5m", rows, "binance", now - 300))[0]
        c.targets = [c.entry + 3 * (c.entry - c.stop)]      # clears the reward rule
        c.setup_score = changes.pop("score", c.setup_score)
        e.pipeline._save(c)
        MARKET.set("BTCUSDT", breakout_rows(now, [1.0042])[0])
        MARKET.set("BTCUSDT", walk(n=20, interval="30m"), "30m")   # no higher trend
        e.auto_trade = auto
        e.interval = changes.get("bot_tf", e.interval)
        if changes.get("killed"):
            e.pipeline.gateway.kill("test")
            e.auto_trade = True
        e.pipeline.confirm_all()
        e.pipeline.confirm_all()
        return e, e.pipeline.candidate(c.id)

    def test_on_trades_once_on_paper(self):
        e, c = self.one_pass(True, score=80)
        self.assertEqual(c.status, "triggered")
        self.assertEqual(len(e.broker.positions), 1)
        o = e.pipeline.gateway.orders()
        self.assertEqual([(x["adapter"], x["state"]) for x in o], [("paper", "filled")])

    def test_off_waits_for_you(self):
        e, c = self.one_pass(False, score=80)
        self.assertEqual((c.status, e.broker.positions), ("confirmed", {}))

    def test_a_setup_from_another_timeframe_waits_for_you(self):
        e, c = self.one_pass(True, score=80, bot_tf="1h")
        self.assertEqual((c.status, e.broker.positions), ("confirmed", {}))

    def test_weak_setups_and_a_halt_stop_it(self):
        for kw in ({"score": 40}, {"score": 80, "killed": True}):
            self.assertEqual(self.one_pass(True, **kw)[0].broker.positions, {}, kw)


class Signals(unittest.TestCase):
    """The original council path still works, and only on real data."""

    def verdict(self, **data):
        rows = walk(100, 300)
        MARKET.set("BTCUSDT", rows)
        v = council.analyze(asset_of("BTCUSDT"), use_llms=False)
        v["verdict"]["confidence"] = 80
        v["data"].update(data)
        return v

    def test_signal_to_ticket_to_trade(self):
        e = reset()
        e._maybe_signal(asset_of("BTCUSDT"), self.verdict())
        self.assertEqual(e.get_signals()["signals"][0]["status"], "waiting")
        r = e.place_trade("BTCUSDT")
        self.assertTrue(r["ok"], r)
        self.assertTrue(r["needs_approval"])
        self.assertEqual(e.broker.positions, {})
        done = e.pipeline.approve(r["ticket"]["id"], r["ticket"]["fingerprint"])
        self.assertTrue(done["ok"], done)
        self.assertEqual(len(e.broker.positions), 1)
        self.assertEqual(e.get_signals()["signals"][0]["status"], "placed")

    def test_no_signal_from_simulated_data(self):
        e = reset()
        e._maybe_signal(asset_of("BTCUSDT"), self.verdict(ok=False, problems=["simulated"]))
        self.assertEqual(e.get_signals()["signals"], [])

    def test_defaults_are_safe(self):
        self.assertFalse(config.AUTO_TRADE)
        self.assertTrue(config.PAPER_TRADING)
        self.assertFalse(config.LIVE_TRADING_ENABLED)
        self.assertEqual(config.HOST, "127.0.0.1")


if __name__ == "__main__":
    unittest.main()
