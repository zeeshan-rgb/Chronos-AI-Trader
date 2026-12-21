import json
import os
import time
import unittest
from unittest import mock

from tests.support import MARKET, config, reset, walk
from chronos_trader import council, llm, vault
from chronos_trader.core.instruments import asset_of

UP = '{"direction": "UP", "score": 40, "confidence": 60, "reason": "trend"}'


class Reply:
    def __init__(self, text=UP, code=200, headers=None, gemini=False):
        self.status_code, self.text, self.headers = code, text, headers or {}
        self.gemini = gemini

    def json(self):
        if self.gemini:
            return {"candidates": [{"content": {"parts": [{"text": self.text}]}}]}
        return {"choices": [{"message": {"content": self.text}}]}


class OnlineAI(unittest.TestCase):
    def setUp(self):
        self.e = reset()
        llm.reset()
        self.addCleanup(llm.reset)
        self.sent, self.answer = [], lambda url, body: Reply(gemini="google" in url)

        def post(url, json=None, headers=None, timeout=None):
            self.sent.append((url, json, headers))
            return self.answer(url, json)

        for p in (mock.patch.object(llm.requests, "post", post),
                  mock.patch.object(config, "GROQ_API_KEY", "groq-test-key")):
            p.start()
            self.addCleanup(p.stop)

    def models(self):
        return [b.get("model") for _, b, _ in self.sent]

    def test_one_groq_key_gives_a_groq_and_a_qwen_vote(self):
        MARKET.set("BTCUSDT", walk(100, 300))
        v = council.analyze(asset_of("BTCUSDT"))
        self.assertEqual(v["members"]["groq"]["score"], 40)
        self.assertEqual(v["members"]["qwen"]["score"], 40)
        self.assertIsNone(v["members"]["gemini"]["score"])
        self.assertEqual(sorted(self.models()), ["openai/gpt-oss-120b", "qwen/qwen3.8-27b"])
        for _, body, headers in self.sent:
            self.assertNotIn("groq-test-key", json.dumps(body))
            self.assertEqual(headers["Authorization"], "Bearer groq-test-key")

    def test_each_model_gets_only_the_settings_it_knows(self):
        llm.ask_all("q")
        by = {b["model"]: b for _, b, _ in self.sent}
        gpt, qwen = by["openai/gpt-oss-120b"], by["qwen/qwen3.8-27b"]
        self.assertEqual((gpt["reasoning_effort"], "reasoning_format" in gpt), ("low", False))
        self.assertEqual((qwen["reasoning_effort"], "include_reasoning" in qwen), ("none", False))

    def test_a_retired_model_is_replaced(self):
        self.answer = lambda u, b: Reply() if b["model"] == "openai/gpt-oss-120b" else \
            Reply("model_decommissioned: decommissioned", 400)
        with mock.patch.dict(os.environ, GROQ_MODEL="llama-3.3-70b-versatile"):
            js, err, model, _ = llm.ask("groq", "q")
        self.assertEqual((err, model), (None, "openai/gpt-oss-120b"))
        self.assertEqual(self.models(), ["llama-3.3-70b-versatile", "openai/gpt-oss-120b"])

    def test_the_request_limit_pauses_that_member_only(self):
        self.answer = lambda u, b: Reply("slow down", 429, {"retry-after": "30"}) \
            if "gpt-oss" in b["model"] else Reply()
        self.assertIn("30 s", llm.ask("groq", "q")[1])
        self.assertIn("limit", llm.ask("groq", "q")[1])
        self.assertEqual(len(self.sent), 1)
        self.assertIsNone(llm.ask("qwen", "q")[1])

    def test_the_scanner_has_a_smaller_share_than_a_person(self):
        self.assertIsNone(llm.ask("groq", "q", "A", auto=True)[1])
        self.assertTrue(llm.ask("groq", "q", "A", auto=True)[3])       # reused
        self.assertIn("waiting", llm.ask("groq", "q", "B", auto=True)[1])
        with mock.patch.object(llm, "AUTO_GAP", 0), mock.patch.object(llm, "AUTO_PER_DAY", 3):
            errs = [llm.ask("groq", "q", f"M{i}", auto=True)[1] for i in range(4)]
        self.assertEqual(errs[:2], [None, None])
        self.assertIn("used up", errs[3])
        self.assertIsNone(llm.ask("groq", "q", "Z")[1])

    def test_a_reused_answer_is_not_scored_again(self):
        MARKET.set("BTCUSDT", walk(100, 300))
        a = asset_of("BTCUSDT")
        council.analyze(a, use_llms="auto")
        v = council.analyze(a, use_llms="auto")
        self.assertTrue(v["members"]["qwen"]["detail"]["reused"])
        self.assertTrue(self.e.pipeline.intelligence.record(v))
        with self.e.pipeline.store.db() as c:
            names = {r[0] for r in c.execute("SELECT model FROM predictions")}
        self.assertIn("indicators", names)
        self.assertNotIn("qwen", names)

    def test_bad_replies_never_break_the_council(self):
        MARKET.set("BTCUSDT", walk(100, 300))
        for text in ("", "UP!", "[1, 2]", '{"direction": "UP"', "null", None):
            self.answer = lambda u, b: Reply(text)
            v = council.analyze(asset_of("BTCUSDT"))
            self.assertIsNone(v["members"]["groq"]["score"], text)
            self.assertIn(v["verdict"]["direction"], ("UP", "DOWN"))

    def test_thinking_text_is_ignored(self):
        self.assertEqual(llm.parse('<think>maybe {"score": -90}</think>' + UP)["score"], 40)

    def test_a_refused_key_is_explained_and_never_shown(self):
        self.answer = lambda u, b: Reply("bad key groq-test-key", 401)
        err = llm.ask("qwen", "q")[1]
        self.assertEqual(err, "the API key was refused")

    def test_gemini_uses_current_models(self):
        with mock.patch.object(config, "GEMINI_API_KEY", "g-test-key"):
            js, err, model, _ = llm.ask("gemini", "q")
        self.assertEqual((js["score"], err, model), (40, None, "gemini-3.8-flash"))
        self.assertNotIn("g-test-key", self.sent[0][0])

    def test_no_key_means_no_request(self):
        with mock.patch.object(config, "GROQ_API_KEY", ""):
            self.assertFalse(llm.configured())
            self.assertEqual({r[1] for r in llm.ask_all("q").values()}, {"no API key"})
        self.assertEqual(self.sent, [])

    def test_a_model_name_must_look_like_one(self):
        with self.assertRaises(ValueError):
            vault.write_env({"QWEN_MODEL": "x?key=1 2"})
