"""Cups to grams for known foods (MEASURE_GRAMS): the table, and everywhere else that reads such a bracket."""

import dataclasses
import io
import random
import re
import unittest
from unittest import mock

from companion import commands, easy_values, food_weights
from companion.cleanup_checks import check_suggestion, ingredient_text
from companion.cleanup_feature import ingredient_line
from companion.food_weights import about, cup_of, grams, said
from companion.measure_again import _line_again
from companion.measure_feature import MeasureSettings, Wrote, plan
from companion.measures import METRIC, US, own_pairs, pairs, put_in, unmeasured, without
from companion.preview import PreviewStore
from companion.store import SnapshotStore
from companion.writer import MARKERS, undo
from tests import test_measure_again as again_tests, test_measure_feature as feature
from tests.test_measure_feature import line, notes_of, recipe

# Grams in a US cup, lowest and highest of the usual charts (flour maker's chart, USDA, packages), from memory and without a source in this repo.
# Flour is spooned and leveled: charts that dip the cup in the flour go up to 156 for bread and whole wheat flour, and are not in here.
RANGES = {
    "flour": (120, 142), "bread flour": (120, 142), "whole wheat flour": (113, 130), "cake flour": (113, 137), "self rising flour": (113, 125), "cornstarch": (112, 128),
    "rye flour": (102, 128), "semolina flour": (163, 167), "cornmeal": (122, 157), "powdered sugar": (100, 125), "tapioca flour": (113, 125), "sugar": (192, 201),
    "arborio rice": (190, 215), "packed brown sugar": (200, 220), "oil": (198, 218), "olive oil": (200, 218), "butter": (226, 227), "sour cream": (227, 242),
    "coconut oil": (216, 226), "shortening": (184, 205), "cocoa powder": (80, 100), "rolled oats": (80, 100), "honey": (336, 340), "molasses": (322, 340),
    "maple syrup": (312, 322), "corn syrup": (312, 341), "milk": (227, 245), "yogurt": (227, 245), "pumpkin puree": (227, 245), "ricotta": (227, 248),
    "water": (227, 240), "heavy cream": (227, 240), "half and half": (227, 242), "mayonnaise": (220, 232), "cream cheese": (225, 232), "long grain rice": (180, 200),
    "basmati rice": (180, 200), "chocolate chips": (168, 182), "raisins": (145, 165), "applesauce": (244, 255)}
SAME = {  # the other names in the table -> the one with the range
    "flour": "all purpose flour, plain flour, white flour, unbleached flour, unbleached all purpose flour, ap flour",
    "bread flour": "strong flour, strong white flour, strong bread flour, strong white bread flour, white bread flour, unbleached bread flour",
    "whole wheat flour": "wholewheat flour, wholemeal flour, white whole wheat flour", "self rising flour": "self raising flour", "cornstarch": "corn starch",
    "cornmeal": "corn meal, yellow cornmeal", "powdered sugar": "confectioners sugar, confectioner's sugar, confectioners' sugar, icing sugar",
    "tapioca flour": "tapioca starch", "sugar": "white sugar, granulated sugar, granulated white sugar, white granulated sugar, cane sugar",
    "packed brown sugar": "packed light brown sugar, packed dark brown sugar", "oil": "vegetable oil, canola oil, sunflower oil, neutral oil, cooking oil",
    "olive oil": "extra virgin olive oil", "butter": "unsalted butter, salted butter", "shortening": "vegetable shortening",
    "cocoa powder": "unsweetened cocoa powder, unsweetened cocoa", "rolled oats": "old fashioned oats, old fashioned rolled oats, oats, quick oats",
    "maple syrup": "pure maple syrup", "corn syrup": "light corn syrup, dark corn syrup", "milk": "whole milk, skim milk, low fat milk, buttermilk",
    "yogurt": "yoghurt, plain yogurt, plain yoghurt", "ricotta": "ricotta cheese", "water": "warm water, lukewarm water, cold water, hot water, boiling water",
    "heavy cream": "whipping cream, heavy whipping cream", "long grain rice": "long grain white rice, uncooked rice, uncooked white rice",
    "basmati rice": "jasmine rice", "chocolate chips": "semisweet chocolate chips, semi sweet chocolate chips", "applesauce": "unsweetened applesauce"}
GRAMS = MeasureSettings(lines="amount", note=True, grams=True)
TAGGED = {MARKERS["measure"]: "x"}


def one(quantity, unit, food, note="", **settings):
    return notes_of(recipe([line(quantity, unit, food, note)]), **{"lines": "amount", "grams": True, **settings})[0]


class TableTests(unittest.TestCase):
    def test_every_line_against_its_range(self):
        range_of = {**{x: x for x in RANGES}, **{name.strip(): x for x, names in SAME.items() for name in names.split(",")}}
        self.assertEqual(sorted(range_of), sorted(food_weights._GRAMS))
        for name, there in range_of.items():
            low, high = RANGES[there]
            weight = food_weights._GRAMS[name]
            self.assertTrue(low <= weight <= high and weight - low <= 0.15 * weight and high - weight <= 0.15 * weight, (name, weight, low, high))
        self.assertEqual(sum(len(x.split(",")) for x in food_weights.CUPS.values()), len(food_weights._GRAMS))  # none twice

    def test_only_the_whole_name(self):
        for food in ("almond flour", "coconut flour", "rice flour", "spelt flour", "coconut sugar", "brown sugar", "sugar snap peas", "butter beans", "peanut butter",
                     "condensed milk", "coconut milk", "milk powder", "milk chocolate", "rice vinegar", "rice", "cooked rice", "sugar-free syrup", "sugar free maple syrup",
                     "honey mustard", "oat milk", "water chestnuts", "butter lettuce", "flour tortillas", "salt", "cream", "syrup", "vegan butter", "flour or cornstarch", ""):
            self.assertIsNone(cup_of(food), food)
        for food in ("All-Purpose Flour", "all purpose  flour", "Confectioners’ Sugar", "half-and-half", "Old-Fashioned Oats"):
            self.assertIsNotNone(cup_of(food), food)

    def test_the_other_words_have_to_be_known(self):
        for note in ("softened", "melted and cooled", "at room temperature", "divided", "cold, cubed", "(softened)"):
            self.assertEqual(cup_of("butter", note), 227, note)
        for note in ("cooked", "heaping", "scant", "or almond flour", "sifted", "packed", "whipped", "browned", "2 sticks", "50% less", "vegan"):
            self.assertIsNone(cup_of("butter", note), note)
        self.assertEqual([cup_of("brown sugar", x) for x in ("packed", "firmly packed", "(packed)", "", "lightly packed", "not packed")], [215, 215, 215, None, None, None])

    def test_units_and_rounding(self):
        for quantity, unit, food, want in (
                (2, "cup", "flour", "about 250 g"), (0.25, "cup", "sugar", "about 50 g"), (0.333, "cup", "butter", "about 75 g"), (8, "cup", "flour", "about 1 kg"),
                (3, "tablespoon", "butter", "about 43 g"), (1, "tablespoon", "flour", ""), (1, "teaspoon", "honey", ""), (2, "teaspoon", "honey", "about 14 g"),
                (500, "milliliter", "flour", "about 265 g"), (1, "liter", "milk", "about 1 kg"), (1, "pint", "milk", "about 480 g"), (4, "fl oz", "honey", "about 170 g"),
                (500, "gram", "flour", ""), (1, "stick", "butter", ""), (0, "cup", "flour", ""), (None, "cup", "flour", ""), (2, None, "flour", ""), (True, "cup", "flour", "")):
            self.assertEqual(about(line(quantity, unit, food)), want, (quantity, unit, food))

    def test_rounding_stays_close(self):
        for tenths in range(95, 60000):
            text = said(tenths / 10)
            value = float(re.search(r"[\d.]+", text)[0]) * (1000 if text.endswith("kg") else 1)
            self.assertLessEqual(abs(value - tenths / 10), 0.055 * tenths / 10, text)

    def test_a_weight_anywhere_is_enough(self):
        for more in ({"note": "120 g"}, {"note": "(4 oz)"}, {"note": "4 ozs"}, {"originalText": "1 cup (125g) flour"}):
            self.assertIsNone(grams({**line(1, "cup", "flour"), **more}), more)


class PlanTests(unittest.TestCase):
    def test_what_a_user_sees(self):
        r = recipe([line(2, "cup", "flour"), line(3, "tablespoon", "butter", "softened"), line(500, "milliliter", "flour"), line(1, "cup", "almonds"), line(500, "gram", "sugar")],
                   ["Mix 2 cups flour with 3 tablespoons butter."])
        out = plan(r, dataclasses.replace(GRAMS, steps=True)).changes
        self.assertEqual([x["note"] for x in out["recipeIngredient"]],
                         ["(480 ml / about 250 g)", "softened (about 43 g)", "(2 cups / about 265 g)", "(240 ml)", "(1.1 lb)"])
        self.assertEqual(out["notes"][0]["text"].split("\n\n")[:3],
                         ["2 cups (480 ml / about 250 g) flour", "3 tablespoons (about 43 g) butter, softened", "500 milliliters (2 cups / about 265 g) flour"])
        self.assertEqual(out["recipeInstructions"][0]["text"], "Mix 2 cups (480 ml) flour with 3 tablespoons butter.")  # never in a step

    def test_the_settings(self):
        for settings, want in (({}, "(480 ml / about 250 g)"), ({"grams": False}, "(480 ml)"), ({"add": METRIC}, "(480 ml / about 250 g)"), ({"add": US}, ""),
                               ({"other": False}, "(about 250 g)"), ({"bigger": True, "other": False}, "(about 250 g)"), ({"kinds": ("volume",)}, "(480 ml / about 250 g)"),
                               ({"kinds": ("weight",)}, ""), ({"lines": "rule"}, "(1 cup = 240 ml)")):
            self.assertEqual(one(2, "cup", "flour", **settings), want, settings)
        only = MeasureSettings(grams=True, other=False)
        self.assertEqual([dataclasses.replace(only, **x).on for x in ({}, {"steps": True}, {"lines": "rule"}, {"lines": "amount"}, {"note": True}, {"note": True, "add": US})],
                         [False, False, False, True, True, False])

    def test_not_where_it_is_not_certain(self):
        for note, want in (("120 g", "120 g"), ("(8 oz)", "(8 oz / 225 g)"), ("plus 2 tablespoons", "plus 2 tablespoons"), ("to 3", "to 3"), ("(sifted)", "(sifted) (480 ml)"),
                           ("or almond flour", "or almond flour (480 ml)")):
            self.assertEqual(one(2, "cup", "flour", note), want)

    def test_text_only_gets_nothing(self):
        text = {**line(0, None, None, "2 cups flour"), "originalText": "2 cups flour"}
        self.assertNotIn("about", str(plan(recipe([text], ["Add 2 cups flour."]), dataclasses.replace(GRAMS, steps=True)).changes))

    def test_a_line_that_mealie_converts_gets_only_the_weight(self):
        r = recipe([feature.MealieConvertsTests.with_standard(line(2, "cup", x, n)) for x, n in (("flour", ""), ("almonds", ""), ("butter", "(cubed)"))], extras=TAGGED)
        self.assertEqual(notes_of(r, lines="amount", grams=True), ["(about 250 g)", "", "(cubed) (about 455 g)"])
        there = {**r, "recipeIngredient": plan(r, MeasureSettings(lines="amount", grams=True)).changes["recipeIngredient"]}
        self.assertEqual(notes_of(there, lines="amount", grams=True), ["(about 250 g)", "", "(cubed) (about 455 g)"])
        self.assertEqual(notes_of(there, lines="amount"), ["", "", "(cubed)"])  # off again

    def test_random_recipes(self):
        pick = random.Random(135)
        foods = [*food_weights._GRAMS, "almonds", "salt", "brown sugar", "peanut butter", "eggs"]
        for _ in range(400):
            lines = [line(pick.choice([0, 0.25, 0.333, 1, 1.5, 2, 7, 250]), pick.choice(["cup", "tablespoon", "teaspoon", "milliliter", "gram", "pound", None]), pick.choice(foods),
                          pick.choice(["", "", "softened", "packed", "(8 oz)", "120 g", "plus 2 tablespoons", "sifted", "or milk", "(cubed)"]), referenceId=str(n)) for n in range(6)]
            lines = [feature.MealieConvertsTests.with_standard(x) if x["unit"] and pick.random() < 0.4 else x for x in lines]
            r = recipe(lines, extras=TAGGED)
            settings = dataclasses.replace(GRAMS, smaller=pick.random() < 0.3, bigger=pick.random() < 0.3, other=pick.random() < 0.8, always=pick.random() < 0.5)
            first = plan({**r, "extras": {}}, settings).changes
            again = {**r, **first}
            put = [put_in(old["note"], new["note"]) if old["note"] else put_in("", f" {new['note']}") if new["note"] else [] for old, new in zip(lines, again["recipeIngredient"])]
            known = Wrote(lines={str(n): set(x) for n, x in enumerate(put)})
            for old, new, mine in zip(lines, again["recipeIngredient"], put):
                self.assertEqual({**new, "note": "", "display": ""}, {**old, "note": "", "display": ""})
                self.assertEqual(without(f" {new['note']}", mine).strip(), old["note"])
                self.assertLessEqual(new["note"].count("about"), 1)
                self.assertEqual(own_pairs(new["note"])[1], [])
            self.assertEqual(plan(again, settings, known).changes, {})
            off = {**again, **plan(again, dataclasses.replace(settings, grams=False), known).changes}
            if settings.other or settings.smaller or settings.bigger:
                self.assertNotIn("about", str([x["note"] for x in off["recipeIngredient"]]) + str(off["notes"]))
            gone = {**again, **plan(again, settings, Wrote()).changes}  # not known to be ours (undo data thrown away): never a second one
            self.assertTrue(all(x["note"].count("about") <= 1 for x in gone["recipeIngredient"]))


class ReadersTests(unittest.TestCase):
    """Who else reads these brackets."""
    THERE = ("2 cups (480 ml / about 250 g) flour", "500 ml (2 cups / about 265 g) flour", "3 tablespoons (about 43 g) butter", "2 cups flour (480 ml / about 250 g)")

    def test_two_sizes_that_fit(self):
        for text in self.THERE:
            self.assertEqual((own_pairs(text)[1], easy_values.mismatch("", text)), ([], ""), text)
            self.assertFalse([p for p in pairs(text) if p.one_end], text)
            self.assertNotIn("(", unmeasured(text))
        for size in ("(480 ml / about 250 g)", "(about 43 g)"):
            self.assertTrue(easy_values.is_size(size))
        self.assertEqual(plan(recipe([line(2, "cup", "flour", "(480 ml / about 250 g)")]), GRAMS).doubts, [])

    def test_the_writers_own_weight_is_an_amount(self):
        own = {**line(1, "cup", "flour", "(about 140 g)"), "display": "1 cup flour (about 140 g)"}
        self.assertEqual(food_weights.unweighed(own), own)

    def test_what_the_parser_left_out(self):
        for text in ("2 heaping cups flour", "2-3 cups flour", "2 to 3 cups flour", "2 cups sifted flour"):
            self.assertEqual(food_weights.about({**line(2, "cup", "flour"), "originalText": text}), "", text)
        self.assertEqual(food_weights.about({**line(1.5, "cup", "sugar"), "originalText": "1-1/2 cups sugar"}), "about 300 g")

    def test_the_ai_and_its_check_do_not_see_it_as_an_amount(self):
        flour = {**line(2, "cup", "flour", "sifted (480 ml / about 250 g)"), "display": "2 cups flour sifted (480 ml / about 250 g)"}
        self.assertEqual(ingredient_line(flour), "2 cups flour sifted (480 ml)")
        self.assertIn("250 g", ingredient_line(flour, fractions=True))  # people do
        self.assertNotIn("250", ingredient_text([flour]))
        reply = {"steps": [{"title": "", "text": "Mix 250 g flour.", "from": [1]}]}
        steps = [{"text": "Mix the flour."}]
        self.assertEqual(check_suggestion(steps, [flour], reply).problems, check_suggestion(steps, [line(2, "cup", "flour", "sifted (480 ml)")], reply).problems)
        writers = line(2, "cup", "hazelnuts", "(about 250 g)")  # no food of ours, so the writer's own
        self.assertIn("250 g", ingredient_line(writers))

    def again(self, old_note, piece, settings=GRAMS, **changes):
        was = line(2, "cup", "flour", old_note, referenceId="1")
        return _line_again(was, {**was, **changes}, {piece}, settings)[0]["note"]

    def test_another_amount_or_food(self):
        both, alone = "(480 ml / about 250 g)", "(about 250 g)"
        almond, sugar = ({"food": {"id": x, "name": x}} for x in ("almond flour", "sugar"))
        off = dataclasses.replace(GRAMS, grams=False)
        for old, changes, settings, want in (
                (both, {}, GRAMS, both), (alone, {}, GRAMS, alone), (both, {"quantity": 3}, GRAMS, "(720 ml / about 375 g)"), (alone, {"quantity": 3}, GRAMS, "(about 375 g)"),
                (both, sugar, GRAMS, "(480 ml / about 400 g)"), (both, almond, GRAMS, "(480 ml)"), (alone, almond, GRAMS, ""), (alone, sugar, GRAMS, "(about 400 g)"),
                (both, almond, off, "(480 ml)"), (alone, almond, off, ""), (both, {"quantity": 3}, off, "(720 ml)"),
                (alone, almond, dataclasses.replace(GRAMS, lines="rule"), ""), (both, {"note": f"or almond flour {both}"}, GRAMS, "or almond flour (480 ml)")):
            with self.subTest(old, changes=changes, off=settings is off):
                self.assertEqual(self.again(old, old, settings, **changes), want)


class ServiceTests(feature.ServiceTest):
    def setUp(self):
        super().setUp()
        self.config = dataclasses.replace(self.config, measure_grams=True)

    run_it = feature.CommandTests.run_it

    def edited(self, slug, **changes):
        r = self.fake.recipes[slug]
        r["recipeIngredient"][0].update(changes)
        self.clock.advance(1)
        r["updatedAt"] = r["dateUpdated"] = self.fake.now()

    def test_new_edited_and_undone(self):
        comp = self.companion()
        slug = self.add(comp)
        self.cycles(comp)
        self.assertEqual(self.now(slug)[0], ["(480 ml / about 250 g)", "(240 ml / about 200 g)"])
        writes = self.fake.count("PATCH")
        self.cycles(comp, 3)
        self.assertEqual(self.fake.count("PATCH"), writes)
        self.edited(slug, quantity=3)
        self.cycles(comp)
        self.assertEqual(self.now(slug)[0][0], "(720 ml / about 375 g)")
        self.assertIn("3 cups (720 ml / about 375 g) flour", self.fake.recipes[slug]["notes"][0]["text"])
        self.edited(slug, food=next(x for x in self.fake.foods if x["name"] == "butter"))
        self.cycles(comp)
        self.assertEqual(self.now(slug)[0][0], "(720 ml / about 680 g)")
        self.assertIn("3 cups (720 ml / about 680 g) butter", self.fake.recipes[slug]["notes"][0]["text"])
        for want in ("(720 ml / about 375 g)", "(480 ml / about 250 g)", ""):
            undo(self.client, SnapshotStore(self.data), slug)
            self.assertEqual(self.now(slug)[0][0], want)
        self.assertEqual(self.fake.recipes[slug]["notes"], [])
        self.cycles(comp)
        self.assertEqual(self.now(slug)[0], ["", ""])

    def test_another_food_on_a_line_that_mealie_converts(self):
        comp = self.companion(measure_lines_always=False)
        slug = self.add(comp)
        self.cycles(comp)
        self.assertEqual(self.now(slug)[0], ["(about 250 g)", "(about 200 g)"])
        self.edited(slug, food=self.fake.add_food("almond flour"))
        self.cycles(comp)
        self.assertEqual(self.now(slug)[0], ["", "(about 200 g)"])
        self.assertIn("(480 ml) almond flour", self.fake.recipes[slug]["notes"][0]["text"])

    def test_switched_on_and_off_later(self):
        comp = self.companion(measure_grams=False)
        slug = self.add(comp)
        self.cycles(comp)
        for on, want in ((True, "(480 ml / about 250 g)"), (False, "(480 ml)")):
            self.run_it(slug, measure_grams=on)
            self.assertEqual(self.now(slug)[0][0], want)
            self.assertEqual("about" in self.fake.recipes[slug]["notes"][0]["text"], on)
            self.assertIn("Nothing to add", self.run_it(slug, measure_grams=on)[1])

    def test_dry_run(self):
        comp = self.companion(dry_run=True)
        slug = self.add(comp)
        self.cycles(comp)
        self.assertIn("2 cups flour (480 ml / about 250 g)", PreviewStore(self.data).all()[0]["measures"])
        self.assertEqual((self.now(slug)[2], self.fake.count("PATCH")), ([], 0))

    def test_read_again_by_the_parser(self):
        comp = self.companion()
        slug = self.add(comp)
        self.cycles(comp)
        before = self.now(slug)
        commands.process(self.config, slug, io.StringIO(), self.client)
        self.cycles(comp)
        self.assertEqual(self.now(slug), before)


class PairTests(again_tests.AgainTest):
    """All of these again with the weights: an easy copy and its sync."""
    MEASURES = {**again_tests.AgainTest.MEASURES, "measure_grams": True}

    def flour_line(self, recipe):
        quantity, note = super().flour_line(recipe)
        self.assertTrue(not note or "about" in note, note)
        return quantity, re.sub(r" / about \d+ g", "", note)

    def test_switched_off(self):
        with mock.patch.dict(self.MEASURES, measure_grams=False):  # with this one on, not everything is off there
            super().test_switched_off()

    def test_an_ingredient_and_the_note_under_the_recipe(self):
        for side in ("original", "copied"):
            self.setUp()
            comp = self.pair_up()
            edited, other = (getattr(self, x)() for x in (side, {"original": "copied", "copied": "original"}[side]))
            self.set_flour(edited, 3)
            self.look(comp)
            self.yes(comp)
            self.later(comp, 2)
            self.later(comp, 2)
            for r in (edited, other):
                self.assertEqual(again_tests.AgainTest.flour_line(self, r), (3, "(720 ml / about 375 g)"))
                self.assertEqual(len(r["notes"]), 1)
                self.assertIn("3 cups (720 ml / about 375 g) flour", r["notes"][0]["text"], side)
            self.quiet(comp)
            self.doCleanups()


if __name__ == "__main__":
    unittest.main()
