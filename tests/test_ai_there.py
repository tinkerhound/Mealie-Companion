"""Is the AI there (#182): the look that loads no model, "it can't be started", and a program that was expected."""

import json
import socket
import threading
import time
import unittest
from datetime import timedelta
from pathlib import Path
from unittest import mock

from companion import ai, ai_pause, background
from companion.access_keys import KEYS_FILE, PAUSE, SUGGEST, TEST, AccessKeys
from companion.ai import AiClient, AiUnavailable
from companion.state import iso
from companion.store import write_json
from tests import test_loop_ai
from tests.fake_ai import FakeAI
from tests.test_api import ApiTest
from tests.test_loop_ai import BACK_TITLE, GOOD, WAIT_TITLE
from tests.test_web import NOW, WebTest


class ThereTest(unittest.TestCase):
    """AiClient.there: a list = there, nobody = an error, anything else = can't tell."""

    def there(self, model_list=None, **more):
        with FakeAI() as server:
            server.model_list = model_list
            found = AiClient(server.url, "m", timeout=2, **more).there()
            self.assertEqual((server.requests, len(server.looks)), ([], 1))  # no question, so no model and no costs
            return found

    def test_a_list_is_there(self):
        self.assertTrue(self.there())
        self.assertTrue(self.there((200, {"data": []})))

    def test_another_answer_says_nothing(self):
        for answer in ((404, {}), (401, {}), (403, {}), (429, {}), (500, {}), (200, {"hello": 1}), (200, b"<html>")):
            self.assertFalse(self.there(answer), answer)

    def test_nobody(self):
        for status in (502, 503, 504):  # a proxy in front of a computer that is off
            with self.assertRaises(AiUnavailable):
                self.there((status, {}))
        with FakeAI() as server:
            url = server.url
        with self.assertRaises(AiUnavailable):
            AiClient(url, "m", timeout=2).there()

    def test_short_and_not_behind_a_question(self):
        with socket.create_server(("127.0.0.1", 0)) as silent, mock.patch.object(ai, "LOOK_SECONDS", 0.2), ai._ONE_AT_A_TIME:
            start = time.monotonic()
            with self.assertRaises(AiUnavailable):
                AiClient(f"http://127.0.0.1:{silent.getsockname()[1]}/v1", "m", timeout=180).there()
            self.assertLess(time.monotonic() - start, 5)


class LookTest(test_loop_ai.AiStageTest):
    """The service. ``self.there``: what the look finds."""

    def setUp(self):
        super().setUp()
        self.there, self.looks = True, 0

        def there(client):
            self.looks += 1
            if self.there is None:
                raise AiUnavailable("the AI is not reachable (cannot connect)")
            return self.there
        fake = mock.patch.object(AiClient, "there", there)
        fake.start(), self.addCleanup(fake.stop)

    def look(self, comp, minutes=5):
        self.clock.advance(minutes * 60)
        comp._look()
        comp.cycle()
        return self.status()["ai"]

    def key(self, name="Script"):
        return AccessKeys(self.data).make(name, [PAUSE], False)[0].id

    def test_the_status_goes_by_the_look_without_a_recipe(self):
        comp = self.companion()
        comp.cycle()
        self.assertIsNone(self.status()["ai"]["lastSeen"])
        found = self.look(comp)
        seen = found["lastSeen"]
        self.assertEqual((found["answering"], bool(seen), found["light"]), (True, True, True))
        self.there = None
        comp.check_now.clear()
        found = self.look(comp)
        self.assertEqual((found["answering"], found["lastSeen"]), (False, seen))
        self.assertTrue(comp.check_now.is_set())  # the change is used at once
        comp.check_now.clear()
        self.look(comp)
        self.assertFalse(comp.check_now.is_set())  # no change, no extra check
        self.assertTrue(self.status()["healthy"])
        self.there = True
        self.assertTrue(self.look(comp)["answering"])
        self.assertEqual((self.chats(), self.notes.sent), (0, []))  # nothing waited: no message, no question

    def test_away_does_not_keep_a_recipe_from_being_tried(self):
        comp = self.companion()
        self.new_recipe(comp)
        self.there = None
        self.ai.replies.append(json.dumps(GOOD))
        self.assertTrue(self.look(comp)["answering"])  # it did answer the question
        self.assertEqual((self.chats(), len(self.suggestion_files())), (1, 1))

    def test_back_is_used_at_once_with_one_message_each(self):
        self.ai.down, self.there = True, None
        comp = self.companion()
        self.new_recipe(comp)
        for _ in range(12):
            self.look(comp)
        self.assertEqual(self.notes.titles(), [WAIT_TITLE])
        self.later(comp, 11)  # tried just now, so it would rest for 10 minutes
        asked = self.chats()
        self.ai.down, self.there = False, True
        self.ai.replies.append(json.dumps(GOOD))
        self.look(comp, 1)
        self.assertEqual((self.chats(), self.notes.titles()), (asked + 1, [WAIT_TITLE, BACK_TITLE]))

    def test_a_server_that_is_there_but_fails_is_not_back(self):
        """Its list works, its questions don't: no flood of messages, and no question at every look."""
        self.ai.down = True
        comp = self.companion()
        self.new_recipe(comp)
        for _ in range(24):
            self.assertFalse(self.look(comp)["answering"])
        self.assertEqual(self.notes.titles(), [WAIT_TITLE])
        self.assertLessEqual(self.chats(), 13)

    def test_only_the_list_works(self):
        """Every question fails, but the list is there: what a program said stays, and nobody says that the AI is back."""
        self.ai.down = True
        comp = self.companion(ai_unavailable="wait-then-continue", ai_catch_up=False, ai_wait_hours=1)
        self.new_recipe(comp)
        comp.cycle()
        ai_pause.fail(self.data, "low_memory", "", self.clock())
        self.assertFalse(self.look(comp)["answering"])
        self.assertTrue(ai_pause.failed(self.data))
        self.look(comp, 31), self.look(comp, 40)  # the message was sent, and nothing waits any more
        for self.there in (None, True, None, True):
            self.look(comp)
        self.assertFalse([t for t in self.notes.titles() if "back" in t])
        self.assertTrue(ai_pause.failed(self.data))
        self.ai.down = False
        self.new_recipe(comp, "Another")
        self.clock.advance(3600)
        comp.cycle()
        self.assertEqual(len([t for t in self.notes.titles() if "back" in t]), 1)
        self.assertFalse(ai_pause.failed(self.data))

    def test_coming_and_going_is_one_outage_until_it_answers(self):
        self.ai.down = True
        comp = self.companion()
        self.new_recipe(comp)
        for n in range(20):
            self.there = None if n % 2 else True
            self.look(comp)
        self.assertEqual(self.notes.titles(), [WAIT_TITLE])

    def test_no_look_while_paused_stopped_busy_or_not_used(self):
        comp = self.companion()
        ai_pause.start(self.data, "", "", 15, self.clock())
        comp._look()
        ai_pause.end(self.data, self.clock())
        background.stop(self.data, "", self.clock())
        comp._look()
        background.go_on(self.data)
        with ai._ONE_AT_A_TIME:
            comp._look()
        self.companion(cleanup=False)._look()
        self.companion(dry_run=True, ai_during_dry_run=False)._look()
        self.assertEqual(self.looks, 0)
        comp._look()
        self.assertEqual(self.looks, 1)

    def test_the_pause_wins_from_a_look_just_before_it(self):
        comp = self.companion()
        comp.cycle()
        self.there = None
        comp._look()
        ai_pause.start(self.data, "", "", 15, self.clock())
        comp.cycle()
        self.assertTrue(self.status()["ai"]["answering"])

    def test_no_light_question_is_as_before(self):
        self.there = False
        comp = self.companion()
        found = self.look(comp)
        self.assertEqual((found["answering"], found["lastSeen"], found["light"]), (True, None, False))

    def test_the_time_until_the_message(self):
        self.ai.down = True
        comp = self.companion(ai_alert_minutes=60)
        self.new_recipe(comp)
        comp.cycle()
        self.later(comp, 55)
        self.assertEqual(self.notes.sent, [])
        self.later(comp, 6)
        self.assertEqual(self.notes.titles(), [WAIT_TITLE])

    def test_a_clock_that_jumps(self):
        self.ai.down = True
        comp = self.companion()
        self.new_recipe(comp)
        comp.cycle()
        self.clock.advance(-86400)
        asked = self.chats()
        self.later(comp, 1)
        self.assertEqual(self.chats(), asked + 1)  # not only after a day
        self.later(comp, 31)
        self.assertEqual(self.notes.titles(), [WAIT_TITLE])
        for days in (3, -3, 3):
            self.clock.advance(days * 86400)
            self.later(comp, 11)
        self.assertEqual(self.notes.titles(), [WAIT_TITLE])

    def test_the_timer(self):
        comp = self.companion()
        looked = threading.Event()
        with mock.patch.object(comp, "_look", side_effect=lambda: (looked.set(), 1 / 0)):  # a mistake there does not end it
            thread = threading.Thread(target=comp._look_on, daemon=True)
            thread.start()
            self.assertTrue(looked.wait(5))
            looked.clear()
            comp._look_now.set()
            self.assertTrue(looked.wait(5))
            comp.stop.set()
            thread.join(5)
        self.assertFalse(thread.is_alive())

    # --- it can't be started ---

    def test_failed_goes_on_trying_and_is_in_the_message(self):
        self.ai.down = True
        comp = self.companion()
        self.new_recipe(comp)
        said, new = ai_pause.fail(self.data, "updating", "v2", self.clock())
        self.assertEqual((new, said.why), (True, "it is stuck in an update (“v2”)"))
        self.assertIsNone(ai_pause.current(self.data, self.clock()))
        comp.cycle()
        self.assertEqual((self.chats(), self.notes.sent), (1, []))
        for _ in range(4):  # said again and again: no extra questions, no extra messages
            ai_pause.fail(self.data, "updating", "v2", self.clock())
            self.later(comp, 1)
        self.assertEqual(self.chats(), 1)
        self.later(comp, 30)
        self.later(comp, 30)
        self.assertEqual(self.notes.titles(), [WAIT_TITLE])
        self.assertIn("A program says that the AI can't be started: it is stuck in an update (“v2”).", self.notes.sent[0][1])
        self.assertIn("can't be started, says a program", comp._summary_message()[1])

    def test_failed_ends_when_the_ai_is_seen(self):
        comp = self.companion()
        comp.cycle()
        comp._look()  # saw it before the program spoke
        self.clock.advance(5)
        ai_pause.fail(self.data, "", "", self.clock())
        comp.cycle()
        self.assertIsNotNone(ai_pause.failed(self.data))
        self.there = False  # something answers, but nobody knows what
        self.look(comp)
        self.assertIsNotNone(ai_pause.failed(self.data))
        self.there = True
        self.look(comp)
        self.assertIsNone(ai_pause.failed(self.data))
        ai_pause.fail(self.data, "", "", self.clock() + timedelta(days=1))  # said before the clock was set back
        self.look(comp)
        self.assertIsNone(ai_pause.failed(self.data))

    def test_failed_does_not_keep_the_message_away(self):
        """The list works, so each "failed" is ended by a look; the questions still fail."""
        self.ai.down = True
        comp = self.companion()
        self.new_recipe(comp)
        for _ in range(9):
            ai_pause.fail(self.data, "", "", self.clock())
            self.look(comp)
        self.assertEqual(self.notes.titles(), [WAIT_TITLE])

    def test_the_service_looks_by_itself(self):
        comp = self.companion()
        thread = threading.Thread(target=comp.run, daemon=True)
        thread.start()
        end = time.monotonic() + 10
        while not self.looks and time.monotonic() < end:
            time.sleep(0.02)
        comp.stop.set()
        thread.join(10)
        self.assertEqual((self.looks, thread.is_alive()), (1, False))

    def test_failed_ends_with_an_answer_or_back(self):
        comp = self.companion()
        self.new_recipe(comp)
        ai_pause.fail(self.data, "", "", self.clock())
        self.ai.replies.append(json.dumps(GOOD))
        self.later(comp, 1)
        self.assertIsNone(ai_pause.failed(self.data))
        ai_pause.fail(self.data, "", "", self.clock())
        self.assertTrue(ai_pause.end(self.data, self.clock()))
        self.assertIsNone(ai_pause.failed(self.data))

    def test_old_and_damaged_files(self):
        ai_pause.start(self.data, "in_use", "", 15, self.clock())
        file = self.data / ai_pause.PAUSE_FILE
        data = json.loads(file.read_text())
        old = {k: v for k, v in data.items() if k != "state"}
        file.write_text(json.dumps(old))  # from the version before
        self.assertEqual(ai_pause.current(self.data, self.clock()).reason, "in_use")
        for state in ("broken", ["failed"], None, 5):
            file.write_text(json.dumps({**data, "state": state}))
            self.assertIsNone(ai_pause.read(self.data))

    def test_readme_lists_every_reason(self):
        readme = (Path(__file__).parents[1] / "README.md").read_text(encoding="utf-8")
        for reason, words in ai_pause.FAILED_REASONS.items():
            self.assertIn(f"| `{reason}` | {words} |", readme)

    # --- a program that was expected ---

    def test_a_program_that_stays_away(self):
        one, other, now = self.key(), self.key("Other"), self.clock()
        self.assertIsNone(ai_pause.expect(self.data, one, None, now))
        self.assertFalse((self.data / ai_pause.SIGNS_FILE).exists())  # it never said so: nothing changes
        ai_pause.expect(self.data, one, 10, now)
        ai_pause.expect(self.data, other, None, now)  # another program does not speak for it
        self.assertIsNone(ai_pause.silent(self.data, now + timedelta(minutes=9)))
        self.assertEqual(iso(ai_pause.silent(self.data, now + timedelta(minutes=10))), iso(now))
        ai_pause.expect(self.data, one, 10, now + timedelta(minutes=20))
        self.assertIsNone(ai_pause.silent(self.data, now + timedelta(minutes=21)))
        ai_pause.expect(self.data, one, None, now)  # promises nothing any more
        self.assertIsNone(ai_pause.silent(self.data, now + timedelta(days=1)))
        ai_pause.expect(self.data, one, 10, now)
        AccessKeys(self.data).remove(one)
        self.assertIsNone(ai_pause.silent(self.data, now + timedelta(days=1)))

    def test_damaged_signs_say_nothing(self):
        who, now = self.key(), self.clock()
        for text in ("{", "[]", "null", '{"a": 5}', json.dumps({who: {"heard": iso(now)}}),
                     json.dumps({who: {"heard": "2020-01-01T00:00:00", "until": "2020-01-01T00:00:00"}})):
            (self.data / ai_pause.SIGNS_FILE).write_text(text)
            self.assertIsNone(ai_pause.silent(self.data, now), text)
        ai_pause.expect(self.data, who, 5, now)
        self.assertIsNotNone(ai_pause.silent(self.data, now + timedelta(minutes=5)))
        (self.data / KEYS_FILE).write_text("{")
        self.assertIsNone(ai_pause.silent(self.data, now + timedelta(minutes=5)))

    def test_silence_is_in_the_message_but_sends_none(self):
        comp = self.companion()
        self.new_recipe(comp)
        ai_pause.expect(self.data, self.key(), 5, self.clock())
        self.ai.replies.append(json.dumps(GOOD))
        self.later(comp, 60)
        self.assertEqual(self.notes.sent, [])
        self.ai.down = True
        self.new_recipe(comp, "Pie")
        comp.cycle()
        self.later(comp, 31)
        self.assertEqual(self.notes.titles(), [WAIT_TITLE])
        self.assertIn("The program that looks after the AI has not been heard from since", self.notes.sent[0][1])


for name in dir(test_loop_ai.AiStageTest):  # only the helpers
    if name.startswith("test_") and name not in vars(LookTest):
        setattr(LookTest, name, None)
del name


class ApiAiTest(ApiTest):
    def on(self, **ai_status):
        write_json(self.data / "status.json", {
            "lastGoodCycle": iso(NOW), "lastCycle": {"at": iso(NOW)}, "staleSeconds": 1800, "problems": [],
            "ai": {"stage": "on", "answering": True, **ai_status},
            "background": {"waits": [{"step": "ai", "count": 2}, {"step": "names", "count": 1}, {"step": "titles", "count": 4}]}})

    def test_a_job_does_not_wait_for_an_ai_that_is_away(self):
        ask = self.start(SUGGEST, TEST)
        self.on(answering=False, away=True)
        for path, body in (("suggest", {"recipe": "cake", "what": "steps"}), ("tests", {"kind": "tags", "recipes": ["cake"]})):
            r = ask(f"/api/v1/{path}", body)
            self.assertEqual((r.status_code, r.json["error"]), (409, "ai_away"))
        self.assertEqual(self.ai.requests, [])
        self.assertEqual(self.page.keys.load()[self.key.id].asked, 0)
        self.assertEqual(ask("/api/v1/tests", {"kind": "parse", "recipes": ["cake"]}).status_code, 202)  # needs no AI
        self.on(answering=False)  # a question failed, but it is there: trying is fine
        self.assertEqual(ask("/api/v1/tests", {"kind": "tags", "recipes": ["cake"]}).json.get("error") in (None, "busy"), True)

    def test_seen_and_waiting(self):
        ask = self.start()
        s = ask("/api/v1/status").json
        self.assertEqual((s["ai_last_seen"], s["ai_waiting"]), (None, None))
        self.on(lastSeen=iso(NOW))
        s = ask("/api/v1/status").json
        self.assertEqual((s["ai_last_seen"], s["ai_waiting"]), (iso(NOW), 3))

    def test_failed(self):
        ask = self.start(PAUSE)
        self.on()
        r = ask("/api/v1/ai", {"state": "failed", "reason": "crashed", "note": "<b>x</b>", "again_within": 20})
        self.assertEqual((r.status_code, r.json["state"], r.json["reason"], r.json["until"], r.json["expected"]),
                         (200, "failed", "crashed", None, iso(NOW + timedelta(minutes=20))))
        s = ask("/api/v1/status").json
        self.assertEqual((s["ai"], s["ai_failed_reason"], s["ai_failed_text"], s["ai_paused_reason"]),
                         ("failed", "crashed", "it stops again right after it starts (“<b>x</b>”)", None))
        ask("/api/v1/ai", {"state": "paused"})  # the last word counts
        s = ask("/api/v1/status").json
        self.assertEqual((s["ai"], s["ai_failed_text"]), ("paused", None))
        ask("/api/v1/ai", {"state": "failed"})
        self.assertEqual(ask("/api/v1/ai", {"state": "back"}).json["expected"], None)
        self.assertEqual(ask("/api/v1/status").json["ai"], "ready")

    def test_alive_says_nothing_about_the_ai(self):
        ask = self.start(PAUSE)
        self.on()
        for said in ("paused", "failed", "back"):
            self.assertEqual(ask("/api/v1/ai", {"state": said}).json["ai_waiting"], 3)
            before = (self.data / ai_pause.PAUSE_FILE).read_bytes()
            r = ask("/api/v1/ai", {"state": "alive", "again_within": 10}).json
            self.assertEqual((r["state"], r["ai_waiting"], bool(r["expected"])), ("alive", 3, True))
            self.assertEqual((self.data / ai_pause.PAUSE_FILE).read_bytes(), before)
        self.assertIsNone(ai_pause.silent(self.data, NOW + timedelta(minutes=9)))
        self.assertTrue(ai_pause.silent(self.data, NOW + timedelta(minutes=11)))

    def test_mistakes_change_nothing(self):
        ask = self.start(PAUSE)
        for more in ({"again_within": 0}, {"again_within": 1441}, {"again_within": True}, {"again_within": "5"}, {"again_within": 1.5},
                     {"reason": "in_use"}, {"reason": "my own"}):
            r = ask("/api/v1/ai", {"state": "failed", **more})
            self.assertEqual((r.status_code, r.json["error"]), (400, "bad_request"), more)
        self.assertEqual(ask("/api/v1/ai", {"state": "paused", "reason": "crashed"}).status_code, 400)
        self.assertFalse((self.data / ai_pause.PAUSE_FILE).exists() or (self.data / ai_pause.SIGNS_FILE).exists())

    def test_a_key_without_the_switch(self):
        ask = self.start()
        self.assertEqual(ask("/api/v1/ai", {"state": "failed"}).status_code, 403)


class HomeAiTest(WebTest):
    AI = {"AI_BASE_URL": "http://ai.test/v1", "AI_MODEL": "small:1b", "AI_TAGS": "true"}

    def page_with(self, **ai_status):
        write_json(self.data / "status.json", {
            "lastGoodCycle": iso(NOW), "lastCycle": {"at": iso(NOW)}, "startedAt": iso(NOW), "staleSeconds": 1800, "mealieVersion": "v3.33.0",
            "dryRun": False, "problems": [], "ai": {"stage": "on", "answering": True, **ai_status}})
        self.connected(**self.AI)
        return self.signed_in().get("/").text

    def test_last_seen_and_no_light_question(self):
        page = self.page_with(answering=False, lastSeen=iso(NOW))
        self.assertIn("Not answering", page)
        self.assertIn("Last seen: Today", page)
        self.assertNotIn("Last seen", self.page_with(lastSeen=iso(NOW), light=True))
        self.assertIn("Only known when a recipe needs it", self.page_with(light=False))

    def test_failed_and_silent(self):
        ai_pause.fail(self.data, "updating", "<b>v2</b>", NOW)
        page = self.page_with()
        self.assertIn("<h2>The AI can&#39;t be started</h2>", page)
        self.assertIn("it is stuck in an update (“&lt;b&gt;v2&lt;/b&gt;”)", page)
        self.assertNotIn("<b>v2", page)
        ai_pause.end(self.data, NOW)
        who = AccessKeys(self.data).make("Script", [PAUSE], False)[0].id
        ai_pause.expect(self.data, who, 5, NOW - timedelta(minutes=10))
        page = self.page_with()
        self.assertIn("The program that looks after the AI has not been heard from. The last time was: Today", page)
        self.assertIn("<h2>All good</h2>", page)


if __name__ == "__main__":
    unittest.main()
