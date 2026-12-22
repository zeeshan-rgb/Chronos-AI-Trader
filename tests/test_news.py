import json
import time
import unittest
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest import mock

from tests.support import candidate, config, reset
from chronos_trader import council, events, news, stories
from chronos_trader.core import gateway, skeptic
from chronos_trader.core.instruments import asset_of

NOW = 1_800_000_000.0


def item(title, source="A", age_h=1.0, s=0.5, **kw):
    return {"title": title, "source": source, "ts": NOW, "link": "",
            "published": NOW - age_h * 3600, "publisher": source, "sentiment": s} | kw


def event(title, country, ts, impact="High"):
    return {"title": title, "country": country, "impact": impact,
            "date": datetime.fromtimestamp(ts, timezone.utc).isoformat()}


class Answer:
    def __init__(self, body=None, code=200, headers=None):
        self.body, self.status_code, self.headers = body, code, headers or {}

    def raise_for_status(self):
        if self.status_code != 200:
            e = RuntimeError("refused")
            e.response = self
            raise e

    def json(self):
        return self.body


class Stories(unittest.TestCase):
    def joined(self, a, b):
        return len(stories.group([item(a, "A"), item(b, "B")], NOW)[0]) == 1

    def test_the_same_event_becomes_one_story(self):
        for a, b in (("Vedanta Aluminium announces Rs 3,400 crore share buyback; fixes December 29 as record date",
                      "Vedanta Aluminium share buyback: Anil Agarwal's firm approves 3,400 crore plan at 425 apiece"),
                     ("BSE Announces 2027 Stock Market Holiday Calendar; Markets to Remain Closed on 10 Weekdays",
                      "Stock Market Holidays 2027 Announced by NSE and BSE; Markets to Remain Closed on 10 Weekdays"),
                     ("Dollar slips ahead of inflation data", "Dollar Slips Ahead of Inflation Data")):
            self.assertTrue(self.joined(a, b), a)

    def test_look_alikes_stay_apart(self):
        for a, b in (("Negative Breakout: These 4 stocks closed below their 200-DMAs",
                      "Positive Breakout: These 4 stocks closed above their 200-DMAs"),
                     ("Yes Bank among 5 stocks showing RSI trending up", "Titagarh among 4 stocks showing RSI trending up"),
                     ("Fed raises rates by 25 basis points", "Fed raises rates by 50 basis points"),
                     ("S&P 500 slips as Micron disappoints chip bulls", "S&P 500 climbs as Tesla deliveries jump"),
                     ("Oil prices rise on supply fears", "Oil prices fall on supply fears")):
            self.assertFalse(self.joined(a, b), a)

    def test_one_publisher_does_not_confirm_itself(self):
        t = "Vedanta announces share buyback"
        got, n = stories.group([item(t, "NSE-ET Feed"), item(t, "EconomicTimes"), item(t, "LiveMint")], NOW)
        self.assertEqual((got[0]["publishers"], n["repeated"]), (["The Economic Times", "Mint"], 2))

    def test_old_and_empty_pages_are_left_out(self):
        got, n = stories.group([
            item("Market ends higher", age_h=23000), item("Bitcoin rallies", age_h=47),
            item("Anjali Labtech Share Price Today, Stock Price Live NSE/BSE Updates"),
            item("Paradium AI (PAAI) Earnings Call Transcript & Audio"),
            item("From tomorrow", age_h=-30), item("No date", published=None)], NOW)
        self.assertEqual(sorted(s["title"] for s in got), ["Bitcoin rallies", "No date"])
        self.assertEqual((n["too old"], n["not news"], n["date in the future"]), (1, 2, 1))

    def test_which_market(self):
        for title, symbol, want in (
                ("Euro falls against dollar", "EURUSD", (1, 1.0)), ("Dollar slips", "EURUSD", (-1, 1.0)),
                ("Dollar slips", "USDJPY", (1, 1.0)), ("Rupee falls against US dollar", "EURUSD", None),
                ("Rupee falls against US dollar", "USDINR", (-1, 1.0)),
                ("Canadian dollar jumps", "EURUSD", None), ("Canadian dollar jumps", "USDCAD", (-1, 1.0)),
                ("Everything is very vivid", "V", None), ("Netherlands beats Spain", "ETHUSDT", None),
                ("Crypto funds see inflows", "SOLUSDT", (1, 0.4)), ("Goldman raises target", "XAUUSD", None),
                ("Sensex tumbles", "TCS", (1, 0.3)), ("Sensex tumbles", "AAPL", None)):
            self.assertEqual(stories.about(title, asset_of(symbol)), want, (title, symbol))

    def test_every_market_has_words(self):
        for a in config.WATCHLIST:
            self.assertTrue(stories.terms(a), a["symbol"])

    def test_the_score(self):
        eur = asset_of("EURUSD")
        got, _ = stories.group([item("Dollar slips", s=-0.6)], NOW)
        self.assertGreater(stories.score(got, eur, NOW)[0], 0)
        self.assertEqual(stories.score(got, asset_of("XAUUSD"), NOW), (None, []))
        fresh = stories.score(got, eur, NOW)[0]
        self.assertLess(stories.score(got, eur, NOW + 86400)[0], fresh)


class Events(unittest.TestCase):
    def setUp(self):
        reset()

    def test_the_whole_week_is_checked(self):
        """The rule used to look at the first ten big events only."""
        news.ENGINE.calendar = [event(f"Early {i}", "USD", NOW - 86400 + i) for i in range(12)] \
            + [event("CPI m/m", "USD", NOW + 600)]
        self.assertIn("CPI", gateway.news_block(asset_of("BTCUSDT"), NOW, 15))

    def test_time_and_currency(self):
        news.ENGINE.calendar = [event("BOJ Rate", "JPY", NOW + 600)]
        block = lambda s, now=NOW: bool(gateway.news_block(asset_of(s), now, 15))
        self.assertEqual([block(s) for s in ("USDJPY", "EURJPY", "N225", "EURUSD", "AAPL")],
                         [True, True, True, False, False])
        self.assertEqual([block("USDJPY", NOW + m * 60) for m in (-6, -4, 24, 26)],
                         [False, True, True, False])

    def test_direct_and_wide(self):
        rel = lambda t, c, s, i="High": events.relation({"title": t, "country": c, "impact": i}, asset_of(s))
        self.assertEqual(rel("FOMC Statement", "USD", "DAX"), "wide")
        self.assertEqual(rel("FOMC Statement", "USD", "SPX"), "direct")
        self.assertEqual(rel("Retail Sales m/m", "USD", "DAX"), "")
        self.assertEqual(rel("OPEC-JMMC Meetings", "All", "CL=F", "Medium"), "direct")
        self.assertEqual(rel("OPEC-JMMC Meetings", "All", "NG=F", "Medium"), "")
        self.assertEqual(rel("CPI m/m", "USD", "SPX", "Low"), "")

    def test_wide_events_never_block(self):
        news.ENGINE.calendar = [event("FOMC Statement", "USD", NOW + 300)]
        dax = asset_of("DAX")
        self.assertEqual(gateway.news_block(dax, NOW, 15), "")
        self.assertIn("FOMC", events.near(dax, NOW, 15))
        self.assertEqual(events.near(dax, NOW, 15, wide=False), "")

    def test_india(self):
        at = datetime(2027, 2, 5, 4, 30, tzinfo=timezone.utc).timestamp()      # 10:00 in India
        reliance, usdinr = asset_of("RELIANCE"), asset_of("USDINR")
        for mode, blocks, shown in (("report", False, True), ("block", True, True), ("off", False, False)):
            with mock.patch.object(config, "INDIA_EVENTS", mode):
                for a in (reliance, usdinr):
                    self.assertEqual("RBI" in gateway.news_block(a, at - 600, 15), blocks, mode)
                    self.assertEqual("RBI" in events.near(a, at - 600, 15), shown, mode)
                self.assertEqual(gateway.news_block(asset_of("EURUSD"), at, 15), "")
                self.assertEqual(gateway.news_block(reliance, at - 1200, 15), "")
        self.assertEqual(config.INDIA_EVENTS, "report")

    def test_india_dates_are_working_days_in_order(self):
        days = [datetime.fromisoformat(r[0]) for r in events.INDIA]
        self.assertEqual(days, sorted(days))
        self.assertTrue(all(d.weekday() < 5 for d in days))

    def test_bad_rows_are_ignored(self):
        news.ENGINE.calendar = [{"title": None, "country": None, "impact": None, "date": "soon"},
                                {"title": "x", "country": "USD", "impact": "High", "date": "2027-01-01T10:00:00"}]
        self.assertEqual(events.near(asset_of("SPX"), NOW, 1e6) and "India" in events.near(
            asset_of("SPX"), NOW, 1e6), "")


class Calendar(unittest.TestCase):
    def setUp(self):
        reset()

    def fetch(self, answer, now):
        with mock.patch.object(news.requests, "get", return_value=answer) as get, \
                mock.patch.object(news.time, "time", return_value=now):
            rows = news.ENGINE._fetch_calendar()
            if rows is not None:
                news.ENGINE._keep_calendar(rows, now)
        return rows, get.call_count

    def test_it_asks_once_an_hour(self):
        a = Answer([event("CPI", "USD", NOW)])
        self.assertEqual([self.fetch(a, NOW + t)[1] for t in (0, 180, 3500, 3700)], [1, 0, 0, 1])

    def test_a_refusal_waits_and_keeps_the_list(self):
        self.fetch(Answer([event("CPI", "USD", NOW)]), NOW)
        self.assertEqual(self.fetch(Answer(code=429, headers={"Retry-After": "1500"}), NOW + 3700), (None, 1))
        self.assertEqual([self.fetch(Answer([]), NOW + 3700 + t)[1] for t in (1400, 1600)], [0, 1])
        self.assertEqual(len(news.ENGINE.calendar), 1)
        self.assertTrue(news.ENGINE.calendar_state(NOW + 5000)["ok"])
        self.assertFalse(news.ENGINE.calendar_state(NOW + 90000)["ok"])

    def test_it_survives_a_restart(self):
        self.fetch(Answer([event("CPI", "USD", NOW + 300)]), NOW)
        news.ENGINE.__init__()
        self.assertIn("CPI", gateway.news_block(asset_of("EURUSD"), NOW, 15))
        (config.DATA_DIR / "economic_calendar.json").write_text(json.dumps([1]))
        news.ENGINE.__init__()
        self.assertEqual(news.ENGINE.high_impact_soon(), [])


class InTheApp(unittest.TestCase):
    def setUp(self):
        self.e = reset()

    def test_the_new_score_does_not_vote(self):
        now = time.time()
        a = asset_of("BTCUSDT")
        plain = council.analyze(a, use_llms=False)
        news.ENGINE.stories = [{"title": "Bitcoin crashes", "ts": now, "publishers": ["A", "B"],
                                "sentiment": -1.0, "link": "", "dated": True}]
        v = council.analyze(a, use_llms=False)
        self.assertLess(v["members"]["news_v2"]["score"], -50)
        self.assertNotIn("news_v2", plain["members"])
        self.assertEqual(v["verdict"], plain["verdict"])
        row = next(e for e in v["evidence"] if e["member"] == "news_v2")
        self.assertEqual((row["votes"], row["weight"]), (False, 0.0))

    def test_the_skeptic_sees_wide_events_and_a_missing_calendar(self):
        c = SimpleNamespace(symbol="DAX", direction="BUY", interval="1h", strategy="flag")
        see = lambda: skeptic.facts(self.e, self.e.pipeline.store, c, asset_of("DAX"), time.time())
        self.assertEqual((see()["event"], see()["calendar_ok"]), ("", False))
        news.ENGINE.calendar = [event("FOMC Statement", "USD", time.time() + 3600)]
        news.ENGINE.calendar_at = time.time()
        self.assertIn("FOMC", see()["event"])
        self.assertTrue(see()["calendar_ok"])

    def test_the_api(self):
        from tests.test_security import client
        from chronos_trader.core import security
        news.ENGINE.calendar = [event("CPI m/m", "USD", time.time() + 7200)]
        news.ENGINE.stories = [{"title": "Bitcoin rallies", "ts": time.time(), "publishers": ["A"],
                                "sentiment": 0.5, "link": "", "dated": True}]
        self.assertEqual(client().get("/api/v2/news").status_code, 401)
        d = client(authorization=f"Bearer {security.api_token()}").get("/api/v2/news").json()
        self.assertEqual(d["stories"][0]["markets"], ["BTCUSDT"])
        cpi = next(e for e in d["events"] if e["title"] == "CPI m/m")
        self.assertTrue(cpi["blocks"] and cpi["wide"] and "EURUSD" in cpi["direct"])

    def test_reading_the_feeds(self):
        from email.utils import formatdate
        now = time.time()
        rss = lambda *rows: ("<rss><channel>" + "".join(
            f"<item><title>{t}</title><link>http://x</link><pubDate>{formatdate(ts)}</pubDate></item>"
            for t, ts in rows) + "</channel></rss>").encode()

        class Page(Answer):
            def __init__(self, content):
                super().__init__()
                self.content, self.text = content, content.decode()

        pages = {"https://news.google.com/a": Page(rss(("Bitcoin rallies past 50,000 - Reuters", now - 60))),
                 "https://b": Page(rss(("Bitcoin rallies past 50,000", now - 30), ("Old", now - 9e6)))}
        with mock.patch.object(news, "FEEDS", [("G", "https://news.google.com/a"), ("B", "https://b"), ("C", "https://c")]), \
                mock.patch.object(news.requests, "get", side_effect=lambda u, **k: pages.get(u) or Answer(code=404)), \
                mock.patch.object(news, "_apply_finbert", lambda x: x):
            news.ENGINE.refresh(force=True)
        self.assertEqual([s["publishers"] for s in news.ENGINE.stories], [["Reuters", "B"]])
        self.assertEqual(len(news.ENGINE.headlines), 2)            # the old list is unchanged
        self.assertEqual(news.ENGINE.useful["B"], [1, 2])
        src = {s["source"]: s for s in news.ENGINE.health.report()["sources"]}
        self.assertEqual(src["C"]["last_error"], "HTTP 404")
        self.assertIn("ForexFactory-Calendar", news.ENGINE.sources_fail)


if __name__ == "__main__":
    unittest.main()
