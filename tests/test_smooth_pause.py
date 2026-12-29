"""A pause of the AI cuts nothing short: no question during it, and what was cut off goes on afterwards (docs/API.md, "Pause until something is done")."""

import dataclasses
import html
import json
import tempfile
import threading
import time
import unittest
from datetime import timedelta, timezone
from pathlib import Path
from unittest import mock

from companion import ai, ai_pause, server
from companion.access_keys import PAUSE, SUGGEST, TEST, AccessKeys
from companion.ai import AiClient, AiPaused, AiUnavailable
from companion.cleanup_feature import SuggestionStore
from companion.httpclient import NETWORK, HttpError, JsonClient
from companion.people import APPROVE, NO_ACCESS, PERMISSIONS, SEE, person_mark
from companion.store import file_lock, utc_now
from companion.waiting import list_waiting
from companion.web import api, site as sites
from companion.web.app import create_app
from companion.web.server import WebServer
from companion.web.site import LONGEST_WAIT, Site
from tests import test_loop_ai
from tests.fake_ai import FakeAI
from tests.test_api import ApiTest
from tests.test_easy import GOOD_EASY, answer
from tests.test_loop_ai import GOOD
from tests.test_tagging import reply
from tests.test_web import NOW
from tests.test_web_recipe import RecipeWeb

SCHEMA = {"type": "object", "required": ["ok"], "properties": {"ok": {"type": "boolean"}}}


def hook(case, before):
    """``before(n)`` runs when question n (from 1) is sent to the AI, just before the fake one gets it. What it raises is what happened to the question."""
    real, count = JsonClient.request, [0]

    def request(client, method, path, **more):
        if path == "/chat/completions":
            count[0] += 1
            before(count[0])
        return real(client, method, path, **more)
    patch = mock.patch.object(JsonClient, "request", request)
    patch.start(), case.addCleanup(patch.stop)
    return count


def cut():
    raise HttpError(NETWORK, "connection dropped")


class QuestionTest(unittest.TestCase):
    """The one place every question goes through."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.data = Path(tmp.name)
        self.ai = FakeAI().__enter__()
        self.addCleanup(self.ai.__exit__)
        self.client = AiClient(self.ai.url, "fake-model", timeout=5, data_dir=self.data)
        self.ai.replies = ['{"ok": true}'] * 5

    def ask(self):
        return self.client.ask("task", {}, SCHEMA).data

    def pause(self):
        ai_pause.start(self.data, "in_use", "", 15, utc_now())

    def test_nothing_is_asked_during_a_pause(self):
        self.pause()
        before = ai.questions()
        with self.assertRaises(AiPaused) as said:
            self.ask()
        self.assertEqual((self.ai.requests, ai.questions(), ai.busy()), ([], before, False))
        self.assertEqual(said.exception.for_people, "The AI is paused: its computer is being used for something else. Nothing was changed.")
        self.assertIn("reachable", self.client.check())  # a list of models is no question
        ai_pause.end(self.data, utc_now())
        self.assertEqual(self.ask(), {"ok": True})

    def test_an_answer_that_still_comes_counts(self):
        hook(self, lambda n: self.pause())
        self.assertEqual(self.ask(), {"ok": True})

    def test_a_second_way_of_the_same_question_is_not_asked_either(self):
        self.ai.replies = [(400, {"error": "response_format is not supported"})]
        hook(self, lambda n: self.pause())
        with self.assertRaises(AiPaused):
            self.ask()
        self.assertEqual(len(self.ai.requests), 1)

    def test_cut_off_just_after_and_just_before_it_was_said(self):
        AccessKeys(self.data).make("Program", [PAUSE], False)
        hook(self, lambda n: (self.pause(), cut()))
        with self.assertRaises(AiPaused):
            self.ask()
        ai_pause.end(self.data, utc_now())
        mock.patch.stopall()

        def late(n):
            timer = threading.Timer(0.4, self.pause)
            timer.start(), self.addCleanup(timer.join)
            cut()
        hook(self, late)
        with self.assertRaises(AiPaused):
            self.ask()
        self.assertFalse(ai.busy())

    def test_without_a_pause_it_is_an_error_and_without_such_a_program_at_once(self):
        hook(self, lambda n: cut())
        start = time.monotonic()
        with self.assertRaises(AiUnavailable) as said:
            self.ask()
        self.assertNotIsInstance(said.exception, AiPaused)
        self.assertLess(time.monotonic() - start, 1)
        AccessKeys(self.data).make("Program", [PAUSE], False)
        with mock.patch.object(ai_pause, "SOON", 0.3), self.assertRaises(AiUnavailable) as said:
            self.ask()
        self.assertNotIsInstance(said.exception, AiPaused)

    def test_a_refusal_during_a_pause_is_a_refusal(self):
        self.ai.replies = [(404, {"error": "no such model"})]
        hook(self, lambda n: self.pause())
        with self.assertRaises(AiUnavailable) as said:
            self.ask()
        self.assertNotIsInstance(said.exception, AiPaused)

    def test_busy_while_a_question_runs_and_not_after_an_error(self):
        seen = []
        hook(self, lambda n: (seen.append(ai.busy()), cut() if n == 2 else None))
        self.ask()
        self.assertEqual((seen, ai.busy()), ([True], False))
        with self.assertRaises(AiUnavailable):
            self.ask()
        self.assertEqual((seen, ai.busy()), ([True, True], False))


class LoopTest(test_loop_ai.AiStageTest):
    def companion(self, **changes):
        comp = super().companion(**changes)
        comp.ai = AiClient.from_config(comp.config, self.clock)
        return comp

    def pause(self):
        ai_pause.start(self.data, "in_use", "", 60, self.clock())

    def test_a_pause_between_two_questions_of_one_recipe(self):
        comp = self.companion(ai_tags=True)
        self.new_recipe(comp)
        self.ai.replies = [json.dumps(reply(["Dessert"], ["Easy"])), json.dumps(GOOD)]
        hook(self, lambda n: self.pause() if n == 1 else None)
        comp.cycle()
        self.assertEqual((self.chats(), len(self.suggestion_files()), self.status()["ai"]["waiting"]), (1, 0, 1))
        self.later(comp, 40)  # longer than AI_ALERT_MINUTES
        self.assertEqual((self.chats(), self.notes.sent, comp.ai_down_since), (1, [], None))
        ai_pause.end(self.data, self.clock())
        self.later(comp, 0)
        self.assertEqual((self.chats(), len(self.suggestion_files()), self.status()["ai"]["waiting"]), (2, 1, 0))

    def test_a_question_that_is_cut_off_is_no_failed_try(self):
        comp = self.companion()
        self.new_recipe(comp)
        self.ai.replies = [json.dumps(GOOD)]
        hook(self, lambda n: (self.pause(), cut()) if n == 1 else None)
        with self.assertLogs("companion", "INFO") as logs:
            comp.cycle()
        self.assertFalse([r for r in logs.records if r.levelname in ("WARNING", "ERROR")], logs.output)
        self.assertEqual((comp.ai_down_since, comp._ai_next_try, self.status()["ai"]["waiting"]), (None, None, 1))
        ai_pause.end(self.data, self.clock())
        self.later(comp, 0)
        self.assertEqual((len(self.suggestion_files()), self.notes.sent), (1, []))


for name in dir(test_loop_ai.AiStageTest):  # only the helpers
    if name.startswith("test_") and name not in vars(LoopTest):
        setattr(LoopTest, name, None)
del name


class Moving:
    """A site whose time can be moved, and that looks often whether a job can go on."""

    def setUp(self):
        self.moved = timedelta(0)
        fast = mock.patch.object(sites, "LOOK_AGAIN", 0.02)
        fast.start(), self.addCleanup(fast.stop)
        super().setUp()

    def site(self, *, start=None):
        self.page = Site(self.data, start=start, tz=timezone.utc, now=self.time, clock=self.clock)
        self.app = create_app(self.page)
        return self.page

    def time(self):
        return NOW + self.moved

    def pause(self, minutes=60):
        ai_pause.start(self.data, "in_use", "", minutes, self.time())

    def back(self):
        ai_pause.end(self.data, self.time())

    def until(self, true):
        end = time.monotonic() + 10
        while not (found := true()):
            self.assertLess(time.monotonic(), end)
            time.sleep(0.01)
        return found


class KeyJobTest(Moving, ApiTest):
    def job(self, r):
        return self.ask(f"/api/v1/jobs/{r.json['id']}").json

    def waits(self, r):
        return self.until(lambda: (j := self.job(r))["waiting_for_ai"] and j)

    def test_cut_off_between_two_recipes_and_goes_on(self):
        ask = self.start(TEST, PAUSE)
        self.ai.replies = [json.dumps(GOOD)] * 3
        count = hook(self, lambda n: (self.pause(), cut()) if n == 2 else None)
        r = ask("/api/v1/tests", {"kind": "cleanup", "recipes": ["cake", "bread", "pie"], "level": "light"})
        job = self.waits(r)
        self.assertEqual((job["state"], job["done"], job["finished"], [x["recipe"] for x in job["results"]]), ("running", 1, None, ["cake"]))
        self.assertFalse(ask("/api/v1/status").json["job_running"])
        self.assertEqual(self.done(ask("/api/v1/tests", {"kind": "parse", "recipes": ["pie"]}))["state"], "done")  # it blocks nothing
        with file_lock(self.data / "anything.json", timeout=0.1):
            pass
        self.assertEqual(count[0], 2)
        ask("/api/v1/ai", {"state": "back"})
        job = self.done(r)
        self.assertEqual((job["state"], job["waiting_for_ai"], [x["recipe"] for x in job["results"]]), ("done", False, ["cake", "bread", "pie"]))
        self.assertEqual((count[0], job["level"]), (4, "light"))  # only bread was asked again
        self.assertEqual(self.page.keys.find(self.text).asked, 4)  # 3 and the one for parse: not counted twice

    def test_a_new_one_during_a_pause_only_with_wait(self):
        ask = self.start(TEST, SUGGEST, PAUSE)
        self.pause()
        body = {"recipe": "cake", "what": "steps"}
        for more in ({}, {"wait": False}):
            r = ask("/api/v1/suggest", {**body, **more})
            self.assertEqual((r.status_code, r.json["error"], r.headers["Retry-After"]), (409, "ai_paused", "60"))
        for wrong in ("yes", 1, None):
            self.assertEqual(ask("/api/v1/suggest", {**body, "wait": wrong}).json["error"], "bad_request")
        self.ai.replies = [json.dumps(GOOD)] * 9
        rs = [ask("/api/v1/suggest", {**body, "wait": True}), ask("/api/v1/tests", {"kind": "cleanup", "recipes": ["bread"], "wait": True})]
        self.assertEqual([(r.status_code, r.json["waiting_for_ai"], r.json["state"]) for r in rs], [(202, True, "running")] * 2)
        rs += [ask("/api/v1/suggest", {**body, "wait": True}) for _ in range(api.MAX_WAITING - 2)]
        self.assertEqual(ask("/api/v1/suggest", {**body, "wait": True}).json["error"], "busy")
        self.assertEqual(self.ai.requests, [])
        self.assertEqual(self.done(ask("/api/v1/tests", {"kind": "parse", "recipes": ["bread"]}))["state"], "done")  # needs no AI: not held up
        self.back()
        self.assertEqual({self.done(r)["state"] for r in rs}, {"done"})
        self.assertEqual((self.ai.max_parallel, self.page.keys.find(self.text).asked), (1, api.MAX_WAITING + 1))
        self.assertEqual([i.title for i in list_waiting(self.data)], ["Clearer steps for Cake"])
        self.assertEqual(self.writes(), [])

    def test_a_recipe_edited_meanwhile_is_read_again(self):
        ask = self.start(SUGGEST)
        self.ai.replies = [json.dumps(GOOD)]
        hook(self, lambda n: (self.pause(), cut()) if n == 1 else None)
        r = ask("/api/v1/suggest", {"recipe": "cake", "what": "steps"})
        self.waits(r)
        recipe = self.fake.recipes["cake"]
        recipe["recipeInstructions"][2]["text"] = "Preheat nothing, grease the tin first."
        recipe["updatedAt"] = "2026-12-28T09:09:09Z"
        self.back()
        self.done(r)
        self.assertIn("grease the tin first", json.dumps(self.ai.requests[-1]["body"]))

    def test_the_pause_runs_out(self):
        ask = self.start(SUGGEST)
        self.pause(minutes=10)
        self.ai.replies = [json.dumps(GOOD)]
        r = ask("/api/v1/suggest", {"recipe": "cake", "what": "steps", "wait": True})
        time.sleep(0.1)
        self.assertTrue(self.job(r)["waiting_for_ai"])
        self.moved = timedelta(minutes=11)
        self.assertEqual(self.done(r)["state"], "done")

    def test_the_longest_wait(self):
        ask = self.start(SUGGEST)
        self.pause(minutes=1440)
        r = ask("/api/v1/suggest", {"recipe": "cake", "what": "steps", "wait": True})
        time.sleep(0.1)
        self.assertTrue(self.job(r)["waiting_for_ai"])
        self.clock.now += LONGEST_WAIT
        job = self.done(r)
        self.assertEqual((job["state"], self.ai.requests), ("failed", []))
        self.assertIn("paused for 12 hours", job["problem"])

    def test_stopped_or_not_allowed_any_more(self):
        for how in ("stop", "remove", "switch off"):
            with self.subTest(how):
                ask = self.start() if how == "stop" else self.ask
                key, text = self.page.keys.make(how, [SUGGEST], False)
                self.pause()
                r = ask("/api/v1/suggest", {"recipe": "cake", "what": "steps", "wait": True}, key=text)
                if how == "stop":
                    ask(f"/api/v1/jobs/{r.json['id']}/stop", post=True, key=text)
                elif how == "remove":
                    self.page.keys.remove(key.id)
                else:
                    self.page.keys.save(key.id, how, [TEST], False, self.page.keys.load()[key.id].mark)
                job = self.until(lambda: next((j for j in self.page.key_jobs.of(key.id) if j.state != "running"), None))
                self.assertEqual((job.state, job.waits, self.ai.requests), ("stopped", "", []))

    def test_the_ai_switched_off_or_another_mealie_meanwhile(self):
        ask = self.start(SUGGEST)
        self.pause()
        r = ask("/api/v1/suggest", {"recipe": "cake", "what": "steps", "wait": True})
        with mock.patch.object(server, "fresh_mark", return_value="other"):
            self.assertIn("another Mealie", self.done(r)["problem"])
        r = ask("/api/v1/suggest", {"recipe": "cake", "what": "steps", "wait": True})
        off = dataclasses.replace(self.page.config(), ai_base_url="")
        with mock.patch.object(self.page, "config", return_value=off):
            job = self.until(lambda: next((j for j in self.page.key_jobs.of(self.key.id) if j.id == r.json["id"] and j.state != "running"), None))
        self.assertIn("switched off", job.error)

    def test_busy_and_can(self):
        ask = self.start(PAUSE)
        answers = [ask("/api/v1/ai", {"state": s}).json for s in ("paused", "alive", "failed", "back")]
        self.assertEqual([(a["busy"], a["can"]) for a in answers], [(False, ["failed", "alive", "again_within", "busy", "wait"])] * 4)
        with ai._ONE_AT_A_TIME:
            self.assertTrue(ask("/api/v1/ai", {"state": "paused"}).json["busy"])
            self.assertTrue(ask("/api/v1/status").json["ai_busy"])
        status = ask("/api/v1/status").json
        self.assertEqual((status["ai_busy"], status["ai_can"]), (False, answers[0]["can"]))
        self.assertEqual(ask("/api/v1/ai", {"state": "paused", "wait": True}).json["error"], "bad_request")  # unknown there, as before

    def test_the_service_stops_at_once_while_a_job_waits(self):
        ask = self.start(SUGGEST)
        self.pause()
        web = WebServer(self.page, 0, "127.0.0.1")
        ask("/api/v1/suggest", {"recipe": "cake", "what": "steps", "wait": True})
        thread = [t for t in threading.enumerate() if t.name == "key-suggest"][-1]
        self.assertTrue(thread.daemon)  # so the end of the process does not wait for it
        start = time.monotonic()
        web.stop()
        self.assertLess(time.monotonic() - start, 3)


class PageTest(Moving, RecipeWeb):
    def press(self, b, kind="steps", path=""):
        return b.post(path or self.path, {"kind": kind}, page="/waiting")

    def ended(self, b, path=""):
        self.until(lambda: not self.page.jobs.busy() and not self.page.jobs.waiting())
        return html.unescape(b.get(path or self.path).text)

    def test_a_button_waits_says_so_and_goes_on(self):
        b = self.start()
        other = self.recipe("Bread")
        self.pause()
        self.press(b)
        self.press(b, path=f"/recipe/{other['id']}")  # two of them wait
        self.assertEqual(self.page.jobs.waiting(), 2)
        page = html.unescape(b.get(self.path).text)
        for words in ("Waiting for the AI", "The AI is paused: its computer is being used for something else. Companion goes on by itself after that.",
                      'content="30"', 'value="stop"'):
            self.assertIn(words, page)
        self.press(b)
        self.assertIn("waits for the AI already", b.get(self.path).text)
        self.ai.replies = [json.dumps(GOOD)] * 2
        self.back()
        self.assertIn("a suggestion waits for your OK", self.ended(b))
        self.assertEqual((len(self.ai.requests), len(list_waiting(self.data)), self.writes()), (2, 2, 0))

    def test_stop_while_it_waits(self):
        b = self.start()
        self.pause()
        self.press(b)
        b.post(self.path, {"do": "stop"})
        self.assertIn("Stopped, as you asked", self.ended(b))
        self.back()
        self.assertEqual(self.ai.requests, [])

    def test_home_says_what_waits(self):
        b = self.start(CLEANUP="true")
        (self.data / "status.json").write_text(json.dumps({"lastGoodCycle": NOW.isoformat(), "lastCycle": {"at": NOW.isoformat()}, "staleSeconds": 1800, "problems": [],
                                                           "ai": {"stage": "on", "answering": True}, "background": {"waits": [{"step": "ai", "count": 3, "names": []}]}}))
        self.pause()
        self.press(b)
        self.assertIn("Companion goes on by itself after that. Until then 3 recipes and 1 started job wait.", b.get("/").text)

    def test_someone_who_may_not_do_it_any_more(self):
        self.start()
        robin = self.signed_in("robin")
        who = next(uid for uid, p in self.page.people.load()["people"].items() if p["username"] == "robin")

        def allow(*can):
            self.page.people.save_person(who, NO_ACCESS, {p: p in can for p in PERMISSIONS}, person_mark(self.page.people.load(), who))
        allow(SEE, APPROVE)
        self.pause()
        self.press(robin)
        time.sleep(0.1)
        self.assertEqual(self.page.jobs.waiting(), 1)
        allow(SEE)
        self.until(lambda: not self.page.jobs.waiting())
        self.assertIn("may not do it any more", self.page.jobs.of("recipe").error)
        self.assertEqual(self.ai.requests, [])

    def test_suggest_again_on_the_waiting_page(self):
        b = self.start()
        self.ask(b, "steps", json.dumps(GOOD))
        self.pause()
        b.post("/waiting", {"do": "again", "id": f"steps:{self.r['id']}"})
        self.assertIn("waits for the AI.", b.get("/waiting").text)
        b.post("/waiting", {"do": "stop-again"})
        self.assertIn("Stopped, as you asked", self.ended(b, "/waiting"))
        self.assertEqual(len(list_waiting(self.data)), 1)  # the old one stays

    def test_suggest_again_after_someone_decided(self):
        b = self.start()
        self.ask(b, "steps", json.dumps(GOOD))
        asked = len(self.ai.requests)
        self.pause()
        b.post("/waiting", {"do": "again", "id": f"steps:{self.r['id']}"})
        SuggestionStore(self.data).remove(self.r["id"])
        self.until(lambda: not self.page.jobs.waiting())
        self.assertIn("decided or replaced in the meantime", self.page.jobs.of("again").error)
        self.back()
        self.assertEqual((len(self.ai.requests), list_waiting(self.data)), (asked, []))

    def test_two_that_wait_are_both_shown_and_can_be_stopped(self):
        b = self.start()
        self.pause()
        hold = threading.Event()
        self.addCleanup(hold.set)
        for n in ("one", "two"):
            self.assertTrue(self.page.jobs.start("again", lambda job: self.until(lambda: job.about.get("stop") or hold.is_set()), waits="The AI is paused", id=f"steps:{n}", name=f"Soup {n}"))
        text = b.get("/waiting").text
        self.assertEqual([f"Soup {n} waits for the AI." in text for n in ("one", "two")], [True, True])
        b.post("/waiting", {"do": "stop-again", "id": "steps:one"})
        self.until(lambda: self.page.jobs.waiting() == 1)
        text = b.get("/waiting").text
        self.assertEqual([f"Soup {n} waits for the AI." in text for n in ("one", "two")], [False, True])

    def test_home_also_when_nothing_is_asked_by_itself(self):
        b = self.start(CLEANUP="true")
        (self.data / "status.json").write_text(json.dumps({"lastGoodCycle": NOW.isoformat(), "lastCycle": {"at": NOW.isoformat()}, "staleSeconds": 1800, "problems": [],
                                                           "ai": {"stage": "off"}}))
        self.pause()
        self.press(b)
        self.assertIn("Companion goes on by itself after that. Until then 1 started job waits.", b.get("/").text)

    def test_a_batch_goes_on_with_the_recipe_that_was_cut_off(self):
        b = self.start()
        self.recipe("Second"), self.recipe("Third")
        self.ai.replies = ['{"no": 1}'] + [answer(GOOD_EASY)] * 2  # the first one gets no usable version
        count = hook(self, lambda n: (self.pause(), cut()) if n == 2 else None)
        b.post("/easy", {"do": "older"})
        self.until(self.page.jobs.waiting)
        self.assertIn("1 of 3 recipes done", b.get("/easy").text)
        self.back()
        page = self.ended(b, "/easy")
        self.assertIn("2 versions wait for your OK.", page)
        self.assertEqual((count[0], page.count("did not pass the checks")), (4, 1))

    def test_a_batch_that_is_stopped_while_it_waits_says_what_was_done(self):
        b = self.start()
        self.recipe("Second")
        self.ai.replies = [answer(GOOD_EASY)] * 2
        hook(self, lambda n: (self.pause(), cut()) if n == 2 else None)
        b.post("/easy", {"do": "older"})
        self.until(self.page.jobs.waiting)
        b.post("/easy", {"do": "stop"})
        self.assertIn("1 version waits for your OK. Stopped, as you asked.", self.ended(b, "/easy"))

    def test_trying_a_tag_and_sorting(self):
        b = self.start()
        self.recipe("Second")
        self.fake.add_tag("Drinks")
        self.ai.replies = [json.dumps(reply(["Dessert"], ["Easy"]))] * 2
        count = hook(self, lambda n: (self.pause(), cut()) if n in (2, 4) else None)
        self.page.try_tag(self.page.config(), {"name": "Roast", "meaning": "meat", "mode": "auto"}, True)
        self.until(self.page.jobs.waiting)
        self.back()
        self.assertIn("of 2 recipes would get it", self.ended(b, "/tags/custom"))
        self.assertEqual(count[0], 3)
        self.ai.replies = [json.dumps({"tags": [{"name": "Drinks", "action": "keep", "into": "", "why": "fits"}]})]
        self.page.sort_tags(self.page.config())
        self.until(self.page.jobs.waiting)
        self.back()
        self.assertIn("Please check this list", self.ended(b, "/tags/existing"))


if __name__ == "__main__":
    unittest.main()
