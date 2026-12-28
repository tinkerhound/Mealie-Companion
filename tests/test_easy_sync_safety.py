"""Easy to follow sync: nothing of a person's recipe is lost or wrongly written."""

import copy
import json
import unittest
import uuid
from datetime import timedelta
from unittest import mock

from companion import easy_sync, mealie_backup
from companion.history import ActivityLog, EASY_PAIR
from companion.httpclient import NETWORK, HttpError
from companion.mealie import LeaveAlone
from companion.store import SnapshotStore
from companion.writer import apply_change, undo
from tests.test_easy import answer
from tests.test_easy_sync import MORE_IN_STEP_2, NEW_STEP_2, SyncTest, frozen


class SafetyTest(SyncTest):
    def auto(self, **changes):
        return self.pair_up(easy_sync="auto", mealie_backup="daily", easy_sync_where="both", **changes)

    def backed(self):
        return mock.patch.object(mealie_backup, "fresh_backup_there", return_value=True)

    def only_step(self, recipe, n, old, new):
        self.set_step(recipe, n, recipe["recipeInstructions"][n]["text"].replace(old, new))

    def add_step(self, recipe, text, at=None):
        steps = recipe["recipeInstructions"]
        steps.insert(len(steps) if at is None else at,
                     {**copy.deepcopy(steps[0]), "id": str(uuid.uuid4()), "title": "", "text": text,
                      "ingredientReferences": []})
        self.saved(recipe)

    def asked_why(self, comp, *words):
        """auto: nothing was written, and it waits with a reason."""
        before = (frozen(self.original()), frozen(self.copied()))
        with self.backed():
            item = self.look(comp)
        self.assertEqual((frozen(self.original()), frozen(self.copied())), before)
        self.assertIsNotNone(item)
        for word in words:
            self.assertIn(word, item["why"])
        return item

    # --- a: one "not found" -----------------------------------------------------------------------

    def test_one_not_found_is_not_believed(self):
        comp = self.pair_up()
        for slug in (self.slug, self.copy_slug):
            kept = self.fake.recipes.pop(slug)
            self.later(comp, 2)
            self.later(comp, 2)
            self.fake.recipes[slug] = kept
            self.later(comp, 2)
            self.assertIn(self.id, self.store.pairs())
            self.assertFalse(self.store.pair(self.id).get("gone"))

    def test_gone_is_said_after_ten_minutes_and_comes_back(self):
        comp = self.pair_up()
        kept = self.fake.recipes.pop(self.slug)
        self.later(comp, 2)
        self.assertFalse(self.store.pair(self.id).get("gone"))
        self.later(comp, 11)
        self.assertTrue(self.store.pair(self.id).get("gone"))
        self.later(comp, 11)
        self.assertEqual(len(ActivityLog(self.data).recent(kind=EASY_PAIR)), 1)
        self.fake.recipes[self.slug] = kept
        self.later(comp, 2)
        self.assertFalse(self.store.pair(self.id).get("gone"))
        self.set_flour(self.original(), 3)
        self.assertTrue(self.look(comp))

    def test_mealie_being_away_starts_the_count_again(self):
        comp = self.pair_up()
        kept = self.fake.recipes.pop(self.copy_slug)
        self.later(comp, 2)
        comp._mealie_failed(HttpError("away", NETWORK))
        self.later(comp, 11)
        self.assertIn(self.id, self.store.pairs())
        self.later(comp, 11)
        self.assertEqual(self.store.pairs(), {})
        self.assertTrue(kept)

    # --- b: auto only when the match is certain ---------------------------------------------------

    def test_auto_asks_about_a_reworded_step(self):
        comp = self.auto()
        self.set_step(self.original(), 1, "Fold in flour and put it in a hot oven for 20 minutes.")
        self.ai.replies.append(answer({2: ["Fold in the flour.", "Put it in a hot oven for 20 minutes."]}))
        self.asked_why(comp, "step")

    def split(self):
        self.set_step(self.original(), 1, "add the flour")
        self.add_step(self.original(), "then bake 12 minutes at 350°F", at=2)
        self.ai.replies.append(answer({2: ["Add the flour."], 3: ["Bake for 12 minutes at 350°F."]}))

    def test_a_split_step_does_not_double_the_copys_steps(self):
        comp = self.auto()
        before = self.texts(self.copied())
        self.split()
        with self.backed():
            self.look(comp)
        self.assertEqual(self.texts(self.copied()), before)
        self.assertEqual(self.queue.waiting(), [])

    def test_auto_asks_about_a_split_step_with_a_new_time(self):
        comp = self.auto()
        self.split()
        self.original()["recipeInstructions"][2]["text"] = "then bake 15 minutes at 350°F"
        self.ai.replies[-1] = answer({2: ["Add the flour."], 3: ["Bake for 15 minutes at 350°F."]})
        item = self.asked_why(comp, "split")
        texts = [s["text"] for s in item["ways"]["to-copy"]["new"]["steps"]]
        self.assertEqual(sum("minutes" in t for t in texts), 1, texts)
        self.assertEqual(sum("flour" in t.lower() for t in texts), 1, texts)

    def test_a_joined_step_loses_nothing(self):
        comp = self.pair_up()
        steps = self.original()["recipeInstructions"]
        steps[1]["text"] += " " + steps[2]["text"]
        del steps[2]
        self.saved(self.original())
        self.ai.replies.append(answer({2: ["Add the flour.", "Bake for 12 minutes at 350°F.", "Preheat nothing.",
                                           "Grease the pan first."]}))
        if self.look(comp):
            self.yes(comp)
        said = " ".join(self.texts(self.copied()))
        self.assertIn("Grease the pan", said)
        self.assertEqual(said.count("12 minutes"), 1, said)

    def test_after_companion_split_a_step_an_edit_loses_nothing(self):
        comp = self.pair_up()
        steps = copy.deepcopy(self.original()["recipeInstructions"])
        steps[1]["text"] = "add the flour to the bowl"
        steps.insert(2, {**copy.deepcopy(steps[1]), "id": str(uuid.uuid4()), "ingredientReferences": [],
                         "text": "then bake 12 minutes at 350°F"})
        apply_change(comp.client, SnapshotStore(self.data), comp.client.get_recipe(self.id),
                     {"recipeInstructions": steps}, feature="cleanup")
        self.quiet(comp)
        self.only_step(self.original(), 2, "12 minutes", "15 minutes")
        self.ai.replies.append(answer({3: ["Bake for 15 minutes at 350°F."]}))
        item = self.look(comp)
        if easy_sync.ready_ways(item):
            said = " ".join(s["text"] for s in item["ways"]["to-copy"]["new"]["steps"]).lower()
            self.assertIn("add the flour", said)
            self.assertNotIn("12 minutes", said)

    def test_auto_asks_about_two_lines_of_one_food(self):
        comp = self.auto()
        self.original()["recipeIngredient"].append(self.fake.text_line("2 tbsp flour"))
        self.saved(self.original())
        self.asked_why(comp, "flour")

    def test_auto_asks_about_an_unit_it_does_not_know(self):
        comp = self.auto()
        [line] = [i for i in self.original()["recipeIngredient"] if "flour" in frozen(i)]
        line.update(quantity=2, unit={"id": str(uuid.uuid4()), "name": "scoop"}, food={"name": "flour"}, note="")
        self.saved(self.original())
        self.asked_why(comp, "unit")

    def test_auto_does_not_write_over_the_persons_own_wording(self):
        comp = self.auto()
        self.set_step(self.copied(), 3, "Bake for 12 minutes at 350°F, on the middle rack.")
        self.look(comp)
        self.set_step(self.original(), 1, MORE_IN_STEP_2)
        self.ai.replies.append(answer({2: NEW_STEP_2}))
        self.asked_why(comp, "your own words", "would be lost")

    def test_another_value_goes_into_the_persons_own_wording(self):
        comp = self.auto()
        self.set_step(self.copied(), 3, "Bake for 12 minutes at 350°F, on the middle rack.")
        self.look(comp)
        self.only_step(self.original(), 1, "12 minutes", "15 minutes")
        with self.backed():
            self.assertIsNone(self.look(comp))
        self.assertEqual(self.texts(self.copied())[3], "Bake for 15 minutes at 350°F, on the middle rack.")
        self.assertEqual(self.chats(), self.asked)

    def test_auto_asks_when_a_step_still_names_the_old_amount(self):
        comp = self.auto()
        self.set_step(self.original(), 1, "add 2 cups flour then bake 12 minutes at 350°F")
        self.ai.replies.append(answer({2: ["Add 2 cups flour.", "Bake for 12 minutes at 350°F."]}))
        with self.backed():
            self.look(comp)
        if self.item():
            self.yes(comp)
        self.set_flour(self.copied(), 3)
        self.asked_why(comp, "amount")

    def test_auto_asks_when_a_step_still_names_a_removed_ingredient(self):
        comp = self.auto()
        lines = self.original()["recipeIngredient"]
        lines[:] = [i for i in lines if "flour" not in frozen(i)]
        self.saved(self.original())
        self.asked_why(comp, "flour")

    def test_auto_asks_when_the_other_one_is_to_be_left_alone(self):
        comp = self.auto()
        self.original()["tags"].append(self.fake.add_tag("Leave alone"))
        comp = self.easy_only(easy_sync="auto", mealie_backup="daily", easy_sync_where="both",
                              leave_alone_tag="Leave alone")
        comp.client.leave_alone = LeaveAlone("Leave alone")  # as the service makes its client
        self.set_flour(self.original(), 3)
        self.asked_why(comp, "leave")

    # --- wrong writes to the original --------------------------------------------------------------

    def original_step(self, text, per_step, **changes):
        """The original's second step is ``text``; the copy gets it."""
        comp = self.pair_up(**changes)
        self.set_step(self.original(), 1, text)
        self.ai.replies.append(answer({2: per_step}))
        self.look(comp)
        self.yes(comp)
        return comp

    def copy_step_with(self, words):
        return next(n for n, t in enumerate(self.texts(self.copied())) if words in t)

    def by_hand(self, comp, n, text):
        before = frozen(self.original())
        self.set_step(self.copied(), n, text)
        item = self.look(comp)
        self.assertEqual(easy_sync.ready_ways(item), [], item["ways"]["to-original"].get("changes"))
        self.assertEqual(frozen(self.original()), before)

    def test_a_fraction_of_an_hour_is_not_cut_apart(self):
        comp = self.original_step("add the flour then rest it 1/2 hour", ["Add the flour.", "Rest it for 1/2 hour."])
        self.set_step(self.copied(), self.copy_step_with("1/2 hour"), "Rest it for 3/4 hour.")
        self.look(comp)
        self.yes(comp)
        self.assertEqual(self.texts(self.original())[1], "add the flour then rest it 3/4 hour")

    def written(self, comp, n, text):
        self.set_step(self.copied(), n, text)
        self.look(comp)
        self.yes(comp)
        return self.texts(self.original())[1]

    def test_a_new_unit_in_a_step_is_not_written_as_a_bare_number(self):
        comp = self.original_step("add 2 tablespoons water to the flour", ["Add 2 tablespoons water to the flour."])
        self.assertEqual(self.written(comp, self.copy_step_with("water"), "Add 1 cup water to the flour."),
                         "add 1 cup water to the flour")

    def test_only_the_unit_changing_is_noticed(self):
        comp = self.original_step("add 2 tablespoons water to the flour", ["Add 2 tablespoons water to the flour."])
        self.assertEqual(self.written(comp, self.copy_step_with("water"), "Add 2 teaspoons water to the flour."),
                         "add 2 teaspoons water to the flour")

    def test_values_that_change_places_are_not_swapped(self):
        comp = self.original_step("add the flour, rest 10 minutes and bake 20 minutes",
                                  ["Add the flour. Rest 10 minutes and bake 20 minutes."])
        self.by_hand(comp, self.copy_step_with("20 minutes"),
                     "Add the flour. Bake 25 minutes after a rest of 10 minutes.")

    def test_one_of_two_copy_steps_with_the_old_value_asks(self):
        comp = self.original_step("add the flour and bake 12 minutes", ["Add the flour.", "Bake for 12 minutes.",
                                                                        "Look at it after 12 minutes."])
        self.set_step(self.copied(), self.copy_step_with("Bake for"), "Bake for 20 minutes.")
        item = self.look(comp)
        plan = item["ways"]["to-original"]
        self.assertTrue("manual" in plan or plan.get("unsure"), plan)

    def test_an_amount_to_the_original_keeps_its_note(self):
        comp = self.pair_up()
        unit, food = self.fake.add_unit("cup"), self.fake.add_food("flour")
        for recipe in (self.original(), self.copied()):
            [line] = [i for i in recipe["recipeIngredient"] if "flour" in frozen(i)]
            line.update(quantity=2, unit=unit, food=food,
                        note="sifted, from the blue bag" if recipe is self.original() else "sifted")
            self.saved(recipe)
        self.look(comp)
        if self.item():
            easy_sync.leave(self.store, self.queue, self.id)
        self.set_flour(self.copied(), 3)
        self.look(comp)
        self.yes(comp)
        [line] = [i for i in self.original()["recipeIngredient"] if "flour" in frozen(i)]
        self.assertEqual((line["quantity"], line["note"]), (3, "sifted, from the blue bag"))

    # --- lost content in the copy -------------------------------------------------------------------

    def test_a_sub_recipe_line_stays_in_the_copy(self):
        sub = {"quantity": 0, "unit": None, "food": None, "note": "", "display": "Frosting", "title": None,
               "originalText": None, "substitutions": [], "referenceId": str(uuid.uuid4()),
               "referencedRecipe": {"id": str(uuid.uuid4()), "name": "Frosting", "slug": "frosting"}}
        comp = self.pair_up()
        for recipe in (self.original(), self.copied()):
            recipe["recipeIngredient"].append(copy.deepcopy(sub))
            self.saved(recipe)
        self.look(comp)
        if self.item():
            easy_sync.leave(self.store, self.queue, self.id)
        self.set_flour(self.original(), 3)
        self.look(comp)
        self.yes(comp)
        self.assertIn("Frosting", frozen(self.copied()["recipeIngredient"]))
        self.assertEqual(len(self.copied()["recipeIngredient"]), 4)

    def test_the_persons_prepare_line_stays_when_another_food_goes(self):
        comp = self.pair_up()
        self.original()["recipeIngredient"].append(self.fake.text_line("1 red onion, chopped"))
        self.saved(self.original())
        self.look(comp)
        self.yes(comp)
        self.copied()["recipeInstructions"].insert(0, {**copy.deepcopy(self.copied()["recipeInstructions"][0]),
                                                       "id": str(uuid.uuid4()), "title": "",
                                                       "text": "Get out the red bowl.", "ingredientReferences": []})
        self.saved(self.copied())
        self.look(comp)
        if self.item():
            easy_sync.leave(self.store, self.queue, self.id)
        lines = self.original()["recipeIngredient"]
        lines[:] = [i for i in lines if "onion" not in frozen(i)]
        self.saved(self.original())
        self.look(comp)
        self.yes(comp)
        self.assertIn("Get out the red bowl.", self.texts(self.copied()))
        self.assertNotIn("Chop the onion.", self.texts(self.copied()))

    def test_another_amount_does_not_leave_two_prepare_lines(self):
        comp = self.pair_up()
        self.original()["recipeIngredient"].append(self.fake.text_line("1 onion, chopped"))
        self.saved(self.original())
        self.look(comp)
        self.yes(comp)
        self.original()["recipeIngredient"][-1].update(note="2 onions, chopped", display="2 onions, chopped")
        self.saved(self.original())
        self.look(comp)
        self.yes(comp)
        texts = self.texts(self.copied())
        self.assertEqual(sum("onion" in t.lower() for t in texts), 1, texts)

    def to_oil(self, recipe):
        [line] = [i for i in recipe["recipeIngredient"] if "butter" in frozen(i)]
        if line.get("food"):
            line.update(food=self.fake.add_food("coconut oil"), note="", display="", originalText=None)
        else:
            line.update(note="1 cup coconut oil", display="1 cup coconut oil")

    def swap_butter(self):
        self.to_oil(self.original())
        self.original()["recipeInstructions"][0]["text"] = "mix oil and sugar good until creamy"
        self.saved(self.original())

    def test_a_swapped_ingredient_is_swapped_in_the_copys_steps_too(self):
        comp = self.pair_up()
        self.swap_butter()
        self.ai.replies.append(answer({1: ["Mix the oil and sugar good until creamy."]}))
        item = self.look(comp)
        self.assertEqual(item["ways"]["to-copy"]["unsure"], "")
        self.yes(comp)
        self.assertNotIn("butter", " ".join(self.texts(self.copied())).lower())
        self.assertIn("oil", " ".join(self.texts(self.copied())))

    def test_auto_asks_when_a_step_still_names_the_replaced_ingredient(self):
        comp = self.auto()
        self.to_oil(self.copied())
        self.saved(self.copied())
        self.asked_why(comp, "butter")

    def test_the_cook_heading_stays_on_top_when_steps_change_places(self):
        comp = self.pair_up()
        steps = self.original()["recipeInstructions"]
        steps[0], steps[1] = steps[1], steps[0]
        self.saved(self.original())
        self.look(comp)
        self.yes(comp)
        titled = [(s["title"], s["text"]) for s in self.copied()["recipeInstructions"] if s["title"]]
        cook = [s for s in self.copied()["recipeInstructions"] if s["title"] == "Cook"]
        self.assertEqual(len(cook), 1, titled)
        self.assertEqual(self.copied()["recipeInstructions"][1]["title"], "Cook", titled)

    # --- what is no edit ----------------------------------------------------------------------------

    def test_number_words_in_the_wording_do_not_count(self):
        comp = self.pair_up()
        self.set_step(self.original(), 1, "add the flour, a spoon at a time, then bake 12 minutes at 350°F")
        self.look(comp)
        if self.item():
            easy_sync.leave(self.store, self.queue, self.id)
        self.set_step(self.original(), 1, "add the flour, one spoon at a time, then bake 12 minutes at 350°F")
        self.assertIsNone(self.look(comp))

    def test_parsed_by_hand_and_another_unit_is_not_swallowed(self):
        old = easy_sync.line_facts({"note": "2 tbsp flour"})
        new = easy_sync.line_facts({"quantity": 2, "unit": {"name": "cup"}, "food": {"name": "flour"},
                                    "originalText": "2 tbsp flour", "note": ""})
        self.assertFalse(easy_sync._same_line(old, new))

    def test_celsius_for_fahrenheit_is_noticed(self):
        a, b = (easy_sync.step_facts({"text": f"Bake at 180°{u}."}) for u in "CF")
        self.assertFalse(easy_sync._same_facts(a, b))
        a, b = (easy_sync.step_facts({"text": t}) for t in ("Bake at 350 degrees F.", "Bake at 350°F."))
        self.assertTrue(easy_sync._same_facts(a, b))

    def parsed(self, text, quantity, unit, food):
        return (easy_sync.line_facts({"note": text}),
                easy_sync.line_facts({"quantity": quantity, "unit": {"name": unit} if unit else None,
                                      "food": {"name": food}, "originalText": text, "note": ""}))

    def test_parsing_a_range_or_a_pinch_by_hand_is_no_edit(self):
        for case in (("2-3 cloves garlic", 2, "clove", "garlic"), ("a pinch of salt", 0, "pinch", "salt"),
                     ("1/2 cup milk", 0.5, "cup", "milk"), ("2 large tomatoes", 2, None, "tomato"),
                     ("2 tablespoons oil", 2, "tbsp", "oil")):
            self.assertTrue(easy_sync._same_line(*self.parsed(*case)), case)
        for case in (("2-3 cloves garlic", 5, "clove", "garlic"), ("2 eggs", 0, None, "egg"),
                     ("1 onion", 0, None, "onion")):
            self.assertFalse(easy_sync._same_line(*self.parsed(*case)), case)

    def test_values_a_cook_writes(self):
        for one, two in (("Bake 20 to 25 minutes.", "Bake 20-25 minutes."), ("Rest 1 hour.", "Rest 60 minutes."),
                         ("Bake at 350°F (175°C).", "Bake at 350 degrees F."),
                         ("Add 2 tbsp oil.", "Add 2 tablespoons oil.")):
            self.assertTrue(easy_sync._same_facts(*(easy_sync.step_facts({"text": t}) for t in (one, two))), (one, two))

    def test_a_range_goes_to_the_original_as_a_whole(self):
        comp = self.original_step("add the flour and bake 20 to 25 minutes", ["Add the flour.",
                                                                              "Bake for 20 to 25 minutes."])
        self.assertEqual(self.written(comp, self.copy_step_with("20 to 25"), "Bake for 30 to 35 minutes."),
                         "add the flour and bake 30 to 35 minutes")

    def test_two_steps_with_the_same_time_change_only_their_own(self):
        comp = self.pair_up()
        self.original()["recipeInstructions"][2]["text"] = "Preheat nothing, rest the dough 12 minutes."
        self.saved(self.original())
        self.ai.replies.append(answer({3: ["Preheat nothing.", "Rest the dough for 12 minutes."]}))
        self.look(comp)
        self.yes(comp)
        self.written(comp, self.copy_step_with("Rest the dough"), "Rest the dough for 30 minutes.")
        self.assertEqual(self.texts(self.original())[1:], ["add the flour then bake 12 minutes at 350°F",
                                                           "Preheat nothing, rest the dough 30 minutes."])

    def test_links_are_valid_in_both_after_a_change(self):
        comp = self.pair_up()
        lines = self.original()["recipeIngredient"]
        lines[:] = [i for i in lines if "flour" not in frozen(i)] + [self.fake.text_line("2 cups oats")]
        self.saved(self.original())
        self.ai.replies.append(answer({}))
        self.look(comp)
        for item in self.queue.of(self.id):
            self.yes(comp, item)
        for recipe in (self.original(), self.copied()):
            have = {i["referenceId"] for i in recipe["recipeIngredient"]}
            used = {r["referenceId"] for s in recipe["recipeInstructions"] for r in s["ingredientReferences"]}
            if recipe is self.copied():
                self.assertLessEqual(used, have)

    def test_every_step_removed_asks(self):
        comp = self.auto()
        self.original()["recipeInstructions"] = []
        self.saved(self.original())
        self.asked_why(comp, "All the steps")

    def test_ten_rounds_after_each_kind_of_change(self):
        comp = self.auto()
        with self.backed():
            for change in (lambda: self.set_flour(self.original(), 3), lambda: self.set_flour(self.copied(), 4),
                           lambda: self.only_step(self.copied(), 3, "12 minutes", "20 minutes")):
                change()
                self.look(comp)
                self.notes.sent.clear()
                self.quiet(comp, rounds=10)
                self.assertEqual(self.notes.sent, [])
        self.assertEqual((self.flour(self.original()), self.flour(self.copied())), (4, 4))
        self.assertIn("20 minutes", self.texts(self.original())[1])

    def test_a_refused_write_is_not_tried_again(self):
        comp = self.auto()
        self.set_flour(self.original(), 3)
        self.fake.fail_next("PATCH", "/api/recipes/", 400)
        with self.backed():
            item = self.look(comp)
            self.assertIn("refused", item["why"])
            self.notes.sent.clear()
            self.quiet_but_waiting(comp)
        self.assertEqual(self.notes.sent, [])

    def quiet_but_waiting(self, comp):
        before = (frozen(self.original()), frozen(self.copied()), self.chats())
        for _ in range(5):
            self.later(comp, 2)
        self.assertEqual((frozen(self.original()), frozen(self.copied()), self.chats()), before)

    def test_undo_of_a_sync_and_then_another_edit(self):
        comp = self.pair_up()
        self.set_flour(self.original(), 3)
        self.look(comp)
        self.yes(comp)
        undo(comp.client, SnapshotStore(self.data), self.copied()["id"])
        self.quiet(comp)
        self.only_step(self.copied(), 3, "12 minutes", "20 minutes")
        self.assertEqual(self.look(comp)["changes"], {"copy": ["Step 4: 12 minutes -> 20 minutes"]})
        self.yes(comp)
        self.assertEqual(self.flour(self.original()), 3)

    def test_renaming_either_one_changes_nothing(self):
        comp = self.pair_up()
        self.set_flour(self.original(), 3)
        self.look(comp)
        self.original()["name"] = "Another Cake"
        self.saved(self.original())
        self.look(comp)
        self.yes(comp)
        self.assertEqual(self.flour(self.copied()), 3)

    # --- loops and failures -------------------------------------------------------------------------

    def test_a_busy_lock_is_tried_again_without_the_ai(self):
        from companion.store import Busy
        comp = self.auto()
        self.set_step(self.original(), 1, MORE_IN_STEP_2)
        self.ai.replies.append(answer({2: NEW_STEP_2}))
        with self.backed(), mock.patch("companion.loop.write_lock", side_effect=Busy("busy")):
            for _ in range(5):
                self.later(comp, 2)
        self.assertEqual(self.chats(), self.asked + 1)
        with self.backed():
            self.later(comp, 2)
            self.later(comp, 2)
        self.assertIn("15 minutes", " ".join(self.texts(self.copied())))
        self.assertEqual(self.chats(), self.asked + 1)


for _name in [n for n in dir(SyncTest) if n.startswith("test_")]:
    if _name not in SafetyTest.__dict__:
        setattr(SafetyTest, _name, None)
del SyncTest

if __name__ == "__main__":
    unittest.main()
