"""Automatic trades on the MT5 demo account (AUTO_ACCOUNT=mt5)."""
import time
import unittest
from pathlib import Path
from unittest import mock

from tests.support import MARKET, candidate, config, reset, walk
from chronos_trader.core import mt5_auto
from chronos_trader.core.gateway import AUTO, Refused


class Auto(unittest.TestCase):
    def setUp(self):
        self.addCleanup(setattr, config, "AUTO_ACCOUNT", "paper")
        self.e = reset()
        self.p, self.g = self.e.pipeline, self.e.pipeline.gateway
        config.MT5_ENABLED = self.e.auto_trade = True
        config.AUTO_ACCOUNT = "mt5"
        self.markets()
        self.sync()

    def markets(self, symbol="BTCUSDT", step=0.01, least=0.01):
        self.g.mt5_set_markets({"markets": [{"symbol": symbol, "step": step, "min": least}]})

    def sync(self, demo=True, bridge=220, equity=100_000, **kw):
        self.g.mt5_sync({"demo": demo, "bridge": bridge, "currency": "USD", "equity": equity,
                         "balance": equity, "positions": []} | kw)

    def hold(self, o, price, qty=10.0, sl=None, entry=100.0, **kw):
        self.sync(positions=[{"id": o["id"], "ticket": "77", "symbol": "BTCUSDT", "side": "BUY",
                              "qty": qty, "entry": entry, "sl": sl or o["plan"]["stop"],
                              "tp": o["plan"]["target"], "price": price}], **kw)
        return self.g.order(o["id"])

    def opened(self):
        r = self.p.auto(candidate(self.e))
        self.assertTrue(r["ok"], r)
        cmd = self.g.mt5_commands()
        self.assertEqual(cmd[0]["demo_only"], "yes")
        self.g.mt5_ack({"id": cmd[0]["id"], "ok": True, "price": 100.0, "qty": 10, "ticket": "77"})
        return self.g.order(cmd[0]["id"])

    def level(self, o, r):
        return 100 + r * (100 - o["plan"]["stop"])

    def again(self, o):
        """Let the pause between two requests pass."""
        self.g._move(o["id"], ("filled",), "filled", asked={})
        return self.g.mt5_commands()

    # ----------------------------------------------------------- where it goes
    def test_the_same_setup_goes_to_mt5_and_not_to_paper(self):
        o = self.opened()
        self.assertEqual((o["adapter"], o["source"], o["state"]), ("mt5", "auto", "filled"))
        self.assertEqual(self.e.broker.positions, {})

    def test_paper_stays_the_default(self):
        config.AUTO_ACCOUNT = "paper"
        self.assertTrue(self.p.auto(candidate(self.e))["ok"])
        self.assertEqual(len(self.e.broker.positions), 1)
        self.assertEqual(self.g.mt5_commands(), [])

    def test_the_size_is_that_of_a_paper_trade(self):
        size = self.opened()["size"]
        self.assertLessEqual(size["notional"], 0.33 * config.PAPER_START_BALANCE + 0.01)
        mine = self.p.prepare(candidate(self.e, "ETHUSDT").id, "mt5")["size"]
        self.assertGreater(mine["notional"], 5 * size["notional"])       # yours: the full account

    # ------------------------------------------------------------- demo only
    def refused(self, word):
        r = self.p.auto(candidate(self.e))
        self.assertFalse(r["ok"])
        self.assertIn(word, r["error"])
        self.assertEqual((self.g.mt5_commands(), self.e.broker.positions), ([], {}))

    def test_never_on_a_real_account_even_with_every_switch_on(self):
        with mock.patch.object(config, "live_allowed", return_value=True):
            for demo in (False, None, "true", 1):
                self.sync(demo=demo)
                self.assertTrue(self.g.adapters["mt5"].account()["ready"])
                self.refused("demo account only")

    def test_an_account_changed_to_real_gets_no_waiting_order(self):
        with mock.patch.object(config, "live_allowed", return_value=True):
            r = self.p.auto(candidate(self.e))
            self.sync(demo=False)
            self.assertEqual(self.g.mt5_commands(), [])
            self.assertEqual(self.g.order(r["ticket"]["id"])["state"], "cancelled")

    def test_other_reasons_to_refuse(self):
        self.sync(bridge=0)
        self.refused("too old")
        self.sync()
        self.markets("EURUSD")
        self.refused("does not offer BTCUSDT")
        self.g.mt5_set_markets({"markets": []})
        self.refused("not said yet")

    def test_the_robot_cannot_approve_your_ticket(self):
        t = self.p.prepare(candidate(self.e).id, "mt5")
        with self.assertRaisesRegex(Refused, "paper"):
            self.g.approve(t["id"], t["fingerprint"], AUTO)

    def test_the_auto_switch_and_the_kill_switch_still_decide(self):
        self.e.auto_trade = False
        self.refused("automatic")
        self.e.auto_trade = True
        self.p.auto(candidate(self.e, "BTCUSDT"))
        self.g.kill("stop")
        self.assertEqual(self.g.mt5_commands(), [])

    # ---------------------------------------------------------------- exits
    def test_half_is_closed_and_the_stop_goes_to_the_entry(self):
        o = self.opened()
        self.assertEqual(self.hold(o, 100.1)["track"]["keep"], 10)
        self.assertEqual(self.g.mt5_commands(), [])
        self.hold(o, self.level(o, 1.25))
        cmd = {c["action"]: c for c in self.g.mt5_commands()}
        self.assertEqual(cmd["REDUCE"]["qty"], 5)
        self.assertEqual((cmd["STOP"]["sl"], cmd["STOP"]["ticket"]), (100.0, "77"))
        self.assertEqual(self.g.mt5_commands(), [])                  # not every three seconds
        self.hold(o, self.level(o, 1.25), qty=5, sl=100.0)
        self.assertEqual(self.again(o), [])                          # the broker did it
        self.assertEqual(self.g.order(o["id"])["track"]["keep"], 5)  # and it is not halved again

    def test_too_small_to_split_only_moves_the_stop(self):
        self.markets(step=10, least=10)
        o = self.opened()
        self.hold(o, self.level(o, 1.25))
        self.assertEqual([c["action"] for c in self.g.mt5_commands()], ["STOP"])

    def test_a_tighter_stop_at_the_broker_is_left_alone(self):
        o = self.opened()
        self.hold(o, self.level(o, 1.25), qty=5, sl=100.5)
        self.assertEqual([c["action"] for c in self.g.mt5_commands() if c["action"] == "STOP"], [])

    def test_a_change_that_never_happens_is_told_once(self):
        o = self.opened()
        self.hold(o, self.level(o, 1.25))
        for _ in range(mt5_auto.TELL_AFTER + 3):
            asked = self.g.order(o["id"]).get("asked") or {}
            self.g._move(o["id"], ("filled",), "filled", asked=asked | {"ts": 0})
            self.assertTrue(self.g.mt5_commands())
        rung = [a for a in self.p.alerts.list() if "has not made a change" in a["message"]]
        self.assertEqual(len(rung), 1)

    def test_a_broken_setup_is_closed_with_its_reason(self):
        o = self.opened()
        self.hold(o, 99.9)
        self.g._move(o["id"], ("filled",), "filled", track=self.g.order(o["id"])["track"] | {
            "opened": time.time() - 3600, "plan": o["plan"] | {"invalidation": 100.5}})
        MARKET.set("BTCUSDT", walk(99.9, 300))
        self.e._follow_mt5("BTCUSDT", 99.9)
        self.assertEqual(self.g.order(o["id"])["close_reason"], "Setup invalidated")
        self.assertEqual(self.g.mt5_commands()[0]["action"], "CLOSE")

    def test_a_close_the_broker_refuses_is_not_asked_all_the_time(self):
        o = self.opened()
        self.g.close_mt5(o["id"])
        t0 = time.time()
        asked = [s for s in range(0, 300, 3)
                 if any(c["action"] == "CLOSE" for c in self.at(t0 + s))]
        self.assertEqual(asked[:3], [0, 3, 6])                       # quick at first
        self.assertEqual(asked[3:], [66, 126, 186, 246])             # then once a minute
        told = [a for a in self.p.alerts.list(50) if "has not closed" in a["message"]]
        self.assertEqual(len(told), 1)
        self.assertEqual(self.g.order(o["id"])["state"], "filled")   # open until MT5 says so

    def at(self, now):
        with mock.patch("chronos_trader.core.gateway.time.time", return_value=now):
            self.hold(self.g.order(self.g.orders(("filled",), 1, "mt5")[0]["id"]), 100.0)
            return self.g.mt5_commands()

    def test_a_loss_counts_once_for_the_safety_rules(self):
        o = self.opened()
        with self.p.store.db() as c:
            c.execute("UPDATE orders SET updated=updated-60")
        self.sync(closed=[{"id": o["id"], "pnl": -9.0}])             # first without a price
        for _ in range(3):
            self.sync(closed=[{"id": o["id"], "pnl": -9.0, "price": 99.1, "time": 5,
                               "reason": "stop hit"}])
        self.assertEqual(self.e.loss_streak, 1)
        self.assertGreater(self.e.symbol_cooldown["BTCUSDT"], time.time())
        self.assertEqual(self.g.mt5_results()["auto"], 1)

    def test_a_trade_you_approved_is_never_managed(self):
        t = self.p.prepare(candidate(self.e).id, "mt5")
        self.p.approve(t["id"], t["fingerprint"])
        self.assertEqual(self.g.mt5_commands()[0]["demo_only"], "no")
        self.g.mt5_ack({"id": t["id"], "ok": True, "price": 100.0, "qty": 10, "ticket": "77"})
        o = self.hold(self.g.order(t["id"]), self.level(t, 1.5))
        self.assertNotIn("track", o)
        self.assertEqual(self.g.mt5_commands(), [])

    def test_paper_is_switched_off(self):
        c = candidate(self.e)
        with self.assertRaisesRegex(Refused, "switched off"):
            self.p.prepare(c.id, "paper")
        self.assertEqual(self.p.prepare(c.id)["adapter"], "mt5")
        self.assertEqual(self.e.broker.positions, {})

    def test_the_same_name_is_not_always_the_same_product(self):
        self.g.mt5_set_markets({"markets": [{"symbol": s, "step": 1, "min": 1} for s in (
            "AAPL", "INFY", "DAX", "USDINR", "XAUUSD", "GLD", "EURUSD")]})
        self.assertEqual(set(self.g.mt5_markets()), {"AAPL", "USDINR", "XAUUSD", "GLD", "EURUSD"})

    # ------------------------------------------------- what the screens show
    def test_the_numbers_are_those_of_mt5(self):
        o = self.opened()
        self.hold(o, 100.4)
        m = self.e.status()["main"]
        self.assertEqual((m["account"], m["equity"], len(m["positions"])), ("mt5", 100_000, 1))
        self.assertEqual((m["positions"][0]["order_id"], m["positions"][0]["auto"]), (o["id"], True))
        from chronos_trader import api_v2
        r = api_v2.risk()
        self.assertEqual((r["account"], r["capital"]), ("mt5", config.PAPER_START_BALANCE))
        self.assertEqual(next(u["used"] for u in r["usage"] if u["name"] == "Open positions"), 1)
        config.AUTO_ACCOUNT = "paper"
        self.assertEqual(self.e.status()["main"]["positions"], [])
        self.assertEqual(api_v2.risk()["equity"], config.PAPER_START_BALANCE)

    def test_finished_trades_fill_the_strategy_results(self):
        o = self.opened()
        with self.p.store.db() as c:
            c.execute("UPDATE orders SET updated=updated-60")
        self.sync(closed=[{"id": o["id"], "pnl": 12.0, "price": 101.2, "time": 5, "reason": "target hit"}])
        a = self.p.analytics()
        self.assertEqual((a["account"], a["overall"]["trades"], a["total_pnl"]), ("mt5", 1, 12.0))
        self.assertEqual(self.p.analytics(account="paper")["overall"]["trades"], 0)
        self.assertEqual(self.p.results(), [])                       # paper keeps its own
        from chronos_trader.core import skeptic
        c = candidate(self.e, strategy=o["strategy"])
        known = skeptic.facts(self.e, self.p.store, c, {"symbol": "BTCUSDT", "type": "crypto"}, time.time())
        self.assertEqual(known["record"]["trades"], 1)               # and the skeptic knows them

    # ------------------------------------------------------- the bridge's words
    def test_odd_market_lists(self):
        for bad in (None, "x", [1, {}, {"symbol": "BTCUSDT"}, {"symbol": "BTCUSDT", "step": "nan", "min": 1},
                                {"symbol": "NOPE", "step": 1, "min": 1}, {"symbol": "BTCUSDT", "step": 0, "min": 1}]):
            self.assertEqual(self.g.mt5_set_markets({"markets": bad}), 0)

    def test_the_routes_need_the_bridge_token(self):
        from tests.test_security import client
        from chronos_trader.core import security
        self.assertEqual(client().get("/mt5/watch").status_code, 401)
        self.assertEqual(client().post("/mt5/markets", json={}).status_code, 401)
        c = client(**{"x-bridge-token": security.bridge_token()})
        self.assertIn("EURUSD", c.get("/mt5/watch").json()["symbols"].split(","))
        r = c.post("/mt5/markets", json={"markets": [{"symbol": "EURUSD", "step": 1000, "min": 1000}]})
        self.assertEqual(r.json()["known"], 1)

    def test_the_bridge_checks_the_demo_account_itself(self):
        ea = (Path(config.__file__).parent.parent / "mt5_bridge" / "ChronosBridge.mq5").read_text(encoding="utf-8")
        start = ea[ea.index("void Open("):ea.index("OrderSend(req,res)")]
        self.assertIn('Field(o,"demo_only")=="yes" && !IsDemo()', start)
        self.assertIn(f"#define BRIDGE {mt5_auto.MIN_BRIDGE}", ea)


if __name__ == "__main__":
    unittest.main()
