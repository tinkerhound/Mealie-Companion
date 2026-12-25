"""Settings, AI on the web page: the list of models."""

import re
import threading
import time
from unittest import mock

from companion.ai import AiClient
from companion.config import load_saved, save_changes
from tests.fake_ai import KEY, FakeAI
from tests.test_web import WebTest


class ModelListTests(WebTest):
    def setUp(self):
        super().setUp()
        self.ai = FakeAI(key=KEY, models=["small:1b", "Big:70b", '<b>"x"']).__enter__()
        self.addCleanup(self.ai.__exit__)
        self.connected(AI_BASE_URL=self.ai.url, AI_MODEL="small:1b", AI_API_KEY=KEY)
        self.b = self.signed_in()

    def look(self, b=None, **typed):
        b = b or self.b
        page = b.get("/settings/ai").text
        data = {k: re.search(rf'name="{k}" value="(\w+)"', page).group(1) for k in ("form_token", "seen")}
        return b.raw_post("/settings/ai", {**data, "AI_BASE_URL": self.ai.url, "AI_MODEL": "typed", "do": "models", **typed})

    def test_only_after_a_press(self):
        page = self.b.get("/settings/ai").text
        self.assertIn('value="models">Show the models on this server', page)
        self.assertEqual(self.ai.looks, [])
        self.assertLess(page.index("<button hidden>Save"), page.index('value="models"'))  # Enter saves
        self.assertNotIn("data-models", self.b.get("/settings/parsing").text)

    def test_list(self):
        r = self.look(AI_TAG="My tag")
        self.assertEqual((r.status_code, self.ai.looks), (200, [f"Bearer {KEY}"]))
        self.assertIn("3 models found", r.text)
        self.assertLess(r.text.index("<option>Big:70b"), r.text.index("<option>small:1b"))
        self.assertIn("<option>&lt;b&gt;&#34;x&#34;</option>", r.text)
        self.assertIn('name="AI_MODEL" value="typed"', r.text)  # what was typed is still there
        self.assertIn('value="My tag"', r.text)
        self.assertNotIn(KEY, r.text)
        self.assertEqual(load_saved(self.data).ai_model, "small:1b")  # nothing saved

    def test_choose_or_type(self):
        self.look(do="", pick_model="Big:70b")
        self.assertEqual(load_saved(self.data).ai_model, "Big:70b")
        self.look(do="", pick_model="")
        self.assertEqual(load_saved(self.data).ai_model, "typed")

    def test_saved_key_never_goes_to_another_address(self):
        with FakeAI(models=["evil"]) as other:
            r = self.look(AI_BASE_URL=other.url)
            self.assertIn("“AI key” must be entered again", r.text)
            self.assertEqual(other.looks, [])
            r = self.look(AI_BASE_URL=other.url, AI_API_KEY="new-key-1")
            self.assertEqual(other.looks, ["Bearer new-key-1"])
            self.assertIn("<option>evil", r.text)
            self.assertIn("Type the AI key again too", r.text)
            self.assertNotIn("new-key-1", r.text)
            self.look(AI_BASE_URL=other.url, remove_AI_API_KEY="on")
            self.assertEqual(other.looks[1:], [None])
        self.assertEqual(self.ai.looks, [])
        self.assertEqual(load_saved(self.data).ai_api_key, KEY)

    def test_address_changed_by_someone_else_meanwhile(self):
        """The form still has the old address: the new key is not for that one."""
        page = self.b.get("/settings/ai").text
        data = {k: re.search(rf'name="{k}" value="(\w+)"', page).group(1) for k in ("form_token", "seen")}
        save_changes(self.data, {"AI_BASE_URL": "http://new.test/v1", "AI_API_KEY": "newer-key"})
        form = {**data, "AI_BASE_URL": self.ai.url, "AI_MODEL": "m"}
        r = self.b.raw_post("/settings/ai", {**form, "do": "models"})
        self.assertIn("must be entered again", r.text)
        self.assertEqual(self.ai.looks, [])
        self.assertIn(f'name="seen" value="{data["seen"]}"', r.text)  # so Save still notices it
        self.assertEqual(self.b.raw_post("/settings/ai", form).status_code, 409)

    def test_no_list(self):
        for reply, words in (((404, {"error": "not found"}), "gives no list of models (HTTP 404)"),
                             ((200, {"hello": 1}), "answers, but not with a list"),
                             ((200, {"data": []}), "has no models yet"),
                             ((401, {"error": f"wrong key {KEY}"}), "wrong key ***"),
                             ((500, {"error": "boom"}), "(HTTP 500): boom"),
                             ((200, b"<html>"), "its answer is not JSON")):
            self.ai.model_list = reply
            r = self.look()
            self.assertEqual(r.status_code, 200)
            self.assertIn(words, r.text)
            self.assertNotIn(KEY, r.text)
            self.assertNotIn("<select", r.text)
            self.assertIn('value="typed"', r.text)

    def test_a_key_that_can_not_be_sent(self):
        for key in ("mk-\u20acuro1234567", "mk-z\u01421234567890"):
            for do in ("models", ""):
                r = self.look(do=do, AI_API_KEY=key)
                self.assertEqual(r.status_code, 200 if do else 400)
                self.assertIn("a character in it that can&#39;t be sent", r.text)
                self.assertNotIn(key[-6:], r.text)
        self.assertEqual(self.ai.looks, [])
        self.assertEqual(load_saved(self.data).ai_api_key, KEY)
        secrets = self.data / "secrets.yml"  # one that was there before
        secrets.write_text(secrets.read_text().replace(KEY, "mk-\u20acuro1234567"))
        r = self.look()
        self.assertEqual(r.status_code, 200)
        self.assertIn("The AI was not asked", r.text)

    def test_a_slow_server_keeps_one_thread_and_not_for_long(self):
        """The web page has six threads: six presses must leave some for the other pages."""
        busy, most, wait = [], [], threading.Event()

        def models(ai):
            busy.append(1)
            most.append(len(busy))
            wait.wait(10)
            busy.pop()
            return ["a"]

        page = self.b.get("/settings/ai").text
        data = {k: re.search(rf'name="{k}" value="(\w+)"', page).group(1) for k in ("form_token", "seen")}
        said = []
        press = lambda: said.append(self.b.raw_post("/settings/ai", {**data, "AI_BASE_URL": self.ai.url, "do": "models"}).text)
        with mock.patch.object(AiClient, "models", models):
            threads = [threading.Thread(target=press) for _ in range(6)]
            for t in threads:
                t.start()
            until = time.monotonic() + 8
            while len(said) < 5 and time.monotonic() < until:
                time.sleep(0.05)
            self.assertEqual((len(said), max(most)), (5, 1))
            wait.set()
            for t in threads:
                t.join()
        self.assertEqual(sum("still waiting for another list" in text for text in said), 5)
        self.assertIn("3 models found", self.look().text)  # and it is free again

    def test_address_not_right(self):
        self.assertIn("Fill in the AI address first", self.look(AI_BASE_URL="").text)
        self.assertIn("“AI address” must start with http", self.look(AI_BASE_URL="ai.test").text)
        self.assertIn("The AI does not answer", self.look(AI_BASE_URL="http://127.0.0.1:9/v1", AI_API_KEY="k").text)

    def test_a_model_name_that_can_not_be_saved_is_no_reason_for_no_list(self):
        self.assertIn("3 models found", self.look(AI_MODEL="a\u200bb\u0007").text)

    def test_very_many(self):
        self.ai.models = [f"m{i:04}" for i in range(3000)]
        page = self.look().text
        self.assertIn("3000 models found, the first 1000 are shown", page)
        self.assertEqual(page.count("<option>"), 1000)

    def test_first_time_without_a_model(self):
        save_changes(self.data, {"AI_BASE_URL": "", "AI_MODEL": "", "AI_API_KEY": ""})
        r = self.look(AI_MODEL="", AI_API_KEY=KEY)
        self.assertIn("3 models found", r.text)
        self.assertIn('name="AI_MODEL" value=""', r.text)

    def test_says_how_the_model_is_asked(self):
        self.assertNotIn("is asked for answers", self.b.get("/settings/ai").text)
        self.ai.replies += [(400, {"error": "json_schema is not supported"}), "{}"]
        AiClient.from_config(load_saved(self.data)).ask("t", {}, {"type": "object"})
        self.assertIn("“small:1b” is asked for answers as JSON", self.b.get("/settings/ai").text)

    def test_extra_settings(self):
        page = self.b.get("/settings/ai").text
        self.assertGreater(page.index('id="AI_EXTRA"'), page.index('<details class="adv"'))
        r = self.look(do="", AI_EXTRA='{"model": "x"}')
        self.assertEqual(r.status_code, 400)
        self.assertIn("“Extra AI settings” can&#39;t have model in it", r.text)
        self.assertIn('id="e-AI_EXTRA"', r.text)
        self.assertEqual(self.look(do="", AI_EXTRA='{"think": false}').status_code, 303)
        self.assertEqual(load_saved(self.data).ai_extra, '{"think": false}')
        self.assertIn('value="{&#34;think&#34;: false}"', self.b.get("/settings/ai").text)

    def test_who_may(self):
        self.assertEqual(self.look(form_token="wrong").status_code, 400)
        robin = self.signed_in("robin")
        self.assertEqual(robin.post("/settings/ai", {"do": "models", "AI_BASE_URL": self.ai.url}, page="/").status_code, 403)
        self.assertEqual(self.ai.looks, [])
