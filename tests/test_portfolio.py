import random
import time
import unittest
from unittest import mock

from tests.support import buy, candidate, config, reset
from chronos_trader import feeds
from chronos_trader.core import portfolio as pf
from tests.test_orders import held, judge

TODAY = int(time.time() // 86400)


def prices(seed, like=None, share=1.0, flip=1, n=200, vol=0.01):
    """Invented daily closes; `share` of each move is copied from `like`."""
    rnd, p, out = random.Random(seed), 100.0, {}
    base = sorted((like or {}).items())
    for i in range(n):
        own = rnd.gauss(0, vol)
        if like and i:
            own = flip * share * (base[i][1] / base[i - 1][1] - 1) + (1 - share) * own
        p *= 1 + own
        out[TODAY - n + i] = p
    return out


def load(**series):
    pf.DAILY.reset()
    for s, c in series.items():
        pf.DAILY.data[s] = (time.time(), c)


def pos(symbol, side="BUY", qty=1.0, entry=100.0, sl=None, fx=1.0, **kw):
    return {"symbol": symbol, "side": side, "qty": qty, "entry": entry, "fx": fx,
            "sl": sl if sl is not None else entry * (0.99 if side == "BUY" else 1.01)} | kw


class Similarity(unittest.TestCase):
    def setUp(self):
        gold = prices(1)
        load(XAUUSD=gold, GLD=prices(2, gold, 0.95), BTCUSDT=prices(3),
             EURUSD=prices(4, gold, 0.95, flip=-1), AAPL=prices(5, n=40))
        self.addCleanup(pf.DAILY.reset)

    def test_measured(self):
        self.assertGreater(pf.similarity("XAUUSD", "GLD")[0], 0.95)
        self.assertLess(pf.similarity("XAUUSD", "EURUSD")[0], -0.95)
        self.assertLess(abs(pf.similarity("XAUUSD", "BTCUSDT")[0]), 0.3)

    def test_too_little_or_no_history_is_unknown(self):
        self.assertIsNone(pf.similarity("XAUUSD", "AAPL")[0])
        self.assertIsNone(pf.similarity("XAUUSD", "TSLA")[0])

    def test_the_same_bet_in_either_direction(self):
        ok = lambda sym, side, *p: pf.check(sym, side, list(p), 0.7)["ok"]
        self.assertFalse(ok("GLD", "BUY", pos("XAUUSD")))
        self.assertTrue(ok("GLD", "SELL", pos("XAUUSD")))          # opposite bets
        self.assertFalse(ok("EURUSD", "SELL", pos("XAUUSD")))      # they move opposite ways
        self.assertTrue(ok("EURUSD", "BUY", pos("XAUUSD")))
        self.assertTrue(ok("BTCUSDT", "BUY", pos("XAUUSD")))
        self.assertTrue(ok("GLD", "BUY"))

    def test_unknown_counts_as_alike(self):
        r = pf.check("TSLA", "BUY", [pos("XAUUSD")], 0.7)
        self.assertFalse(r["ok"])
        self.assertIn("not enough daily prices", r["detail"])

    def test_only_real_finished_days_are_used(self):
        rows = [{"t": (TODAY - 80 + i) * 86400, "o": 1, "h": 1, "l": 1, "c": 1 + i, "v": 1}
                for i in range(81)]
        with mock.patch.object(feeds, "get_candles", return_value=(rows, "yahoo")) as get:
            pf.DAILY.reset()
            pf.DAILY.warm(["AAPL", "AAPL"])
            pf.DAILY.warm(["AAPL"])
            self.assertEqual(get.call_count, 1)                    # kept for hours
        self.assertEqual((len(pf.DAILY.closes("AAPL")), max(pf.DAILY.closes("AAPL"))),
                         (80, TODAY - 1))
        with mock.patch.object(feeds, "get_candles", return_value=(rows, "SIMULATED")):
            pf.DAILY.reset()
            pf.DAILY.warm(["AAPL"])
        self.assertEqual(pf.DAILY.closes("AAPL"), {})

    def test_a_failed_refresh_keeps_the_old_prices_and_tries_again_soon(self):
        old = pf.DAILY.closes("GLD")
        pf.DAILY.data["GLD"] = (time.time() - pf.FRESH - 1, old)
        with mock.patch.object(feeds, "get_candles", side_effect=OSError):
            pf.DAILY.warm(["GLD"])
        self.assertEqual(pf.DAILY.closes("GLD"), old)
        self.assertTrue(pf.DAILY._due("GLD", time.time() + pf.RETRY + 5))
        self.assertFalse(pf.DAILY._due("GLD", time.time()))


class Rule(unittest.TestCase):
    def names(self, r, bad=False):
        return [x["rule"] for x in r.rules if not (bad and x["ok"])]

    def test_blocks_across_types_only_when_switched_on(self):
        gold = prices(1)
        load(XAUUSD=gold, GLD=prices(2, gold, 0.95))
        self.addCleanup(pf.DAILY.reset)
        kw = dict(symbol="GLD", typ="fund", positions=[held("XAUUSD", typ="futures")])
        self.assertEqual(judge(**kw).verdict, "PASS")              # the old rule cannot see it
        self.assertNotIn("similar trades", self.names(judge(**kw)))
        r = judge(**kw, similar=pf.check("GLD", "BUY", kw["positions"], 0.7))
        self.assertEqual((r.verdict, self.names(r, True)), ("BLOCK", ["similar trades"]))
        self.assertIn("alike with the open BUY XAUUSD", r.reasons[0])

    def test_the_old_rule_still_applies_when_nothing_looks_alike(self):
        clear = {"ok": True, "detail": "", "limit": 0.7, "actual": 0.0}
        r = judge(positions=[held(), held("SOLUSDT")], similar=clear)
        self.assertEqual(self.names(r, True), ["correlation"])


class InTheGateway(unittest.TestCase):
    def setUp(self):
        self.e = reset()
        self.p = self.e.pipeline
        btc = prices(1)
        load(BTCUSDT=btc, ETHUSDT=prices(2, btc, 0.95), SOLUSDT=prices(3))
        self.addCleanup(pf.DAILY.reset)

    def mode(self, m):
        patch = mock.patch.object(config, "SIMILAR_TRADES", m)
        patch.start()
        self.addCleanup(patch.stop)

    def ticket(self, symbol):
        return self.p.prepare(candidate(self.e, symbol).id)

    def notes(self, n=1):
        end = time.time() + 5
        while len(got := self.p.store.events_of("similar")) < n and time.time() < end:
            time.sleep(0.02)
        return got

    def test_the_default_is_to_report_only(self):
        import os
        import subprocess
        import sys
        code = "from chronos_trader import config; print(config.SIMILAR_TRADES)"
        for given, want in ((None, "report"), ("nonsense", "report"), ("block", "block")):
            env = {k: v for k, v in os.environ.items() if k != "SIMILAR_TRADES"}
            env |= {"CHRONOS_ENV_FILE": "none"} | ({"SIMILAR_TRADES": given} if given else {})
            out = subprocess.run([sys.executable, "-c", code], env=env, capture_output=True,
                                 text=True, timeout=60)
            self.assertEqual(out.stdout.strip(), want, out.stderr[-300:])

    def test_report_mode_writes_it_down_and_changes_nothing(self):
        buy(self.e, "BTCUSDT")
        self.mode("off")
        plain = self.ticket("ETHUSDT")
        self.mode("report")
        self.p.gateway.decline(plain["id"])
        t = self.ticket("ETHUSDT")
        self.assertEqual(t["state"], "awaiting_approval")
        self.assertEqual([r["rule"] for r in t["risk"]["rules"]],
                         [r["rule"] for r in plain["risk"]["rules"]])
        n = self.notes()[0]
        self.assertTrue(n["data"]["would_block"])
        self.assertIn("report only", n["message"])
        r = self.p.approve(t["id"], t["fingerprint"])              # and it still goes through
        self.assertIn(r["position_id"], self.e.broker.positions)
        self.assertEqual(self.p.store.verify_audit(), (True, None))

    def test_block_mode_blocks_the_ticket(self):
        buy(self.e, "BTCUSDT")
        self.mode("block")
        t = self.ticket("ETHUSDT")
        self.assertEqual(t["state"], "blocked")
        self.assertIn("similar trades", t["reason"])
        self.assertEqual(self.ticket("SOLUSDT")["state"], "awaiting_approval")

    def test_block_mode_checks_again_when_sending(self):
        from chronos_trader.core.gateway import Refused
        self.mode("block")
        t = self.ticket("ETHUSDT")
        self.assertEqual(t["state"], "awaiting_approval", t["reason"])
        self.e.broker.positions.update(
            {"x": pos("BTCUSDT", pnl=0.0, id="x", meta={"asset_type": "crypto"})})
        with self.assertRaisesRegex(Refused, "similar trades"):
            self.p.approve(t["id"], t["fingerprint"])

    def test_a_failing_report_does_no_harm(self):
        buy(self.e, "BTCUSDT")
        self.mode("report")
        with mock.patch.object(pf, "check", side_effect=ValueError):
            self.assertEqual(self.ticket("ETHUSDT")["state"], "awaiting_approval")
            time.sleep(0.2)

    def test_the_api(self):
        from tests.test_security import client
        from chronos_trader.core import security
        buy(self.e, "BTCUSDT")
        c = client(authorization=f"Bearer {security.api_token()}")
        r = c.get("/api/v2/portfolio")
        self.assertEqual(r.status_code, 200, r.text)
        a = r.json()["accounts"]
        self.assertEqual((list(a), a["paper"]["trades"], a["paper"]["waiting"]), (["paper"], 1, []))
        self.assertGreater(a["paper"]["stress"]["past_year"]["days"], 100)
        self.assertEqual(c.get("/api/v2/risk").status_code, 200)


class Numbers(unittest.TestCase):
    def tearDown(self):
        pf.DAILY.reset()

    def test_exposure_by_hand(self):
        # sold 1000 EURUSD at 1.10, bought 500 USDCHF at 0.80 (1 CHF = 1.25 USD), 2 GLD at 300
        e = pf.exposure([pos("EURUSD", "SELL", 1000, 1.10), pos("USDCHF", "BUY", 500, 0.80, fx=1.25),
                         pos("GLD", "BUY", 2, 300.0)], 10_000)
        self.assertEqual({r["name"]: r["net"] for r in e["currencies"]},
                         {"EUR": -1100.0, "USD": 1600.0, "CHF": -500.0})
        g = {r["name"]: r for r in e["groups"]}
        self.assertEqual((g["Gold and silver"]["bought"], g["Gold and silver"]["net_pct"]), (600.0, 6.0))
        self.assertEqual((g["Currencies"]["bought"], g["Currencies"]["sold"]), (500.0, 1100.0))

    def test_every_market_has_a_group(self):
        self.assertEqual([a["symbol"] for a in config.WATCHLIST
                          if pf.group_of(a["symbol"]) == "Other"], [])

    def test_stress_by_hand(self):
        p = [pos("BTCUSDT", "BUY", 10, 100.0), pos("EURUSD", "BUY", 1000, 1.0),
             pos("XAUUSD", "SELL", 1, 100.0)]
        s = pf.stress(p, 10_000)
        m = {r["name"]: r["pnl"] for r in s["moves"]}
        self.assertEqual(m["Crypto falls 20%"], -200.0)
        self.assertEqual(m["US dollar jumps 3%"], -30.0)
        self.assertEqual(m["EUR drops 3%"], -30.0)
        self.assertEqual(m["Gold and silver rise 6%"], -6.0)
        self.assertNotIn("Crypto rises 20%", m)                    # only losses are listed
        self.assertEqual(s["moves"][0]["name"], "Crypto falls 20%")
        self.assertAlmostEqual(s["stops"]["pnl"], -(10 + 10 + 1))

    def test_past_year_by_hand(self):
        flat = {TODAY - 100 + i: 100.0 for i in range(100)}
        crash = {d: (v if d < TODAY - 50 else 80.0) for d, v in flat.items()}
        load(BTCUSDT=crash, GLD=flat)
        y = pf.stress([pos("BTCUSDT", "BUY", 5), pos("GLD", "BUY", 5), pos("TSLA")], 1000)["past_year"]
        self.assertEqual((y["worst_day"], y["worst_day_pct"], y["left_out"]), (-100.0, -10.0, ["TSLA"]))
        self.assertEqual(y["worst_date"], (TODAY - 50) * 86400)
        self.assertEqual(y["bad_day"], 0.0)

    def test_nothing_open(self):
        r = pf.report([], 10_000, 0.7)
        self.assertEqual((r["pairs"], r["stress"]["moves"], r["stress"]["past_year"]["days"]), ([], [], 0))


if __name__ == "__main__":
    unittest.main()
