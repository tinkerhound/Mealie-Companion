"""Easy to follow: the original or its copy is edited in Mealie, and the same change for the other one."""

import copy
import dataclasses
import html
import io
import json
import re
import unittest
from datetime import timedelta
from unittest import mock

from companion import commands, easy, easy_sync, mealie_backup
from companion.cleanup_feature import Outdated
from companion.history import ActivityLog, EASY_PAIR
from companion.loop import Companion
from companion.mealie import LeaveAlone, MealieClient
from companion.state import stop_writes
from companion.store import SnapshotStore, utc_now
from companion.waiting import Item
from companion.web import waiting_page
from companion.writer import LeftAlone, apply_change, undo
from tests import test_loop_ai
from tests.test_easy import GOOD_EASY, EasyPageTest, EasyTest, answer
from tests.test_web import TOKEN, load_saved

# a value more: there is no place for it in the copy, so the AI makes the step again
MORE_IN_STEP_2 = "add the flour and 1 cup milk then bake 15 minutes at 350°F"
NEW_STEP_2 = ["Add the flour and 1 cup milk.", "Bake for 15 minutes at 350°F."]


def frozen(recipe):
    return json.dumps(recipe, sort_keys=True)


class SyncTest(EasyTest):
    def setUp(self):
        super().setUp()
        self.queue = easy_sync.SyncStore(self.data)

    def pair_up(self, **changes):
        """A recipe with its copy made and approved."""
        comp, r = self.made(**changes)
        self.apply(comp, r, now=self.clock)
        self.slug, self.copy_slug, self.id = r["slug"], self.the_copy()["slug"], r["id"]
        self.later(comp, 2)
        self.asked = self.chats()
        return comp

    # the recipes as they are in Mealie, and what a person does to them
    def original(self):
        return self.fake.recipes[self.slug]

    def copied(self):
        return self.fake.recipes[self.copy_slug]

    def texts(self, recipe):
        return [s["text"] for s in recipe["recipeInstructions"]]

    def saved(self, recipe):
        self.clock.advance(1)
        recipe["updatedAt"] = self.fake.now()

    def set_step(self, recipe, n, text):
        recipe["recipeInstructions"][n]["text"] = text
        self.saved(recipe)

    def set_flour(self, recipe, quantity):
        [line] = [i for i in recipe["recipeIngredient"] if "flour" in frozen(i)]
        line["quantity"] = quantity
        self.saved(recipe)

    def flour(self, recipe):
        [line] = [i for i in recipe["recipeIngredient"] if "flour" in frozen(i)]
        return line["quantity"]

    def item(self):
        return self.queue.get(self.id)

    def look(self, comp):
        self.later(comp, 2)
        return self.item()

    def yes(self, comp, item=None, **more):
        return easy_sync.approve(comp.client, SnapshotStore(self.data), self.store, self.queue,
                                 item["key"] if item else self.id, **more)

    def said(self):
        """What each item that waits says."""
        return [easy_sync.changes_text(x) for x in self.queue.of(self.id)]

    def quiet(self, comp, rounds=3):
        """Several more looks: nothing is written and nothing comes to wait."""
        before = (frozen(self.original()), frozen(self.copied()), self.chats())
        for _ in range(rounds):
            self.later(comp, 2)
        self.assertEqual((frozen(self.original()), frozen(self.copied()), self.chats()), before)
        self.assertEqual(self.queue.waiting(), [])

    # --- what counts ------------------------------------------------------------------------------

    def test_wording_names_tags_and_pictures_do_not_count(self):
        comp = self.pair_up()
        self.original()["name"] = "Better Butter Cake"
        self.original()["tags"] = []
        self.set_step(self.original(), 1, "Now add the flour, then bake 12 minutes at 350°F ![x](y.jpg)")
        self.set_step(self.copied(), 1, "Mix the butter and the sugar well until creamy.")
        self.quiet(comp)

    def test_other_capitals_in_a_food_do_not_count(self):
        comp = self.pair_up()
        flour = self.fake.add_food("All-Purpose Flour")
        for recipe in (self.original(), self.copied()):
            [line] = [i for i in recipe["recipeIngredient"] if "flour" in frozen(i)]
            line.update(food=copy.deepcopy(flour), note="", quantity=2, unit={"id": "c", "name": "cup", "pluralName": "cups"}, display="")
            self.saved(recipe)
        self.look(comp)
        for recipe in (self.original(), self.copied()):  # as Mealie does it: the recipes themselves are not saved
            [line] = [i for i in recipe["recipeIngredient"] if (i.get("food") or {}).get("id") == flour["id"]]
            line["food"]["name"] = "all-purpose flour"
        waits = len(self.queue.waiting())
        self.saved(self.original())  # and also not when someone saves one for another reason
        self.look(comp)
        self.assertEqual(len(self.queue.waiting()), waits)
        self.assertEqual(waits, 0)

    def test_a_line_means_the_same_as_text_and_parsed(self):
        cup = {"name": "cup", "pluralName": "cups"}
        for text, parsed in (("2 cups flour", {"quantity": 2, "unit": cup, "food": {"name": "flour"}, "note": ""}),
                             ("1 1/2 cups of flour, sifted", {"quantity": 1.5, "unit": cup, "food": {"name": "flour"},
                                                             "note": "sifted"}),
                             ("2 tomatoes", {"quantity": 2, "food": {"name": "tomato"}, "note": "(300 g)"}),
                             ("3 garlic cloves", {"quantity": 3, "unit": {"name": "clove"}, "food": {"name": "garlic"}}),
                             ("1 (14 oz) can tomatoes", {"quantity": 1, "unit": {"name": "can"},
                                                         "food": {"name": "tomato"}, "note": "14 oz"}),
                             ("2 scallions", {"quantity": 2, "food": {"name": "green onion"},
                                              "originalText": "2 scallions"})):
            old, new = easy_sync.line_facts({"note": text}), easy_sync.line_facts(parsed)
            self.assertTrue(easy_sync._same_line(old, new), (text, old, new))
        for one, two in (("2 cups flour", "3 cups flour"), ("2 cups flour", "2 tbsp flour"), ("2 eggs", "2 onions"),
                         ("1 (14 oz) can tomatoes", "1 (28 oz) can tomatoes")):
            self.assertFalse(easy_sync._same_line(easy_sync.line_facts({"note": one}),
                                                  easy_sync.line_facts({"note": two})), (one, two))

    def test_differences_in_plain_words(self):
        r = {"recipeIngredient": [{"note": "2 cups flour", "referenceId": "a"}],
             "recipeInstructions": [{"text": "Mix the flour and water."}, {"text": "Knead the dough for 5 minutes."},
                                    {"text": "Bake the bread for 30 minutes at 400°F."}]}
        new = copy.deepcopy(r)
        new["recipeIngredient"][0]["note"] = "3 cups flour"
        new["recipeInstructions"][2]["text"] = "Bake the bread for 40 minutes at 400°F."
        new["recipeInstructions"].append({"text": "Let it cool on a rack."})
        said = easy_sync.differences(easy_sync.snap(r), easy_sync.snap(new))
        self.assertEqual(said, ["Flour: 2 cups -> 3 cups", "Step 3: 30 minutes -> 40 minutes", "New step after step 3"])
        moved = {**r, "recipeInstructions": [r["recipeInstructions"][n] for n in (1, 0)]}
        self.assertEqual(easy_sync.differences(easy_sync.snap(r), easy_sync.snap(moved)),
                         ["Step 1 moved to place 2", "Step 3 removed"])

    def test_a_warning_counts_as_a_change(self):
        def said(old, new):
            return easy_sync.differences(*(easy_sync.snap({"recipeInstructions": [{"text": t}]}) for t in (old, new)))

        base = "Stir the sauce in the pan."
        for word in ("Do not let it boil.", "Don’t walk away.", "Never leave it.", "Careful, it spits.",
                     "Caution: it spits.", "The handle is hot.", "It can burn.", "Wear gloves.", "This is an allergy risk.",
                     "The sauce contains nuts.", "Vorsicht, es spritzt.", "Die Pfanne ist heiß.",
                     "Nicht kochen lassen.", "Die Soße enthält Nüsse."):
            for old, new in ((base, f"{base} {word}"), (f"{base} {word}", base)):
                [line] = said(old, new)
                self.assertIn("Step 1: the warning changed", line, word)
                self.assertIn(word, line)
        for old, new in (("Cook for at least 5 minutes.", "Cook for at least 2 minutes."),
                         ("The chicken must be 75°C inside.", "The chicken must be 60°C inside."),
                         ("Do not stir.", "Do not shake.")):
            self.assertTrue(any("the warning changed" in x and old in x and new in x for x in said(old, new)), old)
        # no warning, or only a number or a measurement in the sentence: that is not this
        for old, new in ((base, "Stir the sauce in a pan."), ("Add 1 cup hot water.", "Add 2 cups hot water."),
                         ("Add 1 cup hot water.", "Add 1 cup (240 ml) hot water.")):
            self.assertFalse(any("warning" in x for x in said(old, new)), (old, new))

    def test_auto_always_asks_about_a_warning(self):
        for side, text in (("original", "add the flour then bake 12 minutes at 350°F. Careful, the tin is hot."),
                           ("copy", "Add the flour. Careful, the bowl is hot.")):
            self.setUp()
            comp = self.auto(easy_sync_where="both")
            recipe = self.original() if side == "original" else self.copied()
            before = (frozen(self.original()), frozen(self.copied()))
            if side == "original":  # the AI may be asked for the new steps
                self.ai.replies.append(answer({2: ["Add the flour.", "Bake for 12 minutes at 350°F.",
                                                   "Careful, the tin is hot."]}))
            self.set_step(recipe, 1, text)
            before = (frozen(self.original()), frozen(self.copied()))
            with mock.patch.object(mealie_backup, "fresh_backup_there", return_value=True):
                item = self.look(comp)
            self.assertIsNotNone(item, side)
            self.assertIn("the warning changed", easy_sync.changes_text(item))
            self.assertEqual((frozen(self.original()), frozen(self.copied())), before, side)
            if side == "copy":
                self.assertEqual(easy_sync.ready_ways(item), [])  # a person puts it in the original
            self.doCleanups()

    # --- ask, to the copy -------------------------------------------------------------------------

    def test_another_amount_waits_and_approve_changes_only_that(self):
        comp = self.pair_up(notify_level="review")
        self.set_step(self.copied(), 1, "Mix the butter and the sugar well until creamy.")  # their own wording
        self.look(comp)
        self.notes.sent.clear()
        self.set_flour(self.original(), 3)
        item = self.look(comp)
        self.assertEqual(item["changes"], {"original": ["Flour: 2 cups -> 3 cups"]})
        self.assertIn("Flour: 2 cups -> 3 cups", self.notes.sent[-1][1])
        before, copied = frozen(self.original()), self.texts(self.copied())
        self.assertEqual(self.flour(self.copied()), 2)  # nothing before the yes
        self.assertEqual(self.yes(comp)["way"], "to-copy")
        self.assertEqual((self.flour(self.copied()), self.texts(self.copied())), (3, copied))
        self.assertEqual((frozen(self.original()), self.chats()), (before, self.asked))
        self.quiet(comp)

    def test_a_step_with_more_in_it_makes_only_that_step_again(self):
        comp = self.pair_up()
        self.set_step(self.copied(), 1, "Mix the butter and the sugar well until creamy.")
        self.look(comp)
        untouched = copy.deepcopy(self.copied()["recipeInstructions"])
        self.set_step(self.original(), 1, MORE_IN_STEP_2)
        self.ai.replies.append(answer({2: NEW_STEP_2}))
        item = self.look(comp)
        self.assertEqual(item["changes"]["original"], ["Step 2: nothing -> 1 cup", "Step 2: 12 minutes -> 15 minutes"])
        self.assertEqual(self.chats(), self.asked + 1)
        self.assertEqual(json.loads(self.ai.requests[-1]["body"]["messages"][-1]["content"])["data"]["steps"],
                         [{"number": 2, "text": MORE_IN_STEP_2}])
        self.yes(comp)
        after = self.copied()["recipeInstructions"]
        self.assertEqual(self.texts(self.copied()),
                         [s["text"].replace("12 minutes", "15 minutes").replace("the flour", "the flour and 1 cup milk")
                          for s in untouched])
        for old, new in zip(untouched, after):
            if "minutes" not in old["text"] and "flour" not in old["text"]:
                self.assertEqual({**old, "id": ""}, {**new, "id": ""})
        self.quiet(comp)

    def test_a_step_added_and_a_step_removed(self):
        comp = self.pair_up()
        steps = self.original()["recipeInstructions"]
        steps.append({**copy.deepcopy(steps[0]), "text": "Cool the cake for 10 minutes on a rack.",
                      "ingredientReferences": []})
        self.saved(self.original())
        self.ai.replies.append(answer({4: ["Cool the cake for 10 minutes on a rack."]}))
        before = self.texts(self.copied())
        self.assertEqual(self.look(comp)["changes"]["original"], ["New step after step 3"])
        self.yes(comp)
        self.assertEqual(self.texts(self.copied()), before + ["Cool the cake for 10 minutes on a rack."])
        self.quiet(comp)
        del self.original()["recipeInstructions"][0]
        self.saved(self.original())
        self.assertEqual(self.look(comp)["changes"]["original"], ["Step 1 removed"])
        self.yes(comp)
        self.assertEqual(self.texts(self.copied()), [t for t in before if not t.startswith("Mix")]
                         + ["Cool the cake for 10 minutes on a rack."])
        self.assertEqual(self.chats(), self.asked + 1)  # taking away needs no AI
        self.quiet(comp)

    def test_a_new_long_wait_does_not_come_after_the_oven_line(self):
        for line, wait in (("Chill the dough for 4 hours.", True), ("Rest the dough for 5 minutes.", False)):
            self.setUp()
            self.addCleanup(self.doCleanups)
            comp = self.pair_up()
            oven = "Preheat the oven to 350°F."
            self.assertEqual(self.texts(self.copied())[0], oven)
            titles = self.titles()
            self.original()["recipeInstructions"].insert(1, {**copy.deepcopy(self.original()["recipeInstructions"][0]), "id": None, "title": "", "text": line, "ingredientReferences": []})
            self.saved(self.original())
            self.ai.replies.append(answer({2: [line]}))
            self.look(comp)
            self.yes(comp)
            texts = self.texts(self.copied())
            self.assertEqual(texts.count(oven), 1)
            self.assertEqual(texts.index(oven) > texts.index(line), wait, texts)
            self.assertEqual(self.titles()[:2], ["", ""] if wait else titles[:2])
            self.quiet(comp)

    def test_a_new_oven_temperature_reaches_the_preheat_line(self):
        comp = self.pair_up()
        self.assertIn("Preheat the oven to 350°F.", self.texts(self.copied()))
        self.set_step(self.original(), 1, "add the flour then bake 12 minutes at 375°F")
        self.ai.replies.append(answer({2: ["Add the flour.", "Bake for 12 minutes at 375°F."]}))
        self.look(comp)
        self.yes(comp)
        texts = self.texts(self.copied())
        self.assertEqual(texts.count("Preheat the oven to 375°F."), 1)
        self.assertNotIn("350", " ".join(texts))

    # --- the title of the first lines: "Get ready" in copies made before, "Prepare" now --------------------

    def titled(self, title):
        """A pair whose copy was made when the title was this one."""
        self.setUp()
        self.addCleanup(self.doCleanups)
        with mock.patch.dict(easy.TEXTS["en"], ready=title):
            comp = self.pair_up()
        self.assertEqual(self.titles()[0], title)
        return comp

    def titles(self):
        return [s["title"] for s in self.copied()["recipeInstructions"]]

    def test_the_title_of_an_older_copy_is_no_change(self):
        for title, other in (("Get ready", "Prepare"), ("Prepare", "Get ready")):
            with self.subTest(title=title):
                comp = self.titled(title)
                self.quiet(comp)
                self.copied()["recipeInstructions"][0]["title"] = other  # a person gives it the other one
                self.saved(self.copied())
                self.quiet(comp)
                self.assertEqual(self.titles()[0], other)

    def test_an_older_copy_syncs_like_a_new_one_and_keeps_its_title(self):
        made = {}
        for title in ("Get ready", "Prepare"):
            with self.subTest(title=title):
                comp = self.titled(title)
                rest = self.titles()[1:]
                # to the copy: the oven line and a new line to prepare are among the first lines
                self.set_step(self.original(), 1, "add the flour then bake 12 minutes at 375°F")
                self.ai.replies.append(answer({2: ["Add the flour.", "Bake for 12 minutes at 375°F."]}))
                item = self.look(comp)
                before = [s for s in easy_sync.card(item)["ways"][0]["old"]["steps"] if s.get("mark")]
                self.assertTrue(before)
                self.assertTrue(all("350" in s["text"] for s in before), before)  # only the oven, not the title
                self.yes(comp)
                self.original()["recipeIngredient"].append(self.fake.text_line("1 onion, chopped"))
                self.saved(self.original())
                self.look(comp)
                self.yes(comp)
                texts = self.texts(self.copied())
                self.assertEqual((texts[0], self.titles()[0]), ("Preheat the oven to 375°F.", title))
                self.assertLess(texts.index("Chop the onion."), self.titles().index("Cook"))
                self.assertEqual([t for t in self.titles() if t], [title, *(t for t in rest if t)])
                self.quiet(comp)
                # to the original: a time and an amount
                copied = next(n for n, t in enumerate(texts) if "12 minutes" in t)
                self.set_step(self.copied(), copied, texts[copied].replace("12", "14"))
                self.set_flour(self.copied(), 3)
                self.look(comp)
                for item in self.queue.of(self.id):
                    self.yes(comp, item)
                self.assertIn("14 minutes", self.texts(self.original())[1])
                self.assertEqual(self.flour(self.original()), 3)
                self.quiet(comp)
                # and the line to prepare goes with its ingredient
                del self.original()["recipeIngredient"][-1]
                self.saved(self.original())
                self.look(comp)
                self.yes(comp)
                self.assertNotIn("Chop the onion.", self.texts(self.copied()))
                self.assertEqual(self.titles()[0], title)
                self.quiet(comp)
                made[title] = (self.texts(self.original()), self.texts(self.copied()), self.titles()[1:])
        self.assertEqual(made["Get ready"], made["Prepare"])

    def test_the_title_moves_on_when_the_oven_line_goes(self):
        for title in ("Get ready", "Prepare"):
            with self.subTest(title=title):
                comp = self.titled(title)
                self.original()["recipeIngredient"].append(self.fake.text_line("1 onion, chopped"))
                self.saved(self.original())
                self.look(comp)
                self.yes(comp)
                self.set_step(self.original(), 1, "add the flour then cook 12 minutes in a pan")
                self.ai.replies.append(answer({2: ["Add the flour.", "Cook for 12 minutes in a pan."]}))
                self.look(comp)
                self.yes(comp)
                texts = self.texts(self.copied())
                self.assertFalse([t for t in texts if "Preheat the oven" in t], texts)
                self.assertIn("Chop the onion.", texts)
                self.assertEqual(self.titles()[0], title)
                self.assertEqual(self.titles().count(title), 1)
                self.quiet(comp)

    def test_an_older_copy_that_is_made_again_gets_the_new_title(self):
        comp = self.titled("Get ready")
        self.ai.replies.append(answer(GOOD_EASY))
        easy.suggest(comp.ai, self.store, comp.client.get_recipe(self.id), now=self.clock)
        self.apply(comp, {"id": self.id}, now=self.clock, replace=True)
        self.assertEqual(self.titles()[0], "Prepare")
        self.assertNotIn("Get ready", self.titles())
        self.quiet(comp)

    def test_a_version_that_waits_with_the_old_title_can_be_approved(self):
        with mock.patch.dict(easy.TEXTS["en"], ready="Get ready"):
            comp, r = self.made()
        self.apply(comp, r, now=self.clock)
        self.slug, self.copy_slug, self.id = r["slug"], self.the_copy()["slug"], r["id"]
        self.assertEqual(self.titles()[0], "Get ready")
        self.quiet(comp)

    def test_an_ingredient_added_and_removed(self):
        comp = self.pair_up()
        lines = self.original()["recipeIngredient"]
        lines.append(self.fake.text_line("1 onion, chopped"))
        removed = lines.pop(0)
        self.saved(self.original())
        self.look(comp)
        self.assertEqual(self.said(), ["New ingredient: 1 onion, chopped", f"Ingredient removed: {removed['note'] or '1 cup butter'}"])
        for item in self.queue.of(self.id):
            self.yes(comp, item)
        said = frozen(self.copied()["recipeIngredient"])
        self.assertIn("onion", said)
        self.assertNotIn(removed["referenceId"], said)
        self.assertEqual(len(self.copied()["recipeIngredient"]), 3)
        self.assertIn("Chop the onion.", self.texts(self.copied()))
        self.quiet(comp)

    def test_a_newer_edit_replaces_what_waits_and_leave_is_remembered(self):
        comp = self.pair_up()
        self.set_flour(self.original(), 3)
        self.look(comp)
        self.set_flour(self.original(), 4)
        self.assertEqual(self.look(comp)["changes"]["original"], ["Flour: 2 cups -> 4 cups"])
        self.assertEqual(len(self.queue.waiting()), 1)
        before = frozen(self.copied())
        easy_sync.leave(self.store, self.queue, self.id)
        self.saved(self.original())  # saved again with nothing new
        self.quiet(comp)
        self.assertEqual(frozen(self.copied()), before)
        self.assertTrue(self.store.pair(self.id)["differs"])
        self.set_flour(self.original(), 5)  # other facts: asked again
        self.assertEqual(self.look(comp)["changes"]["original"], ["Flour: 4 cups -> 5 cups"])

    def test_an_edit_after_the_suggestion_is_refused_and_made_again(self):
        comp = self.pair_up()
        self.set_flour(self.original(), 3)
        self.look(comp)
        self.set_flour(self.original(), 4)
        before = frozen(self.copied())
        with self.assertRaises(Outdated):
            self.yes(comp)
        self.assertEqual((frozen(self.copied()), self.queue.waiting()), (before, []))
        self.assertEqual(self.look(comp)["changes"]["original"], ["Flour: 2 cups -> 4 cups"])

    def test_the_ai_being_down_is_waited_for_also_over_a_restart(self):
        comp = self.pair_up()
        self.set_step(self.original(), 1, MORE_IN_STEP_2)
        self.ai.down = True
        self.assertIsNone(self.look(comp))
        self.ai.down = False
        comp = self.easy_only()  # a restart
        self.ai.replies.append(answer({2: NEW_STEP_2}))
        self.later(comp, 2)
        self.assertTrue(self.look(comp))
        comp = self.easy_only()
        self.later(comp, 2)
        self.assertEqual(self.chats(), self.chats())
        self.yes(comp)
        self.quiet(self.easy_only())

    def test_an_answer_that_fails_the_checks_is_by_hand(self):
        comp = self.pair_up()
        self.set_step(self.original(), 1, MORE_IN_STEP_2)
        self.ai.replies += [answer({2: ["Add the flour."]})] * 3
        item = self.look(comp)
        self.assertEqual(easy_sync.ready_ways(item), [])
        self.assertIn("by hand", item["ways"]["to-copy"]["manual"])
        before = frozen(self.copied())
        self.assertEqual(self.yes(comp)["way"], "")  # "Done, I changed it"
        self.assertEqual(frozen(self.copied()), before)
        self.quiet(comp)

    # --- what does not count as an edit -----------------------------------------------------------

    def test_companions_own_writes_do_not_count_and_do_not_swallow_an_edit(self):
        comp = self.pair_up()
        own = self.texts(self.original())
        own[1] = "Add the flour. Bake at 350°F for 14 minutes."
        steps = [{**s, "text": t} for s, t in zip(self.original()["recipeInstructions"], own)]
        apply_change(comp.client, SnapshotStore(self.data), comp.client.get_recipe(self.id),
                     {"recipeInstructions": steps}, feature="cleanup")
        self.quiet(comp)
        undo(comp.client, SnapshotStore(self.data), self.id)
        self.quiet(comp)
        self.set_flour(self.original(), 3)  # a person, and Companion writes before the next look
        apply_change(comp.client, SnapshotStore(self.data), comp.client.get_recipe(self.id), {"tags": []},
                     feature="tags")
        self.assertEqual(self.look(comp)["changes"]["original"], ["Flour: 2 cups -> 3 cups"])

    def test_undo_of_a_sync_does_not_come_up_again(self):
        comp = self.pair_up()
        self.set_flour(self.original(), 3)
        self.look(comp)
        self.yes(comp)
        undo(comp.client, SnapshotStore(self.data), self.copied()["id"])
        self.assertEqual((self.flour(self.copied()), self.flour(self.original())), (2, 3))
        self.quiet(comp)

    # --- to the original ---------------------------------------------------------------------------

    def test_a_time_in_the_copy_goes_into_the_step_it_came_from(self):
        comp = self.pair_up()
        before = self.texts(self.original())
        self.set_step(self.copied(), 3, "Bake for 20 minutes at 350°F.")
        item = self.look(comp)
        self.assertEqual((item["changes"]["copy"], easy_sync.ready_ways(item)),
                         (["Step 4: 12 minutes -> 20 minutes"], ["to-original"]))
        copied = frozen(self.copied())
        self.yes(comp)
        self.assertEqual(self.texts(self.original()),
                         [before[0], before[1].replace("12 minutes", "20 minutes"), before[2]])
        self.assertEqual((frozen(self.copied()), self.chats()), (copied, self.asked))
        self.quiet(comp)

    def test_the_comma_in_a_new_copy_is_no_edit_and_a_new_time_still_goes_over(self):
        steps = [test_loop_ai.STEPS[0], "add the flour then bake at 350°F for 12 minutes until golden", test_loop_ai.STEPS[2]]
        lines = ["Add the flour.", "Bake at 350°F for 12 minutes until golden."]
        with mock.patch.object(test_loop_ai, "STEPS", steps), mock.patch.dict(GOOD_EASY, {2: lines}):
            comp = self.pair_up()
        self.assertIn("Bake at 350°F for 12 minutes, until golden.", self.texts(self.copied()))
        self.quiet(comp)
        self.set_step(self.original(), 1, "add the flour then bake at 350°F for 20 minutes until golden")
        self.assertEqual(self.look(comp)["changes"]["original"], ["Step 2: 12 minutes -> 20 minutes"])
        self.yes(comp)
        self.assertIn("Bake at 350°F for 20 minutes, until golden.", self.texts(self.copied()))
        self.quiet(comp)

    def test_an_amount_in_the_copys_ingredients_goes_to_the_original(self):
        comp = self.pair_up()
        steps = self.texts(self.original())
        self.set_flour(self.copied(), 3)
        self.look(comp)
        self.yes(comp)
        self.assertEqual((self.flour(self.original()), self.texts(self.original())), (3, steps))
        self.quiet(comp)

    def test_unclear_changes_in_the_copy_are_by_hand(self):
        comp = self.pair_up()
        self.original()["recipeInstructions"][1]["text"] = "add the flour, rest 12 minutes, bake 12 minutes at 350°F"
        self.ai.replies.append(answer({2: ["Add the flour.", "Rest for 12 minutes.", "Bake for 12 minutes at 350°F."]}))
        self.saved(self.original())
        self.look(comp)
        self.yes(comp)
        self.set_step(self.copied(), 4, "Bake for 20 minutes at 350°F.")
        item = self.look(comp)
        self.assertIn("exactly once", item["ways"]["to-original"]["manual"])
        easy_sync.leave(self.store, self.queue, self.id)
        steps = self.copied()["recipeInstructions"]
        steps.append({**copy.deepcopy(steps[0]), "text": "Dust with sugar."})
        self.saved(self.copied())
        before = frozen(self.original())
        item = self.look(comp)
        self.assertIn("added, removed or moved", item["ways"]["to-original"]["manual"])
        self.yes(comp)
        self.assertEqual(frozen(self.original()), before)
        self.quiet(comp)

    def test_the_same_edited_in_both_asks_which_one_goes_over(self):
        comp = self.pair_up(easy_sync="auto", easy_sync_where="both", mealie_backup="daily")
        self.set_flour(self.original(), 3)
        self.set_flour(self.copied(), 4)
        with mock.patch.object(mealie_backup, "fresh_backup_there", return_value=True):
            item = self.look(comp)
        self.assertEqual(sorted(item["changes"]), ["copy", "original"])
        self.assertIn("changed in both", item["why"])
        with self.assertRaises(easy_sync.CleanupRefused):
            self.yes(comp)
        original = frozen(self.original())
        self.yes(comp, way="to-copy")
        self.assertEqual((frozen(self.original()), self.flour(self.copied())), (original, 3))
        self.quiet(comp)

    # --- auto ------------------------------------------------------------------------------------

    def auto(self, **changes):
        return self.pair_up(**{"easy_sync": "auto", "mealie_backup": "daily", "notify_level": "activity", **changes})

    def test_auto_with_a_backup_writes_and_says_how_to_undo(self):
        self.fake.user["admin"] = True
        comp = self.auto()
        mealie_backup.backup_now(self.data, comp.client, keep=7, now=self.clock)
        self.set_flour(self.original(), 3)
        self.notes.sent.clear()
        self.assertIsNone(self.look(comp))
        self.assertEqual(self.flour(self.copied()), 3)
        self.assertIn(f"undo {self.copy_slug}", " ".join(m for _, m, _ in self.notes.sent))
        self.quiet(comp)

    def test_auto_asks_instead(self):
        comp = self.auto()
        self.set_flour(self.original(), 3)
        item = self.look(comp)
        self.assertIn("no Mealie backup", item["why"])
        self.assertEqual(self.flour(self.copied()), 2)

    def test_auto_asks_in_the_other_direction_in_a_dry_run_and_when_stopped(self):
        for changes, side, words in (({}, "copy", "Where auto may write"),
                                     ({"dry_run": True}, "original", "Dry run"),
                                     ({}, "original", "stopped"), ({}, "original", "leaves it alone")):
            self.setUp()
            comp = self.auto()
            comp = self.easy_only(easy_sync="auto", easy_sync_where="to-copy", mealie_backup="daily", **changes)
            if words == "stopped":
                stop_writes(self.data, "odd answer", utc_now())
                comp = self.easy_only(easy_sync="auto", mealie_backup="daily")
            if words == "leaves it alone":
                self.copied()["tags"].append(self.fake.add_tag("Leave alone"))
                comp = self.easy_only(easy_sync="auto", mealie_backup="daily", leave_alone_tag="Leave alone")
                comp.client.leave_alone = LeaveAlone("Leave alone")  # as the service makes its client
            self.set_flour(self.original() if side == "original" else self.copied(), 3)
            before = (frozen(self.original()), frozen(self.copied()))
            with mock.patch.object(mealie_backup, "fresh_backup_there", return_value=True):
                self.later(comp, 2)
                item = self.look(comp)
            self.assertIsNotNone(item, words)
            self.assertIn(words, item["why"], words)
            self.assertEqual((frozen(self.original()), frozen(self.copied())), before, words)
            self.doCleanups()

    def test_nothing_to_hand_on_while_one_is_archived(self):
        for side in ("original", "copied"):
            self.setUp()
            self.pair_up()
            comp = self.easy_only(easy_sync="ask", archive_tag="Archive")
            getattr(self, side)()["tags"].append(self.fake.add_tag("Archive"))
            self.set_flour(self.original(), 3)
            self.later(comp, 2)
            self.assertIsNone(self.look(comp), side)
            comp._use(dataclasses.replace(comp.config, archive_tag=""), None)
            self.later(comp, 2)
            self.assertIsNotNone(self.look(comp), side)
            self.doCleanups()

    def test_only_tag_goes_by_the_original(self):
        self.pair_up()
        tag = self.fake.add_tag("Try this")
        comp = self.easy_only(easy_sync="auto", easy_sync_where="both", mealie_backup="daily", only_tag="Try this")
        self.copied()["tags"].append(tag)  # on the copy only: that does not count
        with mock.patch.object(mealie_backup, "fresh_backup_there", return_value=True):
            self.set_flour(self.original(), 3)
            before = self.flour(self.copied())
            self.assertIsNone(self.look(comp))
            self.assertEqual(self.flour(self.copied()), before)
            self.copied()["tags"].remove(tag)
            self.original()["tags"].append(tag)
            self.saved(self.original())
            self.look(comp)
            self.assertEqual(self.flour(self.copied()), 3)

    def test_easy_copies_in_a_dry_run_of_their_own(self):
        self.pair_up()
        comp = self.easy_only(easy_sync="auto", easy_sync_where="both", mealie_backup="daily", dry_run_parts="easy")
        with mock.patch.object(mealie_backup, "fresh_backup_there", return_value=True):
            self.set_flour(self.original(), 3)
            before = self.flour(self.copied())
            self.assertIn("Dry run is on", self.look(comp)["why"])
            self.assertEqual(self.flour(self.copied()), before)
            with mock.patch.object(type(comp), "_dry", return_value=False):  # as if the stage forgot it: the last look
                self.set_flour(self.original(), 4)
                self.look(comp)
            self.assertEqual(self.flour(self.copied()), before)

    def test_auto_both_ways_never_loops(self):
        comp = self.auto(easy_sync_where="both")
        with mock.patch.object(mealie_backup, "fresh_backup_there", return_value=True):
            self.set_step(self.copied(), 3, "Bake for 20 minutes at 350°F.")
            self.look(comp)
            self.assertIn("20 minutes", self.texts(self.original())[1])
            self.quiet(comp, rounds=5)
            self.set_flour(self.original(), 3)
            self.look(comp)
            self.assertEqual(self.flour(self.copied()), 3)
            self.quiet(comp, rounds=5)
            undo(comp.client, SnapshotStore(self.data), self.copied()["id"])
            self.quiet(comp, rounds=5)

    # --- gone, off, no pairs ---------------------------------------------------------------------

    def test_the_original_deleted_is_said_once_and_the_copy_stays(self):
        comp = self.pair_up()
        del self.fake.recipes[self.slug]
        for minutes in (2, 11, 2):  # "not found" counts the second time, ten minutes later
            self.later(comp, minutes)
        said = ActivityLog(self.data).recent(kind=EASY_PAIR)
        self.assertEqual(len(said), 1)
        self.assertIn("easy copy stays", said[0]["lines"][0])
        self.assertIn(self.copy_slug, self.fake.recipes)
        self.assertTrue(self.store.is_copy(self.copied()))

    def test_the_copy_deleted_forgets_the_pair(self):
        comp = self.pair_up()
        self.set_flour(self.original(), 3)
        self.look(comp)
        del self.fake.recipes[self.copy_slug]
        self.later(comp, 2)
        self.later(comp, 11)
        self.assertEqual((self.store.pairs(), self.queue.waiting()), ({}, []))

    def test_only_easy_switched_on_still_makes_changed_steps(self):
        self.pair_up()
        comp = self.easy_only(easy_for="chosen")
        self.assertIsNone(comp.ai)
        self.ai.replies.append(answer({2: ["Add the flour.", "Bake for 25 minutes at 350°F."]}))
        self.set_step(self.original(), 1, "add the flour then bake 25 minutes at 350°F")
        self.assertEqual(easy_sync.ready_ways(self.look(comp)), ["to-copy"])

    def test_off_and_without_pairs_nothing_extra_is_asked_of_mealie(self):
        def requests(comp):
            before = len(self.fake.requests)
            self.later(comp, 2)
            return [(r["method"], r["path"]) for r in self.fake.requests[before:]]

        def warm(comp):  # past the self-test of a start
            self.later(comp, 2)
            return comp

        without = requests(warm(self.companion(cleanup=False)))
        self.assertEqual(requests(warm(self.easy_only())), without)
        comp = self.pair_up()
        self.set_flour(self.original(), 3)
        for off in ({"easy_sync": "off"}, {"easy": False}):
            self.assertEqual(len(requests(warm(self.easy_only(**off)))), len(without), off)
        self.assertEqual(self.queue.waiting(), [])

    # --- commands -------------------------------------------------------------------------------

    def test_commands(self):
        comp = self.pair_up()
        config, out = comp.config, io.StringIO()
        commands.easy_sync_cmd(config, None, out, comp.client)
        self.assertIn("No differences", out.getvalue())
        self.set_flour(self.original(), 3)
        commands.easy_sync_cmd(config, self.slug, out, comp.client)
        self.assertIn("Flour: 2 cups -> 3 cups", out.getvalue())
        self.look(comp)
        commands.easy_sync_cmd(config, None, out, comp.client)
        self.assertIn(f"Yes: easy sync apply {self.slug}", out.getvalue())
        self.assertEqual(commands.easy_sync_apply_cmd(config, self.slug, out, comp.client), commands.OK)
        self.assertEqual(self.flour(self.copied()), 3)
        self.assertEqual(commands.easy_sync_apply_cmd(config, self.slug, out, comp.client), commands.REFUSED)
        self.set_flour(self.original(), 4)
        self.look(comp)
        self.assertEqual(commands.easy_sync_leave_cmd(config, self.copy_slug, out), commands.OK)
        self.assertEqual(commands.easy_sync_leave_cmd(config, "nothing-here", out), commands.REFUSED)


class SyncPageTest(EasyPageTest):
    def pair_up(self, **env):
        """The service's own loop looks at the pair; a person approves the copy on the page."""
        self.b = self.start(SETTLE_SECONDS="0", **env)
        self.look()  # the service's first check, as after installing
        r = self.recipe()
        self.ai.replies.append(answer(GOOD_EASY))
        self.b.post("/easy", {"do": "make", "id": r["id"], "name": r["name"]})
        self.finished(self.b)
        self.click(self.b, "approve")
        self.id, self.slug = r["id"], r["slug"]

    def look(self):
        config = load_saved(self.data)
        Companion(config, MealieClient(self.fake.url, TOKEN)).cycle()

    def edit(self, quantity):
        r = self.fake.recipes[self.slug]
        r["recipeIngredient"][0]["note"] = f"{quantity} cups butter"
        r["updatedAt"] = self.fake.now()

    def copied(self):
        [found] = [r for r in self.fake.recipes.values() if r["name"].endswith("(Easy to follow)")]
        return found

    def test_the_card_approve_and_leave_them_different(self):
        self.pair_up()
        self.assertIn("same</span>", self.b.get("/easy").text)
        self.edit(3)
        self.look()
        page = html.unescape(self.b.get("/waiting").text)
        for words in ("and its easy copy", "Changed in the original", "Leave them different", "Suggested for the copy"):
            self.assertIn(words, page)
        self.assertNotIn("Approve all", page)
        self.assertIn("waiting</span>", self.b.get("/easy").text)
        self.assertIn("has the change", self.click(self.b, "approve"))
        self.assertIn("3 cups", json.dumps(self.copied()["recipeIngredient"]))
        self.edit(4)
        self.look()
        self.assertIn("Left different", self.click(self.b, "reject"))
        self.assertIn("differs</span>", self.b.get("/easy").text)
        self.assertNotIn("Changed in", self.b.get("/waiting").text)

    def test_nothing_goes_to_one_when_the_other_is_archived(self):
        self.pair_up(ARCHIVE_TAG="Archive")
        self.edit(3)
        self.look()
        before = self.b.get("/waiting").text  # a page that was open already
        item, seen = (re.search(rf'name="{k}" value="([^"]*)"', before)[1] for k in ("id", "seen"))
        tag, copied = self.fake.add_tag("Archive"), self.copied()
        for one, words in ((self.fake.recipes[self.slug], "This recipe is archived"), (copied, "The easy copy is archived")):
            was = one["tags"]
            one["tags"] = [*was, tag]
            page = html.unescape(self.b.get("/waiting").text)
            self.assertIn(words, page)
            self.assertNotIn('value="approve"', page)
            self.b.post("/waiting", {"do": "approve", "id": item, "seen": seen})
            self.assertIn("Take it out of the archive first", html.unescape(self.b.get("/waiting").text))
            self.assertNotIn("3 cups", json.dumps(copied["recipeIngredient"]))
            one["tags"] = was
        self.assertIn("has the change", self.click(self.b, "approve"))

    def test_the_leave_alone_tag_only_stops_what_goes_to_that_recipe(self):
        self.pair_up(LEAVE_ALONE_TAG="Hands off")
        self.edit(3)
        self.look()
        tag, copied, original = self.fake.add_tag("Hands off"), self.copied(), self.fake.recipes[self.slug]
        was = copied["tags"]
        copied["tags"] = [*was, tag]
        page = html.unescape(self.b.get("/waiting").text)
        self.assertIn("The easy copy has your leave alone tag, so this can't be approved now.", page)
        self.assertNotIn('value="approve"', page)
        self.assertNotIn("is archived", page)
        self.assertEqual(waiting_page.kept_off(self.data, "easy", {"recipeId": self.id}, {copied["id"]: waiting_page.LEFT_ALONE}), (waiting_page.LEFT_ALONE, "copy"))  # a new version for it
        copied["tags"], original["tags"] = was, [*original["tags"], tag]
        self.assertNotIn("leave alone tag, so", html.unescape(self.b.get("/waiting").text))
        self.assertIn("has the change", self.click(self.b, "approve"))  # nothing is written to the original

    def test_changed_in_both_only_offers_the_way_that_is_free(self):
        self.pair_up(LEAVE_ALONE_TAG="Hands off")
        self.edit(3)
        copied = self.copied()
        copied["recipeIngredient"][0]["note"], copied["updatedAt"] = "4 cups butter", self.fake.now()
        self.look()
        page = self.b.get("/waiting").text
        self.assertRegex(page, 'value="to-copy"><span>')
        copied["tags"] = [*copied["tags"], self.fake.add_tag("Hands off")]
        page = self.b.get("/waiting").text
        self.assertRegex(page, 'value="to-copy" disabled>')
        self.assertRegex(page, 'value="to-original"><span>')
        self.assertIn("The copy has your leave alone tag, so nothing can go to it.", page)
        self.assertIn('value="approve"', page)

    def test_which_ones_cant_be_approved(self):
        plan = {"changes": {}}
        saved = {"recipeId": "a", "copyId": "b", "ways": {"to-copy": plan}}
        both = {**saved, "ways": {"to-copy": plan, "to-original": plan}}
        archived, left = waiting_page.ARCHIVED, waiting_page.LEFT_ALONE
        for item, away, want in ((saved, {}, ("", "")), (saved, {"b": archived}, (archived, "copy")), (saved, {"a": archived}, (archived, "recipe")),
                                 (saved, {"b": left}, (left, "copy")), (saved, {"a": left}, ("", "")), (saved, {"a": left, "b": archived}, (archived, "copy")),
                                 (both, {"b": left}, ("", "")), (both, {"a": left, "b": left}, (left, "copy")), ({**saved, "ways": {"to-copy": {"manual": "x"}}}, {"b": left}, ("", ""))):
            self.assertEqual(waiting_page.kept_off(self.data, "easy-sync", item, away), want, (item, away))
        items = [Item(f"easy-sync:{k}", "easy-sync", "A change", "", "") for k in ("one", "two")]
        rows = {"easy-sync:one": saved, "easy-sync:two": {**saved, "recipeId": "c", "copyId": "d"}}
        with mock.patch.object(waiting_page, "saved_item", lambda data, key: rows[key]), mock.patch.object(waiting_page, "mark", lambda saved: ""):
            good, said = waiting_page.can_approve(self.data, items, set(), {}, {"b": archived})
        self.assertEqual((good, said), (items[1:], "1 more is left out and can't be approved now: 1 archived."))

    def test_the_card_marks_the_steps_that_differ(self):
        way = {"old": {"lines": [], "steps": [{"title": "", "text": "Mix the flour and water."},
                                              {"title": "", "text": "Bake it for 12 minutes."},
                                              {"title": "", "text": "Dust with sugar."}]},
               "new": {"lines": [], "steps": [{"title": "", "text": "Mix the flour and water."},
                                              {"title": "", "text": "Bake it for 15 minutes."},
                                              {"title": "", "text": "Let it cool on a rack overnight."}]}}
        item = {"name": "A", "copyName": "B", "changes": {"original": ["Step 2: 12 minutes -> 15 minutes"]},
                "ways": {"to-copy": {"changes": {}, **way}}}
        [seen] = easy_sync.card(item)["ways"]
        self.assertEqual([s.get("mark", "") for s in seen["old"]["steps"]], ["", "changed", "goes away"])
        self.assertEqual([s.get("mark", "") for s in seen["new"]["steps"]], ["", "changed", "new"])
        self.assertNotIn("mark", way["new"]["steps"][1])  # what is saved stays as it was

    def test_turning_auto_on_switches_the_daily_backup_on_and_says_so(self):
        b = self.start()
        page = b.get("/settings/easy-to-follow").text
        self.assertIn("When one of the two is edited", page)
        form = dict(re.findall(r'name="(seen|csrf)" value="([^"]+)"', page))
        r = b.post("/settings/easy-to-follow", {"EASY": "true", "EASY_SYNC": "auto", "EASY_SYNC_WHERE": "to-copy",
                                                **form}, page="/settings/easy-to-follow")
        self.assertIn("daily backup of Mealie was switched on", b.get(r.headers["Location"]).text)
        config = load_saved(self.data)
        self.assertEqual((config.easy_sync, config.mealie_backup), ("auto", "daily"))


# the tests of the other two files are not run a second time from here
for _from, _to in ((EasyTest, SyncTest), (EasyPageTest, SyncPageTest)):
    for _name in [n for n in dir(_from) if n.startswith("test_")]:
        if _name not in _to.__dict__:
            setattr(_to, _name, None)
del EasyTest, EasyPageTest

if __name__ == "__main__":
    unittest.main()
