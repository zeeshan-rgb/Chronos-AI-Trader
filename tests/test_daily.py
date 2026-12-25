"""Trading on 1-day candles, and starting the paper test over."""
import sqlite3
import time
import unittest
from contextlib import closing
from unittest import mock

from tests.support import MARKET, candidate, reset, walk

from chronos_trader import config, feeds, fresh_start, market_hours as mh
from chronos_trader.core import exits, marketdata as md, scanner, timemachine as tm
from chronos_trader.core.instruments import asset_of
from chronos_trader.core.store import Store
from chronos_trader.regime import REGIME_PARAMS
from tests.test_market import ts

DAY = 86400


def days(symbol, last, n=120, hour=0):
    """Daily candles of the dates on which the market trades, newest on `last`."""
    out, t = [], ts(last)
    while len(out) < n:
        if mh.trades_on(asset_of(symbol), mh._utc_day(t)):
            out.append({"t": t + hour * 3600, "o": 100, "h": 101, "l": 99, "c": 100, "v": 10})
        t -= DAY
    return out[::-1]


class Candles(unittest.TestCase):
    def test_one_candle_per_trading_date(self):
        row = {"o": 1, "h": 2, "l": 1, "c": 1.5, "v": 5}
        rows = [dict(row, t=ts("2026-10-23 22:00") + 3600),       # London midnight, summer
                dict(row, t=ts("2026-10-26 00:00")),              # winter
                dict(row, t=ts("2026-10-27 14:30")),              # New York open
                dict(row, t=ts("2026-10-27 18:11"), h=3, c=2.5)]  # the last trade
        got = feeds.daily(rows)
        self.assertEqual([c["t"] for c in got], [ts("2026-10-24 00:00"), ts("2026-10-26 00:00"),
                                                 ts("2026-10-27 00:00")])
        self.assertEqual((got[-1]["o"], got[-1]["h"], got[-1]["c"], got[-1]["v"]), (1, 3, 2.5, 5))
        self.assertEqual((rows[2]["h"], rows[2]["c"]), (2, 1.5))      # the input is left alone

    def ok(self, symbol, last, now):
        return md.build(symbol, "1d", days(symbol, last), "yahoo", ts(now)).ok

    def test_weekends_and_holidays_are_not_stale(self):
        self.assertTrue(self.ok("AAPL", "2026-12-24 00:00", "2026-12-28 15:00"))  # Christmas
        self.assertTrue(self.ok("RELIANCE", "2026-12-24 00:00", "2026-12-28 04:00"))
        self.assertTrue(self.ok("EURUSD", "2026-12-18 00:00", "2026-12-21 09:00"))
        self.assertTrue(self.ok("BTCUSDT", "2026-12-20 00:00", "2026-12-21 09:00"))

    def test_a_missing_day_is_stale(self):
        self.assertFalse(self.ok("AAPL", "2026-12-21 00:00", "2026-12-23 15:00"))
        self.assertFalse(self.ok("BTCUSDT", "2026-12-19 00:00", "2026-12-21 09:00"))
        self.assertFalse(self.ok("EURUSD", "2026-12-15 00:00", "2026-12-21 09:00"))

    def test_a_few_faulty_days_are_left_out(self):
        rows = days("EURUSD", "2026-12-21 00:00")
        for k in range(5, 45, 5):
            rows[k]["c"] = rows[k]["h"] + 0.01
        now = ts("2026-12-22 09:00")
        s = md.build("EURUSD", "1d", rows, "yahoo", now)
        self.assertTrue(s.ok, s.problems)
        self.assertEqual(len(s.bars), 112)
        for r in rows[50:60]:
            r["l"] = float("nan")
        self.assertFalse(md.build("EURUSD", "1d", rows, "yahoo", now).ok)

    def test_a_setup_lives_for_four_trading_days(self):
        fri_close = ts("2026-12-19 00:00")
        self.assertEqual(scanner.expiry(asset_of("BTCUSDT"), "1d", fri_close), fri_close + 4 * DAY)
        # Monday to Thursday; for one found on Christmas Eve, Monday to Thursday too
        self.assertEqual(scanner.expiry(asset_of("AAPL"), "1d", fri_close), ts("2026-12-25 00:00"))
        self.assertEqual(scanner.expiry(asset_of("AAPL"), "1d", ts("2026-12-25 00:00")),
                         ts("2027-01-01 00:00"))
        self.assertEqual(scanner.expiry(asset_of("AAPL"), "1h", 7200), 7200 + 4 * 3600)


    def test_a_holiday_nobody_listed(self):
        reset()
        dax, now = asset_of("DAX"), ts("2026-12-25 10:00")
        self.assertTrue(mh.market_status(dax, now)["open"])
        for last, says in ((now - 40 * 3600, False), (now, True)):
            MARKET.set("DAX", walk(100, 60, "1h", now=last), "1h")
            self.assertEqual(md.trading_now(dax, "1d", now), says)
        self.assertFalse(md.trading_now(asset_of("AAPL"), "1d", now))
        self.assertTrue(md.trading_now(asset_of("BTCUSDT"), "1d", now))


class Trades(unittest.TestCase):
    def setUp(self):
        self.e = reset()
        self.e.interval = "1d"
        MARKET.set("BTCUSDT", walk(100, 300, "1d", vol=0.01), "1d")

    def open(self, **plan):
        p = exits.new_state("BUY", 100.0, 90.0, 130.0, plan, time.time() - 5 * DAY)
        p |= {"id": "p1", "symbol": "BTCUSDT", "qty": 1.0, "meta": {"interval": "1d"},
              "last": 100.0, "pnl": 0.0}
        self.e.broker.positions["p1"] = p
        return p

    def look(self, price):
        with mock.patch.object(self.e, "_fill", side_effect=lambda p, f: bool(f)) as f:
            self.e._manage_positions("BTCUSDT", price, walk(price, 60, "1h"))
        return [c.args[1][0]["reason"] for c in f.call_args_list if c.args[1]]

    def test_open_trades_are_followed_on_hourly_candles(self):
        p = self.open()
        self.assertEqual(self.e.follow, "1h")
        self.assertEqual(self.look(100.0), [])
        self.assertEqual(p["watch"]["iv"], 3600)
        self.assertEqual(self.look(89.0), ["SL hit"])

    def test_setup_is_broken_by_a_daily_close_only(self):
        self.open(invalidation=98.0)
        self.assertEqual(self.look(97.0), [])                 # below, but not a daily close
        rows = walk(100, 300, "1d", vol=0.01)
        rows[-2].update(c=96.0, l=95.0)
        MARKET.set("BTCUSDT", rows, "1d")
        self.assertEqual(self.look(97.0), ["Setup invalidated"])

    def test_a_close_before_the_entry_does_not_count(self):
        p = self.open(invalidation=98.0)
        p["opened"] = time.time()
        rows = walk(100, 300, "1d", vol=0.01)
        rows[-2].update(c=96.0, l=95.0)
        MARKET.set("BTCUSDT", rows, "1d")
        self.assertEqual(self.look(99.0), [])

    def test_no_daily_candles_means_no_trailing_but_the_stop_works(self):
        p = self.open(trail_start_r=0.5)
        p["partial_done"] = p["partial2_done"] = True
        MARKET.set("BTCUSDT", walk(100, 20, "1d"), "1d")      # too few
        self.assertEqual(self.look(112.0), [])
        self.assertEqual(p["sl"], 90.0)
        self.assertEqual(self.look(89.0), ["Partial TP + stop"])

    def test_the_council_of_one_day_has_no_higher_timeframe(self):
        from chronos_trader import council
        self.assertEqual(council._htf_bias(asset_of("BTCUSDT"), "1d"), (0, 0.0, "1d"))

    def test_shares_are_kept_overnight(self):
        now = ts("2026-12-22 15:00")
        px = walk(100, 300, "1d", vol=0.01, now=now)
        with mock.patch("time.time", return_value=now):
            for iv in ("1d", "5m"):
                MARKET.set("AAPL", px if iv == "1d" else walk(100, now=now), iv)
                c = candidate(self.e, "AAPL", asset_type="stock", interval=iv, risk=4.0)
                t = self.e.pipeline.prepare(c.id)
                self.assertEqual(t["plan"]["flat_by"] is None, iv == "1d", t["reason"])

    def test_confirmed_only_while_the_market_is_open(self):
        cand = mock.Mock(symbol="AAPL", interval="1d", strategy="breakout", status="potential",
                         direction="BUY", id="c1")
        plan = mock.Mock(state="confirmed", reason="held")
        pipe = self.e.pipeline
        for is_open, calls in ((False, 0), (True, 1)):
            plan.state = "confirmed"
            with mock.patch.object(pipe, "active", return_value=[cand]), \
                    mock.patch("chronos_trader.core.pipeline.entry.evaluate", return_value=plan), \
                    mock.patch.object(pipe.store, "put"), mock.patch.object(pipe, "_settle"), \
                    mock.patch.object(pipe, "_context"), \
                    mock.patch.object(pipe, "_confirmed") as go, \
                    mock.patch("chronos_trader.core.pipeline.market_hours.market_status",
                               return_value={"open": is_open, "holidays_known": True}):
                pipe.confirm_all()
            self.assertEqual(go.call_count, calls)

    def test_time_machine_compares_targets_for_a_share(self):
        now = ts("2026-12-22 15:00")
        rows, px = days("AAPL", "2026-12-21 00:00", 600), walk(100, 600, "1d", vol=0.01)
        rows = [dict(p, t=r["t"]) for r, p in zip(rows, px)]
        out = tm.compare_targets(asset_of("AAPL"), rows, "1d", "yahoo", "BUY", 100.0, 96.0,
                                 108.0, REGIME_PARAMS["BULL_TREND"], now, runs=60)
        self.assertEqual(out["status"], "ok", out["why"])
        self.assertGreater(len(out["rows"]), 3)


class Fresh(unittest.TestCase):
    def setUp(self):
        self.e = reset()
        self.dir, s = config.DATA_DIR, self.e.pipeline.store
        self.e.update_settings(interval="1h", risk_pct=0.5)
        s.add_experiment({"id": "x1", "created": 1.0, "kind": "study", "code_version": "v",
                          "rules_hash": "h"})
        self.e.broker.balance, self.e.loss_streak = 9_000.0, 5
        self.e.save()

    def test_old_results_are_kept_and_the_new_record_is_empty(self):
        before = self.e.pipeline.store.events_of("system")
        away = fresh_start.start_over("1d")
        self.assertTrue((away / "trader_state.json").exists())
        self.assertFalse((self.dir / "trader_state.json").exists())
        self.assertEqual(Store(away / "chronos_v2.db").events_of("system"), before)
        from chronos_trader import trader
        e = trader.TradingEngine()
        self.assertEqual((e.interval, e.risk_pct, e.loss_streak, e.broker.balance),
                         ("1d", 0.5, 0, config.PAPER_START_BALANCE))
        self.assertEqual((e.broker.positions, e.broker.history, e.journal), ({}, [], []))
        s = Store(self.dir / "chronos_v2.db")
        self.assertEqual([x["id"] for x in s.experiments()], ["x1"])
        self.assertEqual(s.list("candidate"), [])

    def test_an_order_on_its_way_stops_it(self):
        with mock.patch.object(fresh_start, "BUSY", ("approved",)), \
                closing(sqlite3.connect(self.dir / "chronos_v2.db")) as c:
            cols = [r[1:4] for r in c.execute("PRAGMA table_info(orders)")]
            vals = ["approved" if n == "state" else 1 if "INT" in t or "REAL" in t else n
                    for n, t, _ in cols]
            c.execute(f"INSERT INTO orders VALUES ({','.join('?' * len(vals))})", vals)
            c.commit()
            with self.assertRaisesRegex(ValueError, "on its way"):
                fresh_start.start_over("1d")
        self.assertTrue((self.dir / "trader_state.json").exists())
        self.assertFalse((self.dir / "archive").exists())

    def test_a_failure_puts_everything_back(self):
        with mock.patch.object(Store, "event", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                fresh_start.start_over("1d")
        self.assertTrue((self.dir / "trader_state.json").exists())
        self.assertEqual(Store(self.dir / "chronos_v2.db").kv_get("settings")["interval"], "1h")

    def test_refuses_an_unknown_timeframe(self):
        with self.assertRaises(ValueError):
            fresh_start.start_over("4h")


if __name__ == "__main__":
    unittest.main()
