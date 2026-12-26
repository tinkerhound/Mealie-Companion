"""Easy to follow sync: each value belongs to one thing. When it is not certain which value belongs where, nothing is written."""

import unittest
from unittest import mock

from companion import easy_sync, mealie_backup
from companion.easy_values import astray, placed, unplaced, values
from tests.test_easy import answer
from tests.test_easy_sync import SyncTest, frozen

BAKE = "Bake at 425°F for 15 minutes, then at 350°F for 30 minutes."
SWAPPED = "Bake at 350°F for 15 minutes, then at 425°F for 30 minutes."
SWAPS = (  # a step, the same step cut in two for the copy, two values in each other's place
    (BAKE, ["Bake at 425°F for 15 minutes.", "Then at 350°F for 30 minutes."], SWAPPED),
    ("Fry 2 minutes, then simmer 20 minutes.", ["Fry 2 minutes.", "Simmer 20 minutes."], "Fry 20 minutes, then simmer 2 minutes."),
    ("Mix 2 cups milk and 1 cup cream.", ["Mix 2 cups milk.", "Add 1 cup cream."], "Mix 1 cup milk and 2 cups cream."))


def step(text, n=0):
    return {"id": f"s{n}", "title": "", "summary": "", "text": text, "ingredientReferences": [], "noteReferences": [], "durationSeconds": None}


def said(old, new):
    return easy_sync.differences(*(easy_sync.snap({"recipeInstructions": [step(t)]}) for t in (old, new)))


class PlacesTest(SyncTest):
    def pair_of(self, ours, theirs, auto=False):
        """A pair with these steps: the original's texts, and (text, number of the original's step) for the copy."""
        comp = self.pair_up(**({"easy_sync": "auto", "easy_sync_where": "both", "mealie_backup": "daily"} if auto else {}))
        for recipe, texts in ((self.original(), ours), (self.copied(), [t for t, _ in theirs])):
            recipe["recipeInstructions"] = [step(t, n) for n, t in enumerate(texts)]
            self.saved(recipe)
        self.start_from(comp, [{"from": n, "kind": "preheat" if t.startswith("Preheat") else "action"} for t, n in theirs])
        self.quiet(comp)
        return comp

    def start_from(self, comp, items):
        pair = {k: v for k, v in self.store.pair(self.id).items() if k != "checked"}
        recipes = [comp.client.get_recipe(slug) for slug in (self.slug, self.copy_slug)]
        self.store.set_pair(self.id, {**pair, "sync": easy_sync.first_baseline(*recipes, items)})
        self.queue.remove(self.id)

    def look(self, comp):
        with mock.patch.object(mealie_backup, "fresh_backup_there", return_value=True):
            self.later(comp, 2)
        return self.item()

    def by_hand(self, comp, words=""):
        """Nothing is written, and one card says so."""
        before = frozen(self.original()), frozen(self.copied())
        self.look(comp)
        self.assertEqual((frozen(self.original()), frozen(self.copied())), before)
        [item] = self.queue.waiting()
        self.assertEqual(easy_sync.ready_ways(item), [], item["changes"])
        self.assertIn(words, " ".join(p["manual"] for p in item["ways"].values()))
        return item

    def as_an_older_version_saved(self, side):
        """Before, a swap was taken as the new starting point without a card."""
        pair = self.store.pair(self.id)
        recipe = self.original() if side == "original" else self.copied()
        for saved, now in zip(pair["sync"][side]["steps"], recipe["recipeInstructions"]):
            saved.update(easy_sync.step_facts(now))
        pair["sync"].pop("reads")
        self.store.set_pair(self.id, pair)

    def really_made(self, steps, answers):
        """The copy as the page makes it from this original, approved."""
        comp = self.easy_only()
        r = self.new_recipe(comp)
        self.fake.recipes[r["slug"]]["recipeInstructions"] = [step(t, n) for n, t in enumerate(steps)]
        self.ai.replies.append(answer(answers))
        comp.cycle()
        self.apply(comp, comp.client.get_recipe(r["id"]), now=self.clock)
        self.slug, self.copy_slug, self.id = r["slug"], self.the_copy()["slug"], r["id"]
        self.later(comp, 2)
        self.quiet(comp)
        return comp

    def test_the_oven_line_never_comes_behind_the_baking(self):
        chill, oven, bake = "Chill the dough for 1 hour.", "Preheat the oven to 350°F.", "Bake at 350°F for 20 minutes."
        cut = "Chill the dough for 1 hour, then bake at 350°F for 20 minutes."
        whole, soon = "Chill the dough for 1 hour, slice, then bake at 350°F for 20 minutes.", "Preheat the oven to 350°F only shortly before you need it."
        alone, cold = "Bake the dough at 350°F for 20 minutes.", "Serve cold after 2 hours in the fridge."
        for first, made, n, new, after in (
                (cut, [chill, oven, bake], 2, cold, ["Mix the dough.", chill, oven, bake, cold]),
                (cut, [chill, oven, bake], 1, alone, ["Mix the dough.", oven, alone, "Serve warm."]),
                (whole, [soon, whole], 2, cold, ["Mix the dough.", soon, whole, cold]),
                (whole, [soon, whole], 1, alone, ["Mix the dough.", oven, alone, "Serve warm."])):
            with self.subTest(first=first, new=new):
                self.setUp()
                self.addCleanup(self.doCleanups)
                comp = self.really_made(["Mix the dough.", first, "Serve warm."], {1: ["Mix the dough."], 2: [first], 3: ["Serve warm."]})
                self.assertEqual(self.texts(self.copied()), ["Mix the dough.", *made, "Serve warm."])
                self.set_step(self.original(), n, new)
                self.ai.replies += [answer({n + 1: [new]})] * 3
                self.assertTrue(self.look(comp))
                self.yes(comp)
                self.assertEqual(self.texts(self.copied()), after)
                self.quiet(comp)

    def goes_over(self, comp, n, new):
        """An edit of the original, looked at and approved: the texts of the copy."""
        self.set_step(self.original(), n, new)
        self.ai.replies.clear()
        self.ai.replies += [answer({n + 1: [new]})] * 3
        if self.look(comp):
            self.yes(comp)
        self.quiet(comp)
        return self.texts(self.copied())

    def test_what_a_step_does_beside_heating_the_oven_is_never_lost(self):
        oven, mix, shape, chill, bake = "Preheat the oven to 350°F", "Mix the dough.", "Shape it.", "Chill it for 1 hour.", "Bake at 350°F for 20 minutes."
        rack, stone = f"{oven} and place a rack in the middle.", f"{oven} with a stone inside."
        for steps, edits in (
                ([mix, chill, bake], [(0, f"{oven} and mix the dough.", [mix, chill, f"{oven}.", bake])]),
                ([mix, chill, bake], [(0, f"{oven} and mix the dough for 5 minutes.", ["Mix the dough for 5 minutes.", chill, f"{oven}.", bake])]),
                (["Grease a pan.", mix, bake], [(0, "Heat the oven to 350°F; line a tray.", [f"{oven}.", "Line a tray.", mix, bake])]),
                (["Grease a pan.", mix, bake], [(0, rack, [rack, mix, bake]), (0, "Grease a pan.", [f"{oven}.", "Grease a pan.", mix, bake])]),
                (["Grease a pan.", mix, bake], [(0, stone, [stone, mix, bake])]),
                ([f"{oven} and mix the dough.", shape, bake], [(0, mix, [f"{oven}.", mix, shape, bake])])):
            with self.subTest(steps=steps, edits=edits):
                self.setUp()
                self.addCleanup(self.doCleanups)
                comp = self.really_made(steps, {n: [t] for n, t in enumerate(steps, 1)})
                for n, new, after in edits:
                    self.assertEqual(self.goes_over(comp, n, new), after)

    def test_the_card_says_what_a_step_does_beside_heating_the_oven(self):
        old, new = "Mix the dough.", "Preheat the oven to 350°F and mix the dough well."
        self.assertEqual(said(old, new), [f"Step 1: “{old}” -> “{new}”"])
        self.assertEqual(said(new, old), [f"Step 1: “{new}” -> “{old}”"])
        self.assertEqual(said("Bake at 350°F.", "Bake at 375°F."), ["Step 1: 350°F -> 375°F"])

    def test_a_wait_before_it_goes_in_the_oven_changes_the_oven_line(self):
        mix, bake = "Mix the dough.", "Bake at 350°F for 20 minutes."
        for whole in ("Chill for 1 hour before placing it in the oven at 350°F for 20 minutes.", "Rest the dough for 30 minutes before you bake it at 350°F for 20 minutes."):
            with self.subTest(whole):
                self.setUp()
                self.addCleanup(self.doCleanups)
                comp = self.really_made([mix, bake], {1: [mix], 2: [bake]})
                self.assertEqual(self.goes_over(comp, 1, whole), [mix, "Preheat the oven to 350°F only shortly before you need it.", whole])

    def test_a_person_s_words_in_the_oven_line_do_not_go_without_a_word(self):
        comp = self.really_made(["Mix the dough.", "Bake at 350°F for 20 minutes."], {1: ["Mix the dough."], 2: ["Bake at 350°F for 20 minutes."]})
        self.set_step(self.copied(), 0, "Preheat the oven to 350°F with my stone inside.")
        self.look(comp)
        self.set_step(self.original(), 1, "Fry for 20 minutes.")
        self.ai.replies += [answer({2: ["Fry for 20 minutes."]})] * 3
        item = self.look(comp)
        self.assertIn(easy_sync.OWN_LOST, item["ways"][easy_sync.TO_COPY]["unsure"])

    def test_a_line_that_waits_now_changes_what_the_oven_line_says(self):
        oven, bake = "Preheat the oven to 350°F.", "Bake the dough at 350°F for 20 minutes."
        whole = "Chill the dough for 1 hour, slice, then bake the dough at 350°F for 20 minutes."
        comp = self.really_made(["Mix the dough.", bake], {1: ["Mix the dough."], 2: [bake]})
        self.assertEqual(self.texts(self.copied()), [oven, "Mix the dough.", bake])
        self.set_step(self.original(), 1, whole)
        self.ai.replies += [answer({2: [whole]})] * 3
        self.assertTrue(self.look(comp))
        self.yes(comp)
        self.assertEqual(self.texts(self.copied()), ["Mix the dough.", "Preheat the oven to 350°F only shortly before you need it.", whole])
        self.quiet(comp)

    def test_a_wait_that_got_long_goes_before_the_oven_line(self):
        ours = ["Mix the dough.", "Rest the dough for 10 minutes.", "Bake at 350°F for 20 minutes."]
        oven = "Preheat the oven to 350°F."
        for longer, order in (("4 hours", ["Mix the dough.", "Rest the dough for 4 hours.", oven]), ("12 minutes", [oven, "Mix the dough.", "Rest the dough for 12 minutes."])):
            with self.subTest(longer):
                self.setUp()
                self.addCleanup(self.doCleanups)
                comp = self.pair_of(ours, [(oven, 3), *((t, n) for n, t in enumerate(ours, 1))])
                self.set_step(self.original(), 1, f"Rest the dough for {longer}.")
                self.look(comp)
                self.yes(comp)
                self.assertEqual(self.texts(self.copied()), [*order, ours[2]])
                self.quiet(comp)

    # --- two values change places -----------------------------------------------------------------

    def test_a_swap_in_the_original_goes_to_the_right_places(self):
        for auto in (False, True):
            for before, cut, after in SWAPS:
                for theirs in ([before], cut):
                    with self.subTest(before, auto=auto, steps=len(theirs)):
                        self.setUp()
                        comp = self.pair_of([before], [(t, 1) for t in theirs], auto)
                        self.set_step(self.original(), 0, after)
                        item = self.look(comp)
                        if not auto:
                            self.assertIn(" -> ", easy_sync.changes_text(item))
                            self.yes(comp)
                        kind = "temps" if "°F" in before else "times" if "minutes" in before else "amounts"
                        text = " ".join(self.texts(self.copied()))
                        self.assertEqual([v.key for v in values(text)[kind]], [v.key for v in values(after)[kind]])
                        self.quiet(comp)
                        self.doCleanups()

    def test_a_swap_in_the_copy_is_seen_and_never_put_in_the_wrong_place(self):
        for auto in (False, True):
            for before, _, after in SWAPS:
                with self.subTest(before, auto=auto):
                    self.setUp()
                    comp = self.pair_of([before], [(before, 1)], auto)
                    self.set_step(self.copied(), 0, after)
                    self.by_hand(comp, "changed places")
                    self.set_step(self.original(), 0, after)  # done by hand
                    self.look(comp)
                    self.quiet(comp)
                    self.doCleanups()

    def test_the_edit_after_a_swap_goes_to_the_same_place(self):
        """The fault of before: 450°F came to stand on the bake of 15 minutes."""
        for auto in (False, True):
            with self.subTest(auto=auto):
                self.setUp()
                comp = self.pair_of([BAKE], [(BAKE, 1)], auto)
                self.set_step(self.original(), 0, SWAPPED)
                self.look(comp)
                last = SWAPPED.replace("425", "450")
                self.set_step(self.original(), 0, last)
                if self.look(comp):
                    self.yes(comp)
                self.assertEqual(self.texts(self.copied()), [last])
                self.quiet(comp)
                self.doCleanups()

    def test_the_words_change_places_and_the_numbers_stay(self):
        self.assertTrue(said("Mix 2 cups milk and 1 cup cream.", "Mix 2 cups cream and 1 cup milk."))
        self.assertTrue(said("Fry the onions for 2 minutes, then simmer the sauce for 20 minutes.",
                             "Simmer the sauce for 2 minutes, then fry the onions for 20 minutes."))
        comp = self.pair_of(["Mix 2 cups milk and 1 cup cream."], [("Mix 2 cups milk and 1 cup cream.", 1)])
        self.set_step(self.copied(), 0, "Mix 4 cups cream and 3 cups milk.")
        self.by_hand(comp)

    def test_only_other_words_or_another_order_with_its_own_words_is_no_change(self):
        for old, new in (("Add 2 cups milk and 1 cup cream.", "Pour in 1 cup cream and 2 cups milk."), (BAKE, "Now bake at 425°F for 15 minutes, and then at 350°F for 30 minutes!"),
                         ("Bake for 15 minutes at 350°F.", "Bake at 350°F for 15 minutes."), ("Simmer 1 and 1/2 hours.", "Simmer 1½ hours."),
                         ("Chill 1 and a half hours.", "Chill 1 1/2 hours."), ("Fry the onions 2 minutes, then simmer the sauce 20 minutes.",
                                                                              "Simmer the sauce 20 minutes after you fry the onions 2 minutes.")):
            self.assertEqual(said(old, new), [], (old, new))

    def test_a_copy_with_its_steps_in_an_order_of_its_own_gets_no_card(self):
        ours = "Toast the rice for 5 minutes, then simmer the sauce for 20 minutes and add 2 cups milk."
        comp = self.pair_of([ours], [("Simmer the sauce for 20 minutes.", 1), ("Toast the rice for 5 minutes.", 1), ("Add 2 cups milk.", 1)])
        pair = self.store.pair(self.id)
        pair["sync"].pop("reads")  # also when it is read again
        self.store.set_pair(self.id, pair)
        self.quiet(comp)
        self.set_step(self.original(), 0, ours.replace("20", "25"))
        self.look(comp)
        self.yes(comp)
        self.assertEqual(self.texts(self.copied())[:2], ["Simmer the sauce for 25 minutes.", "Toast the rice for 5 minutes."])

    # --- the same value twice, and values that differ already --------------------------------------

    def test_the_same_value_twice_is_not_guessed(self):
        text = "Bake at 350°F for 10 minutes, turn, then at 350°F for 20 minutes."
        for auto in (False, True):
            for side in ("original", "copied"):
                with self.subTest(side, auto=auto):
                    self.setUp()
                    comp = self.pair_of([text], [(text, 1)], auto)
                    self.set_step(getattr(self, side)(), 0, text.replace("then at 350", "then at 400"))
                    if side == "original":  # the AI has to make it again, and does not answer here
                        self.ai.replies.append("nonsense")
                    self.by_hand(comp)
                    self.doCleanups()

    def test_the_old_number_about_something_else_is_left_alone(self):
        """Left different: 10 and 20 minutes here, 20 and 30 there. The 20 there is not the 20 here."""
        ours, theirs = "Bake for 10 minutes, turn, bake for 20 minutes.", "Bake for 20 minutes, turn, bake for 30 minutes."
        for side, last in (("original", ours.replace("20", "25")), ("copied", theirs.replace("20", "25"))):
            with self.subTest(side):
                self.setUp()
                comp = self.pair_of([ours], [(theirs, 1)], auto=True)
                self.set_step(getattr(self, side)(), 0, last)
                self.by_hand(comp, "not certain")
                self.doCleanups()
        self.assertEqual(unplaced(*(placed([t], "times") for t in (ours, theirs))), {1})
        self.assertEqual(unplaced(*(placed([t], "times") for t in (ours, ours))), set())

    def test_a_value_about_another_food_is_not_overwritten(self):
        comp = self.pair_of(["Add 2 cups water."], [("Add 2 cups stock.", 1)], auto=True)
        self.set_step(self.original(), 0, "Add 3 cups water.")
        self.by_hand(comp, "something else")
        self.set_step(self.original(), 0, "Add 2 cups water.")
        self.look(comp)
        self.set_step(self.copied(), 0, "Add 3 cups stock.")
        self.by_hand(comp, "something else")

    # --- pairs from an older version ---------------------------------------------------------------

    def test_a_pair_that_is_out_of_step_already_is_noticed(self):
        for side in ("original", "copy"):
            for before, cut, after in SWAPS:
                for theirs in ([before], cut):
                    with self.subTest(before, side=side, steps=len(theirs)):
                        self.setUp()
                        comp = self.pair_of([before], [(t, 1) for t in theirs], auto=True)
                        if side == "original":
                            self.set_step(self.original(), 0, after)
                        elif len(theirs) > 1:
                            continue
                        else:
                            self.set_step(self.copied(), 0, after)
                        self.as_an_older_version_saved(side)
                        item = self.by_hand(comp, "in other places")
                        self.assertIn("in the copy", easy_sync.changes_text(item))
                        self.look(comp)  # it stays until someone answers
                        self.assertEqual(len(self.queue.waiting()), 1)
                        self.set_step(self.original(), 0, before if side == "original" else after)
                        self.look(comp)
                        self.quiet(comp)
                        self.doCleanups()

    def test_an_edit_after_the_old_fault_is_not_put_on_the_wrong_place(self):
        comp = self.pair_of([BAKE], [(BAKE, 1)], auto=True)
        self.set_step(self.original(), 0, SWAPPED)
        self.as_an_older_version_saved("original")
        self.set_step(self.original(), 0, SWAPPED.replace("425", "450"))
        self.by_hand(comp, "in other places")

    def test_done_by_hand_settles_it(self):
        comp = self.pair_of([BAKE], [(BAKE, 1)])
        self.set_step(self.original(), 0, SWAPPED)
        self.as_an_older_version_saved("original")
        self.by_hand(comp)
        self.yes(comp)
        self.quiet(comp)
        self.set_step(self.original(), 0, SWAPPED.replace("425", "450"))  # they are different now, so this is not certain
        self.by_hand(comp, "not certain")

    def test_other_edits_do_not_go_with_it(self):
        """Putting the swap right in Mealie does not count for another value of that step."""
        comp = self.pair_of([BAKE], [(BAKE, 1)])
        self.set_step(self.original(), 0, SWAPPED)
        self.as_an_older_version_saved("original")
        self.set_step(self.original(), 0, BAKE.replace("15 minutes", "18 minutes"))
        self.by_hand(comp)

    # --- steps that were split and joined ----------------------------------------------------------

    def test_an_amount_that_went_to_another_step_is_one_change(self):
        comp = self.pair_of(["Bake the cake for 15 minutes and add 1 cup water.", "Toast the rice for 5 minutes, then add 2 cups milk."],
                            [("Bake the cake for 15 minutes.", 1), ("Add 1 cup water.", 1), ("Toast the rice for 5 minutes.", 2), ("Add 2 cups milk.", 2)])
        for n, text in enumerate(("Bake the cake for 15 minutes.", "Add 1 cup water; toast the rice for 5 minutes, then add 2 cups milk.")):
            self.original()["recipeInstructions"][n]["text"] = text
        self.saved(self.original())
        self.look(comp)
        self.assertEqual(len(self.queue.waiting()), 1)

    def test_a_step_a_person_joined_is_not_moved(self):
        """It would take "Bake at 325°F" along, and leave "Then at 375°F" before it."""
        bread, bake, crust = "Bake the bread at 325°F for 5 minutes.", "Bake at 350°F for 15 minutes, then at 375°F for 8 minutes.", "Fry the onions for 10 minutes."
        for settled in (False, True):
            with self.subTest(settled=settled):
                self.setUp()
                joined = [("Bake the bread at 325°F for 5 minutes; bake at 350°F for 15 minutes.", 1), ("Then at 375°F for 8 minutes.", 2), (crust, 3)]
                comp = self.pair_of([bread, bake, crust], joined if settled else
                                    [(bread, 1), ("Bake at 350°F for 15 minutes.", 2), ("Then at 375°F for 8 minutes.", 2), (crust, 3)])
                if not settled:
                    self.copied()["recipeInstructions"] = [step(t, n) for n, (t, _) in enumerate(joined)]
                    self.saved(self.copied())
                self.original()["recipeInstructions"] = [self.original()["recipeInstructions"][n] for n in (1, 2, 0)]
                self.saved(self.original())
                self.look(comp)
                self.assertTrue(self.queue.waiting())
                for item in self.queue.waiting():
                    self.assertNotIn("to-copy", easy_sync.ready_ways(item))
                self.doCleanups()

    def test_nothing_is_said_twice_or_lost(self):
        ours = ["Add 2 cups flour.", "Add 1 cup milk."]
        for before, after, words in ((["Add 2 cups flour.", "Add 1 cup milk."], ["Add 2 cups flour.", "Add 1 cup milk."], ""),
                                     (["Add 2 cups flour and 1 cup milk."], ["Add 2 cups flour and 1 cup milk.", "Add 1 cup milk."], "more often"),
                                     (["Add 2 cups flour.", "Add 1 cup milk."], ["Add 2 cups flour."], "no longer"),
                                     (["Add 2 cups flour."], ["Add 2 cups flour."], "")):
            found = easy_sync._twice_or_lost(ours, before, after)
            self.assertEqual(bool(found), bool(words), found)
            self.assertIn(words, found)
        self.assertIn("no longer", easy_sync._twice_or_lost([BAKE], ["Bake at 425°F.", "Then at 350°F."], ["Bake at 425°F."]))

    def test_an_ai_that_swaps_two_values_is_refused(self):
        def made(_, original, numbers, style):
            return {n: [{"text": t, "from": n, "kind": "action", "title": ""} for t in wrong] for n in numbers}, [], "m"
        text = "Fry the onions for 2 minutes, then simmer the sauce for 20 minutes."
        for wrong, fine in ((["Fry the onions for 20 minutes.", "Simmer the sauce for 2 minutes.", "Add 1 cup milk."], False),
                            (["Fry the onions for 2 minutes.", "Simmer the sauce for 20 minutes.", "Add 1 cup milk."], True)):
            with self.subTest(fine=fine), mock.patch.object(easy_sync, "_new_items", made):
                self.setUp()
                comp = self.pair_of([text], [("Fry the onions for 2 minutes.", 1), ("Simmer the sauce for 20 minutes.", 1)])
                self.set_step(self.original(), 0, text[:-1] + " and add 1 cup milk.")
                item = self.look(comp)
                self.assertEqual(easy_sync.ready_ways(item), ["to-copy"] if fine else [])
                self.doCleanups()

    def test_both_changed_each_in_another_way(self):
        """Only a part would go over, and the rest would stay different without a word."""
        comp = self.pair_of([BAKE], [("Bake at 425°F for 15 minutes.", 1), ("Then at 350°F for 30 minutes.", 1)])
        self.set_step(self.original(), 0, SWAPPED)
        self.set_step(self.copied(), 1, "Then at 350°F for 40 minutes.")
        self.look(comp)
        for item in self.queue.waiting():
            if len(item["changes"]) > 1:
                self.assertNotIn("to-original", easy_sync.ready_ways(item))
        self.assertTrue(self.queue.waiting())

    def test_the_other_recipe_keeps_no_other_value_without_a_word(self):
        """The copy got 3 cups and the original a swap: a yes to one card may not leave 2 and 3 cups."""
        ours = "Steam the carrots for 2 minutes and add 2 cups stock and bake the bread for 10 minutes."
        comp = self.pair_of([ours], [("Steam the carrots for 2 minutes.", 1), ("Add 2 cups stock.", 1), ("Bake the bread for 10 minutes.", 1)])
        self.set_step(self.copied(), 1, "Add 3 cups stock.")
        self.set_step(self.original(), 0, "Steam the carrots for 10 minutes and add 2 cups stock and bake the bread for 2 minutes.")
        self.look(comp)
        for item in self.queue.waiting():
            if any("3 cups" in line for lines in item["changes"].values() for line in lines):
                self.assertNotIn("to-copy", easy_sync.ready_ways(item))

    def test_a_time_that_moved_does_not_tell_which_temperature_it_is(self):
        comp = self.pair_of(["Bake at 400°F for 15 minutes, then at 350°F for 20 minutes."],
                            [("Bake at 350°F for 20 minutes, then at 400°F for 15 minutes.", 1)], auto=True)
        self.set_step(self.original(), 0, "Bake at 400°F for 20 minutes, then at 425°F for 15 minutes.")
        self.by_hand(comp)

    def test_a_number_the_copy_has_twice_is_not_certain(self):
        comp = self.pair_of(["Bake at 425°F for 20 minutes, then at 350°F for 10 minutes."],
                            [("Bake at 350°F for 20 minutes.", 1), ("Then at 425°F for 20 minutes.", 1)], auto=True)
        self.set_step(self.copied(), 1, "Then at 425°F for 30 minutes.")
        self.by_hand(comp, "not certain")

    def test_a_value_the_step_has_for_another_thing(self):
        """Left different: the rice takes 2 minutes here and 15 there. The 15 of the original is the bread's."""
        comp = self.pair_of(["Bake the bread for 15 minutes; toast the rice for 2 minutes."],
                            [("Bake the bread for 15 minutes.", 1), ("Toast the rice for 15 minutes.", 1)], auto=True)
        self.set_step(self.copied(), 1, "Toast the rice for 10 minutes.")
        self.by_hand(comp)

    def test_a_step_of_the_copy_for_two_of_the_original(self):
        ours = ["Fry the onion for 2 minutes until done.", "Rest the dough for 2 minutes until done."]
        comp = self.pair_of(ours, [("Fry the onion for 10 minutes until done; rest the dough for 2 minutes until done.", 1)], auto=True)
        self.set_step(self.original(), 0, "Fry the onion for 15 minutes until done.")
        self.by_hand(comp)

    def test_a_value_the_copy_no_longer_has_does_not_make_the_other_one_certain(self):
        comp = self.pair_of(["Bake at 425°F for 20 minutes, then at 425°F for 30 minutes."], [("Bake at 425°F for 30 minutes.", 1)], auto=True)
        self.set_step(self.copied(), 0, "Bake at 425°F for 20 minutes.")
        self.by_hand(comp)

    def test_steps_that_were_joined_are_one_change_also_with_a_number_that_was_there(self):
        """"Step 2 removed" alone would take its temperature out of the copy, while the original says it in step 1 now."""
        first, second = "Bake the bread at 375°F for 30 minutes.", "Bake at 375°F for 30 minutes, then at 425°F for 5 minutes."
        comp = self.pair_of([first, second], [(first, 1), ("Bake at 375°F for 30 minutes.", 2), ("Then at 425°F for 5 minutes.", 2)])
        self.original()["recipeInstructions"] = [step(first[:-1] + "; b" + second[1:])]
        self.saved(self.original())
        self.look(comp)
        self.assertEqual(len(self.queue.waiting()), 1)
        [item] = self.queue.waiting()
        self.assertIn("removed", easy_sync.changes_text(item))
        self.assertIn("Step 1", easy_sync.changes_text(item))

    def test_steps_changed_in_both_and_an_amount_in_the_copy(self):
        """The new steps of the original go over; the copy's own 4 cups would stay without a word."""
        comp = self.pair_of(["Bake the cake for 20 minutes; add 1 cup cream.", "Simmer the sauce for 2 minutes.", "Fry the onion for 30 minutes."],
                            [("Bake the cake for 20 minutes, then add 1 cup cream.", 1), ("Simmer the sauce for 2 minutes.", 2), ("Fry the onion for 30 minutes.", 3)])
        for recipe, texts in ((self.original(), ["Bake the cake for 20 minutes; add 1 cup cream.", "Simmer the sauce for 2 minutes; fry the onion for 30 minutes."]),
                              (self.copied(), ["Bake the cake for 20 minutes.", "Add 4 cups cream.", "Simmer the sauce for 2 minutes.", "Fry the onion for 5 minutes."])):
            recipe["recipeInstructions"] = [step(t, n) for n, t in enumerate(texts)]
            self.saved(recipe)
        self.look(comp)
        for item in self.queue.waiting():
            if "copy" in item["changes"]:
                self.assertNotIn("to-copy", easy_sync.ready_ways(item))

    # --- how amounts and times are read ------------------------------------------------------------

    def test_a_teaspoon_is_not_a_tablespoon(self):
        for one, two, same in (("1 t salt", "1 T salt", False), ("1 tsp salt", "1 T salt", False), ("1 t salt", "1 tsp salt", True),
                               ("1 T salt", "1 tbsp salt", True), ("1 Tsp salt", "1 tsp salt", True)):
            self.assertEqual(easy_sync._same_line(*(easy_sync.line_facts({"note": x}) for x in (one, two))), same, (one, two))
        self.assertEqual(said("Add 1 t salt.", "Add 1 T salt."), ["Step 1: 1 t -> 1 T"])
        self.assertEqual(said("Add 1 T salt.", "Add 1 tablespoon salt."), [])

    def test_a_line_saved_before_that_was_read_gives_no_card(self):
        old = {**easy_sync.line_facts({"note": "1 T salt"}), "unit": "t"}
        self.assertTrue(easy_sync._same_line(old, easy_sync.line_facts({"note": "1 T salt"})))

    def test_a_saved_unit_with_a_dot_gives_no_card(self):
        for name in ("Tbsp.", "oz.", "t.", "pkt.", "cup"):
            line = {"quantity": 1, "unit": {"name": name}, "food": {"name": "flour"}, "note": "", "referenceId": "a"}
            now = easy_sync.snap({"recipeIngredient": [line], "recipeInstructions": []})
            saved = {**now, "lines": [{**now["lines"][0], "unit": name.lower()}]}  # as an earlier build read it
            base = easy_sync._upgraded({"v": 2, "original": saved, "copy": saved, "refs": {}})
            self.assertEqual(easy_sync.differences(base["original"], now), [], name)
            other = easy_sync.snap({"recipeIngredient": [{**line, "quantity": 2}], "recipeInstructions": []})
            self.assertEqual(len(easy_sync.differences(base["original"], other)), 1, name)

    def test_the_whole_amount_is_on_the_card(self):
        def lines(*notes):
            return easy_sync.differences(*(easy_sync.snap({"recipeIngredient": [{"note": x, "referenceId": "a"}]}) for x in notes))
        self.assertEqual(lines("2 and 1/2 cups milk", "3 and 1/2 cups milk"), ["Milk: 2 1/2 cups -> 3 1/2 cups"])
        for text in ("2 and 1/2 cups milk", "2 and a 1/2 cups milk", "2 and a half cups milk", "2 **and 1/2** cups milk"):
            self.assertEqual(easy_sync.line_facts({"note": text})["amount"], [2.5], text)
            self.assertEqual(lines(text, text.replace("2 ", "3 ", 1)), ["Milk: 2 1/2 cups -> 3 1/2 cups"])
        self.assertEqual(lines("2 and a 1/2 cups milk", "2 1/2 cups milk"), [])
        for one, two in (("1 and a half hours", "2 and a half hours"), ("1 hour and a half", "1 hour"), ("one and a half hours", "2 hours"),
                         ("2 and 1/2 hours", "3 and 1/2 hours"), ("1 and a 1/2 hours", "2 and a 1/2 hours")):
            self.assertEqual(said(f"Chill for {one}.", f"Chill for {two}."), [f"Step 1: {one} -> {two}"])

    def test_overnight_leaves_a_right_sentence_or_goes_by_hand(self):
        for before, after, want in (("Rest the dough overnight.", "Rest the dough for 2 hours.", True), ("Rest the dough for 2 hours.", "Rest the dough overnight.", True),
                                    ("Chill the pie in the fridge for about 2 hours.", "Chill the pie in the fridge overnight.", True), ("Leave the overnight dough.", "Leave the 2 hours dough.", False)):
            with self.subTest(before):
                self.setUp()
                comp = self.pair_of([before], [(before, 1)])
                self.set_step(self.copied(), 0, after)
                if want:
                    self.look(comp)
                    self.yes(comp)
                    self.assertEqual(self.texts(self.original()), [after])
                else:
                    self.by_hand(comp)
                self.doCleanups()

    def test_the_places_of_values(self):
        def wrong(one, two, kind="times"):
            return astray(placed([one], kind), placed([two], kind))
        self.assertEqual(wrong(BAKE, BAKE), {})
        self.assertEqual(wrong(BAKE, SWAPPED, "temps"), {0: True, 1: True})
        self.assertEqual(wrong("Fry 2 minutes, simmer 20 minutes.", "Simmer 20 minutes, fry 2 minutes."), {})


for _name in [n for n in dir(SyncTest) if n.startswith("test_")]:  # those run in their own file
    if _name not in PlacesTest.__dict__:
        setattr(PlacesTest, _name, None)
del SyncTest

if __name__ == "__main__":
    unittest.main()
