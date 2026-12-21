import os
import unittest
from datetime import datetime
from unittest import mock

from tests.support import candidate, config, reset
from chronos_trader import earnings
from chronos_trader.core.gateway import news_block
from chronos_trader.core.instruments import asset_of
from chronos_trader.market_hours import NY

HEAD = "symbol,name,reportDate,fiscalDateEnding,estimate,currency,timeOfTheDay\n"
PAGE = HEAD + ("AAPL,APPLE INC,2027-01-25,2026-12-31,2.5,USD,post-market\n"
               "TSLA,TESLA INC,2027-01-27,2026-12-31,0.5,USD,\n"
               "RELIANCE,OTHER US COMPANY,2027-01-25,2026-12-31,1,USD,\n")
KEY = "alpha-test-key"


def ny(*a):
    return datetime(*a, tzinfo=NY).timestamp()


class Calendar(unittest.TestCase):
    def setUp(self):
        self.engine = reset()
        self.calls, self.page = 0, PAGE
        self.E = earnings.ENGINE

        def get(url, params=None, timeout=None, **k):
            self.calls += 1
            if isinstance(self.page, Exception):
                raise self.page
            return mock.Mock(text=self.page, raise_for_status=lambda: None)

        for p in (mock.patch.object(earnings.requests, "get", get),
                  mock.patch.dict(os.environ, ALPHA_VANTAGE_KEY=KEY)):
            p.start()
            self.addCleanup(p.stop)
        self.now = ny(2027, 1, 22, 11)              # a Friday

    def block(self, symbol, now):
        return news_block(asset_of(symbol), now, 15)

    def test_blocks_the_day_before_over_a_weekend_and_the_day_itself(self):
        self.assertTrue(self.E.refresh(self.now))
        self.assertEqual(self.block("AAPL", ny(2027, 1, 21, 11)), "")
        self.assertIn("2027-01-25 after the close", self.block("AAPL", self.now))
        self.assertTrue(self.block("AAPL", ny(2027, 1, 25, 11)))
        self.assertEqual(self.block("AAPL", ny(2027, 1, 26, 11)), "")
        self.assertEqual(self.block("TSLA", self.now), "")

    def test_only_us_stocks(self):
        self.E.refresh(self.now)
        for s in ("RELIANCE", "BTCUSDT", "EURUSD"):
            self.assertEqual(self.block(s, self.now), "", s)

    def test_one_request_a_day_even_after_a_restart(self):
        self.E.refresh(self.now)
        self.E.refresh(self.now + 3600)
        self.E.reset()
        self.assertTrue(self.E.refresh(self.now + 7200))
        self.assertEqual(self.calls, 1)
        self.E.refresh(self.now + 90000)
        self.assertEqual(self.calls, 2)

    def test_a_refusal_keeps_the_old_calendar_and_waits(self):
        self.E.refresh(self.now)
        self.page = HEAD + "I,n,f,o,r,m,a\n"        # the real shape of a refusal
        later = self.now + 90000
        self.assertTrue(self.E.refresh(later))
        self.assertIn("25 free requests", self.E.error)
        self.E.refresh(later + 60)
        self.assertEqual(self.calls, 2)
        self.assertTrue(self.block("AAPL", self.now))
        self.assertFalse(self.E.usable(self.now + 8 * 86400))

    def test_errors_never_show_the_key(self):
        self.page = RuntimeError(f"failed: https://x/query?apikey={KEY}")
        self.assertFalse(self.E.refresh(self.now))
        self.assertNotIn(KEY, self.E.error)

    def test_without_a_key_nothing_is_asked(self):
        with mock.patch.dict(os.environ, ALPHA_VANTAGE_KEY=""):
            self.assertFalse(self.E.refresh(self.now))
        self.assertEqual(self.calls, 0)

    def test_a_broken_file_is_ignored(self):
        (config.DATA_DIR / "earnings.json").write_text("{oops", encoding="utf-8")
        self.assertEqual(self.block("AAPL", self.now), "")

    def test_the_risk_check_uses_it(self):
        with mock.patch.object(self.E, "block", lambda asset, now: "X reports earnings"):
            t = self.engine.pipeline.prepare(candidate(self.engine).id)
        self.assertEqual(t["state"], "blocked")
        self.assertIn("X reports earnings", t["reason"])
