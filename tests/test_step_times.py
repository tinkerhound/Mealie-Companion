"""The time a step says, in Mealie's own field for it (STEP_TIMES)."""

import unittest
from unittest import mock

from companion.cleanup_checks import check_suggestion
from companion.history import recipe_changes
from companion.measure_feature import MeasureSettings, plan
from companion.step_times import fill, follow, says_so, stated, words
from companion.store import SnapshotStore
from companion.web.history_page import before_after
from companion.writer import MARKERS, undo
from tests.test_measure_feature import ServiceTest, recipe

M, H = 60, 3600
TIMES = MeasureSettings(times=True)


def step(text, seconds=None):
    return {"text": text, "title": "", "durationSeconds": seconds}


class TextTests(unittest.TestCase):
    def check(self, want, *texts):
        for text in texts:
            self.assertEqual(stated(text), want, text)

    def test_one_time(self):
        self.check(25 * M, "Bake for 25 minutes.", "Bake 25 min. at 350°F.", "Bake for about 25 minutes, until golden")
        self.check(90 * M, "Simmer 1 hour 30 minutes.", "Simmer for 1 hour and 30 minutes", "Simmer 1 1/2 hours", "Simmer 1½ hours", "Simmer 1.5 hrs")
        self.check(30 * M, "Rest for half an hour.", "Cook 1/2 hour", "Boil thirty minutes")
        self.check(H, "Chill for an hour.", "Bake for 1h")
        self.check(90, "Heat 1 minute 30 seconds")

    def test_the_lower_one_of_a_range_as_mealie_does(self):
        self.check(25 * M, "Bake 25-30 minutes", "Bake for 25 to 30 min.", "Bake 25 – 30 minutes", "Bake 25 or 30 minutes")
        self.check(45 * M, "Chill 45 minutes to 1 hour.", "Bake for 45 minutes to an hour")
        self.check(H, "Cook for 1 to 1 1/2 hours")
        self.check(30, "Microwave for 30 seconds to 1 minute")

    def test_with_more_the_one_to_set_a_timer_for(self):
        self.check(20 * M, "Fry the onions 5 minutes, then add the stock and simmer 20 minutes.")
        self.check(H, "Knead for 8 minutes. Let rise 1 hour.")
        self.check(10 * M, "Grill 5 minutes per side, about 10 minutes total.")
        self.check(15 * M, "Bring to a boil, then simmer for 15-20 minutes, stirring every 5 minutes.")

    def test_more_minutes_are_a_time_but_never_only_a_part_of_it(self):
        self.check(5 * M, "Bake for 5 more minutes.", "Bake 5 further minutes.", "Stir and bake 5 additional minutes.", "Bake another 5 minutes.", "Bake 5 minutes longer.", "Bake five more minutes, until golden.")
        self.check(20 * M, "Bake 20 to 25 more minutes.")
        self.check(None, "Cook 5 minutes, turn, cook 5 more minutes.", "Simmer 10 minutes. Stir and cook 5 more minutes.", "Simmer 20 minutes, add the peas and cook a few more minutes.",
                   "Simmer 20 minutes, stir in the cream and cook another minute.", "Fry 3 minutes, then add the garlic and bake 20 minutes longer.", "Bake 30 minutes. Remove the foil and brown 10 further minutes.",
                   "Cook until brown, turn, cook 5 more minutes.", "After 20 minutes, turn it and bake 10 more minutes.", "Cook 5 more minutes. Let rest 10 minutes.")
        self.check(None, "Cook for a while, 15 minutes more.", "Cook briefly, turn, cook 15 more minutes.", "Saute the onions, then add the garlic and cook 1 minute longer.")
        self.check(10 * M, "Grill 5 minutes, turn, grill 5 more minutes, about 10 minutes total.")

    def test_none_when_it_is_not_certain(self):
        self.check(None, "Bake 15 minutes, turn, bake 15 minutes more.", "Cook 2 minutes. Flip and cook 2 minutes.",
                   "Stir constantly for 40 minutes, let stand 1 minute.", "Cook on low for 6 to 8 hours or on high for 3 to 4 hours.",
                   "If it is dry, cook 5 minutes.", "Refrigerate for 2 hours or overnight.", "Bake the cookies 10 minutes. Cool for 5 minutes.")

    def test_a_time_that_is_not_how_long_it_takes(self):
        self.check(None, "Mix well.", "", None, "Stir every 5 minutes.", "After 20 minutes, turn the pan.", "Preheat the oven 30 minutes before baking.",
                   "Grill 5 minutes on each side.", "Roast 20 minutes per pound.", "Chill for up to 24 hours.", "Use 5-minute rice.",
                   "Keeps for 3 days in the fridge.", "It can be stored 2 hours.", "Marinate overnight.", "Cook 0 minutes")
        self.check(25 * M, "Bake for 25 minutes, turning after 10 minutes.")
        self.check(30 * M, "Bake 30 minutes, uncover for the last 5 minutes.")
        self.check(5 * M, "Rest 5 minutes before slicing.")

    def test_words(self):
        self.assertEqual([words(x) for x in (30, 60, 25 * M, 90 * M, H, 2 * H + 90)],
                         ["30 seconds", "1 minute", "25 minutes", "1 hour 30 minutes", "1 hour", "2 hours 1 minute 30 seconds"])


class StepTests(unittest.TestCase):
    def test_only_where_one_lacks(self):
        steps = [step("Bake 25 minutes."), step("Bake 25 minutes.", 1200), step("Mix.")]
        self.assertEqual([s["durationSeconds"] for s in fill(steps)], [1500, 1200, None])

    def test_a_mealie_without_the_field_gets_nothing(self):
        self.assertTrue(plan(recipe(steps=["Bake 25 minutes."]), TIMES).empty)

    def test_only_in_english(self):
        german = {**recipe(), "recipeInstructions": [step("Die Suppe mit dem Gemüse und der Brühe kochen, alle 10 Minuten rühren und nicht zu heiß werden lassen.")]}
        french = {**recipe(), "recipeInstructions": [step("Laisser cuire la soupe avec les légumes dans une casserole, remuer toutes les 10 minutes et servir.")]}
        self.assertTrue(plan(german, TIMES).empty)
        self.assertTrue(plan(french, TIMES).empty)

    def test_a_time_goes_along_with_its_words(self):
        old = [step("Bake 25 minutes.", 1500), step("Rest.", 600)]
        new = follow(old, [step("Bake 30 minutes.", 1500), step("Rest well.", 600)])
        self.assertEqual([s["durationSeconds"] for s in new], [1800, 600])
        self.assertTrue(says_so(new[0]))

    def test_clearer_steps_may_split_and_join_them(self):
        """A time that only repeats the words is no reason to refuse new steps; one that says more still is."""
        reply = {"steps": [{"text": "Fry the onions for 5 minutes.", "from": [1]}, {"text": "Simmer for 20 minutes.", "from": [1]}], "additions": []}
        old = [step("Fry the onions 5 minutes, then simmer 20 minutes.", 20 * M)]
        result = check_suggestion(old, [], reply)
        self.assertEqual((result.problems, [s["durationSeconds"] for s in result.steps]), ([], [5 * M, 20 * M]))
        old[0]["durationSeconds"] = 23 * M
        self.assertTrue([p for p in check_suggestion(old, [], reply).problems if "a time" in p])


class LoopTests(ServiceTest):
    STEPS = ("Mix the flour and sugar.", "Bake at 350°F for 25 to 30 minutes.")

    def only(self, **changes):
        return self.companion(**{"step_times": True, "measure_steps": False, "measure_lines": "off", "measure_note": False, **changes})

    def times(self, slug):
        return [s["durationSeconds"] for s in self.fake.recipes[slug]["recipeInstructions"]]

    def person(self, slug, **changes):
        self.fake.recipes[slug]["recipeInstructions"][1].update(changes)
        self.fake.recipes[slug]["updatedAt"] = self.fake.now()

    def history(self, slug):
        return SnapshotStore(self.data).history(self.fake.recipes[slug]["id"])

    def test_a_new_recipe_gets_them_once(self):
        comp = self.only()
        slug = self.add(comp, steps=self.STEPS)
        self.cycles(comp)
        self.assertEqual(self.times(slug), [None, 1500])
        self.assertEqual(self.now(slug), (["", ""], list(self.STEPS), []))
        self.cycles(comp, 3), self.cycles(self.only(), 2)
        self.assertEqual(len(self.history(slug)), 2)  # the ingredients, and this

    def test_in_one_write_with_the_measurements(self):
        comp = self.companion(step_times=True)
        slug = self.add(comp, steps=self.STEPS)
        self.cycles(comp)
        self.assertEqual(self.times(slug), [None, 1500])
        self.assertIn("350°F (175°C)", self.now(slug)[1][1])
        self.assertEqual(len(self.history(slug)), 2)
        undo(self.client, SnapshotStore(self.data), slug)
        self.assertEqual((self.times(slug), self.now(slug)[1]), ([None, None], list(self.STEPS)))

    def test_off_older_and_there_already(self):
        old = self.fake.add_recipe("Old", ["1 cup flour"], steps=list(self.STEPS))["slug"]
        comp = self.only()
        slug = self.add(comp, steps=self.STEPS)
        self.person(slug, durationSeconds=1200)
        self.cycles(comp)
        self.assertEqual((self.times(old), self.times(slug)), ([None, None], [None, 1200]))
        off = self.only(step_times=False)
        other = self.add(off, steps=self.STEPS, name="Pie")
        self.cycles(off)
        self.assertEqual(self.times(other), [None, None])

    def test_it_follows_a_persons_edit_of_the_words(self):
        comp = self.only()
        slug = self.add(comp, steps=self.STEPS)
        self.cycles(comp)
        self.person(slug, text="Bake at 350°F for 40 minutes.")
        self.cycles(comp)
        self.assertEqual(self.times(slug), [None, 2400])
        undo(self.client, SnapshotStore(self.data), slug)  # the edit of the person stays
        self.assertEqual((self.times(slug)[1], self.now(slug)[1][1]), (1500, "Bake at 350°F for 40 minutes."))

    def test_a_step_that_says_something_else_now(self):
        """Nothing in the words is as it was: the time Companion gave it may not stay with them."""
        for text, seconds in (("Add the sugar.", None), ("Simmer the sauce 40 minutes.", 2400), ("Chill 1 hour or overnight.", None)):
            with self.subTest(text):
                comp = self.only()
                slug = self.add(comp, steps=self.STEPS, name=text)
                self.cycles(comp)
                self.person(slug, text=text)
                self.cycles(comp)
                self.assertEqual((self.times(slug), self.now(slug)[1][1]), ([None, seconds], text))
                writes = len(self.history(slug))
                self.cycles(comp)
                self.assertEqual(len(self.history(slug)), writes)
                undo(self.client, SnapshotStore(self.data), slug), undo(self.client, SnapshotStore(self.data), slug)
                self.assertEqual((self.times(slug), self.now(slug)[1][1]), ([None, None], text))

    def test_with_the_words_of_another_step(self):
        comp = self.only()
        slug = self.add(comp, steps=("Add the sugar.", "Bake it 45 minutes."))
        self.cycles(comp)
        self.person(slug, text="Add the sugar.")
        self.cycles(comp)
        self.assertEqual(self.times(slug), [None, None])

    def test_a_step_a_person_took_out_or_moved(self):
        comp = self.only()
        slug = self.add(comp, steps=("Boil the potatoes 20 minutes.", "Fry the onions 10 minutes.", "Bake it 45 minutes."))
        self.cycles(comp)
        steps = self.fake.recipes[slug]["recipeInstructions"]
        steps[:] = [steps[2], steps[0]]
        self.fake.recipes[slug]["updatedAt"] = self.fake.now()
        self.cycles(comp)
        self.assertEqual(self.times(slug), [2700, 1200])

    def test_a_time_a_person_set_or_took_away_stays(self):
        for seconds in (3000, None):
            with self.subTest(seconds):
                comp = self.only()
                slug = self.add(comp, steps=self.STEPS, name=f"Cake {seconds}")
                self.cycles(comp)
                self.person(slug, durationSeconds=seconds, text="Bake at 350°F for 40 minutes.")
                self.cycles(comp)
                self.assertEqual(self.times(slug), [None, seconds])

    def test_after_an_undo_not_again(self):
        comp = self.only()
        slug = self.add(comp, steps=self.STEPS)
        self.cycles(comp)
        undo(self.client, SnapshotStore(self.data), slug)
        self.cycles(comp, 4)
        self.assertEqual(self.times(slug), [None, None])
        self.assertIn("undone", self.fake.recipes[slug]["extras"][MARKERS["measure"]])

    def test_an_edit_keeps_the_brackets_known(self):
        """With the brackets switched off meanwhile, a new time must not make Companion forget its own bracket."""
        comp = self.companion(step_times=True)
        slug = self.add(comp, steps=self.STEPS)
        self.cycles(comp)
        text = self.now(slug)[1][1]
        self.person(slug, text=text.replace("25 to 30", "40"))
        self.cycles(self.only())
        self.assertEqual(self.times(slug)[1], 2400)
        self.person(slug, text=self.now(slug)[1][1].replace("350°F", "375°F"))
        self.cycles(self.companion(step_times=True))
        self.assertEqual(self.now(slug)[1][1], "Bake at 375°F (190°C) for 40 minutes.")

    def test_a_dry_run_writes_nothing(self):
        comp = self.only(dry_run=True)
        slug = self.add(comp, steps=self.STEPS)
        self.cycles(comp)
        self.assertEqual((self.times(slug), self.history(slug)), ([None, None], []))
        from companion.preview import PreviewStore
        self.assertEqual(PreviewStore(self.data).all()[0]["measures"], ["Step 2, its time: 25 minutes"])

    def test_the_history_shows_the_time(self):
        comp = self.only()
        slug = self.add(comp, steps=self.STEPS)
        self.cycles(comp)
        [steps] = before_after(recipe_changes(self.data)[0], self.history(slug)[-1][1])
        self.assertEqual(([x["time"] for x in steps["old"]], [x["time"] for x in steps["new"]]), (["", ""], ["", "25 minutes"]))

    def test_waits_for_new_steps(self):
        comp = self.only()
        with mock.patch("companion.measure_feature.steps_wait", side_effect=lambda s, rid, settings: settings.in_steps):
            slug = self.add(comp, steps=self.STEPS)
            self.cycles(comp)
            self.assertEqual(self.times(slug), [None, None])
        self.cycles(comp)
        self.assertEqual(self.times(slug), [None, 1500])


if __name__ == "__main__":
    unittest.main()
