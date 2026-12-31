"""The loop's AI stage (CLEANUP=true): suggestions, and what happens while the AI is down (#4)."""

import dataclasses
import json
import tempfile
import unittest
from datetime import timedelta
from pathlib import Path

from companion.ai import AiClient
from companion import tagging
from companion.cleanup_feature import SuggestionStore, apply_suggestion, suggest
from companion.config import Config
from companion.health import read_status
from companion.loop import Companion
from companion.mealie import MealieClient
from companion.state import State
from companion.store import SnapshotStore, utc_now
from companion.web.home import _left_over
from companion.writer import undo
from tests.fake_ai import FakeAI
from tests.fake_mealie import TOKEN, FakeMealie
from tests.test_loop import Clock, Recorder

STEPS = ["mix butter and sugar good until creamy",
         "add the flour then bake 12 minutes at 350°F",
         "Preheat nothing, grease the pan first."]
GOOD = {"steps": [{"text": "Grease the pan.", "from": [3]},
                  {"text": "Mix the butter and sugar until creamy.", "from": [1]},
                  {"text": "Add the flour. Bake at 350°F for 12 minutes.", "from": [2]}],
        "additions": []}
WAIT_TITLE = "Mealie Companion: recipes wait for the AI"
BACK_TITLE = "Mealie Companion: AI is back"


class Ticking(Clock):
    def __call__(self):
        self.advance(0.001)
        return super().__call__()


class AiStageTest(unittest.TestCase):
    def setUp(self):
        self.fake = FakeMealie().start()
        self.addCleanup(self.fake.stop)
        self.ai = FakeAI().__enter__()
        self.addCleanup(self.ai.__exit__)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.data = Path(tmp.name)
        self.clock = Clock()
        self.notes = Recorder()
        self.fake.add_unit("cup", "cups", standard=(1, "cup"))
        for food in ("flour", "sugar", "butter"):
            self.fake.add_food(food)
        self.config = Config(dry_run=False, mealie_url=self.fake.url, token=TOKEN, data_dir=self.data, settle_seconds=0,
                             stale_seconds=1800, poll_seconds=120, cleanup=True, ai_base_url=self.ai.url,
                             ai_model="fake-model")

    def companion(self, **changes):
        config = dataclasses.replace(self.config, **changes)
        client = MealieClient(self.fake.url, TOKEN, timeout=2, retries=0, sleep=lambda s: None)
        ai = AiClient(config.ai_base_url, config.ai_model, timeout=2)
        return Companion(config, client, notifier=self.notes, now=self.clock, ai=ai)

    def new_recipe(self, comp, name="Butter Cake"):
        """A recipe made after the first cycle (so after the cutoff)."""
        comp.cycle()
        return self.fake.add_recipe(name, ["1 cup butter", "1 cup sugar", "2 cups flour"], steps=STEPS)

    def status(self):
        return read_status(self.data / "status.json")

    def state(self):
        return json.loads((self.data / "state.json").read_text())

    def suggestion_files(self):
        return sorted((self.data / "suggestions").glob("*.json"))

    def chats(self):
        return sum(1 for r in self.ai.requests if r["path"] == "/v1/chat/completions")

    def later(self, comp, minutes):
        self.clock.advance(minutes * 60)
        return comp.cycle()

    # --- AI up ----------------------------------------------------------------------------

    def test_parsed_recipe_gets_a_suggestion_and_nothing_else_changes(self):
        comp = self.companion()
        recipe = self.new_recipe(comp)
        self.ai.replies.append(json.dumps(GOOD))
        comp.cycle()
        self.assertEqual(len(self.suggestion_files()), 1)
        steps = [s["text"] for s in self.fake.recipes[recipe["slug"]]["recipeInstructions"]]
        self.assertEqual(steps, STEPS)  # suggest never writes
        status = self.status()
        self.assertEqual(status["suggestionsWaiting"], 1)
        self.assertEqual(status["ai"]["waiting"], 0)
        self.assertTrue(status["ai"]["answering"])
        self.assertTrue(status["healthy"])
        comp.cycle()
        self.assertEqual(self.chats(), 1)  # not asked twice
        self.assertEqual(self.notes.sent, [])

    def test_no_part_of_the_key_in_the_status_or_a_message(self):
        """The server repeats it, just where a long answer is cut."""
        key = "sk-proj-Zq7WmT4vXb9LcR2dHs8JfK1nPg6YaUe3Qo5iBtMx0wVzNhC"
        comp = self.companion()
        comp.ai = AiClient(self.ai.url, "fake-model", key, timeout=2)
        self.new_recipe(comp)
        self.ai.replies += [(401, {"error": {"message": "x" * 248 + " " + key}})] * 9
        with self.assertLogs("companion", "INFO") as logs:
            comp.cycle()
            self.later(comp, 31)
            self.later(comp, 31)
        self.assertIn(WAIT_TITLE, [title for title, _, _ in self.notes.sent])
        said = str(self.notes.sent) + str(logs.output) + "".join(p.read_text() for p in self.data.glob("*.json*"))
        self.assertIn("xxxx", said)
        for i in range(len(key) - 5):
            self.assertNotIn(key[i:i + 6], said)

    def test_suggestion_message_at_review_level(self):
        comp = self.companion(notify_level="review")
        self.new_recipe(comp)
        self.ai.replies.append(json.dumps(GOOD))
        comp.cycle()
        messages = [m for _, m, _ in self.notes.sent]
        self.assertEqual(len(messages), 1)
        self.assertIn("Clean-up suggestion waiting: Butter Cake (see it with: show butter-cake)", messages[0])

    def test_cleanup_off_never_asks_the_ai(self):
        comp = self.companion(cleanup=False)
        self.new_recipe(comp)
        comp.cycle()
        comp.cycle()
        self.assertEqual(self.ai.requests, [])
        self.assertEqual(self.status()["ai"], {"stage": "off"})

    def test_dry_run_still_suggests_by_default(self):
        comp = self.companion(dry_run=True)
        recipe = self.new_recipe(comp)
        self.ai.replies.append(json.dumps(GOOD))
        comp.cycle()
        self.assertEqual(len(self.suggestion_files()), 1)
        self.assertNotIn("mealieCompanionParse", self.fake.recipes[recipe["slug"]]["extras"])
        self.assertEqual(self.fake.count("PATCH"), 0)

    def test_dry_run_can_skip_the_ai(self):
        comp = self.companion(dry_run=True, ai_during_dry_run=False)
        self.new_recipe(comp)
        comp.cycle()
        comp.cycle()
        self.assertEqual(self.ai.requests, [])
        self.assertEqual(self.state()["aiWaiting"], {})
        self.assertTrue(self.status()["ai"]["stage"].startswith("paused"))

    def test_bad_reply_is_not_retried(self):
        comp = self.companion()
        self.new_recipe(comp)
        self.ai.replies.append("not json")
        comp.cycle()
        comp.cycle()
        self.assertEqual(self.chats(), 1)
        self.assertEqual(self.suggestion_files(), [])
        self.assertEqual(self.state()["aiWaiting"], {})
        [entry] = self.state()["aiFailed"].values()  # Home shows it
        self.assertIn("clearer steps: the AI reply is not JSON", entry["reason"])

    def test_home_says_how_to_ask_again(self):
        state = State.load(self.data)
        for n, (what, command) in enumerate((("clearer steps", "suggest"), ("step names", "names suggest"),
                                             ("tags", "tags suggest"), ("the easy version", "easy suggest"))):
            state.ai_failed(f"id{n}", name="Pie", slug="pie", updated_at="", reason=f"{what}: no", now=utc_now())
            [mine] = [x for x in _left_over(state)[1] if x["id"] == f"id{n}"]
            self.assertEqual(mine["again"], f"{command} pie")

    def test_unusable_answer_is_forgotten_when_the_recipe_is_edited(self):
        comp = self.companion()
        recipe = self.new_recipe(comp)
        self.ai.replies.append("not json")
        comp.cycle()
        self.ai.replies.append(json.dumps(GOOD))
        comp.client.patch_recipe(recipe["slug"], {"description": "edited"})
        comp.cycle()
        comp.cycle()
        self.assertEqual(self.state()["aiFailed"], {})
        self.assertEqual(len(self.suggestion_files()), 1)

    # --- from the dry run to real writing ---------------------------------------------------

    def saved(self):
        [path] = self.suggestion_files()
        return json.loads(path.read_text())

    def test_suggestion_of_the_dry_run_still_counts_after_the_real_parse(self):
        dry = self.companion(dry_run=True)
        recipe = self.new_recipe(dry)
        self.ai.replies.append(json.dumps(GOOD))
        dry.cycle()
        before = self.saved()
        live = self.companion()
        live.cycle()
        self.assertIn("mealieCompanionParse", self.fake.recipes[recipe["slug"]]["extras"])
        after = self.saved()
        self.assertNotEqual(after["basedOnUpdatedAt"], before["basedOnUpdatedAt"])
        self.assertEqual(after["basedOnUpdatedAt"], self.fake.recipes[recipe["slug"]]["updatedAt"])
        self.assertEqual(after["createdAt"], before["createdAt"])
        self.assertEqual(self.chats(), 1)  # the AI did not have to do it again
        result = apply_suggestion(live.client, live.store, live.suggestions, live.client.get_recipe(recipe["slug"]))
        self.assertEqual(len(result.recipe["recipeInstructions"]), len(GOOD["steps"]))

    def test_suggestion_goes_when_someone_edited_the_steps(self):
        comp = self.companion()
        recipe = self.new_recipe(comp)
        self.ai.replies.append(json.dumps(GOOD))
        comp.cycle()
        steps = self.fake.recipes[recipe["slug"]]["recipeInstructions"]
        comp.client.patch_recipe(recipe["slug"], {"recipeInstructions": [{**s, "text": s["text"] + " Slowly."} for s in steps]})
        self.ai.replies.append("not json")
        comp.cycle()
        comp.cycle()
        self.assertEqual((self.suggestion_files(), self.chats()), ([], 2))  # the AI looked again

    # --- AI down (#4) -----------------------------------------------------------------------

    def test_ai_down_parsing_goes_on_recipe_waits_alerts_once_then_back(self):
        self.ai.down = True
        comp = self.companion()
        recipe = self.new_recipe(comp)
        comp.cycle()
        self.assertIn("mealieCompanionParse", self.fake.recipes[recipe["slug"]]["extras"])  # parsed anyway
        status = self.status()
        self.assertTrue(status["healthy"], status["unhealthyReasons"])
        self.assertFalse(status["ai"]["answering"])
        self.assertEqual(status["ai"]["waiting"], 1)
        self.assertEqual(self.chats(), 1)

        self.later(comp, 5)  # before the retry time: the AI is not asked
        self.assertEqual(self.chats(), 1)
        self.later(comp, 26)  # waited 31 min: one alert
        self.assertEqual(self.notes.titles(), [WAIT_TITLE])
        self.later(comp, 60)
        self.assertEqual(self.notes.titles(), [WAIT_TITLE])  # not repeated
        self.assertTrue(self.status()["healthy"])

        self.ai.down = False
        self.ai.replies.append(json.dumps(GOOD))
        self.later(comp, 10)
        self.assertEqual(self.notes.titles(), [WAIT_TITLE, BACK_TITLE])
        self.assertEqual(len(self.suggestion_files()), 1)
        self.assertEqual(self.status()["ai"]["waiting"], 0)

    def test_status_command_shows_the_ai_stage(self):
        import io
        from companion.commands import status
        self.ai.down = True
        comp = self.companion()
        self.new_recipe(comp)
        comp.cycle()
        out = io.StringIO()
        client = MealieClient(self.fake.url, TOKEN, timeout=2, retries=0, sleep=lambda s: None)
        status(self.config, out, client=client, ai=AiClient(self.ai.url, "fake-model", timeout=2))
        text = out.getvalue()
        self.assertIn("AI stage:   NOT answering since", text)
        self.assertIn("waiting 1, catch-up 0", text)
        self.assertIn("Dry run:    no", text)

    def test_failed_ai_alert_is_sent_later(self):
        self.ai.down = True
        comp = self.companion()
        self.new_recipe(comp)
        comp.cycle()
        self.notes.fail = True
        self.later(comp, 31)
        self.assertEqual(self.notes.sent, [])
        self.notes.fail = False
        self.later(comp, 2)
        self.assertEqual(self.notes.titles(), [WAIT_TITLE])
        self.ai.down = False
        self.ai.replies.append(json.dumps(GOOD))
        self.notes.fail = True
        self.later(comp, 10)  # AI back, but the message fails
        self.assertEqual(self.notes.titles(), [WAIT_TITLE])
        self.assertTrue(self.state()["aiAlert"])  # still owed

    def test_short_ai_outage_sends_nothing(self):
        self.ai.down = True
        comp = self.companion()
        self.new_recipe(comp)
        comp.cycle()
        self.ai.down = False
        self.ai.replies.append(json.dumps(GOOD))
        self.later(comp, 11)
        self.assertEqual(self.notes.sent, [])
        self.assertEqual(len(self.suggestion_files()), 1)

    def test_waiting_survives_a_restart(self):
        self.ai.down = True
        comp = self.companion()
        self.new_recipe(comp)
        comp.cycle()
        self.assertEqual(len(self.state()["aiWaiting"]), 1)
        self.ai.down = False
        self.ai.replies.append(json.dumps(GOOD))
        comp2 = self.companion()  # restart: tries the AI at once
        comp2.cycle()
        self.assertEqual(len(self.suggestion_files()), 1)
        self.assertEqual(self.state()["aiWaiting"], {})

    def test_wait_then_continue_moves_to_catch_up_after_the_wait_hours(self):
        self.ai.down = True
        comp = self.companion(ai_wait_hours=6)
        self.new_recipe(comp)
        comp.cycle()
        self.later(comp, 5 * 60)
        self.assertEqual(len(self.state()["aiWaiting"]), 1)
        self.later(comp, 61)
        state = self.state()
        self.assertEqual(state["aiWaiting"], {})
        self.assertEqual(len(state["aiCatchUp"]), 1)
        self.ai.down = False
        self.ai.replies.append(json.dumps(GOOD))
        self.later(comp, 10)
        self.assertEqual(self.state()["aiCatchUp"], {})
        self.assertEqual(len(self.suggestion_files()), 1)

    def test_wait_mode_keeps_waiting(self):
        self.ai.down = True
        comp = self.companion(ai_unavailable="wait")
        self.new_recipe(comp)
        comp.cycle()
        self.later(comp, 24 * 60)
        self.assertEqual(len(self.state()["aiWaiting"]), 1)
        self.assertEqual(self.state()["aiCatchUp"], {})

    def test_continue_without_catch_up_drops_at_once_and_never_alerts(self):
        self.ai.down = True
        comp = self.companion(ai_unavailable="continue", ai_catch_up=False)
        self.new_recipe(comp)
        comp.cycle()
        state = self.state()
        self.assertEqual(state["aiWaiting"], {})
        self.assertEqual(state["aiCatchUp"], {})
        self.later(comp, 60)
        self.assertEqual(self.notes.sent, [])
        self.ai.down = False
        self.later(comp, 10)
        self.assertEqual(self.chats(), 1)  # only the first, failed try

    def test_continue_with_catch_up_waits_silently_for_the_ai(self):
        self.ai.down = True
        comp = self.companion(ai_unavailable="continue")
        self.new_recipe(comp)
        comp.cycle()
        self.assertEqual(len(self.state()["aiCatchUp"]), 1)
        self.later(comp, 60)
        self.assertEqual(self.notes.sent, [])


    # --- CLEANUP_AUTO: without asking, when there is nothing to check -----------------------

    def applied(self, reply, **changes):
        comp = self.companion(cleanup_auto=True, **changes)
        recipe = self.new_recipe(comp)
        self.ai.replies.append(json.dumps(reply))
        comp.cycle()
        return comp, self.fake.recipes[recipe["slug"]]

    def test_steps_are_put_on_and_can_be_undone(self):
        self.clock = Ticking()  # the parsing and the new steps are two changes, one after the other
        comp, recipe = self.applied(GOOD, notify_level="activity")
        self.assertEqual([s["text"] for s in recipe["recipeInstructions"]], [s["text"] for s in GOOD["steps"]])
        self.assertEqual(self.suggestion_files(), [])
        self.assertEqual((comp.totals["stepsApplied"], comp.totals["suggestions"]), (1, 0))
        self.assertTrue(any("Clearer steps put on Butter Cake" in m for _, m, _ in self.notes.sent))
        comp.cycle(), comp.cycle()
        self.assertEqual(self.chats(), 1)  # its own change is no reason to ask again
        undo(comp.client, comp.store, recipe["slug"])
        self.assertEqual([s["text"] for s in self.fake.recipes[recipe["slug"]]["recipeInstructions"]], STEPS)
        comp.cycle(), comp.cycle()
        self.assertEqual((self.chats(), self.suggestion_files()), (1, []))  # undone stays undone

    def test_a_tag_suggestion_and_steps_do_not_spoil_each_other(self):
        easy = self.fake.add_tag("Easy")
        client = MealieClient(self.fake.url, TOKEN, timeout=2, retries=0, sleep=lambda s: None)
        for first in ("steps", "tags"):
            with self.subTest(first):
                slug = self.fake.add_recipe(f"Cake {first}", ["1 cup butter"], steps=STEPS)["slug"]
                recipe, snaps = client.get_recipe(slug), SnapshotStore(self.data)
                steps, tags = SuggestionStore(self.data), tagging.TagSuggestionStore(self.data)
                self.ai.replies.append(json.dumps(GOOD))
                suggest(AiClient(self.ai.url, "m", timeout=2), steps, recipe)
                tagging.save_suggestion(tags, recipe, tagging.Picks(tags=[easy["name"]]), "m")
                order = [lambda: apply_suggestion(client, snaps, steps, client.get_recipe(slug), ai_tag="AI enhanced"),
                         lambda: tagging.apply_suggestion(client, snaps, tags, client.get_recipe(slug), ai_tag="AI enhanced")]
                for do in order if first == "steps" else order[::-1]:
                    do()
                after = client.get_recipe(slug)
                self.assertEqual({t["name"] for t in after["tags"]}, {"Easy", "AI enhanced"})
                self.assertEqual(len(after["recipeInstructions"]), 3)
                self.assertEqual(after["recipeInstructions"][0]["text"], "Grease the pan.")

    def test_something_to_check_waits(self):
        for what in ("addition", "unsaid", "warning"):
            with self.subTest(what):
                reply = json.loads(json.dumps(GOOD))
                if what == "addition":
                    reply["additions"] = ["a bowl"]
                elif what == "unsaid":
                    reply["steps"][2]["text"] = "Add the flour. Cover with foil. Bake at 350°F for 12 minutes."
                else:
                    reply["steps"][1]["text"] = "Mix 1 cup butter and the sugar until creamy."
                comp, recipe = self.applied(reply)
                self.assertEqual([s["text"] for s in recipe["recipeInstructions"]], STEPS)
                self.assertEqual(len(self.suggestion_files()), 1)
                self.doCleanups(), self.setUp()

    def test_nothing_is_applied_in_a_dry_run_or_when_switched_off(self):
        for changes in ({"dry_run": True}, {"cleanup_auto": False}):
            with self.subTest(changes):
                comp = self.companion(**{"cleanup_auto": True, **changes})
                recipe = self.new_recipe(comp)
                self.ai.replies.append(json.dumps(GOOD))
                comp.cycle()
                self.assertEqual([s["text"] for s in self.fake.recipes[recipe["slug"]]["recipeInstructions"]], STEPS)
                self.assertEqual(len(self.suggestion_files()), 1)
                self.doCleanups(), self.setUp()

    def test_the_level_decides_what_the_ai_is_asked(self):
        for level, words in (("light", "only the wording"), ("normal", "in a sensible order"), ("thorough", "split a long step")):
            with self.subTest(level):
                comp = self.companion(cleanup_level=level)
                self.new_recipe(comp)
                self.ai.replies.append(json.dumps(GOOD))
                comp.cycle()
                self.assertIn(words, self.ai.requests[-1]["body"]["messages"][0]["content"])
                # GOOD moves a step, which is too much for "light"
                self.assertEqual(len(self.suggestion_files()), 0 if level == "light" else 1)
                self.doCleanups(), self.setUp()


if __name__ == "__main__":
    unittest.main()
