import re
import time
import unittest
from datetime import datetime, timedelta
from unittest import mock

from tests.support import config, feeds, reset
from chronos_trader import india, news, stories
from chronos_trader.core.contracts import TradeCandidate
from chronos_trader.core.instruments import asset_of, spec_for

NOW = datetime(2026, 12, 24, 15, 0, tzinfo=india.IST).timestamp()


def days(step, last=0.0, n=60, now=NOW):
    """`n` closes that move `step` % a day; the last day moves `last` % more."""
    end, out, price = datetime.fromtimestamp(now, india.IST).date(), [], 100.0
    for i in range(n):
        price *= 1 + (step + (last if i == n - 1 else 0)) / 100
        out.append((end - timedelta(days=n - 1 - i), price))
    return out


class Report(unittest.TestCase):
    def setUp(self):
        for p in (mock.patch.object(config, "INDIA_REPORT", True), mock.patch.object(india, "refresh"),
                  mock.patch.dict(india._days, clear=True)):
            p.start()
            self.addCleanup(p.stop)

    def verdict(self, nifty, sector, side="BUY", symbol="TCS"):
        india._days.update({india.NIFTY: nifty, "^CNXIT": sector, "TCS.NS": days(0.2)})
        return india.context(asset_of(symbol), side, NOW)

    def test_the_verdict(self):
        up, down, flat = days(0.3), days(-0.3), [(d, 100.0) for d, _ in days(0)]
        for nifty, sector, side, want in (
                (up, up, "BUY", "with"), (down, down, "BUY", "against"), (up, down, "BUY", "mixed"),
                (flat, down, "BUY", "against"), (flat, flat, "BUY", "mixed"), (down, up, "BUY", "against"),
                (up, up, "SELL", "against"), (down, down, "SELL", "with"),
                (days(0.3, -1.6), up, "BUY", "against"),        # a bad day counts, whatever the trend
                (days(-0.3, 1.6), down, "SELL", "against")):
            self.assertEqual(self.verdict(nifty, sector, side)["verdict"], want)

    def test_the_words(self):
        india._days[india.VIX] = days(1)
        c = self.verdict(days(0.1), days(-0.1))
        text = " | ".join(c["notes"])
        self.assertIn("NIFTY 50 is rising, +0.10% on the day", text)
        self.assertIn("The IT index is falling", text)
        self.assertRegex(text, r"TCS did 2\.\d% better than NIFTY 50")
        self.assertIn("the market is nervous", text)
        self.assertEqual((c["day"], c["source"]), ("2026-12-24", "yahoo"))

    def test_a_sector_without_prices_is_not_agreement(self):
        self.assertEqual(self.verdict(days(0.3), [])["verdict"], "mixed")
        self.assertEqual(self.verdict(days(-0.3), [])["verdict"], "against")

    def test_old_or_few_prices_say_nothing(self):
        for bad in (days(0.3, now=NOW - 7 * 86400), days(0.3, n=20), []):
            self.assertEqual(self.verdict(bad, days(0.3))["verdict"], "unknown")
            self.assertIsNone(india.market(NOW))
        self.assertEqual(self.verdict(days(0.3, now=NOW - 4 * 86400), days(0.3))["verdict"], "with")

    def test_a_stock_is_not_compared_across_days(self):
        self.verdict(days(0.1), days(0.1))
        india._days["TCS.NS"] = days(0.2, now=NOW - 86400)
        self.assertNotIn("than NIFTY", " ".join(india.context(asset_of("TCS"), "BUY", NOW)["notes"]))

    def test_other_markets_get_nothing(self):
        india._days[india.NIFTY] = days(0.3)
        for s in ("AAPL", "EURUSD", "USDINR", "BTCUSDT", "SPX"):
            self.assertEqual(india.context(asset_of(s), "BUY", NOW), {})
        self.assertEqual(india.context(None, "BUY", NOW), {})
        self.assertEqual(len(india.context(asset_of("NIFTY50"), "BUY", NOW)["notes"]), 1)
        with mock.patch.object(config, "INDIA_REPORT", False):
            self.assertEqual(india.context(asset_of("TCS"), "BUY", NOW), {})
            self.assertIsNone(india.market(NOW))

    def test_the_market(self):
        india._days.update({india.NIFTY: days(0.1), "^CNXIT": days(-0.2), "^CNXAUTO": days(0.4)})
        m = india.market(NOW)
        self.assertEqual([s["name"] for s in m["sectors"]], ["Auto", "IT"])
        self.assertIsNone(m["vix"])


class Prices(unittest.TestCase):
    def setUp(self):
        for p in (mock.patch.object(config, "INDIA_REPORT", True), mock.patch.dict(india._days, clear=True),
                  mock.patch.dict(india._next, clear=True), mock.patch.object(india.feeds.data_health, "HEALTH")):
            p.start()
            self.addCleanup(p.stop)

    def test_the_running_day_counts_once(self):
        t = datetime(2026, 12, 24, 9, 15, tzinfo=india.IST).timestamp()
        with mock.patch.object(feeds, "_yahoo", return_value=[{"t": t, "c": 1.0}, {"t": t + 3600, "c": 2.0}]):
            self.assertEqual([c for _, c in india._fetch("X")], [2.0])

    def test_it_asks_in_the_background_and_not_again_at_once(self):
        asked = []

        def yahoo(symbol, *a):
            asked.append(symbol)
            if symbol == india.VIX:
                raise ValueError("no answer")
            return [{"t": NOW, "c": 1.0}]
        with mock.patch.object(feeds, "_yahoo", side_effect=yahoo):
            india.refresh([asset_of("TCS"), asset_of("AAPL")])
            end = time.time() + 10
            while india._running and time.time() < end:
                time.sleep(0.01)
            n = len(asked)
            india.refresh([asset_of("TCS")])
        self.assertFalse(india._running)
        self.assertEqual(len(asked), n)
        self.assertEqual(set(asked), {india.NIFTY, india.VIX, *india.SECTORS, "TCS.NS"})
        self.assertNotIn(india.VIX, india._days)

    def test_switched_off_it_asks_nothing(self):
        with mock.patch.object(config, "INDIA_REPORT", False), mock.patch.object(india.threading, "Thread") as t:
            india.refresh([asset_of("TCS")])
            t.assert_not_called()


class Apart(unittest.TestCase):
    def test_the_report_changes_nothing_but_itself(self):
        """The same setup with a report for and against it: same score, plan and state."""
        e, seen = reset(), []
        for verdict in ({"verdict": "with"}, {"verdict": "against"}):
            c = TradeCandidate(symbol="TCS", asset_type="stock", interval="1h", direction="BUY", strategy="breakout",
                               entry=100, stop=99, targets=[102], level=99.5, detected_at=NOW, bar_time=NOW,
                               expires_at=NOW + 9, data_source="yahoo", setup_score=70, invalidation=99, id="cand_x",
                               trace_id="tr_x")
            with mock.patch.object(india, "context", return_value=verdict):
                e.pipeline._context(asset_of("TCS"), c)
            self.assertEqual(c.india, verdict)
            seen.append(c.model_dump(exclude={"india", "created"}))
        self.assertEqual(*seen)

    def test_nothing_that_decides_reads_it(self):
        from pathlib import Path
        root = Path(config.__file__).parent
        users = {p.relative_to(root).as_posix() for p in root.rglob("*.py")
                 if re.search(r"^\s*(from \.+ import .*\bindia\b|from \.+india import|import .*\bindia\b)",
                              p.read_text(encoding="utf-8"), re.M)}
        self.assertEqual(users, {"api_v2.py", "server.py", "core/pipeline.py"})
        self.assertNotIn("nse", [getattr(india, n, None) and n for n in dir(india)])


class Stocks(unittest.TestCase):
    NEW = ("TMPV", "TMCV", "BHARTIARTL", "LT", "ITC", "HINDUNILVR", "KOTAKBANK", "AXISBANK", "MARUTI",
           "SUNPHARMA", "BAJFINANCE", "NTPC", "TITAN", "TATASTEEL")

    def test_the_list(self):
        self.assertIsNone(asset_of("TATAMOTORS"))
        self.assertEqual(len({a["symbol"] for a in config.WATCHLIST}), len(config.WATCHLIST))
        for s in self.NEW:
            self.assertEqual((spec_for(asset_of(s)).quote, asset_of(s)["yahoo"]), ("INR", s + ".NS"))
        for s, index in india.SECTOR_OF.items():
            self.assertTrue(asset_of(s), s)
            self.assertIn(index, india.SECTORS)
        self.assertTrue(india.is_indian(asset_of("USDINR")))
        self.assertFalse(india.is_indian(asset_of("EURUSD")))

    def test_short_symbols_do_not_match_other_words(self):
        for title, symbol, want in (("Quarterly results lift Wall Street", "LT", None), ("Nintendo Switch sales", "ITC", None),
                                    ("L&T wins order", "LT", (1, 1.0)), ("ITC raises prices", "ITC", (1, 1.0)),
                                    ("Titanic exhibition opens", "TITAN", None), ("Tata Motors rises", "TMPV", (1, 1.0))):
            self.assertEqual(stories.about(title, asset_of(symbol)), want, title)
        for s in self.NEW:
            for word in news.ASSET_KEYWORDS.get(s, [s.lower()]):
                for text in ("results", "switch", "titanic", "built", "salt"):
                    self.assertNotIn(word, text)


if __name__ == "__main__":
    unittest.main()
