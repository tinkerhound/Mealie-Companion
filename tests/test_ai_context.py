"""AI_CONTEXT: an Ollama server is asked at its own address, with the size of the context. All else is as at the other address."""

import json
import unittest
from unittest import mock

from companion import ai as ai_mod
from companion.ai import AiBadReply, AiClient, AiCutOff, AiUnavailable, is_ollama
from companion.config import ConfigError, load_config
from companion.httpclient import HttpError
from tests.fake_ai import KEY, FakeAI, chat
from tests.test_ai import BASE, SCHEMA, free_port
from tests.test_web import WebTest

GOOD = '{"tags": ["a"]}'


class Context(unittest.TestCase):
    def setUp(self):
        self.fake = FakeAI().__enter__()
        self.addCleanup(self.fake.__exit__)
        self.fake.version = (200, {"version": "0.12.3"})
        self.addCleanup(ai_mod._ollama.clear)
        self.addCleanup(ai_mod._known_ways.clear)

    def client(self, **env):
        return AiClient.from_config(load_config({**BASE, "AI_BASE_URL": self.fake.url, "AI_MODEL": "m", "AI_CONTEXT": "8192", **env}))

    def ask(self, ai, *replies, **more):
        self.fake.replies[:] = replies or [GOOD]
        return ai.ask("Do it.", {"x": "1 cup"}, SCHEMA, **more).data

    def sent(self):
        return [(r["path"], r["body"]) for r in self.fake.requests]

    def test_off_is_exactly_as_before(self):
        self.ask(self.client(AI_CONTEXT="0"))
        [(path, body)] = self.sent()
        self.assertEqual(path, "/v1/chat/completions")
        self.assertEqual(set(body), {"temperature", "model", "max_tokens", "stream", "messages", "response_format"})
        self.assertEqual(self.fake.looks, [])  # not even a look at what it is

    def test_the_same_question_at_ollamas_own_address(self):
        self.fake.key = KEY
        ai = self.client(AI_API_KEY=KEY)
        self.assertEqual(self.ask(ai), {"tags": ["a"]})
        self.ask(ai)
        (path, body), _ = self.sent()
        self.assertEqual(path, "/api/chat")
        messages = body.pop("messages")
        self.assertEqual(body, {"model": "m", "stream": False, "format": SCHEMA, "options": {"temperature": 0, "num_ctx": 8192, "num_predict": 4096}})
        self.assertEqual([m["role"] for m in messages], ["system", "user"])
        self.assertEqual(json.loads(messages[1]["content"]), {"data": {"x": "1 cup"}})
        self.assertEqual(self.fake.looks, [f"Bearer {KEY}"])  # looked once

    def test_the_owners_settings(self):
        extra = {"reasoning_effort": "low", "top_p": 0.5, "keep_alive": "10m", "Options": {"num_gpu": 1, "num_ctx": 5, "temperature": 0.3}}
        self.ask(self.client(AI_EXTRA=json.dumps(extra), AI_MAX_TOKENS="3000"))
        [(_, body)] = self.sent()
        self.assertEqual(body["options"], {"temperature": 0.3, "top_p": 0.5, "num_gpu": 1, "num_ctx": 8192, "num_predict": 3000})
        self.assertEqual((body["think"], body["keep_alive"]), ("low", "10m"))
        self.assertFalse({"Options", "reasoning_effort", "max_tokens", "response_format"} & set(body))

    def test_cut_off_is_asked_once_more_without_thinking(self):
        ai = self.client(AI_EXTRA='{"think": true}')
        self.assertEqual(self.ask(ai, chat('{"tags": ["', "length"), GOOD, max_tokens=700), {"tags": ["a"]})
        (_, first), (_, again) = self.sent()
        self.assertEqual((first["think"], first["options"]["num_predict"]), (True, 700))
        self.assertEqual((again["think"], again["options"]["num_predict"], again["options"]["num_ctx"]), (False, 1400, 8192))
        with self.assertRaises(AiCutOff):
            self.ask(self.client(), chat(GOOD, "length"), chat(GOOD, "length"))

    def test_a_full_context_is_cut_off_too(self):
        self.fake.counts = {"prompt_eval_count": 8000, "eval_count": 192}
        with self.assertRaises(AiCutOff):
            self.ask(self.client(), GOOD, GOOD)
        self.fake.counts = {"prompt_eval_count": 8000, "eval_count": 100}
        self.assertEqual(self.ask(self.client()), {"tags": ["a"]})

    def test_the_same_checks(self):
        for reply in ('{"tags": "a"}', "no", "", (200, {"model": "m", "message": {"content": GOOD}, "done": False}), (200, {"done": True}), (200, [])):
            with self.assertRaises(AiBadReply, msg=reply):
                self.ask(self.client(), reply)
        with self.assertRaises(AiUnavailable) as ctx:
            self.ask(self.client(), (404, {"error": "model 'm' not found"}))
        self.assertIn("model 'm' not found", ctx.exception.for_people)

    def test_a_refused_form_is_asked_in_a_simpler_way(self):
        self.ask(self.client(), (400, {"error": "invalid JSON schema in format"}), GOOD)
        self.assertEqual([b.get("format") for _, b in self.sent()], [SCHEMA, "json"])
        self.assertIn("The JSON schema of your reply", self.sent()[1][1]["messages"][0]["content"])

    def test_another_server_is_asked_as_before(self):
        for version in (None, (200, {"version": "1", "name": "other"}), (200, {"version": 3}), (200, ["x"]), (200, b"<html>"), (404, {})):
            self.fake.version, self.fake.requests, self.fake.looks = version, [], []
            ai_mod._ollama.clear()
            ai = self.client()
            self.ask(ai), self.ask(ai)
            self.assertEqual([p for p, _ in self.sent()], ["/v1/chat/completions"] * 2, version)
            self.assertNotIn("options", self.sent()[0][1])
            self.assertEqual((len(self.fake.looks), is_ollama(self.fake.url)), (1, False), version)

    def test_a_refused_key_or_another_server_later(self):
        self.fake.version = (401, {})
        self.ask(self.client())
        self.assertIsNone(is_ollama(self.fake.url))
        ai_mod._ollama[self.fake.url.rstrip("/")] = True
        with mock.patch.object(ai_mod, "_native", side_effect=HttpError("http", "gone", status=404)), self.assertRaises(AiUnavailable):
            self.ask(self.client())
        self.assertIsNone(is_ollama(self.fake.url))

    def test_no_answer_is_not_remembered(self):
        self.fake.version = (503, {})
        self.ask(self.client())
        self.assertIsNone(is_ollama(self.fake.url))
        self.fake.version = (200, {"version": "0.12.3"})
        self.ask(self.client())
        self.assertEqual([p for p, _ in self.sent()], ["/v1/chat/completions", "/api/chat"])
        away = f"http://127.0.0.1:{free_port()}/v1"
        with self.assertRaises(AiUnavailable):
            self.ask(self.client(AI_BASE_URL=away))
        self.assertIsNone(is_ollama(away))

    def test_what_the_setting_takes(self):
        for changes in ({"AI_CONTEXT": "100"}, {"AI_CONTEXT": "-1"}, {"AI_CONTEXT": "4000", "AI_MAX_TOKENS": "4000"}):
            with self.assertRaisesRegex(ConfigError, "AI_CONTEXT"):
                load_config({**BASE, **changes})
        self.assertEqual(load_config(BASE).ai_context, 0)


class Page(WebTest):
    def test_the_page_says_if_it_is_used(self):
        url = "http://ai.test:11434/v1"
        self.addCleanup(ai_mod._ollama.clear)
        self.connected(AI_BASE_URL=url, AI_MODEL="m", AI_CONTEXT="8192")
        b = self.signed_in()
        for known, words in ((None, "at its next question"), (True, "so this is used"), (False, "so this is not used")):
            ai_mod._ollama.clear()
            if known is not None:
                ai_mod._ollama[url] = known
            self.assertIn(words, b.get("/settings/ai").text)


if __name__ == "__main__":
    unittest.main()
