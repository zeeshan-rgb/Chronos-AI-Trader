import os
import time
import unittest

from tests.support import MARKET, buy, candidate, config, reset, walk
from chronos_trader import server, vault
from chronos_trader.core import security
from fastapi.testclient import TestClient

HOST = {"host": "127.0.0.1:8000"}
SECRET = "a-long-enough-test-secret"


def client(ip="127.0.0.1", **headers):
    return TestClient(server.app, base_url="http://127.0.0.1:8000", client=(ip, 5000),
                      headers=headers, follow_redirects=False)


class Auth(unittest.TestCase):
    def setUp(self):
        self.e = reset()
        self.addCleanup(setattr, config, "ALLOWED_HOSTS", config.ALLOWED_HOSTS)

    def signed_in(self):
        return client(authorization=f"Bearer {security.api_token()}")

    def test_every_route_refuses_without_a_session(self):
        open_paths = {"/", "/login", "/static/{name}", "/webhook/tradingview"}
        checked = 0
        for path, ops in server.app.openapi()["paths"].items():
            if path in open_paths:
                continue
            for method in ops:
                url = path.replace("{", "").replace("}", "")
                r = client().request(method.upper(), url)
                self.assertEqual(r.status_code, 401, f"{method} {path}")
                checked += 1
        self.assertGreater(checked, 50)
        self.assertEqual(client().get("/docs").status_code, 401)
        self.assertEqual(client().get("/openapi.json").status_code, 401)

    def test_local_browser_gets_a_session(self):
        c = client()
        r = c.get("/")
        self.assertEqual(r.status_code, 200)
        cookie = r.headers["set-cookie"].lower()
        self.assertIn("httponly", cookie)
        self.assertIn("samesite=strict", cookie)
        self.assertEqual(c.get("/api/status").status_code, 200)

    def test_no_automatic_session_from_elsewhere(self):
        for c in (client("192.168.1.9"), client(**{"x-forwarded-for": "1.2.3.4"})):
            r = c.get("/")
            self.assertEqual((r.status_code, r.headers["location"]), (303, "/login"))
        config.ALLOWED_HOSTS = ["trade.example"]
        self.assertEqual(client().get("/").status_code, 303)

    def test_login_needs_the_token(self):
        c = client("192.168.1.9")
        self.assertEqual(c.post("/login", data={"token": "wrong"}).status_code, 401)
        r = c.post("/login", data={"token": security.api_token()})
        self.assertEqual(r.status_code, 303)
        self.assertEqual(c.get("/api/status").status_code, 200)

    def test_wrong_tokens_are_slowed_down(self):
        c = client()
        codes = [c.post("/login", data={"token": "x"}).status_code for _ in range(25)]
        self.assertEqual(codes[-1], 429)

    def test_foreign_host_and_origin_are_refused(self):
        c = self.signed_in()
        self.assertEqual(c.get("/api/status", headers={"host": "evil.example"}).status_code, 421)
        for origin in ("https://evil.example", "http://127.0.0.1:9999", "null"):
            r = c.post("/api/v2/kill", json={}, headers={"origin": origin})
            self.assertEqual(r.status_code, 403, origin)
        self.assertEqual(c.post("/api/v2/kill", json={}, headers={
            "origin": "http://127.0.0.1:8000"}).status_code, 200)

    def test_large_and_unsized_bodies_are_refused(self):
        c = self.signed_in()
        self.assertEqual(c.post("/api/selection", content=b"x" * 70_000).status_code, 413)
        self.assertEqual(c.post("/api/selection", content=iter([b"{}"])).status_code, 411)

    def test_settings_are_bounded(self):
        c = self.signed_in()
        for bad in ({"risk_pct": 50}, {"risk_pct": -1}, {"risk_pct": 2}, {"min_confidence": 200},
                    {"trade_capital": -5}, {"live_trading_enabled": True}, {"risk_pct": "x"}):
            self.assertEqual(c.post("/api/settings", json=bad).status_code, 422, bad)
        self.assertEqual(c.post("/api/settings", json={"risk_pct": 0.5}).status_code, 200)
        self.assertEqual(self.e.risk_pct, 0.5)
        self.assertFalse(config.ENV_FILE.exists(), "settings must not write .env")

    def test_no_endpoint_can_turn_on_live_trading(self):
        self.assertFalse(config.live_allowed())
        self.assertFalse(self.e.auto_trade)
        c = self.signed_in()
        c.post("/api/vault", json={"LIVE_TRADING_ENABLED": "true", "PAPER_TRADING": "false"})
        self.assertFalse(config.ENV_FILE.exists())

    def test_secrets_are_never_shown(self):
        vault.write_env({"GEMINI_API_KEY": "AIza-super-secret-value"})
        self.addCleanup(lambda: (config.ENV_FILE.unlink(), os.environ.pop("GEMINI_API_KEY"),
                                 setattr(config, "GEMINI_API_KEY", "")))
        text = self.signed_in().get("/api/vault").text
        for part in ("AIza", "super", "secret-v"):
            self.assertNotIn(part, text)
        self.assertNotIn("super", security.redact("GET /x?key=AIza-super-secret-value failed"))

    def test_vault_refuses_injected_lines(self):
        c = self.signed_in()
        r = c.post("/api/vault", json={"GROQ_API_KEY": "abc\nLIVE_TRADING_ENABLED=true"})
        self.assertEqual(r.status_code, 422)
        self.assertFalse(config.ENV_FILE.exists())

    def test_vault_keeps_other_lines(self):
        config.ENV_FILE.write_text("# note\nOTHER=1\nGROQ_API_KEY=\n", encoding="utf-8")
        self.addCleanup(config.ENV_FILE.unlink)
        self.addCleanup(setattr, config, "GROQ_API_KEY", "")
        self.addCleanup(os.environ.pop, "GROQ_API_KEY", None)
        vault.write_env({"GROQ_API_KEY": "k1"})
        self.assertEqual(config.ENV_FILE.read_text(encoding="utf-8"),
                         "# note\nOTHER=1\nGROQ_API_KEY=k1\n")

    def test_static_files_cannot_escape(self):
        c = client()
        for name in ("..%2fserver.py", "index.html", "nothing.js"):
            self.assertEqual(c.get(f"/static/{name}").status_code, 404, name)
        self.assertIn("user guide", c.get("/static/guide.html").text)

    def test_security_headers(self):
        h = client().get("/login").headers
        self.assertEqual(h["x-frame-options"], "DENY")
        self.assertIn("frame-ancestors 'none'", h["content-security-policy"])


class Launcher(unittest.TestCase):
    def test_restarts_stop_after_five_crashes_in_half_an_hour(self):
        import run
        now = 10_000.0
        self.assertTrue(run.may_restart([], now))
        self.assertTrue(run.may_restart([now - 60] * 4, now))
        self.assertFalse(run.may_restart([now - 60] * 5, now))
        self.assertTrue(run.may_restart([now - 31 * 60] * 5, now))   # old crashes

    def test_crash_log(self):
        import run
        path = config.DATA_DIR / "crash_test.log"
        run.note("Chronos stopped unexpectedly (exit code 0xc0000005)", path)
        self.assertIn("0xc0000005", path.read_text(encoding="utf-8"))
        run.note("never raises", config.DATA_DIR / "no" / "such" / "folder.log")


class Kill(unittest.TestCase):
    def test_kill_cancels_and_blocks(self):
        e = reset()
        pos, _ = buy(e)
        c = candidate(e, "ETHUSDT")
        t = e.pipeline.prepare(c.id)
        e.auto_trade = True
        api = client(authorization=f"Bearer {security.api_token()}")
        self.assertEqual(api.post("/api/v2/kill", json={"reason": "test"}).status_code, 200)
        self.assertFalse(e.auto_trade)
        self.assertEqual(e.pipeline.gateway.order(t["id"])["state"], "cancelled")
        self.assertEqual(api.post(f"/api/v2/orders/{t['id']}/approve", json={
            "fingerprint": t["fingerprint"]}).status_code, 409)
        again = e.pipeline.prepare(candidate(e, "SOLUSDT").id)
        self.assertEqual(again["state"], "blocked")
        self.assertIn("kill switch", again["reason"])
        self.assertEqual(api.post("/api/settings", json={"auto_trade": True}).status_code, 409)
        # closing is still possible
        self.assertTrue(api.post(f"/api/close/{pos['id']}").json()["closed"])
        # and only an explicit yes lifts it
        self.assertEqual(api.post("/api/v2/resume", json={}).status_code, 422)
        self.assertEqual(api.post("/api/v2/resume", json={"confirm": True}).status_code, 200)
        self.assertEqual(e.pipeline.gateway.killed(), "")

    def test_kill_survives_a_restart(self):
        from tests.support import reopen
        reset().pipeline.gateway.kill("stop")
        self.assertEqual(reopen().pipeline.gateway.killed(), "stop")


class Webhook(unittest.TestCase):
    def setUp(self):
        self.e = reset()
        MARKET.set("BTCUSDT", walk(100.0))
        os.environ["TV_WEBHOOK_SECRET"] = SECRET
        self.addCleanup(os.environ.pop, "TV_WEBHOOK_SECRET", None)
        self.body = {"secret": SECRET, "symbol": "BTCUSDT", "side": "BUY", "price": 100,
                     "id": "a1", "time": time.time()}

    def post(self, **kw):
        return client("52.1.1.1").post("/webhook/tradingview", json=self.body | kw)

    def test_off_without_a_real_secret(self):
        for s in ("", "short"):
            os.environ["TV_WEBHOOK_SECRET"] = s
            self.assertEqual(self.post(secret=s).status_code, 503)

    def test_wrong_secret(self):
        self.assertEqual(self.post(secret="x" * 20).status_code, 401)
        self.assertEqual(self.e.pipeline.active(), [])

    def test_makes_a_candidate_and_never_an_order(self):
        self.e.auto_trade = True
        r = self.post()
        self.assertEqual(r.status_code, 200, r.text)
        c = self.e.pipeline.active()
        self.assertEqual([(x.strategy, x.status) for x in c], [("tradingview", "potential")])
        self.assertEqual(self.e.pipeline.gateway.orders(), [])
        self.assertEqual(self.e.broker.positions, {})

    def test_repeats_and_old_alerts(self):
        self.post()
        self.assertTrue(self.post().json()["duplicate"])
        self.assertEqual(self.post(id="b", time=time.time() - 600).status_code, 409)

    def test_bad_messages(self):
        for bad in ({"side": "HOLD"}, {"price": -1}, {"symbol": "X" * 50}, {"stop": "abc"}):
            self.assertEqual(self.post(**bad).status_code, 422, bad)
        self.assertEqual(self.post(id="c", symbol="NOPE").status_code, 409)
        self.assertEqual(self.post(id="d", price=150).status_code, 409)
        r = client().post("/webhook/tradingview", content=b"x" * 5000)
        self.assertEqual(r.status_code, 413)

    def test_simulated_data_is_refused(self):
        MARKET.source = "SIMULATED"
        self.assertEqual(self.post().status_code, 409)

    def test_the_secret_is_not_logged(self):
        self.post()
        self.assertNotIn(SECRET, str(self.e.logs) + str(self.e.activity))


if __name__ == "__main__":
    unittest.main()
