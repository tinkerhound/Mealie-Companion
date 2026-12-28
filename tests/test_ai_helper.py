"""AI_HELPER_URL: Companion tells a program of the owner's own when it needs the AI, and when it is done (#182)."""

import json
import re
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from dataclasses import replace
from unittest import mock

from companion import ai, ai_helper, ai_pause, background, backup
from companion.access_keys import SUGGEST
from companion.ai import AiClient, AiUnavailable
from companion.ai_helper import NOT_ANSWERING, READY, AiHelper, Facts
from companion.config import Config, load_saved, save_changes
from companion.options import ConfigError
from companion.people import NO_ACCESS, PERMISSIONS, SETTINGS, person_mark
from companion.state import iso
from tests import test_loop_ai
from tests.test_ai_there import ApiAiTest
from tests.test_web import NOW, WebTest

SECRET, KEY = "hook-id-7f3a9c1b", "helper-key-55aa77"
SECRET_KEYS = ("AI_HELPER_URL", "AI_HELPER_KEY")


class FakeHelper:
    """``answer``: (status, body[, headers]). ``heard``: each call as {"key", "path", and its JSON}."""

    def __init__(self):
        self.answer, self.delay, self.heard = (200, b""), 0, []
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                fake.heard.append({**body, "key": self.headers.get("Authorization"), "path": self.path})
                time.sleep(fake.delay)
                status, raw, *more = fake.answer
                try:
                    self.send_response(status)
                    for name, value in (more[0] if more else {}).items():
                        self.send_header(name, value)
                    self.send_header("Content-Length", str(len(raw)))
                    self.end_headers()
                    self.wfile.write(raw)
                except OSError:  # Companion hung up
                    pass

            do_GET = do_POST

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True).start()

    @property
    def url(self):
        return f"http://127.0.0.1:{self.server.server_address[1]}/api/webhook/{SECRET}"

    @property
    def events(self):
        return [h["event"] for h in self.heard]

    def stop(self):
        self.server.shutdown()
        self.server.server_close()


class TickTest(unittest.TestCase):
    def setUp(self):
        self.fake = FakeHelper()
        self.addCleanup(self.fake.stop)
        self.time = 1000.0
        self.helper = AiHelper(lambda: NOW, lambda: self.time)
        self.config = Config(ai_helper_url=self.fake.url, ai_helper_key=KEY, mealie_url="http://m", token="t", ai_base_url="http://ai/v1", ai_model="m")

    def tick(self, waiting=0, word=NOT_ANSWERING, after=0, **more):
        self.time += after
        return self.helper.tick(self.config, Facts(waiting, word, **more))

    def test_what_is_sent(self):
        self.assertTrue(self.tick(3))
        (sent,) = self.fake.heard
        self.assertEqual((sent.pop("key"), sent.pop("path")), (f"Bearer {KEY}", f"/api/webhook/{SECRET}"))
        self.assertEqual(set(sent), {"event", "ai_waiting", "ai", "at", "version"})
        self.assertEqual((sent["event"], sent["ai_waiting"], sent["ai"], sent["at"]), ("needed", 3, "not_answering", iso(NOW)))

    def test_needed_again_only_after_a_while(self):
        for _ in range(120):  # 10 minutes
            self.tick(3, after=5)
        self.assertEqual(self.fake.events, ["needed"] * 2)

    def test_not_needed_when_ready_paused_or_not_looked_yet(self):
        self.tick(3, READY)
        self.tick(3, ai_pause.PAUSED)
        self.helper.want(gone=True)
        self.tick(3, ai_pause.PAUSED)
        self.tick(3, first_look=True)
        self.helper.want()
        self.tick(0, READY)
        self.tick(0)
        self.assertEqual(self.fake.heard, [])
        self.tick(3, ai_pause.FAILED)
        self.assertEqual((self.fake.events, self.fake.heard[0]["ai"]), (["needed"], "failed"))

    def test_someone_asks_for_something(self):
        self.helper.want()
        self.assertTrue(self.tick())
        self.assertEqual((self.fake.heard[0]["event"], self.fake.heard[0]["ai_waiting"]), ("needed", 0))
        self.helper.want()
        self.assertFalse(self.tick(after=10))
        self.helper.want(gone=True)  # it looked ready, but did not answer
        self.assertTrue(self.tick(word=READY, after=300))
        self.assertEqual(self.fake.heard[1]["ai"], "not_answering")

    def test_done_once_after_the_quiet_time(self):
        self.tick(3)
        self.tick(3, READY, after=60)
        self.tick(0, READY, after=5)
        self.tick(0, READY, after=594)
        self.assertEqual(self.fake.events, ["needed"])
        for _ in range(100):
            self.tick(0, READY, after=60)
        self.assertEqual(self.fake.events, ["needed", "done"])
        self.tick(1, after=5)  # needed again at once, however short ago it was
        self.assertEqual(self.fake.events, ["needed", "done", "needed"])

    def test_done_waits_for_a_question(self):
        self.tick(0, READY)
        self.time += 599
        with ai._ONE_AT_A_TIME:
            self.tick(0, READY)
        self.tick(0, READY, after=599)
        ai._questions[0] += 1  # one between two ticks
        self.tick(0, READY, after=2)
        self.tick(0, READY, after=599)
        self.assertEqual(self.fake.events, [])
        self.tick(0, READY, after=1)
        self.assertEqual(self.fake.events, ["done"])

    def test_done_also_during_a_pause(self):
        self.tick(0, ai_pause.PAUSED)
        self.tick(0, ai_pause.PAUSED, after=600)
        self.assertEqual(self.fake.events, ["done"])

    def test_the_wait(self):
        for said, wait in (({"wait_seconds": 90}, 90), ({"wait_seconds": 1e9}, 600), ({"wait_seconds": 0}, 0), ({}, 120), ([], 120),
                           ({"wait_seconds": -1}, 120), ({"wait_seconds": True}, 120), ({"wait_seconds": "9"}, 120), ({"wait_seconds": float("nan")}, 120)):
            self.fake.answer = (200, json.dumps(said).encode())
            self.assertEqual(ai_helper.call(self.config, {}), (wait, ""), said)
        self.fake.answer = (200, b'{"wait_seconds": 600}')
        self.tick(1)
        self.assertTrue(self.helper.starting)
        self.assertFalse(self.tick(1, after=599))  # it is still at it: not told again
        self.assertTrue(self.tick(1, after=1))
        self.helper.arrived()
        self.assertFalse(self.helper.starting)

    def test_heard_whatever_the_answer_is(self):
        for answer in ((204, b""), (202, b"ok"), (200, b"{"), (200, b"x" * 5_000_000)):
            self.fake.answer = answer
            self.assertEqual(ai_helper.call(self.config, {}), (120, ""), answer[1][:5])

    def test_not_heard(self):
        other = FakeHelper()
        self.addCleanup(other.stop)
        for answer, why in (((500, b"boom"), "HTTP 500"), ((404, b""), "HTTP 404"), ((302, b"", {"Location": other.url}), "another address"), ((302, b"", {"Location": "http://[bad"}), "")):
            self.fake.answer = answer
            said = ai_helper.call(self.config, {})[1]
            self.assertTrue(said)
            self.assertIn(why, said)
        self.assertEqual(other.heard, [])
        self.fake.delay = 3
        with mock.patch.object(ai_helper, "SECONDS", 0.2):
            start = time.monotonic()
            self.assertIn("too long", ai_helper.call(self.config, {})[1])
            self.assertLess(time.monotonic() - start, 2)

    def test_down_is_one_line_without_the_secret_and_no_flood(self):
        self.fake.answer = (500, f"{SECRET} {KEY}".encode())
        with self.assertLogs("companion", "DEBUG") as logs:
            for _ in range(240):  # 20 minutes
                self.tick(1, after=5)
            self.assertEqual(len(self.fake.heard), 4)
            self.assertEqual(sum(r.levelname == "WARNING" for r in logs.records), 1)
            self.assertIn("HTTP 500", self.helper.trouble[0])
            self.fake.answer = (200, b"")
            self.tick(1, after=300)
        self.assertIsNone(self.helper.trouble)
        self.assertNotIn(SECRET, str(logs.output))
        self.assertNotIn(KEY, str(logs.output))

    def test_done_that_did_not_arrive_is_told_again(self):
        self.fake.answer = (503, b"")
        self.tick()
        self.tick(after=600), self.tick(after=5)
        self.assertEqual(self.fake.events, ["done"])
        self.fake.answer = (200, b"")
        self.tick(after=300), self.tick(after=900)
        self.assertEqual(self.fake.events, ["done"] * 2)

    def test_needed_again_after_done(self):
        """The helper stopped the AI at done; the last look still says ready."""
        self.tick(word="ready")
        for how in ("a button", "a recipe"):
            self.tick(word="ready", after=11 * 60)
            self.assertEqual(self.fake.events[-1], "done", how)
            if how == "a button":
                self.helper.want()
            self.tick(waiting=int(how == "a recipe"), word="ready", after=5)
            self.assertEqual(self.fake.events[-1], "needed", how)
            self.tick(waiting=int(how == "a recipe"), word="ready", after=5)
            self.assertEqual(self.fake.events[-2:], ["done", "needed"], how)

    def test_off_sends_nothing(self):
        self.config = Config(mealie_url="http://m", token="t")
        self.helper.want()
        self.tick(5), self.tick(0, after=9999)
        self.assertEqual((self.fake.heard, self.helper.trouble), ([], None))

    def test_the_ai_is_off(self):
        on, off = self.config, replace(self.config, ai_base_url="", ai_model="")
        self.config = off
        self.helper.want(), self.tick(5), self.tick(0, after=9999)
        self.assertEqual(self.fake.heard, [])
        self.config = on
        self.tick(5)
        self.config = off  # it was told to start something: it may stop that again
        self.tick(5, after=1), self.tick(0, after=9999), self.tick(0, after=9999)
        self.assertEqual(self.fake.events, ["needed", "done"])

    def test_a_test_of_an_address_that_is_gone(self):
        self.tick(5)
        self.assertTrue(self.helper.test(replace(self.config, ai_helper_url="http://127.0.0.1:1/")))
        self.assertIsNone(self.helper.trouble)


class ServiceTest(test_loop_ai.AiStageTest):
    """The recipe loop with a helper. ``self.there``: what a look finds."""

    def setUp(self):
        super().setUp()
        self.fake_helper = FakeHelper()
        self.addCleanup(self.fake_helper.stop)
        self.there = None

        def there(client):
            if self.there is None:
                raise AiUnavailable("the AI is not reachable (cannot connect)")
            return self.there
        patch = mock.patch.object(AiClient, "there", there)
        patch.start(), self.addCleanup(patch.stop)

    def service(self, **changes):
        comp = self.companion(ai_helper_url=self.fake_helper.url, **changes)
        comp._settings_seen = None
        with mock.patch.object(comp, "_check_settings"):
            self.new_recipe(comp)
        comp._check_settings = lambda: None  # there are no files here
        return comp

    def tick(self, comp):
        return comp.helper.tick(comp.config, comp._helper_facts())

    def test_needed_and_then_the_recipe_is_done(self):
        self.ai.down = True
        comp = self.service()
        self.tick(comp)
        self.assertEqual(self.fake_helper.heard, [])
        comp._look()
        comp.cycle()
        self.assertTrue(self.tick(comp))
        self.assertEqual((self.fake_helper.heard[0]["event"], self.fake_helper.heard[0]["ai_waiting"]), ("needed", 1))
        self.assertTrue(comp.helper.starting)
        self.ai.down, self.there = False, True  # the helper started it
        self.ai.replies.append(json.dumps(test_loop_ai.GOOD))
        self.clock.advance(20)
        comp.check_now.clear()
        comp._look()
        self.assertTrue(comp.check_now.is_set())
        self.assertFalse(comp.helper.starting)
        comp.cycle()
        self.assertEqual(len(self.suggestion_files()), 1)
        self.assertEqual(comp._helper_facts(), Facts(0, READY))

    def test_facts(self):
        self.ai.down = True
        comp = self.service()
        self.assertTrue(comp._helper_facts().first_look)
        comp.cycle()
        self.assertEqual(comp._helper_facts(), Facts(1, NOT_ANSWERING))
        ai_pause.start(self.data, "in_use", "", 15, self.clock())
        self.assertEqual(comp._helper_facts().ai, "paused")
        ai_pause.fail(self.data, "", "", self.clock())
        self.assertEqual(comp._helper_facts().ai, "failed")
        background.stop(self.data, "", self.clock())  # nothing is asked by itself
        self.assertEqual(comp._helper_facts().waiting, 0)
        dry = self.companion(dry_run=True, ai_during_dry_run=False)
        dry.progress.waits = [{"step": "ai", "count": 2}]
        self.assertEqual(dry._helper_facts().waiting, 0)

    def test_the_clock_is_set(self):
        self.ai.down = True
        comp = self.service()
        comp.cycle()
        self.tick(comp)
        for days in (3, -9, 5):
            self.clock.advance(days * 86400)
            self.tick(comp)
        self.assertEqual(self.fake_helper.events, ["needed"])

    def test_a_slow_helper_holds_up_no_check(self):
        self.ai.down, self.fake_helper.delay = True, 5
        comp = self.service()
        comp.cycle()
        thread = threading.Thread(target=comp._helper_on, daemon=True)
        thread.start()
        end = time.monotonic() + 5
        while not self.fake_helper.heard and time.monotonic() < end:
            time.sleep(0.02)
        self.assertEqual(self.fake_helper.events, ["needed"])
        start = time.monotonic()
        comp.cycle()
        self.assertLess(time.monotonic() - start, 3)
        comp.stop.set()
        thread.join(15)
        self.assertFalse(thread.is_alive())

    def test_a_mistake_does_not_end_the_thread(self):
        comp, told = self.companion(), threading.Event()
        with mock.patch.object(comp.helper, "tick", side_effect=lambda *a: (told.set(), 1 / 0)):
            thread = threading.Thread(target=comp._helper_on, daemon=True)
            thread.start()
            self.assertTrue(told.wait(5))
            told.clear()
            comp.helper.want()
            self.assertTrue(told.wait(5))
            comp.stop.set()
            thread.join(5)


for name in dir(test_loop_ai.AiStageTest):  # only the helpers
    if name.startswith("test_") and name not in vars(ServiceTest):
        setattr(ServiceTest, name, None)
del name


class JobTest(ApiAiTest):
    def test_a_refused_job_calls_the_helper(self):
        ask = self.start(SUGGEST, AI_HELPER_URL="http://helper.test/x")
        self.on(answering=False, away=True)
        r = ask("/api/v1/suggest", {"recipe": "cake", "what": "steps"})
        self.assertEqual((r.json["error"], r.headers["Retry-After"]), ("ai_away", "60"))
        self.assertIn("helper", r.json["message"])
        self.assertTrue(self.page.ai_helper.wake.is_set())
        self.assertFalse(self.page.ai_helper._gone)

    def test_not_for_a_job_that_a_pause_refuses(self):
        ask = self.start(SUGGEST)
        ai_pause.start(self.data, "", "", 15, NOW)
        self.assertEqual(ask("/api/v1/suggest", {"recipe": "cake", "what": "steps"}).json["error"], "ai_paused")
        self.assertFalse(self.page.ai_helper.wake.is_set())

    def test_an_ai_that_does_not_answer_after_all(self):
        ask = self.start(SUGGEST, AI_BASE_URL="http://127.0.0.1:9/v1")
        self.on()
        self.assertEqual(self.done(ask("/api/v1/suggest", {"recipe": "cake", "what": "steps"}))["state"], "failed")
        self.assertTrue(self.page.ai_helper._gone)

    def test_never_in_an_answer(self):
        ask = self.start(AI_HELPER_URL=f"http://helper.test/{SECRET}", AI_HELPER_KEY=KEY)
        found = ask("/api/v1/settings").json
        self.assertLessEqual(set(SECRET_KEYS), set(found["secrets_set"]))
        for path in ("status", "settings", "waiting", "history"):
            self.assertNotIn(SECRET, ask(f"/api/v1/{path}").text)
            self.assertNotIn(KEY, ask(f"/api/v1/{path}").text)


for name in dir(ApiAiTest):  # only the helpers
    if name.startswith("test_") and name not in vars(JobTest):
        setattr(JobTest, name, None)
del name


class PageTest(WebTest):
    def setUp(self):
        super().setUp()
        self.fake_helper = FakeHelper()
        self.addCleanup(self.fake_helper.stop)

    def press(self, b, **typed):
        page = b.get("/settings/ai").text
        data = {k: re.search(rf'name="{k}" value="(\w+)"', page).group(1) for k in ("form_token", "seen")}
        return b.raw_post("/settings/ai", {**data, "do": "helper", **typed})

    def test_send_a_test(self):
        self.connected(AI_HELPER_URL=self.fake_helper.url, AI_HELPER_KEY=KEY)
        b = self.signed_in()
        r = self.press(b, AI_TAG="Typed")
        self.assertIn("Your helper heard it.", r.text)
        self.assertIn('value="Typed"', r.text)
        self.assertEqual((self.fake_helper.events, self.fake_helper.heard[0]["key"]), (["test"], f"Bearer {KEY}"))
        self.fake_helper.answer = (500, SECRET.encode())
        self.assertIn("It did not arrive: it answered with an error (HTTP 500).", self.press(b).text)
        page = b.get("/settings/ai").text
        self.assertIn("The last call to your helper did not arrive", page)
        for secret in (SECRET, KEY):
            self.assertNotIn(secret, r.text + page + self.logs.getvalue())

    def test_only_what_is_saved(self):
        self.connected(AI_HELPER_URL=self.fake_helper.url, AI_HELPER_KEY=KEY)
        b = self.signed_in()
        for typed in ({"AI_HELPER_URL": "http://evil.test/"}, {"AI_HELPER_KEY": "x"}, {"remove_AI_HELPER_KEY": "on"}):
            self.assertIn("Save the address and key first", self.press(b, **typed).text)
        save_changes(self.data, {"AI_HELPER_URL": "", "AI_HELPER_KEY": ""})
        self.assertIn("Save the address and key first", self.press(b).text)
        self.assertEqual(self.fake_helper.heard, [])

    def test_admins_only(self):
        self.connected(AI_HELPER_URL=self.fake_helper.url)
        b = self.signed_in("robin")  # known from now on
        uid = next(p["user"]["id"] for p in self.fake.people if p["user"]["username"] == "robin")
        self.page.people.save_person(uid, NO_ACCESS, {k: k == SETTINGS for k in PERMISSIONS}, person_mark(self.page.people.load(), uid))
        page = b.get("/settings/ai")
        self.assertEqual(page.status_code, 200)
        self.assertNotIn("AI_HELPER", page.text)
        self.assertEqual(self.press(b).status_code, 403)
        self.press(b, do="", AI_HELPER_URL="http://evil.test/")
        self.assertEqual(load_saved(self.data).ai_helper_url, self.fake_helper.url)
        self.assertEqual(self.fake_helper.heard, [])

    def test_the_key_stays_with_its_address(self):
        self.connected(AI_HELPER_URL=self.fake_helper.url, AI_HELPER_KEY=KEY)
        with self.assertRaisesRegex(ConfigError, "AI_HELPER_KEY must be entered again"):
            save_changes(self.data, {"AI_HELPER_URL": "http://other.test/"})
        with self.assertRaisesRegex(ConfigError, "AI_HELPER_KEY is set but"):
            save_changes(self.data, {"AI_HELPER_URL": "", "AI_HELPER_KEY": KEY})
        self.assertEqual(save_changes(self.data, {"AI_HELPER_URL": "http://other.test/", "AI_HELPER_KEY": ""}).ai_helper_key, "")

    def test_addresses(self):
        self.connected()
        for bad in ("ftp://h/x", "h/x", "http://", "http://h:99999/", f"http://u:{SECRET}@h/", f"http://h/{SECRET} x", f"http://h/{SECRET}#x",
                    f"http://h/{SECRET}\u20ac"):
            with self.assertRaises(ConfigError) as caught:
                save_changes(self.data, {"AI_HELPER_URL": bad})
            self.assertNotIn(SECRET, str(caught.exception))
        with self.assertRaisesRegex(ConfigError, "can't be sent"):
            save_changes(self.data, {"AI_HELPER_URL": "http://h/", "AI_HELPER_KEY": "a\u20acb"})
        self.assertEqual(save_changes(self.data, {"AI_HELPER_URL": "https://f.test/run?code=abc"}).ai_helper_url, "https://f.test/run?code=abc")

    def test_the_secrets_stay_in_their_file(self):
        self.connected(AI_HELPER_URL=self.fake_helper.url, AI_HELPER_KEY=KEY)
        config = load_saved(self.data)
        made = json.dumps(backup.make(self.data, config, now=NOW))
        texts = made + str(config.summary()) + repr(config) + (self.data / "settings.yml").read_text()
        for secret in (SECRET, KEY):
            self.assertNotIn(secret, texts)
            self.assertIn(secret, config.secrets()[-1] + config.secrets()[-2])


for name in dir(WebTest):
    if name.startswith("test_") and name not in vars(PageTest):
        setattr(PageTest, name, None)


if __name__ == "__main__":
    unittest.main()
