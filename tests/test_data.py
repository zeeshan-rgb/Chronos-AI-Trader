import inspect as pyinspect
import ssl
import time
import unittest
from datetime import datetime, timezone
from unittest import mock

import requests

from tests.support import MARKET, reset, walk
from chronos_trader import data_health, feeds, net
from chronos_trader.core import marketdata, security
from chronos_trader.core.instruments import asset_of

# the real functions; reset() swaps them for a made-up market
GET, HISTORY = feeds.get_candles, feeds.get_history
HOUR = 3600


def ts(s):
    return datetime.fromisoformat(s).replace(tzinfo=timezone.utc).timestamp()


def rows(start, n, step=HOUR, price=100.0):
    return [{"t": start + i * step, "o": price, "h": price + 1, "l": price - 1,
             "c": price, "v": 10.0} for i in range(n)]


class Inspect(unittest.TestCase):
    btc, aapl, eur = (asset_of(s) for s in ("BTCUSDT", "AAPL", "EURUSD"))
    t0 = ts("2026-12-15T00:00")

    def look(self, bars, asset=None, now=None, step=HOUR):
        return data_health.inspect(asset or self.btc, bars, step,
                                   bars[-1]["t"] + step if now is None else now)

    def test_a_clean_series(self):
        r = self.look(rows(self.t0, 50))
        self.assertEqual(r["status"], "ok")
        self.assertEqual([r[k] for k in ("duplicates", "missing", "maybe_missing", "damaged",
                                         "out_of_order", "off_schedule")], [0] * 6)
        self.assertIsNone(r["late_sec"])

    def test_repeated_candles(self):
        b = rows(self.t0, 50)
        same = self.look(b[:10] + [dict(b[9])] + b[10:])
        self.assertEqual((same["duplicates"], same["conflicting"], same["status"]), (1, 0, "ok"))
        other = self.look(b[:10] + [dict(b[9], c=100.5)] + b[10:])
        self.assertEqual((other["duplicates"], other["conflicting"], other["status"]),
                         (1, 1, "check"))

    def test_missing_candles_are_counted_and_located(self):
        b = rows(self.t0, 50)
        r = self.look(b[:20] + b[23:])
        self.assertEqual((r["missing"], r["maybe_missing"], r["status"]), (3, 0, "check"))
        self.assertEqual((r["holes"][0]["after"], r["holes"][0]["before"]), (b[19]["t"], b[23]["t"]))

    def test_a_closed_market_is_not_a_hole(self):
        # Wed 23 Dec, early close on the 24th, Christmas, weekend, Mon 28 Dec
        day = rows(ts("2026-12-23T14:30"), 7) + rows(ts("2026-12-24T14:30"), 4) \
            + rows(ts("2026-12-28T14:30"), 7)
        r = self.look(day, self.aapl)
        self.assertEqual((r["missing"], r["maybe_missing"]), (0, 0))
        r = self.look(day[:7] + day[11:], self.aapl)             # the 24th did not arrive
        self.assertEqual(r["missing"], 4)

    def test_a_quiet_sunday_evening_is_only_a_maybe(self):
        week = rows(ts("2026-12-18T00:00"), 22) + rows(ts("2026-12-21T00:00"), 10)
        r = self.look(week, self.eur)
        self.assertEqual((r["missing"], r["maybe_missing"], r["status"]), (0, 2, "ok"))

    def test_damaged_and_out_of_order(self):
        b = rows(self.t0, 50)
        b[5] = dict(b[5], h=1.0)
        b[20], b[21] = b[21], b[20]
        r = self.look(b)
        self.assertEqual((r["damaged"], r["out_of_order"], r["missing"]), (1, 1, 1))

    def test_the_live_price_row_is_not_an_error(self):
        b = rows(self.t0, 50)
        b.append(dict(b[-1], t=b[-1]["t"] + HOUR + 1234))
        self.assertEqual(self.look(b)["off_schedule"], 0)
        b.append(dict(b[0], t=self.t0 + 50 * HOUR + 2000))
        self.assertEqual(self.look(b)["off_schedule"], 1)

    def test_late_only_while_the_market_is_open(self):
        b = rows(self.t0, 50)
        end = b[-1]["t"] + HOUR
        self.assertIsNone(self.look(b, now=end + 1.4 * HOUR)["late_sec"])
        self.assertEqual(self.look(b, now=end + 3 * HOUR)["late_sec"], 3 * HOUR)
        fri = rows(ts("2026-12-18T14:30"), 7)
        for when in ("2026-12-19T12:00", "2026-12-21T14:40"):    # Saturday; Monday's opening
            self.assertIsNone(self.look(fri, self.aapl, ts(when))["late_sec"])

    def test_nothing_usable(self):
        self.assertEqual(data_health.inspect(self.btc, [], HOUR)["status"], "empty")
        self.assertEqual(data_health.inspect(self.btc, [{"t": 1}], HOUR)["damaged"], 1)


class Sources(unittest.TestCase):
    def setUp(self):
        data_health.HEALTH.reset()
        feeds._cache.clear()
        self.addCleanup(feeds._cache.clear)
        self.addCleanup(data_health.HEALTH.reset)

    def by_name(self):
        return {s["source"]: s for s in data_health.HEALTH.report()["sources"]}

    def test_old_prices_do_not_pile_up_in_memory(self):
        clock = [1000.0]
        with mock.patch.object(feeds.time, "time", lambda: clock[0]):
            for k in range(50):
                feeds._remember(f"hist:M{k}:1h:3000", [{"c": k}], "binance")
                clock[0] += 60
            self.assertEqual(len(feeds._cache), 10)              # the last ten minutes
            self.assertIn("hist:M49:1h:3000", feeds._cache)
            self.assertNotIn("hist:M0:1h:3000", feeds._cache)

    def test_certificates_are_read_once_and_still_checked(self):
        with mock.patch.object(net, "_context", None), mock.patch.object(
                net, "create_urllib3_context", wraps=net.create_urllib3_context) as made:
            c = net.context()
            pools = [net._Adapter().poolmanager.connection_pool_kw for _ in range(3)]
            self.assertEqual(made.call_count, 1)
        self.assertTrue(all(p["ssl_context"] is c for p in pools))
        self.assertEqual((c.verify_mode, c.check_hostname), (ssl.CERT_REQUIRED, True))
        self.assertGreater(len(c.get_ca_certs()), 50)
        conn = mock.Mock()
        net._Adapter().cert_verify(conn, "https://example.test", True, None)
        self.assertEqual((conn.cert_reqs, conn.ca_certs), ("CERT_REQUIRED", None))
        own = requests.certs.where()                 # a list the PC's owner chose is still used
        net._Adapter().cert_verify(conn, "https://example.test", own, None)
        self.assertEqual(conn.ca_certs, own)

    def test_quick_downloads_do_not_become_more_downloads(self):
        with mock.patch.object(net.time, "monotonic", lambda: 1000.0):
            self.assertEqual(net.pause(12, 60, 1000 - 20), 40)     # quick: wait for the minute
            self.assertEqual(net.pause(12, 60, 1000 - 70), 12)     # slow: the usual rest
            self.assertEqual(net.pause(5, 0, 1000 - 1), 5)

    def test_the_order_of_sources(self):
        names = lambda s, iv="1h": [p.name for p in feeds.chain(asset_of(s), iv)]
        self.assertEqual(names("BTCUSDT")[:5],
                         ["binance", "binance.vision", "okx", "kraken", "coinbase"])
        self.assertEqual(names("AAPL"), ["yahoo"])
        self.assertNotIn("stooq", names("EURUSD"))               # daily only
        self.assertEqual(names("AAPL", "1d"), ["yahoo", "stooq"])

    def test_the_callers_see_the_same_functions(self):
        self.assertEqual(list(pyinspect.signature(GET).parameters), ["asset", "interval", "limit"])
        self.assertEqual(list(pyinspect.signature(HISTORY).parameters), ["asset", "interval", "bars"])

    def test_a_failure_is_written_down_and_the_next_source_answers(self):
        busy = requests.HTTPError("429 for https://example.test/?secret=abc")
        busy.response = mock.Mock(status_code=429)
        good = walk(100, 60, "1h")
        with mock.patch.object(feeds, "_binance", side_effect=[busy, good[:5]]), \
                mock.patch.object(feeds, "_okx", return_value=good):
            got, source = GET(asset_of("BTCUSDT"), "1h", 60)
        self.assertEqual((got, source), (good, "okx"))
        s = self.by_name()
        self.assertEqual(s["binance"]["last_error"], "HTTP 429 (too many requests)")
        self.assertEqual(s["binance.vision"]["last_error"], "only 5 candles")
        self.assertEqual((s["okx"]["answers"], s["okx"]["success"]), (1, 1.0))
        self.assertGreaterEqual(s["okx"]["typical_ms"], 0)
        self.assertNotIn("secret", str(data_health.HEALTH.report()))
        self.assertEqual(data_health.HEALTH.report()["series"][0]["symbol"], "BTCUSDT")

    def test_all_sources_down_still_gives_labelled_simulation(self):
        self.assertEqual(GET(asset_of("BTCUSDT"), "1h", 60)[1], "SIMULATED")
        s = self.by_name()
        self.assertEqual((s["binance"]["failures"], s["binance"]["success"]), (1, 0.0))
        self.assertEqual(data_health.HEALTH.report()["series"], [])   # not real prices

    def test_a_broken_report_does_not_cost_the_prices(self):
        good = walk(100, 60, "1h")
        with mock.patch.object(feeds, "_binance", return_value=good), \
                mock.patch.object(data_health, "inspect", side_effect=ValueError):
            self.assertEqual(GET(asset_of("BTCUSDT"), "1h", 60)[1], "binance")

    def test_history_is_recorded_too(self):
        good = walk(100, 400, "1h")
        with mock.patch.object(feeds, "_binance_pages", side_effect=[OSError(), good]):
            got, source = HISTORY(asset_of("BTCUSDT"), "1h", 400)
        self.assertEqual((len(got), source), (400, "binance.vision"))
        self.assertEqual(self.by_name()["binance"]["last_error"], "OSError")

    def test_slow_is_never_faster_than_usual(self):
        for n in (1, 2, 3, 50):
            data_health.HEALTH.reset()
            for ms in range(n):
                data_health.HEALTH.record("okx", True, 10 * ms)
            s = self.by_name()["okx"]
            self.assertGreaterEqual(s["slow_ms"], s["typical_ms"])

    def test_kept_across_a_restart_and_for_a_week(self):
        store, now, H = reset().pipeline.store, time.time(), data_health.HEALTH
        H.reset()
        for d in range(10):
            H.record("yahoo", True, 100 + d, now=now - (9 - d) * 86400)
        H.record("yahoo", False, error="HTTP 500")
        self.assertTrue(H.save(store))
        self.assertFalse(H.save(store))                          # at most once a minute
        H.reset()
        H.load(store)
        y = self.by_name()["yahoo"]
        self.assertEqual((y["answers"], y["failures"], y["days"]), (7, 1, 7))
        self.assertEqual((y["last_error"], y["failures_in_a_row"]), ("HTTP 500", 1))


class OnlyWatches(unittest.TestCase):
    def test_a_hole_is_reported_but_the_trade_check_is_unchanged(self):
        """The running paper and demo tests must keep the same trade rules."""
        bars = walk(100, 300, "1h")
        holed = bars[:200] + bars[202:]
        self.assertEqual(data_health.inspect(asset_of("BTCUSDT"), holed, HOUR)["missing"], 2)
        self.assertTrue(marketdata.build("BTCUSDT", "1h", holed, "binance").ok)

    def test_the_api_answers(self):
        from fastapi.testclient import TestClient
        from chronos_trader import server
        reset()
        data_health.HEALTH.reset()
        r = TestClient(server.app, base_url="http://127.0.0.1:8000",
                       client=("127.0.0.1", 5000), headers={
                           "authorization": f"Bearer {security.api_token()}"}).get("/api/v2/data_health")
        self.assertEqual(r.status_code, 200)
        self.assertEqual((r.json()["sources"], r.json()["to_check"]), ([], 0))


if __name__ == "__main__":
    unittest.main()
