import ast
import json
import pathlib
import time
import unittest
from unittest import mock

import requests

from tests.support import TMP, config, reset
from chronos_trader import data_health, feeds, nse
from chronos_trader.core import marketdata

PKG = pathlib.Path(nse.__file__).parent
AFTER = nse.when("2026-12-23 22:00:00")          # Wednesday evening, market closed
DURING = nse.when("2026-12-23 11:00:00")


class Reply:
    status_code = 200

    def __init__(self, body, stream=False):
        text = json.dumps(body)
        self.content = (f"event: message\ndata: {text}\n\n" if stream else text).encode()
        self.headers = {"content-type": "text/event-stream" if stream else "application/json"}

    def raise_for_status(self):
        pass


def bar(date, close, **kw):
    return {"date": date, "open": close, "high": close + 1, "low": close - 1, "close": close,
            "volume": 10} | kw


STOCK = {"stock": {"symbol": "TCS", "lastTradedPrice": 2500.0, "perChange": -1.3, "highPrice": 2552.0,
                   "lowPrice": 2490.1, "latestTimestamp": "2026-12-23 16:00:27"},
         "updatedAt": "2026-12-23T18:49:31Z"}


class Base(unittest.TestCase):
    def setUp(self):
        nse.reset()
        data_health.HEALTH.reset()
        self.calls, self.answers, self.stream = [], {}, False
        for p in (mock.patch.object(config, "NSE_VIEW", True),
                  mock.patch.object(nse.net, "post", self.post)):
            p.start()
            self.addCleanup(p.stop)

    def post(self, url, json=None, **kw):
        self.calls.append((url, json["method"], json["params"].get("name")))
        self.kw = kw
        if json["method"] == "initialize":
            return Reply({"result": {}})
        a = self.answers[json["params"]["name"]]
        if isinstance(a, Exception):
            raise a
        return a if isinstance(a, Reply) else Reply(
            {"result": {"content": [{"type": "text", "text": globals()["json"].dumps(a)}]}}, self.stream)

    def asked(self):
        return [c[2] for c in self.calls if c[1] == "tools/call"]


class KeptApart(unittest.TestCase):
    """NSE's terms: not for virtual trading, simulation or training."""

    @staticmethod
    def reads_nse(src):
        for node in ast.walk(ast.parse(src)):
            names = []
            if isinstance(node, (ast.Import, ast.ImportFrom)):
                names = [a.name for a in node.names] + [getattr(node, "module", None) or ""]
            elif isinstance(node, ast.Constant) and isinstance(node.value, str):
                names = [node.value] if node.value in ("nse.py", "chronos_trader.nse") else []
                if "mcp.nseindia" in node.value:
                    return True
            if any(n.split(".")[-1] == "nse" or n == "nse.py" for n in names):
                return True
        return False

    def test_no_other_module_reads_nse(self):
        for bad in ("from . import feeds, nse", "from .. import nse as x", "from ..nse import quote",
                    "import chronos_trader.nse", "u = 'https://mcp.nseindia.in/cmmkt/mcp'",
                    "importlib.import_module('chronos_trader.nse')"):
            self.assertTrue(self.reads_nse(bad), bad)
        # the API may show the figures; anything else would be a path into trading
        for f in PKG.rglob("*.py"):
            if f.name not in ("nse.py", "api_v2.py"):
                self.assertFalse(self.reads_nse(f.read_text(encoding="utf-8")), f.name)

    def test_the_api_uses_it_only_for_the_indian_screen(self):
        for f in ast.parse((PKG / "api_v2.py").read_text(encoding="utf-8")).body:
            uses = [n for n in ast.walk(f) if isinstance(n, ast.Name) and n.id == "nse"]
            if uses:
                self.assertIn(getattr(f, "name", "?"), ("_india", "india", "india_watch", "india_stock"))
                calls = {n.id for n in ast.walk(f) if isinstance(n, ast.Name)}
                self.assertFalse(calls & {"pipe", "ENGINE", "feeds", "marketdata", "scanner"})

    def test_it_is_not_a_price_source(self):
        self.assertFalse([p.name for p in feeds.PROVIDERS if "nse" in p.name])
        now = time.time() // 3600 * 3600 + 60
        rows = [{"t": now - 60 - 3600 * i, "o": 9., "h": 9., "l": 9., "c": 9., "v": 1.} for i in range(1, 90)]
        self.assertTrue(marketdata.build("TCS", "1h", rows, "yahoo", now).ok)
        for name in (nse.LIVE, nse.EOD):
            self.assertFalse(marketdata.build("TCS", "1h", rows, name, now).ok)

    def test_it_imports_no_trading_code_and_writes_nothing(self):
        src = (PKG / "nse.py").read_text(encoding="utf-8")
        self.assertIn("from . import config, data_health, market_hours", src)
        self.assertEqual(src.count("from ."), 1)
        for word in ("open(", "write_", "sqlite", "kv_set", "DATA_DIR"):
            self.assertNotIn(word, src)


class Asking(Base):
    def test_off_means_no_request(self):
        with mock.patch.object(config, "NSE_VIEW", False), self.assertRaises(nse.Unavailable):
            nse.quote("TCS")
        self.assertEqual(self.calls, [])

    def test_only_listed_tools(self):
        for tool in ("force_gc", "cm_get_bond_stocks"):
            with self.assertRaises(ValueError):
                nse.ask(tool)
        self.assertEqual(self.calls, [])

    def test_answers_are_reused_then_asked_again(self):
        self.answers["cm_get_stock_quote"] = STOCK
        nse.quote("TCS")
        nse.quote("tcs")
        self.assertEqual(len(self.asked()), 1)
        with mock.patch.object(nse.time, "time", return_value=time.time() + 61):
            nse.quote("TCS")
        self.assertEqual(len(self.asked()), 2)
        self.assertFalse(self.kw["allow_redirects"])

    def test_the_memory_is_limited(self):
        self.answers["cm_get_stock_quote"] = {"error": "x"}
        for i in range(nse.KEEP + 9):
            with self.assertRaises(nse.Unavailable):
                nse.quote(f"S{i}")
        self.assertEqual(len(nse._cache), nse.KEEP)

    def test_a_changed_answer_does_not_change_the_kept_one(self):
        self.answers["get_stock_vs_index"] = {"stock": {}}
        nse.ask("get_stock_vs_index")["stock"]["x"] = 1
        self.assertEqual(nse.ask("get_stock_vs_index"), {"stock": {}})

    def test_failures_are_told_and_then_it_rests(self):
        self.answers["cm_get_stock_quote"] = requests.ConnectionError("secret address")
        for _ in range(5):
            with self.assertRaises(nse.Unavailable) as e:
                nse.quote("TCS")
            self.assertNotIn("secret", str(e.exception))
        self.assertEqual(len(self.asked()), nse.GIVE_UP)
        row = data_health.HEALTH.report()["sources"][0]
        self.assertEqual((row["source"], row["failures"]), (nse.LIVE, nse.GIVE_UP))
        self.answers["cm_get_stock_quote"] = STOCK
        with mock.patch.object(nse.time, "time", return_value=time.time() + nse.REST + 1):
            self.assertEqual(nse.quote("TCS").values["last"], 2500.0)

    def test_broken_answers(self):
        for bad in (Reply({"error": {"code": 1}}), Reply([]), Reply({"result": {"content": []}}),
                    Reply({"result": {"isError": True}})):
            nse.reset()
            self.answers["cm_get_stock_quote"] = bad
            with self.assertRaises(nse.Unavailable):
                nse.quote("TCS")

    def test_event_stream_answers(self):
        self.stream, self.answers["cm_get_stock_quote"] = True, STOCK
        self.assertEqual(nse.quote("TCS").values["last"], 2500.0)

    def test_an_unknown_symbol_is_not_a_fault(self):
        self.answers["cm_get_stock_quote"] = {"error": "Symbol 'ZZ' not found"}
        with self.assertRaisesRegex(nse.Unavailable, "not found"):
            nse.quote("ZZ")
        self.assertEqual(data_health.HEALTH.report()["sources"][0]["failures"], 0)

    def test_odd_names_are_never_sent(self):
        for f, x in ((nse.quote, "TCS;x"), (nse.quote, ""), (nse.index_history, "a\nb"), (nse.indices, "all")):
            with self.assertRaises(nse.Unavailable):
                f(x)
        with self.assertRaises(nse.Unavailable):
            nse.stock_history("TCS", end="soon")
        self.assertEqual(self.calls, [])


class Checking(Base):
    def test_age_uses_nse_time(self):
        close = nse.when("23-Dec-2026 15:40:00")
        self.assertEqual(nse.freshness(close, AFTER), "closing")
        self.assertEqual(nse.freshness(close, nse.when("2026-12-24 08:00:00")), "closing")
        self.assertEqual(nse.freshness(close, nse.when("2026-12-24 11:00:00")), "old")
        self.assertEqual(nse.freshness(DURING - 120, DURING), "delayed 1-3 min")
        self.assertEqual(nse.freshness(DURING - 1200, DURING), "old")
        self.assertEqual(nse.freshness(DURING, AFTER), "old")
        self.assertEqual(nse.freshness(None, AFTER), "unknown")
        self.assertEqual(nse.freshness(AFTER + 999, AFTER), "unknown")
        friday = nse.when("2026-12-18")
        self.assertEqual(nse.freshness(friday, nse.when("2026-12-20 12:00:00")), "closing")

    def test_every_record_says_where_it_is_from(self):
        self.answers["cm_get_stock_quote"] = STOCK
        d = nse.quote("TCS", AFTER).as_dict()
        self.assertEqual([d[k] for k in ("provider", "instrument", "exchange", "data_type", "freshness", "validation")],
                         ["nse.live", "TCS", "NSE", "quote", "closing", "ok"])
        self.assertEqual(d["ts"], nse.when("2026-12-23 16:00:27"))

    def test_another_symbol_is_refused(self):
        self.answers["cm_get_stock_quote"] = STOCK
        with self.assertRaises(nse.Unavailable):
            nse.quote("INFY")

    def test_bad_prices_are_marked(self):
        for change, word in (({"lastTradedPrice": 0}, "price"), ({"lastTradedPrice": None}, "price"),
                             ({"highPrice": 1.0}, "below"), ({"perChange": -94.03}, "split")):
            nse.reset()
            self.answers["cm_get_stock_quote"] = {"stock": STOCK["stock"] | change}
            self.assertIn(word, nse.quote("TCS", AFTER).as_dict()["validation"])

    def test_indices(self):
        row = {"indexName": "NIFTY IT", "last": 32353.1, "percChange": -1.28, "high": 2.0, "low": 1.0}
        self.answers["cm_get_live_indices"] = {"nseTimestamp": "23-Dec-2026 15:40:00",
                                               "indices": {"sectoral": [row, row]}}
        got = nse.indices("sectoral", AFTER)
        self.assertEqual([(r.instrument, r.freshness, r.values["open"]) for r in got], [("NIFTY IT", "closing", None)])
        nse.reset()
        self.answers["cm_get_live_indices"] = {"indices": {}}
        with self.assertRaises(nse.Unavailable):
            nse.indices()

    def wrap(self, **stocks):
        bosch = {"symbol": "BOSCHLTD", "name": "Bosch", "lastPrice": 3270.0, "percChange": -94.03}
        cipla = {"symbol": "CIPLA", "name": "Cipla", "lastPrice": 1564.5, "percChange": 3.38}
        return {"nseTimestamp": "23-Dec-2026 15:40:00",
                "stocks": {"segment": "mainboard", "series": ["EQ"], "count": 10, "advanced": 5,
                           "declined": 4, "unchanged": 1} | stocks,
                "niftyMovers": {"index": "Nifty 50", "gainers": [cipla], "losers": []},
                "mostActive": {"byValue": [bosch | {"valueCrore": 1921.1}], "byVolume": []},
                "fiftyTwoWeek": {"newHighs": 44, "newLows": 160, "highs": [bosch], "lows": []}}

    def test_a_split_is_not_shown_as_a_crash(self):
        self.answers["cm_get_market_wrap"] = self.wrap()
        r = nse.overview(AFTER)
        self.assertTrue(r.ok)
        self.assertEqual((r.values["by_value"], r.values["highs"]), ([], []))
        self.assertEqual([f["symbol"] for f in r.values["flagged"]], ["BOSCHLTD"])
        self.assertEqual(r.values["gainers"][0]["symbol"], "CIPLA")
        self.assertIn("mainboard", r.values["breadth"]["group"])

    def test_breadth_must_add_up(self):
        for change in ({"declined": 9}, {"count": None}):
            nse.reset()
            self.answers["cm_get_market_wrap"] = self.wrap(**change)
            self.assertFalse(nse.overview(AFTER).ok)

    def test_daily_rows(self):
        self.answers["get_stock_history"] = {"data": [
            bar("2026-12-22", 100.0), bar("2026-12-21", 99.0), bar("2026-12-22", 100.0),
            bar("2026-12-18", 9.0) | {"close": None}, bar("2026-12-23", 6.0)]}
        r = nse.stock_history("X", now=AFTER)
        self.assertEqual([d["date"] for d in r.values["days"]], ["2026-12-21", "2026-12-22", "2026-12-23"])
        text = r.as_dict()["validation"]
        for part in ("2026-12-22: repeated", "2026-12-18: unusable", "2026-12-23: moved -94.0%"):
            self.assertIn(part, text)
        self.assertEqual((r.freshness, r.values["adjusted"]), ("closing", False))
        nse.reset()
        self.answers["get_stock_history"] = {"data": []}
        with self.assertRaises(nse.Unavailable):
            nse.stock_history("X")

    def test_actions_and_comparison(self):
        self.answers["get_corporate_actions"] = {"actions": [
            {"exDate": "2026-12-23", "actionType": "SPLIT", "purpose": "5 for 1", "adjustmentFactor": 0.2}]}
        self.assertEqual(nse.corporate_actions("BOSCHLTD", now=AFTER).values["actions"][0]["factor"], 0.2)
        self.answers["get_stock_vs_index"] = {"date": "2026-12-23", "stock": {"return_pct": -21.4},
                                              "index": {"return_pct": -2.5}, "warnings": ["demerger"]}
        r = nse.against_index("RELIANCE", now=AFTER)
        self.assertEqual((r.values["stock_pct"], r.freshness, r.problems), (-21.4, "closing", ["demerger"]))

    def test_nothing_is_written(self):
        before = sorted(pathlib.Path(TMP).rglob("*"))
        self.answers["cm_get_stock_quote"] = STOCK
        nse.quote("TCS")
        self.assertEqual(sorted(pathlib.Path(TMP).rglob("*")), before)


class Screen(Base):
    def setUp(self):
        super().setUp()
        from fastapi.testclient import TestClient
        from chronos_trader import server
        from chronos_trader.core import security
        reset()
        c = TestClient(server.app, base_url="http://127.0.0.1")
        self.assertEqual(c.get("/api/v2/india").status_code, 401)
        self.get = lambda p: c.get("/api/v2/" + p, headers={
            "authorization": f"Bearer {security.api_token()}"}).json()

    def test_off(self):
        with mock.patch.object(config, "NSE_VIEW", False):
            self.assertFalse(self.get("india")["on"])
            self.assertEqual(self.get("india/watch")["stocks"], {})
            self.assertIn("off", self.get("india/stock/TCS")["quote"]["error"])
        self.assertEqual(self.calls, [])

    def test_one_missing_part_does_not_hide_the_rest(self):
        self.answers |= {"cm_get_market_wrap": {"error": "closed for repair"}, "cm_get_live_indices": {
            "nseTimestamp": "23-Dec-2026 15:40:00", "indices": {g: [{"indexName": g, "last": 5.0}]
                                                                for g in ("sectoral", "derivatives")}}}
        d = self.get("india")
        self.assertIn("repair", d["market"]["error"])
        self.assertEqual([d[k]["records"][0]["instrument"] for k in ("indices", "sectors")], ["derivatives", "sectoral"])
        self.assertEqual([s["source"] for s in d["sources"]], ["nse.live"])

    def test_watch_and_stock(self):
        self.answers |= {"cm_get_stock_quote": STOCK, "get_stock_history": {"data": [bar("2026-12-23", 9.0)]},
                         "get_corporate_actions": {"actions": []}, "get_stock_vs_index": {"error": "no data"}}
        w = self.get("india/watch")["stocks"]
        self.assertEqual(w["TCS"]["records"][0]["values"]["last"], 2500.0)
        self.assertTrue(w["RELIANCE"]["error"])
        s = self.get("india/stock/tcs")
        self.assertEqual((s["symbol"], s["history"]["records"][0]["values"]["days"][0]["close"]), ("TCS", 9.0))
        self.assertIn("no data", s["against"]["error"])
        self.assertIn("not an NSE symbol", self.get("india/stock/a;b")["quote"]["error"])


if __name__ == "__main__":
    unittest.main()
