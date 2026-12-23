"""Every change between a recipe and its easy copy is an item of its own, answered on its own."""

import copy
import html
import io
import json
import threading
import unittest
from unittest import mock

from companion import commands, easy_sync, mealie_backup, waiting
from companion.cleanup_feature import CleanupRefused, Outdated
from companion.loop import Companion
from companion.store import SnapshotStore
from companion.writer import EditedSince, undo
from tests.test_easy import answer
from tests.test_easy_sync import SyncPageTest, SyncTest, frozen

MORE_IN_STEP_2 = "add the flour and 1 cup milk then bake 15 minutes at 350°F"
NEW_STEP_2 = ["Add the flour and 1 cup milk.", "Bake for 15 minutes at 350°F."]

FLOUR = "Flour: 2 cups -> 3 cups"
TIME = "Step 2: 12 minutes -> 15 minutes"
OVEN_OF_COPY = "Step 4: 350°F -> 375°F"


class EachTest(SyncTest):
    def auto(self, **changes):
        return self.pair_up(easy_sync="auto", easy_sync_where="both", mealie_backup="daily", **changes)

    def backed(self):
        return mock.patch.object(mealie_backup, "fresh_backup_there", return_value=True)

    def only(self, recipe, n, old, new):
        self.set_step(recipe, n, recipe["recipeInstructions"][n]["text"].replace(old, new))

    def waits(self):
        return self.queue.waiting()

    def said(self):
        return sorted(easy_sync.changes_text(x) for x in self.waits())

    def the(self, words):
        [found] = [x for x in self.waits() if words in easy_sync.changes_text(x)]
        return found

    def yes(self, comp, words, **more):
        item = self.the(words)
        return easy_sync.approve(comp.client, SnapshotStore(self.data), self.store, self.queue,
                                 item.get("key") or self.id, **more)

    def no(self, words):
        easy_sync.leave(self.store, self.queue, self.the(words).get("key") or self.id)

    def two_sides(self, comp):
        """Another baking time in the original, another oven in the copy."""
        self.only(self.original(), 1, "12 minutes", "15 minutes")
        self.only(self.copied(), 3, "350°F", "375°F")
        self.look(comp)

    # --- answers in any order ---------------------------------------------------------------------

    def test_two_changes_on_two_sides_are_two_items_in_any_order(self):
        for first, second in ((TIME, OVEN_OF_COPY), (OVEN_OF_COPY, TIME)):
            with self.subTest(first=first):
                self.setUp()
                comp = self.pair_up()
                self.two_sides(comp)
                self.assertEqual(self.said(), [TIME, OVEN_OF_COPY])
                self.yes(comp, first)
                self.look(comp)
                self.assertEqual(self.said(), [second])
                self.yes(comp, second)
                self.assertIn("bake 15 minutes at 375°F", self.texts(self.original())[1])
                self.assertEqual(self.texts(self.copied())[3], "Bake for 15 minutes at 375°F.")
                self.quiet(comp)
                self.doCleanups()

    def test_one_left_different_and_the_other_one_carried_over(self):
        for refuse, take in ((TIME, OVEN_OF_COPY), (OVEN_OF_COPY, TIME)):
            for refuse_first in (True, False):
                with self.subTest(refuse=refuse, refuse_first=refuse_first):
                    self.setUp()
                    comp = self.pair_up()
                    self.two_sides(comp)
                    if refuse_first:
                        self.no(refuse)
                        self.look(comp)
                        self.assertEqual(self.said(), [take])
                    self.yes(comp, take)
                    if not refuse_first:
                        self.look(comp)
                        self.no(refuse)
                    self.quiet(comp)
                    mine, theirs = self.texts(self.original())[1], self.texts(self.copied())[3]
                    self.assertIn("bake 15 minutes at " + ("350°F" if refuse == OVEN_OF_COPY else "375°F"), mine)
                    self.assertEqual(theirs, f"Bake for {'12' if refuse == TIME else '15'} minutes at 375°F.")
                    self.assertTrue(self.store.pair(self.id)["differs"])
                    self.doCleanups()

    def test_two_values_of_one_step_are_two_items(self):
        comp = self.pair_up()
        self.set_step(self.original(), 1, "add the flour then bake 15 minutes at 375°F")
        self.look(comp)
        self.assertEqual(self.said(), [TIME, "Step 2: 350°F -> 375°F"])
        self.notes.sent.clear()
        self.no("375°F")
        self.look(comp)
        self.assertEqual(self.notes.sent, [])  # the other one was told already
        self.yes(comp, TIME)
        self.assertEqual(self.texts(self.copied())[3], "Bake for 15 minutes at 350°F.")
        self.assertEqual(self.chats(), self.asked)  # a value is put in its place, without the AI
        self.quiet(comp)

    def test_auto_gives_both_recipes_both_changes(self):
        comp = self.auto()
        with self.backed():
            self.only(self.copied(), 0, "350°F", "375°F")
            self.two_sides(comp)
        self.assertEqual(self.said(), [])
        self.assertIn("bake 15 minutes at 375°F", self.texts(self.original())[1])
        self.assertEqual(self.texts(self.copied())[3], "Bake for 15 minutes at 375°F.")
        self.quiet(comp)

    def test_auto_writes_both_ways_unless_told_otherwise(self):
        comp = self.pair_up(easy_sync="auto", mealie_backup="daily")
        with self.backed():
            self.only(self.copied(), 0, "350°F", "375°F")
            self.two_sides(comp)
        self.assertEqual(self.said(), [])
        self.assertIn("bake 15 minutes at 375°F", self.texts(self.original())[1])

    def test_auto_asks_only_about_the_one_it_is_not_sure_of(self):
        comp = self.auto()
        self.set_flour(self.original(), 3)
        with self.backed():
            self.set_step(self.copied(), 1, "Mix butter and sugar good until creamy. Careful, the bowl is hot.")
            self.look(comp)
        self.assertEqual(self.flour(self.copied()), 3)
        [item] = self.waits()
        self.assertIn("the warning changed", easy_sync.changes_text(item))

    # --- one change -------------------------------------------------------------------------------

    def test_the_same_thing_changed_in_both_is_one_item_with_two_ways(self):
        comp = self.pair_up()
        self.set_flour(self.original(), 3)
        self.set_flour(self.copied(), 4)
        self.only(self.original(), 1, "12 minutes", "15 minutes")
        self.look(comp)
        self.assertEqual(len(self.waits()), 2)
        item = self.the("Flour")
        self.assertEqual(sorted(easy_sync.ready_ways(item)), ["to-copy", "to-original"])
        self.yes(comp, "Flour", way="to-original")
        self.assertEqual((self.flour(self.original()), self.flour(self.copied())), (4, 4))
        self.assertEqual(self.said(), [TIME])

    def test_the_same_value_of_a_step_changed_in_both(self):
        comp = self.pair_up()
        self.only(self.original(), 1, "12 minutes", "15 minutes")
        self.only(self.copied(), 3, "12 minutes", "20 minutes")
        self.look(comp)
        [item] = self.waits()
        self.assertEqual(sorted(easy_sync.ready_ways(item)), ["to-copy", "to-original"])
        self.yes(comp, "15 minutes", way="to-copy")
        self.assertEqual(self.texts(self.copied())[3], "Bake for 15 minutes at 350°F.")
        self.quiet(comp)

    def test_the_same_change_made_in_both_by_hand_is_no_question(self):
        comp = self.pair_up()
        self.set_flour(self.original(), 3)
        self.set_flour(self.copied(), 3)
        self.only(self.original(), 1, "12 minutes", "15 minutes")
        self.look(comp)
        self.assertEqual(self.said(), [TIME])

    def test_an_amount_in_the_ingredients_and_in_a_step_is_one_change(self):
        comp = self.pair_up()
        self.set_step(self.original(), 1, "add the 2 cups flour then bake 12 minutes at 350°F")
        self.ai.replies.append(answer({2: ["Add the 2 cups flour.", "Bake for 12 minutes at 350°F."]}))
        self.look(comp)
        self.yes(comp, "Step 2")
        self.set_flour(self.original(), 3)
        self.only(self.original(), 1, "2 cups", "3 cups")
        self.look(comp)
        [item] = self.waits()
        self.assertEqual(item["changes"], {"original": [FLOUR, "Step 2: 2 cups -> 3 cups"]})
        self.yes(comp, "Flour")
        self.assertEqual(self.flour(self.copied()), 3)
        self.assertIn("Add the 3 cups flour.", self.texts(self.copied()))
        self.quiet(comp)

    def test_steps_added_and_moved_are_one_item_beside_the_others(self):
        comp = self.pair_up()
        steps = self.original()["recipeInstructions"]
        steps.append({**copy.deepcopy(steps[0]), "id": "new-step", "text": "Let it cool on a rack.",
                      "ingredientReferences": []})
        self.set_flour(self.original(), 3)
        self.ai.replies.append(answer({len(steps): ["Let it cool on a rack."]}))
        self.look(comp)
        self.assertEqual(len(self.waits()), 2, self.said())
        self.yes(comp, "New step")
        self.assertIn("Let it cool on a rack.", self.texts(self.copied()))
        self.assertEqual(self.flour(self.copied()), 2)
        self.yes(comp, "Flour")
        self.assertEqual(self.flour(self.copied()), 3)
        self.quiet(comp)

    def test_a_new_step_the_copy_has_already_is_no_second_one(self):
        comp = self.pair_up()
        for recipe in (self.copied(), self.original()):
            steps = recipe["recipeInstructions"]
            steps.append({**copy.deepcopy(steps[0]), "id": "x", "title": "", "text": "Let it cool on a rack.",
                          "ingredientReferences": []})
            self.saved(recipe)
            self.look(comp)
            if recipe is self.copied():
                self.no("New step")
        self.quiet(comp)

    def test_auto_does_not_undo_what_was_left_different(self):
        comp = self.auto()
        with self.backed():
            self.only(self.copied(), 3, "12 minutes", "20 minutes")
            self.look(comp)  # over to the original
            self.only(self.original(), 1, "20 minutes", "12 minutes")
            self.only(self.copied(), 3, "20 minutes", "30 minutes")
            self.look(comp)  # both: asked
            self.no("30 minutes")
            self.set_step(self.original(), 1, "add the flour and 1 cup milk then bake 12 minutes at 350°F")
            self.ai.replies.append(answer({2: ["Add the flour and 1 cup milk.", "Bake for 12 minutes at 350°F."]}))
            item = self.look(comp)
        self.assertIn("The copy says something else", item["why"])
        self.assertIn("30 minutes", self.texts(self.copied())[3])

    def test_a_step_that_was_removed_from_the_copy_is_not_put_back_by_auto(self):
        comp = self.auto()
        self.copied()["recipeInstructions"].pop(3)
        self.saved(self.copied())
        self.only(self.original(), 1, "12 minutes", "15 minutes")
        self.ai.replies.append(answer({2: ["Add the flour.", "Bake for 15 minutes at 350°F."]}))
        with self.backed():
            self.look(comp)
        self.assertNotIn("Bake", " ".join(self.texts(self.copied())))
        self.assertTrue(self.waits())

    def test_both_sizes_go_over_also_when_the_copy_had_one(self):
        comp = self.pair_up()
        self.only(self.original(), 1, "350°F", "375°F (190°C)")
        self.look(comp)
        self.yes(comp, "375°F")
        self.assertEqual(self.texts(self.copied())[0], "Preheat the oven to 375°F (190°C).")
        self.assertEqual(self.texts(self.copied())[3], "Bake for 12 minutes at 375°F (190°C).")
        self.quiet(comp)

    def test_a_step_the_copy_says_already_is_not_added_again(self):
        comp = self.auto()
        steps = self.copied()["recipeInstructions"]
        steps[3]["text"] = "Now wait until it is brown."  # rewritten: not known as the baking step any more
        self.saved(self.copied())
        with self.backed():
            self.look(comp)
            for item in self.waits():
                easy_sync.leave(self.store, self.queue, item["key"])
            self.set_step(self.copied(), 3, "Bake for 15 minutes at 350°F.")
            self.look(comp)
            for item in self.waits():
                easy_sync.leave(self.store, self.queue, item["key"])
            self.only(self.original(), 1, "12 minutes", "15 minutes")
            self.ai.replies.append(answer({2: ["Add the flour.", "Bake for 15 minutes at 350°F."]}))
            self.look(comp)
        self.assertEqual(" ".join(self.texts(self.copied())).count("Bake for 15 minutes"), 1)
        self.assertEqual(self.said(), [])

    def test_auto_asks_when_the_copy_does_not_say_the_old_value(self):
        comp = self.auto()
        with self.backed():
            self.set_step(self.copied(), 3, "Now wait until it is brown.")
            self.look(comp)
            for item in self.waits():
                easy_sync.leave(self.store, self.queue, item["key"])
            self.only(self.original(), 1, "12 minutes", "15 minutes")
            self.ai.replies.append(answer({2: ["Add the flour.", "Bake for 15 minutes at 350°F."]}))
            before = frozen(self.copied())
            self.look(comp)
        self.assertEqual(frozen(self.copied()), before)
        self.assertEqual(self.said(), [TIME])

    def test_a_value_never_goes_to_another_one_with_the_same_number(self):
        two = "add the flour then bake 12 minutes at 350°F and rest 5 minutes"
        for rest in ("12", "5"):  # typed now, or the same number from the start
            with self.subTest(rest=rest):
                self.setUp()
                comp = self.pair_up()
                self.set_step(self.original(), 1, two if rest == "12" else two.replace("rest 5", "rest 12"))
                self.set_step(self.copied(), 3, f"Bake for 18 minutes at 350°F and rest {'5' if rest == '12' else '12'} minutes.")
                self.ai.replies += [answer({2: ["Add the flour.", "Bake for 12 minutes at 350°F and rest 5 minutes."]})] * 3
                self.look(comp)
                while self.waits():
                    easy_sync.leave(self.store, self.queue, self.waits()[0]["key"])
                self.only(self.original(), 1, "bake 12", "bake 40")
                if rest == "12":
                    self.only(self.copied(), 3, "rest 5", "rest 12")
                self.ai.replies[:] = [answer({2: ["Add the flour.", "Bake for 40 minutes at 350°F and rest 5 minutes."]})] * 3
                self.look(comp)
                for item in self.waits():
                    for way in item["ways"].values():
                        for step in (way.get("new") or {"steps": []})["steps"]:
                            self.assertNotIn("rest 40", step["text"])
                self.doCleanups()

    def test_a_persons_words_around_a_value_stay(self):
        comp = self.pair_up()
        self.set_step(self.copied(), 3, "Bake for 12 minutes at 350°F. Keep the tin in the middle.")
        self.look(comp)
        self.only(self.original(), 1, "12 minutes", "15 minutes")
        self.look(comp)
        self.yes(comp, TIME)
        self.assertEqual(self.texts(self.copied())[3], "Bake for 15 minutes at 350°F. Keep the tin in the middle.")

    # --- meanwhile --------------------------------------------------------------------------------

    def test_another_edit_of_the_same_value_takes_the_place_of_its_item_only(self):
        comp = self.pair_up()
        self.two_sides(comp)
        before = self.the(OVEN_OF_COPY)
        self.only(self.original(), 1, "15 minutes", "18 minutes")
        self.look(comp)
        self.assertEqual(self.said(), ["Step 2: 12 minutes -> 18 minutes", OVEN_OF_COPY])
        self.assertEqual(self.the(OVEN_OF_COPY)["key"], before["key"])

    def test_an_edit_before_the_answer_refuses_only_that_item(self):
        comp = self.pair_up()
        self.two_sides(comp)
        self.only(self.original(), 1, "15 minutes", "18 minutes")
        with self.assertRaises(Outdated):
            self.yes(comp, TIME)
        self.assertEqual(self.texts(self.copied())[3], "Bake for 12 minutes at 375°F.")
        self.yes(comp, OVEN_OF_COPY)
        self.assertIn("bake 18 minutes at 375°F", self.texts(self.original())[1])
        self.look(comp)
        self.assertEqual(self.said(), ["Step 2: 12 minutes -> 18 minutes"])

    def test_an_edit_put_back_takes_its_item_away(self):
        comp = self.pair_up()
        self.two_sides(comp)
        self.only(self.original(), 1, "15 minutes", "12 minutes")
        self.look(comp)
        self.assertEqual(self.said(), [OVEN_OF_COPY])

    def test_a_stop_between_the_write_and_the_note_of_it(self):
        comp = self.pair_up()
        self.two_sides(comp)
        with mock.patch.object(easy_sync, "_settled", side_effect=KeyboardInterrupt), \
                self.assertRaises(KeyboardInterrupt):
            self.yes(comp, TIME)
        comp = Companion(comp.config, comp.client, now=self.clock, notifier=self.notes)
        self.look(comp)
        self.assertEqual(self.said(), [OVEN_OF_COPY])
        self.yes(comp, OVEN_OF_COPY)
        self.quiet(comp)

    def test_two_people_at_once(self):
        comp = self.pair_up()
        self.two_sides(comp)
        items, said = self.waits(), []

        def click(item):
            try:
                easy_sync.approve(comp.client, SnapshotStore(self.data), self.store, self.queue, item["key"])
                said.append("yes")
            except (CleanupRefused, Outdated) as exc:
                said.append(type(exc).__name__)
        for them in (items, [items[0], items[0]]):
            threads = [threading.Thread(target=click, args=(x,)) for x in them]
            for t in threads:
                t.start()
            for t in threads:
                t.join()
        self.look(comp)
        for _ in range(2):  # one that was told to look again
            for item in self.waits():
                click(item)
            self.look(comp)
        self.assertEqual(self.said(), [], said)
        self.assertIn("bake 15 minutes at 375°F", self.texts(self.original())[1])
        self.assertEqual(self.texts(self.copied())[3], "Bake for 15 minutes at 375°F.")

    def test_the_ai_being_down_holds_up_only_what_needs_it(self):
        comp = self.pair_up()
        self.ai.down = True
        self.set_flour(self.original(), 3)
        self.set_step(self.original(), 1, MORE_IN_STEP_2)
        self.look(comp)
        self.assertEqual(self.said(), [FLOUR])
        self.ai.down = False
        self.ai.replies.append(answer({2: NEW_STEP_2}))
        self.later(comp, 60)
        self.look(comp)
        self.assertEqual(len(self.waits()), 2)

    def test_leave_works_while_mealie_is_away(self):
        comp = self.pair_up()
        self.two_sides(comp)
        kept, self.fake.recipes = self.fake.recipes, {}
        self.no(TIME)
        self.fake.recipes = kept
        self.look(comp)
        self.assertEqual(self.said(), [OVEN_OF_COPY])

    def test_what_an_earlier_version_saved(self):
        comp = self.pair_up()
        pair = self.store.pair(self.id)
        sync = pair["sync"]
        number = {s.get("uid"): n + 1 for n, s in enumerate(sync["original"]["steps"])}
        for step in sync["original"]["steps"] + sync["copy"]["steps"]:
            step.pop("uid", None)
            if isinstance(step.get("from"), str):
                step["from"] = number[step["from"]]
        sync.pop("v", None)
        self.store.set_pair(self.id, pair)
        self.queue.root.mkdir(exist_ok=True)
        self.queue.path(self.id).write_text(json.dumps({"recipeId": self.id, "snaps": {}, "ways": {}, "changes": {}}))
        self.assertEqual(self.waits(), [])
        self.two_sides(comp)
        self.assertEqual(self.said(), [TIME, OVEN_OF_COPY])

    # --- told, counted, taken back ----------------------------------------------------------------

    def test_each_is_told_and_counted(self):
        comp = self.pair_up(notify_level="review")
        self.notes.sent.clear()
        self.two_sides(comp)
        self.assertEqual(waiting.count_waiting(self.data), 2)
        told = "\n".join(m for _, m, _ in self.notes.sent)
        self.assertIn(f"{self.original()['name']} was changed: {TIME}. It waits for your OK.", told)
        self.assertIn(f"The easy copy of {self.original()['name']} was changed: {OVEN_OF_COPY}. It waits for your OK.", told)
        self.notes.sent.clear()
        self.yes(comp, TIME)
        self.look(comp)
        self.assertEqual(self.notes.sent, [])  # the other one was told already
        self.assertEqual(waiting.count_waiting(self.data), 1)

    def test_many_at_once_are_one_message(self):
        comp = self.pair_up(notify_level="review")
        self.notes.sent.clear()
        for n, line in enumerate(self.original()["recipeIngredient"]):
            line.update(quantity=7 + n)
        self.two_sides(comp)
        self.assertEqual(len(self.waits()), 5)
        told = "\n".join(m for _, m, _ in self.notes.sent)
        self.assertEqual(told.count("OK"), 1, told)
        self.assertIn("has 5 new changes", told)

    def test_undo_takes_back_only_that_change(self):
        comp = self.pair_up()
        self.set_flour(self.original(), 3)
        self.two_sides(comp)
        self.yes(comp, FLOUR)
        self.yes(comp, TIME)
        copied = self.copied()["id"]
        undo(comp.client, SnapshotStore(self.data), copied)  # the newest: the time
        self.assertEqual(self.texts(self.copied())[3], "Bake for 12 minutes at 375°F.")
        self.assertEqual(self.flour(self.copied()), 3)
        self.look(comp)
        self.assertEqual(self.said(), [OVEN_OF_COPY])

    def test_a_second_undo_does_not_take_back_an_edit_made_in_between(self):
        comp = self.pair_up()
        store = SnapshotStore(self.data)
        self.set_flour(self.original(), 3)
        self.look(comp)
        self.yes(comp, FLOUR)
        self.set_step(self.copied(), 1, "Mix it all until creamy.")  # a person's own words, between the two
        self.only(self.original(), 1, "12 minutes", "15 minutes")
        self.look(comp)
        self.yes(comp, TIME)
        undo(comp.client, store, self.copied()["id"])
        with self.assertRaises(EditedSince):
            undo(comp.client, store, self.copied()["id"])
        self.assertEqual(self.texts(self.copied())[1], "Mix it all until creamy.")
        undo(comp.client, store, self.copied()["id"], force=True)
        self.assertEqual(self.flour(self.copied()), 2)

    def test_commands_take_the_number(self):
        comp = self.pair_up()
        self.two_sides(comp)
        out = io.StringIO()
        commands.easy_sync_cmd(comp.config, None, out, comp.client)
        self.assertIn(f"Yes: easy sync apply {self.slug} {self.the(TIME)['no']}", out.getvalue())
        self.assertEqual(commands.easy_sync_apply_cmd(comp.config, self.slug, out, comp.client), commands.REFUSED)
        self.assertIn("say which one", out.getvalue())
        self.assertEqual(commands.easy_sync_apply_cmd(comp.config, self.slug, out, comp.client,
                                                      number=self.the(TIME)["no"]), commands.OK)
        self.assertEqual(self.said(), [OVEN_OF_COPY])
        self.assertEqual(commands.easy_sync_leave_cmd(comp.config, self.slug, out), commands.OK)
        self.assertEqual(self.said(), [])


class EachPageTest(SyncPageTest):
    def test_two_cards_and_one_answered(self):
        self.pair_up()
        self.edit(3)
        copied = self.copied()
        for step in copied["recipeInstructions"]:
            step["text"] = step["text"].replace("12 minutes", "20 minutes")
        copied["updatedAt"] = self.fake.now()
        self.look()
        page = html.unescape(self.b.get("/waiting").text)
        self.assertEqual(page.count("Leave them different"), 2)
        self.assertIn("has the change", self.click(self.b, "approve"))
        page = html.unescape(self.b.get("/waiting").text)
        self.assertEqual(page.count("Leave them different"), 1)
        self.assertEqual(waiting.count_waiting(self.data), 1)
        self.click(self.b, "approve")
        self.assertEqual(waiting.count_waiting(self.data), 0)
        self.assertIn("3 cups", json.dumps(self.copied()["recipeIngredient"]))
        self.assertIn("20 minutes", frozen(self.fake.recipes[self.slug]))


for _from, _to in ((SyncTest, EachTest), (SyncPageTest, EachPageTest)):
    for _name in [n for n in dir(_from) if n.startswith("test_")]:
        if _name not in _to.__dict__:
            setattr(_to, _name, None)
del SyncTest, SyncPageTest, _from

if __name__ == "__main__":
    unittest.main()
