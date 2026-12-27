""""Leave as is": nothing more is asked about a recipe until a person changes it in Mealie."""

import dataclasses
import io
import json
import tempfile
import unittest
from datetime import timedelta
from pathlib import Path
from unittest import mock

from companion import easy, easy_sync, step_names, titles
from companion import tagsettings as ts
from companion.ai import AiClient, AiUnavailable
from companion.as_is import FILE, AsIsStore, content
from companion.cleanup_feature import SuggestionStore, suggest
from companion.config import Config
from companion.loop import Companion
from companion.mealie import MealieClient
from companion.state import State
from companion.store import SnapshotStore, read_json, utc_now, write_json
from companion.tagging import TagSuggestionStore
from companion.waiting import TagQueue, list_waiting
from companion.web import easy_page
from companion.writer import apply_change, undo
from tests.fake_ai import FakeAI
from tests.fake_mealie import TOKEN, FakeMealie
from tests.test_loop import Clock
from tests.test_loop_ai import GOOD, STEPS


class AsIsTest(unittest.TestCase):
    def setUp(self):
        self.fake = FakeMealie().start()
        self.addCleanup(self.fake.stop)
        self.ai = FakeAI().__enter__()
        self.addCleanup(self.ai.__exit__)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.data, self.clock = Path(tmp.name), Clock()
        self.fake.add_unit("cup", "cups", standard=(1, "cup"))
        for food in ("flour", "sugar", "butter"):
            self.fake.add_food(food)
        self.config = Config(dry_run=False, mealie_url=self.fake.url, token=TOKEN, data_dir=self.data, settle_seconds=0,
                             stale_seconds=1800, poll_seconds=120, cleanup=True, ai_base_url=self.ai.url, ai_model="m")
        self.client = MealieClient(self.fake.url, TOKEN, timeout=2, retries=0, sleep=lambda s: None)
        self.store = AsIsStore(self.data)

    def companion(self, **changes):
        config = dataclasses.replace(self.config, **changes)
        return Companion(config, self.client, now=self.clock, ai=AiClient(config.ai_base_url, config.ai_model, timeout=2))

    def chats(self):
        return sum(1 for r in self.ai.requests if r["path"] == "/v1/chat/completions")

    def cycle(self, comp, seconds=60):
        self.clock.advance(seconds)
        return comp.cycle()

    def recipe(self, name="Butter Cake"):
        return self.fake.add_recipe(name, ["1 cup butter", "1 cup sugar", "2 cups flour"], steps=STEPS)

    def edit(self, slug, **changes):
        """As a person does in Mealie."""
        self.fake.recipes[slug].update(changes, updatedAt=self.fake.now())

    def live(self, r):
        return self.client.get_recipe(r["id"])

    def leave(self, r):
        self.store.leave(self.live(r), utc_now())
        self.store.put_away(r["id"])

    def waiting_steps(self, **changes):
        """The service made a suggestion for a new recipe, and someone leaves it as it is."""
        comp = self.companion(**changes)
        comp.cycle()
        r = self.recipe()
        self.ai.replies.append(json.dumps(GOOD))
        self.cycle(comp)
        self.assertEqual([i.kind for i in list_waiting(self.data)], ["steps"])
        self.leave(r)
        self.assertEqual(list_waiting(self.data), [])
        return comp, r, self.chats()

    # --- what counts as a change ---

    def test_what_counts_as_a_change(self):
        r = self.live(self.recipe())
        for key, value in {"rating": 5, "lastMade": "2026-12-20T00:00:00Z", "updatedAt": "2027-01-01T00:00:00Z", "image": "x",
                           "tags": [{"id": "t", "name": "Quick"}], "recipeCategory": [{"id": "c", "name": "Main"}],
                           "extras": {"mealieCompanionParse": "x"}, "nutrition": {"calories": "5"}, "tools": [{"id": "x"}]}.items():
            self.assertEqual(content({**r, key: value}), content(r), key)
        steps, lines = r["recipeInstructions"], r["recipeIngredient"]
        self.assertEqual(content({**r, "recipeInstructions": [{**s, "id": "new"} for s in steps]}), content(r))
        for key, value in {"name": "Pie", "description": "New", "totalTime": "1 h", "recipeServings": 9,
                           "notes": [{"title": "", "text": "Good"}], "recipeInstructions": steps[::-1],
                           "recipeYield": "2 loaves",
                           "recipeIngredient": [{**lines[0], "note": "2 cups butter"}, *lines[1:]]}.items():
            self.assertNotEqual(content({**r, key: value}), content(r), key)
        self.assertNotEqual(content({**r, "recipeInstructions": [{**steps[0], "durationSeconds": 900}, *steps[1:]]}), content(r))
        self.assertNotEqual(content({**r, "recipeIngredient": [{**lines[0], "referencedRecipe": {"id": "x"}}, *lines[1:]]}), content(r))

    def test_rating_it_does_not_end_it_and_an_edit_does(self):
        comp, r, asked = self.waiting_steps()
        self.edit(r["slug"], rating=5)
        self.cycle(comp), self.cycle(comp)
        self.assertEqual((self.chats(), list_waiting(self.data)), (asked, []))
        self.assertIn(r["id"], self.store.all())
        self.edit(r["slug"], description="With more butter")
        self.ai.replies.append(json.dumps(GOOD))
        self.cycle(comp), self.cycle(comp)
        self.assertEqual(self.chats(), asked + 1)
        self.assertEqual([i.kind for i in list_waiting(self.data)], ["steps"])
        self.assertEqual(self.store.all(), {})

    def test_a_copy_read_before_it_was_left_does_not_end_it(self):
        r = self.recipe()
        old = self.live(r)
        self.edit(r["slug"], description="New")
        self.leave(r)
        self.assertTrue(self.store.holds(old))
        self.assertIn(r["id"], self.store.all())

    # --- the service ---

    def test_no_stage_asks_or_writes_but_ingredients_are_read(self):
        comp = self.companion(ai_tags=True, step_names="all", easy=True, easy_for="new", title_remove_words="Cake",
                              title_apply="auto", measure_steps=True, cleanup_auto=True)
        comp.cycle()
        r = self.recipe()
        self.leave(r)
        before = self.live(r)
        self.cycle(comp), self.cycle(comp), self.cycle(comp)
        after = self.live(r)
        self.assertEqual(self.chats(), 0)
        self.assertEqual(list_waiting(self.data), [])
        self.assertEqual([s["text"] for s in after["recipeInstructions"]], STEPS)
        self.assertEqual((after["name"], after["tags"]), (before["name"], before["tags"]))
        self.assertIn("mealieCompanionParse", after["extras"])
        self.assertEqual(after["recipeIngredient"][0]["food"]["name"], "butter")
        self.assertTrue(self.store.holds(after))  # Companion's own write did not end it

    def test_measurements_are_written_without_it(self):
        """The counterpart of the test above: the same recipe, not left as it is, gets them."""
        comp = self.companion(cleanup=False, measure_steps=True)
        comp.cycle()
        r, other = self.recipe(), self.recipe("Other Cake")
        self.leave(r)
        self.cycle(comp), self.cycle(comp)
        self.assertIn("(175°C)", self.live(other)["recipeInstructions"][1]["text"])
        self.assertNotIn("(175°C)", self.live(r)["recipeInstructions"][1]["text"])

    def test_left_while_the_ai_is_busy_with_it(self):
        comp = self.companion()
        comp.cycle()
        r = self.recipe()
        self.ai.replies.append(json.dumps(GOOD))
        ask = comp.ai.ask

        def slow(*args, **more):
            answer = ask(*args, **more)
            self.leave(r)
            return answer
        comp.ai.ask = slow
        self.cycle(comp)
        self.assertEqual(self.chats(), 1)
        self.assertEqual(list_waiting(self.data), [])

    def test_ask_again(self):
        comp, r, asked = self.waiting_steps()
        self.assertTrue(comp.suggestions.was_rejected(r["id"], self.live(r)["updatedAt"]))
        self.assertEqual(self.store.ask_again(r["id"]), "Butter Cake")
        self.assertIsNone(self.store.ask_again(r["id"]))
        self.assertFalse(comp.suggestions.was_rejected(r["id"], self.live(r)["updatedAt"]))
        self.ai.replies.append(json.dumps(GOOD))
        self.cycle(comp), self.cycle(comp)
        self.assertEqual(self.chats(), asked + 1)
        self.assertEqual([i.kind for i in list_waiting(self.data)], ["steps"])

    # --- asked again, and the new idea is not used ---

    LOST = {**GOOD, "steps": [{**s, "text": s["text"].replace("12", "15")} for s in GOOD["steps"]]}

    def asked_again(self, *replies, **changes):
        comp, r, asked = self.waiting_steps(**changes)
        self.store.ask_again(r["id"])
        self.ai.replies += [x if isinstance(x, str) else json.dumps(x) for x in replies]
        self.cycle(comp)
        return comp, r, asked

    def said(self):
        return [x.get("said") for x in State.load(self.data).ai_failed_list]

    def test_a_refused_new_idea_is_said_once_and_not_asked_for_again(self):
        for dry in (True, False):
            with self.subTest(dry):
                self.setUp()
                comp, r, asked = self.asked_again(self.LOST, dry_run=dry)
                [said] = self.said()
                self.assertRegex(said["steps"], "asked again for clearer steps, but its new idea was not used, because Companion's checks found a mistake in it: .*15")
                before = self.fake.count("PATCH")
                self.cycle(comp), self.cycle(comp)
                self.assertEqual((self.chats(), self.said(), self.fake.count("PATCH")), (asked + 1, [said], before))
                again = self.companion(dry_run=dry)
                self.cycle(again)
                self.assertEqual((self.chats(), self.said()), (asked + 1, [said]))
                self.edit(r["slug"], name="Pie")  # changed by a person: over
                self.ai.replies.append(json.dumps(GOOD))
                self.cycle(again), self.cycle(again)
                self.assertEqual(self.said(), [])

    def test_no_new_idea_and_an_unusable_answer_are_said_too(self):
        same = {"steps": [{"text": t, "from": [n]} for n, t in enumerate(STEPS, 1)], "additions": []}
        self.asked_again(same)
        self.assertIn("has nothing new to suggest", self.said()[0]["steps"])
        self.setUp()
        self.asked_again("not json")
        self.assertIn("could not be used", self.said()[0]["steps"])

    def test_the_ai_is_away_first(self):
        comp, r, asked = self.waiting_steps()
        self.store.ask_again(r["id"])
        ask = comp.ai.ask
        comp.ai.ask = mock.Mock(side_effect=AiUnavailable("away"))
        self.cycle(comp)
        self.assertEqual(self.said(), [])
        self.assertTrue(State.load(self.data).was_asked_again(r["id"]))
        comp.ai.ask = ask
        self.ai.replies.append(json.dumps(self.LOST))
        self.cycle(comp, 3600)
        self.assertIn("was not used", self.said()[0]["steps"])
        self.assertFalse(State.load(self.data).was_asked_again(r["id"]))

    def test_a_refused_idea_that_nobody_asked_again_for_is_not_said(self):
        comp = self.companion()
        comp.cycle()
        self.recipe()
        self.ai.replies.append(json.dumps(self.LOST))
        self.cycle(comp)
        self.assertEqual((self.chats(), self.said()), (1, []))

    def test_what_is_said_stays_after_a_title_and_after_a_persons_ok(self):
        comp, r, asked = self.asked_again(self.LOST, title_remove_words="Cake", title_apply="auto")
        self.cycle(comp), self.cycle(comp), self.cycle(comp)
        self.assertEqual(self.live(r)["name"], "Butter")  # written after the AI's idea was refused
        [said] = self.said()
        for n, (feature, stays) in enumerate((("tags", 1), ("tidy", 1), ("cleanup", 0)), 5):  # as the web page does, beside the service
            apply_change(self.client, SnapshotStore(self.data), self.live(r), {"recipeServings": n}, feature=feature)
            self.ai.replies.append(json.dumps(self.LOST if stays else GOOD))  # the recipe has a new version: the AI looks once more
            self.cycle(comp), self.cycle(comp)
            self.assertEqual(self.said(), [said] * stays, feature)

    def test_what_is_said_goes_when_a_person_edits_between_two_writes(self):
        comp, r, asked = self.asked_again(self.LOST)
        self.edit(r["slug"], rating=4)
        apply_change(self.client, SnapshotStore(self.data), self.live(r), {"recipeServings": 5}, feature="tags")
        self.ai.replies.append(json.dumps(GOOD))
        self.cycle(comp), self.cycle(comp)
        self.assertEqual(self.said(), [])

    def test_what_is_said_stays_after_companions_own_write_and_goes_after_a_week(self):
        state, now = State.load(self.data), self.clock()
        state.ai_failed("x", name="Pie", slug="pie", updated_at="1", reason="clearer steps: no", now=now, said={"steps": "No."})
        state.ai_failed_follow("x", "2")
        state.keep_ai_failed({"x": "2"}, now + timedelta(days=6))
        self.assertEqual(len(state.ai_failed_list), 1)
        state.keep_ai_failed({"x": "2"}, now + timedelta(days=8))
        self.assertEqual(state.ai_failed_list, [])

    def test_an_earlier_rejection_stays_after_ask_again(self):
        r = self.recipe()
        store, titles_store = SuggestionStore(self.data), titles.TitleStore(self.data)
        saved = titles.suggestion(self.live(r), "Butter", utc_now())
        titles_store.save(saved), titles.reject(titles_store, r)
        self.leave(r)
        self.store.ask_again(r["id"])
        self.assertTrue(titles_store.was_rejected(r["id"], "Butter Cake"))
        self.assertFalse(store.was_rejected(r["id"], r["updatedAt"]))

    def test_undo_and_a_persons_own_question_still_work(self):
        comp, r, asked = self.waiting_steps()
        undo(self.client, SnapshotStore(self.data), r["slug"])  # the ingredients
        self.assertNotIn("food", {k for k, v in self.live(r)["recipeIngredient"][0].items() if v})
        self.assertTrue(self.store.holds(self.live(r)))
        self.ai.replies.append(json.dumps(GOOD))
        suggest(comp.ai, comp.suggestions, self.live(r))
        self.cycle(comp), self.cycle(comp)
        self.assertEqual([i.kind for i in list_waiting(self.data)], ["steps"])  # it stays until it is answered

    def test_dry_run(self):
        comp, r, asked = self.waiting_steps(dry_run=True)
        self.cycle(comp), self.cycle(comp)
        self.assertEqual((self.chats(), self.fake.count("PATCH")), (asked, 0))
        real = self.companion()  # the dry run goes off: the ingredients are read, nothing else
        self.cycle(real), self.cycle(real)
        self.assertEqual(self.chats(), asked)
        self.assertIn("mealieCompanionParse", self.live(r)["extras"])

    # --- all kinds, and the easy copy ---

    def test_puts_every_kind_away(self):
        r = self.recipe()
        live = self.live(r)
        base = {"recipeId": r["id"], "slug": r["slug"], "name": r["name"], "createdAt": "2026-12-13T12:00:00+00:00",
                "basedOnUpdatedAt": live["updatedAt"]}
        stores = SuggestionStore(self.data), step_names.NameSuggestionStore(self.data), titles.TitleStore(self.data), \
            TagSuggestionStore(self.data), easy.EasyStore(self.data)
        for store, more in zip(stores, ({"oldSteps": [], "newSteps": []}, {"names": {}, "sections": {}}, {"newName": "Cakes"},
                                        {"tags": ["Easy"], "categories": []}, {"basis": {}, "items": []})):
            store.save({**base, **more})
        TagQueue(self.data).want_name("Brunch", kind="tag", recipe_id=r["id"], recipe_name=r["name"])
        TagQueue(self.data).want_name("Picnic", kind="tag", recipe_id=r["id"], recipe_name=r["name"])
        TagQueue(self.data).want_name("Picnic", kind="tag", recipe_id="other", recipe_name="Other")
        self.leave(r)
        self.assertEqual([(i.kind, i.recipes) for i in list_waiting(self.data)], [("new-tag", ("Other",))])
        for store in stores:
            self.assertEqual(len(list((store.root / "log").glob("*-rejected.json"))), 1, store.root.name)
        self.assertEqual(len(self.store.all()[r["id"]]["put"]), 5)
        self.store.ask_again(r["id"])
        self.assertFalse(stores[3].was_rejected(r["id"]))

    def test_a_pair_is_not_compared_until_it_is_taken_back(self):
        self.ai.replies = []
        r = self.recipe("Pie")
        original = self.live(r)
        copy = self.live(self.recipe("Pie Easy"))
        base = easy_sync.first_baseline(original, copy, [{"text": s, "from": n, "kind": "action"} for n, s in enumerate(STEPS, 1)])
        easy.EasyStore(self.data).set_pair(r["id"], {"copyId": copy["id"], "sync": base, "names": ["Pie", "Pie Easy"]})
        comp = self.companion(easy=True, easy_sync="ask", cleanup=False)
        self.cycle(comp), self.cycle(comp)
        self.assertEqual(list_waiting(self.data), [])
        self.leave(r)
        self.edit(copy["slug"], recipeInstructions=[
            {**s, "text": s["text"].replace("350°F", "375°F")} for s in copy["recipeInstructions"]])
        self.cycle(comp), self.cycle(comp)
        reads = self.fake.count("GET", f"/api/recipes/{copy['id']}")
        self.cycle(comp), self.cycle(comp)
        self.assertEqual(self.fake.count("GET", f"/api/recipes/{copy['id']}"), reads)  # not read again and again
        self.assertEqual(list_waiting(self.data), [])
        self.store.ask_again(r["id"])
        self.cycle(comp), self.cycle(comp)
        self.assertEqual([i.kind for i in list_waiting(self.data)], ["easy-sync"])
        self.leave(r)
        self.cycle(comp), self.cycle(comp)
        self.assertEqual(list_waiting(self.data), [])
        self.store.ask_again(r["id"])  # put away is not an answer: the two are still different
        self.cycle(comp), self.cycle(comp)
        self.assertEqual([i.kind for i in list_waiting(self.data)], ["easy-sync"])

    def test_batches_leave_it_out(self):
        from companion.commands import tags_tidy_cmd
        r, other = self.recipe(), self.recipe("Pie")
        self.leave(r)
        config = dataclasses.replace(self.config, easy=True, ai_tags=True, tag_cleanup="recipes")
        found = easy_page.older(config, self.client, easy.EasyStore(self.data))
        self.assertEqual([x["name"] for x in found], ["Pie"])
        ts.save(self.data, ts.parse({"remove": ["Coal"], "sorting": "reviewed"}))
        coal = self.fake.add_tag("Coal")
        for x in (r, other):
            self.fake.recipes[x["slug"]]["tags"] = [dict(coal)]
        out = io.StringIO()
        tags_tidy_cmd(config, None, False, out, self.client)
        self.assertIn("Pie", out.getvalue())
        self.assertNotIn("Butter Cake", out.getvalue())
        out = io.StringIO()
        tags_tidy_cmd(config, r["slug"], False, out, self.client)  # asked for by name
        self.assertIn("Butter Cake", out.getvalue())

    # --- on disk ---

    def test_a_deleted_recipe_drops_off(self):
        comp, r, _ = self.waiting_steps()
        self.fake.recipes.pop(r["slug"])
        self.cycle(comp, 3700)
        self.assertIn(r["id"], self.store.all())  # said once: not believed
        self.cycle(comp, 700)
        self.assertEqual(self.store.all(), {})

    def test_an_older_recipe_that_changed_drops_off(self):
        r = self.recipe()
        comp = self.companion()  # everything there is older than the start
        comp.cycle()
        self.leave(r)
        self.cycle(comp, 3700)
        self.assertIn(r["id"], self.store.all())
        self.edit(r["slug"], description="New")
        self.cycle(comp, 3700)
        self.assertEqual((self.store.all(), self.chats()), ({}, 0))

    def test_a_damaged_file_stops_nothing(self):
        comp, r, _ = self.waiting_steps()
        path = self.data / FILE
        good = read_json(path)
        for bad in ("{oops", "[]", '{"recipes": []}', json.dumps({**good, "recipes": {r["id"]: {"name": 1}}}),
                    json.dumps({**good, "recipes": {r["id"]: None}}), json.dumps({"recipes": {}})):
            path.write_text(bad)
            self.assertTrue(self.cycle(comp)["good"], bad)
            self.assertNotIn("cycle_error", comp.problems)
            self.assertFalse(self.store.holds(self.live(r)))
        self.assertEqual(len(list(self.data.glob(f"{FILE}*.damaged"))), 6)
        self.leave(r)  # it can be used again
        self.assertTrue(self.store.holds(self.live(r)))
        write_json(path, {**read_json(path), "recipes": {r["id"]: {**self.store.all()[r["id"]], "put": ["../../x-rejected.json"]}}})
        self.assertEqual(self.store.ask_again(r["id"]), "Butter Cake")
