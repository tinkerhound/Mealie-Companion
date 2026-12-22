"""A program of the owner's own says that the AI is paused or back (#4): the file, and what the service does."""

import io
import json
import unittest
from datetime import timedelta
from pathlib import Path
from unittest import mock

from companion import ai_pause
from companion.ai import AiClient
from companion.commands import status
from companion.my_notify import AI as AI_EVENT
from tests import test_loop_ai
from tests.test_loop_ai import BACK_TITLE, GOOD, WAIT_TITLE


class PauseTest(test_loop_ai.AiStageTest):
    def pause(self, reason="in_use", minutes=15, note="Backup"):
        return ai_pause.start(self.data, reason, note, minutes, self.clock())

    def back(self):
        return ai_pause.end(self.data, self.clock())

    def setUp(self):
        super().setUp()
        self.looks = 0  # the fake AI does not record who only asks for its models

        def check(client, real=AiClient.check):
            self.looks += 1
            return real(client)

        spy = mock.patch.object(AiClient, "check", check)
        spy.start(), self.addCleanup(spy.stop)

    def checks(self):
        return self.looks

    # --- the file ---

    def test_start_renew_end(self):
        now = self.clock()
        self.assertIsNone(ai_pause.current(self.data, now))
        first, new = self.pause()
        self.assertTrue(new)
        self.clock.advance(600)
        again, new = self.pause("", note="")
        self.assertEqual((new, again.since, again.why), (False, first.since, ""))
        self.assertEqual(again.until, self.clock() + timedelta(minutes=15))
        self.clock.advance(899)
        self.assertIsNotNone(ai_pause.current(self.data, self.clock()))
        self.clock.advance(1)
        self.assertIsNone(ai_pause.current(self.data, self.clock()))  # by itself
        self.pause()
        self.assertEqual((self.back(), self.back()), (True, False))
        self.assertIsNone(ai_pause.current(self.data, self.clock()))

    def test_damaged_file_or_a_changed_clock_is_no_pause(self):
        now = self.clock()
        self.pause()
        self.assertIsNone(ai_pause.current(self.data, now - timedelta(days=1)))
        good = json.loads((self.data / ai_pause.PAUSE_FILE).read_text())
        for text in ("{", "[]", "null", "{}", json.dumps({**good, "until": 5}), json.dumps({**good, "until": None}), json.dumps({**good, "note": 5}), json.dumps({**good, "reason": []}),
                     json.dumps({**good, "until": "2026-12-22T10:00:00"})):
            (self.data / ai_pause.PAUSE_FILE).write_text(text)
            self.assertIsNone(ai_pause.read(self.data), text)
        self.assertTrue(self.pause()[1])  # and the next one works again

    def test_note_is_one_short_line(self):
        self.assertEqual(ai_pause.clean_note(" a\n\tb\x00\u202e  c "), "a b c")
        self.assertEqual(len(ai_pause.clean_note("x" * 500)), ai_pause.MAX_NOTE)

    def test_why_in_words(self):
        for reason, note, words in (("", "", ""), ("overloaded", "", "it has too much to do"), ("", "Own words", "“Own words”"),
                                    ("updating", "v2", "it is being updated (“v2”)")):
            self.pause(reason, note=note)
            self.assertEqual(ai_pause.read(self.data).why, words)
        data = json.loads((self.data / ai_pause.PAUSE_FILE).read_text())  # a reason from a newer version: still a pause
        (self.data / ai_pause.PAUSE_FILE).write_text(json.dumps({**data, "reason": "new_one"}))
        self.assertEqual(ai_pause.current(self.data, self.clock()).why, "“v2”")

    def test_readme_lists_every_reason(self):
        readme = (Path(__file__).parents[1] / "README.md").read_text(encoding="utf-8")
        for reason, words in ai_pause.REASONS.items():
            self.assertIn(f"| `{reason}` | {words} |", readme)

    # --- the service ---

    def test_paused_asks_nothing_and_says_nothing_then_back_tries_at_once(self):
        comp = self.companion()
        recipe = self.new_recipe(comp)
        self.pause(minutes=120)
        self.ai.down = True
        comp.cycle()
        self.assertIn("mealieCompanionParse", self.fake.recipes[recipe["slug"]]["extras"])  # parsed anyway
        self.later(comp, 60)
        self.assertEqual((self.chats(), self.checks(), self.notes.sent), (0, 0, []))
        self.assertEqual(self.status()["ai"]["waiting"], 1)
        self.assertTrue(self.status()["healthy"])
        self.ai.down = False
        self.ai.replies.append(json.dumps(GOOD))
        self.back()
        self.later(comp, 0)
        self.assertEqual((self.chats(), len(self.suggestion_files()), self.notes.sent), (1, 1, []))

    def test_the_ai_stopped_before_the_program_said_so(self):
        self.ai.down = True
        comp = self.companion()
        self.new_recipe(comp)
        comp.cycle()
        self.assertEqual(self.chats(), 1)
        self.pause(minutes=60)
        self.later(comp, 40)
        self.assertEqual((self.chats(), self.notes.sent), (1, []))
        self.ai.down = False
        self.ai.replies.append(json.dumps(GOOD))
        self.back()
        self.later(comp, 0)  # not after the 10 minutes between two tries
        self.assertEqual((self.chats(), self.notes.sent), (2, []))
        self.assertTrue(self.status()["ai"]["answering"])

    def test_a_forgotten_pause_ends_and_the_ai_is_tried(self):
        comp = self.companion()
        self.new_recipe(comp)
        self.pause()
        comp.cycle()
        self.ai.replies.append(json.dumps(GOOD))
        self.later(comp, 14)
        self.assertEqual(self.chats(), 0)
        self.later(comp, 1)
        self.assertEqual((self.chats(), len(self.suggestion_files())), (1, 1))

    def test_after_a_pause_the_ai_gets_time_then_the_alert_comes(self):
        self.ai.down = True
        comp = self.companion()
        self.new_recipe(comp)
        self.pause(minutes=120)
        comp.cycle()
        self.later(comp, 100)
        self.back()
        for _ in range(5):  # a program that keeps saying "back" can't keep the alert away
            self.later(comp, 5)
            self.back()
        self.assertEqual(self.notes.sent, [])
        self.later(comp, 6)
        self.assertEqual(self.notes.titles(), [WAIT_TITLE])
        self.pause()
        self.later(comp, 1)
        self.assertEqual(self.notes.titles(), [WAIT_TITLE])  # a pause is not "back"
        self.ai.down = False
        self.ai.replies.append(json.dumps(GOOD))
        self.back()
        self.later(comp, 1)
        self.assertEqual(self.notes.titles(), [WAIT_TITLE, BACK_TITLE])

    def test_back_without_a_waiting_recipe_asks_if_it_is_there(self):
        self.ai.down = True
        comp = self.companion(ai_unavailable="continue", ai_catch_up=False)
        self.new_recipe(comp)
        comp.cycle()
        self.assertEqual((self.status()["ai"]["waiting"], self.status()["ai"]["answering"]), (0, False))
        self.ai.down = False
        self.back()
        self.later(comp, 0)
        self.assertEqual((self.checks(), self.status()["ai"]["answering"]), (1, True))
        self.later(comp, 5)
        self.assertEqual(self.checks(), 1)  # once for each "back"

    def test_back_but_it_is_not(self):
        comp = self.companion()
        comp.cycle()
        self.ai.__exit__()
        self.back()
        self.later(comp, 1)
        self.assertFalse(self.status()["ai"]["answering"])
        self.assertTrue(self.status()["healthy"])
        self.ai.__exit__ = lambda *a: None

    def test_restart_keeps_the_pause_and_forgets_an_old_one(self):
        self.new_recipe(self.companion())
        self.pause()
        comp = self.companion()
        self.later(comp, 1)
        self.later(comp, 1)
        self.assertEqual((self.chats(), self.checks()), (0, 0))
        self.clock.advance(3600)
        comp = self.companion()
        self.ai.replies.append(json.dumps(GOOD))
        comp.cycle()
        self.later(comp, 1)
        self.assertEqual((self.chats(), self.checks()), (1, 0))

    def test_waiting_ends_as_the_settings_say(self):
        comp = self.companion(ai_wait_hours=1)
        self.new_recipe(comp)
        self.pause(minutes=180)
        comp.cycle()
        self.later(comp, 61)
        self.assertEqual((self.status()["ai"]["waiting"], self.status()["ai"]["catchUp"], self.chats()), (0, 1, 0))
        self.ai.replies.append(json.dumps(GOOD))
        self.back()
        self.later(comp, 0)
        self.assertEqual((self.status()["ai"]["catchUp"], self.chats()), (0, 1))

    def test_own_messages_do_not_say_it_is_back_during_a_pause(self):
        self.ai.down = True
        comp = self.companion()
        self.new_recipe(comp)
        comp.cycle()
        self.later(comp, 31)
        seen = []
        comp.people.check = lambda config, problems, due, unsure, total: seen.append((AI_EVENT in problems, AI_EVENT in unsure))
        self.later(comp, 1)
        self.pause()
        self.later(comp, 1)
        self.assertEqual((seen[0][0], seen[1]), (True, (False, True)))

    def test_status_and_summary_say_it(self):
        from companion.store import utc_now
        comp = self.companion()
        comp.cycle()
        self.pause()
        self.assertIn("AI: paused by a program: its computer is being used for something else (“Backup”) (0 recipes waiting).", comp._summary_message()[1])
        ai_pause.start(self.data, "overloaded", "", 15, utc_now())  # the command uses the real clock
        out = io.StringIO()
        status(self.config, out, client=comp.client, ai=comp.ai)
        self.assertIn("AI stage:   paused by a program: it has too much to do; waiting 0", out.getvalue())


for name in dir(test_loop_ai.AiStageTest):  # only the helpers of AiStageTest
    if name.startswith("test_") and name not in vars(PauseTest):
        setattr(PauseTest, name, None)
del name

if __name__ == "__main__":
    unittest.main()
