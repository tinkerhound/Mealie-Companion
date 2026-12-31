"""Baker's percentages in a note of their own (BAKERS_PERCENT)."""

import dataclasses
import random
import unittest
from types import SimpleNamespace

from companion import bakers
from companion.history import describe_change, recipe_changes
from companion.measure_feature import MeasureSettings, name_of, no_percents, plan
from companion.preview import PreviewStore, mark, no_percents_of
from companion.store import SnapshotStore
from companion.writer import MARKERS, undo
from tests import test_measure_feature as feature
from tests.test_measure_feature import line, recipe

ON = MeasureSettings(bakers=True)
BREAD = [line(500, "gram", "bread flour"), line(325, "gram", "water"), line(10, "gram", "salt"), line(5, "gram", "instant yeast")]


def said(lines, steps=("Knead and bake.",), **more):
    notes = plan({**recipe(lines, steps), **more}, ON).changes.get("notes") or [{"text": ""}]
    return notes[0]["text"]


class TextTests(unittest.TestCase):
    def test_by_weight(self):
        self.assertEqual(said(BREAD), "Flour 100%, water 65%, salt 2%, instant yeast 1%.")
        two = [line(400, "gram", "bread flour"), line(100, "gram", "dark rye flour"), line(100, "gram", "sourdough starter"), *BREAD[1:3]]
        self.assertEqual(said(two), "Flour 100%, water 65%, sourdough starter 20%, salt 2%.")
        self.assertEqual(said([line(1, "pound", "flour"), line(10, "ounce", "milk"), line(2, "gram", "dry yeast")]), "Flour 100%, milk 62%, dry yeast 0.4%.")

    def test_by_cup_and_spoon_it_says_about(self):
        cups = [line(4, "cup", "flour"), line(1.5, "cup", "warm water"), line(2, "teaspoon", "salt"), line(1, "tablespoon", "yeast"), line(2, "tablespoon", "butter", "melted")]
        self.assertEqual(said(cups), "Flour 100%, warm water about 70%, salt about 2.4%, yeast about 1.8%, butter about 5.7%.")
        self.assertEqual(said([*BREAD[:2], line(1, "teaspoon", "yeast")]), "Flour 100%, water 65%, yeast about 0.6%.")

    def test_not_counted_is_named(self):
        more = [line(50, "cup", "seeds"), line(0, None, "pepper", "to taste"), line(2, None, "eggs"), line(1, "tablespoon", "oil", "for the bowl"), line(1, "teaspoon", "sugar", "divided")]
        self.assertEqual(said([*BREAD, *more]), "Flour 100%, water 65%, salt 2%, instant yeast 1%. Not counted: seeds, pepper, eggs, oil, sugar.")
        self.assertEqual(said([*BREAD[:2], BREAD[3], line(2, "teaspoon", "kosher salt")]), "Flour 100%, water 65%, instant yeast 1%. Not counted: kosher salt.")

    def test_nothing_with_a_food_it_does_not_know_or_one_that_is_not_only_for_the_dough(self):
        for more in ([line(200, "gram", "maida")], [line(200, "gram", "strong white")], [line(200, "gram", "tomato passata"), line(250, "gram", "mozzarella")],
                     [line(75, "gram", "butter"), line(100, "gram", "butter")], [line(200, "gram", "water", "in the roasting tray")]):
            self.assertEqual(said([*BREAD, *more]), "", more)
        self.assertEqual(said([*BREAD, line(150, "gram", "milk", "to soak the raisins")]), "")
        self.assertEqual(said([*BREAD, line(75, "gram", "butter")], ["Knead.", "Spread the butter on it and roll it up."]), "")
        self.assertEqual(said(BREAD, name="Pizza dough"), "")

    def test_flour_for_the_board_that_is_extra(self):
        self.assertEqual(said([{**BREAD[0], "note": "plus more for dusting"}, *BREAD[1:]]), said(BREAD))

    def test_nothing_when_it_is_not_certain(self):
        flour, water, salt, yeast = BREAD
        text = line(0, None, None, "50 g flour")
        for name, lines in {
                "no yeast": BREAD[:3], "no water": [flour, salt, yeast], "no flour": BREAD[1:], "a flour without a weight": [*BREAD, line(1, "cup", "spelt flour")],
                "flour without an amount": [*BREAD, line(0, None, "flour", "for dusting")], "flour for the board": [*BREAD, line(50, "gram", "flour", "for dusting")],
                "another flour": [*BREAD, line(50, "gram", "almond flour")], "only text": [*BREAD, text], "water without a weight": [flour, line(1, "glass", "water"), salt, yeast],
                "water to choose": [flour, line(300, "gram", "water", "or milk"), salt, yeast], "more in the words": [{**flour, "note": "plus 50 grams"}, *BREAD[1:]],
                "two sizes that differ": [{**flour, "note": "(2 lb)"}, *BREAD[1:]], "a weight in the note": [line(4, "cup", "flour", "480 g"), *BREAD[1:]],
                "a batter": [flour, line(700, "gram", "water"), salt, yeast], "nutritional yeast": [*BREAD[:3], line(5, "gram", "nutritional yeast")],
                "parts": [{**flour, "title": "Dough"}, water, salt, {**yeast, "title": "Rest"}], "a filling": [{**flour, "title": "Filling"}, *BREAD[1:]],
                "a second part": [flour, water, salt, {**yeast, "title": "Dough"}]}.items():
            self.assertEqual(said(lines), "", name)
        for steps in (["Spread the filling."], ["Brush with the glaze."], ["Add the toppings."]):
            self.assertEqual(said(BREAD, steps), "", steps)
        self.assertEqual(said([{**flour, "title": "Dough"}, *BREAD[1:]]), said(BREAD))

    def test_why_there_are_none(self):
        """One line is the reason, and only for what looks like a dough."""
        def why(lines, steps=("Knead and bake.",), **more):
            return no_percents({**recipe(lines, steps), **more}, ON)

        flour, water, salt, yeast = BREAD
        for lines, words in (([flour, water, salt, line(1, "teaspoon", None, "dry yeast")], "“dry yeast” is not linked to a food"),
                             ([flour, water, yeast, line(0, None, None, "a pinch of salt")], "“a pinch of salt” is not linked to a food"),
                             ([line(0, None, None, "500 g flour"), line(0, None, None, "300 g water"), line(0, None, None, "5 g yeast")], "“500 g flour” is not linked to a food"),
                             ([line(4, "glass", "flour"), water, yeast], "it is not certain what “flour” weighs"), ([flour, line(1, "glass", "water"), yeast], "it is not certain what “water” weighs"),
                             ([*BREAD, line(200, "gram", "maida")], "Companion does not know if “maida” goes in the dough")):
            self.assertEqual(why(lines), f"No baker's percentages: {words}.")
            self.assertEqual(said(lines), "")
            self.assertEqual(no_percents(recipe(lines), MeasureSettings(note=True)), "")
        for lines in (BREAD, BREAD[:3], [flour, salt, yeast], [line(0, None, None, "2 cups flour"), line(1, "cup", "milk")], [line(200, "gram", "beef"), line(1, "cup", "water")],
                      [flour, line(700, "gram", "water"), yeast], [line(200, "gram", "almond flour"), water, yeast], [*BREAD, {**line(1, None, None, "sauce"), "referencedRecipe": {"id": "x"}}]):
            self.assertEqual(why(lines), "", lines)
        unclear = [flour, water, line(1, "teaspoon", None, "dry yeast")]
        self.assertEqual(why(unclear, ["Spread the filling."]), "")
        self.assertEqual(why(unclear, notes=[{"title": "Baker's percentages", "text": "Mine"}]), "")
        self.assertEqual(why(unclear, extras={MARKERS["measure"]: "undone"}), "")

    def test_servings_do_not_matter(self):
        self.assertEqual({said(BREAD, recipeServings=n) for n in (None, 0, 1, 40)}, {said(BREAD)})

    def test_random_doughs(self):
        pick = random.Random(149)
        other = [line(30, "gram", "butter"), line(2, "tablespoon", "honey"), line(1, "cup", "seeds"), line(50, "gram", "flour", "for dusting"), line(1, None, "egg"), line(1, "cup", "rolled oats")]
        mine = {"title": "Tip", "text": "Good with soup."}
        for _ in range(300):
            lines = [{**x, "quantity": x["quantity"] * pick.choice([0.5, 1, 1.3])} for x in pick.sample(BREAD, pick.choice([3, 4, 4, 4]))] + pick.sample(other, pick.randint(0, 4))
            settings = MeasureSettings(lines=pick.choice(["off", "amount"]), note=pick.random() < 0.5, grams=pick.random() < 0.5, bakers=True)
            r = recipe(lines, notes=[mine])
            first = {**r, **plan(r, settings).changes, "extras": {MARKERS["measure"]: "x"}}
            self.assertEqual(plan(first, settings).changes, {})
            self.assertEqual(first["notes"][0], mine)
            off = {**first, **plan(first, dataclasses.replace(settings, bakers=False, note=True)).changes}
            self.assertEqual([n for n in off["notes"] if n["title"] == bakers.TITLE], [])
            self.assertIn(mine, off["notes"])

    def test_a_note_of_the_writer(self):
        own = {"title": "Baker’s Percentages", "text": "Water 70%"}
        self.assertTrue(plan(recipe(BREAD, notes=[own]), ON).empty)


class ServiceTests(feature.ServiceTest):
    run_it = feature.CommandTests.run_it

    def setUp(self):
        super().setUp()
        for food in ("water", "instant yeast", "salt", "almonds"):
            self.fake.add_food(food)
        self.config = dataclasses.replace(self.config, measure_steps=False, measure_lines="off", measure_note=False, bakers_percent=True, create_foods="off")

    def bread(self, comp):
        return self.add(comp, ("500 grams flour", "325 grams water", "5 grams instant yeast"), ("Knead and bake.",))

    def notes_now(self, slug):
        return [n["text"] for n in self.fake.recipes[slug]["notes"]]

    def edited(self, slug, **changes):
        r = self.fake.recipes[slug]
        r["recipeIngredient"][1].update(changes)
        self.clock.advance(1)
        r["updatedAt"] = r["dateUpdated"] = self.fake.now()

    WAS, NEW = "Flour 100%, water 65%, instant yeast 1%.", "Flour 100%, water 70%, instant yeast 1%."

    def test_new_edited_and_undone(self):
        for settings in ({}, {"measure_note": True, "measure_lines": "amount", "measure_grams": True}):
            self.setUp()
            comp = self.companion(**settings)
            slug = self.bread(comp)
            self.cycles(comp)
            self.assertEqual(self.notes_now(slug)[-1], self.WAS)
            writes = self.fake.count("PATCH")
            self.cycles(comp, 3)
            self.assertEqual(self.fake.count("PATCH"), writes)
            self.edited(slug, quantity=350)
            self.cycles(comp)
            self.assertEqual(self.notes_now(slug)[-1], self.NEW)
            self.assertEqual(len(self.notes_now(slug)), 2 if settings else 1)
            for want in ([self.WAS], []):
                undo(self.client, SnapshotStore(self.data), slug)
                self.assertEqual(self.notes_now(slug)[-1:], want)
            self.cycles(comp)
            self.assertEqual(self.notes_now(slug), [])
            self.doCleanups()

    def test_it_goes_when_it_is_not_certain_any_more_and_undo_brings_it_back(self):
        comp = self.companion()
        slug = self.bread(comp)
        self.cycles(comp)
        self.edited(slug, unit=None)
        self.cycles(comp)
        self.assertEqual(self.notes_now(slug), [])
        undo(self.client, SnapshotStore(self.data), slug)
        self.assertEqual(self.notes_now(slug), [self.WAS])

    def test_a_note_that_a_person_changed_stays(self):
        comp = self.companion()
        slug = self.bread(comp)
        self.cycles(comp)
        self.fake.recipes[slug]["notes"][0]["text"] = "My own words"
        self.edited(slug, quantity=350)
        self.cycles(comp)
        self.assertEqual(self.notes_now(slug), ["My own words"])
        self.run_it(slug)
        self.assertEqual(self.notes_now(slug), ["My own words"])

    def test_off_again_and_nothing_to_add(self):
        slug = self.bread(comp := self.companion())
        self.cycles(comp)
        self.assertIn("Nothing to add", self.run_it(slug)[1])
        self.run_it(slug, bakers_percent=False, measure_steps=True)
        self.assertEqual(self.notes_now(slug), [])

    def test_dry_run(self):
        comp = self.companion(dry_run=True)
        slug = self.bread(comp)
        self.cycles(comp)
        self.assertIn(f"Note “Baker's percentages”: {self.WAS}", PreviewStore(self.data).all()[0]["measures"])
        self.assertEqual((self.notes_now(slug), self.fake.count("PATCH")), ([], 0))

    def test_dry_run_says_why_there_are_none(self):
        self.fake.foods[:] = [f for f in self.fake.foods if "yeast" not in f["name"]]
        comp = self.companion(dry_run=True)
        self.bread(comp)
        self.cycles(comp)
        entry = PreviewStore(self.data).all()[0]
        self.assertRegex(entry["noPercents"], "^No baker's percentages: “.*yeast” is not linked to a food.$")
        self.assertNotIn("measures", entry)
        self.assertEqual(mark(entry), mark({k: v for k, v in entry.items() if k != "noPercents"}))  # writes the same

    def test_dry_run_says_that_the_new_foods_come_first(self):
        dough = recipe([*BREAD[:3], line(0, "gram", None, note="5 g instant yeast")], ("Knead and bake.",))
        def look(r, new, settings=ON):
            return no_percents_of(r, SimpleNamespace(created_foods=new, write=None), settings)
        self.assertIn("is not linked to a food", look(dough, []))
        self.assertIn("new foods have to be in Mealie first", look(dough, ["instant yeast"]))
        self.assertEqual(look(dough, ["instant yeast"], MeasureSettings(steps=True)), "")
        self.assertEqual(look(recipe([line(1, "cup", "sugar")], ("Stir.",)), ["syrup"]), "")  # no dough

    def test_what_one_recipe_gets_is_called(self):
        settings = MeasureSettings(steps=True, lines="amount", times=True, grams=True, bakers=True)
        bake = "Put it in the oven and bake it at 180°C for 25 minutes."
        for lines, steps, want in ((BREAD, ["Knead."], "other measurements and baker's percentages"), (BREAD[:3], ["Knead."], "other measurements"), ([line(2, None, "egg")], ["Put the egg in the oven and bake it for 25 minutes."], "step times"),
                                   (BREAD, [bake], "other measurements, step times and baker's percentages"), ([line(2, None, "egg")], [bake], "other measurements and step times")):
            r = recipe(lines, steps)
            r["recipeInstructions"] = [{**x, "durationSeconds": None} for x in r["recipeInstructions"]]
            self.assertEqual(name_of(plan(r, settings).said), want)
        self.assertEqual(name_of(plan(recipe(BREAD), ON).said), "baker's percentages")

    def test_history_and_log_name_only_what_was_added(self):
        self.config = dataclasses.replace(self.config, measure_steps=True, step_times=True)
        comp = self.companion()
        with self.assertLogs("companion", "INFO") as logs:
            slug = self.bread(comp)
            self.cycles(comp)
        self.assertIn("Added the baker's percentages to", " ".join(logs.output))
        self.assertIn("baker's percentages added", describe_change(recipe_changes(self.data)[0]))
        undo(self.client, SnapshotStore(self.data), slug)
        self.assertIn("undo of: baker's percentages added", describe_change(recipe_changes(self.data)[0]))

    def test_what_it_is_called(self):
        for on, want in (({"bakers": True}, "baker's percentages"), ({"times": True, "note": True}, "other measurements and step times"),
                         ({"times": True, "note": True, "bakers": True}, "other measurements, step times and baker's percentages"), ({}, "other measurements")):
            self.assertEqual(MeasureSettings(**on).name, want)


if __name__ == "__main__":
    unittest.main()
