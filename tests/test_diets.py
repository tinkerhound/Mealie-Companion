"""Diet tags are checked against the ingredients and steps; Make Ahead against the text."""

import json
import unittest
from pathlib import Path

from companion import tagsettings as ts
from companion.diets import diet_problem
from companion.tagging import check_picks
from companion.timing import Times, make_ahead_problem

EVAL = Path(__file__).parent.parent / "eval-recipes" / "test-recipes-2026-12-14.json"


def recipe(*ingredients, steps=(), **extra):
    return {"id": "r1", "slug": "r", "name": "Test dish", "recipeIngredient": [{"display": i} for i in ingredients],
            "recipeInstructions": [{"text": s} for s in steps], **extra}


class Diets(unittest.TestCase):
    def setUp(self):
        self.s = ts.TagSettings()

    def wrong(self, tag, *ingredients, steps=()):
        with self.subTest(tag=tag, ingredients=ingredients, steps=steps):
            self.assertNotEqual(diet_problem(tag, recipe(*ingredients, steps=steps), self.s), "")

    def fits(self, tag, *ingredients, steps=()):
        with self.subTest(tag=tag, ingredients=ingredients, steps=steps):
            self.assertEqual(diet_problem(tag, recipe(*ingredients, steps=steps), self.s), "")

    def test_gluten(self):
        for line in ("3 cups all-purpose flour", "12 lasagna noodles", "2 tbsp soy sauce", "1 cup rolled oats",
                     "1 cup chicken broth", "8 flour tortillas", "1 box cake mix", "2 slices bread", "20 Oreos",
                     "1 can cream of mushroom soup", "1 cup gluten-free flour or regular flour",
                     "1 cup flour, not gluten-free", "1 cup panko", "12 oz beer", "1 cup breadcrumbs"):
            self.wrong("Gluten Free", line)
        for line in ("2 cups almond flour", "1 cup gluten-free all-purpose flour", "8 oz rice noodles",
                     "12 corn tortillas", "1/2 cup rice", "1 bottle ginger beer", "1 tsp cream of tartar",
                     "2 tbsp cornstarch", "1 spaghetti squash", "1 cup buckwheat flour"):
            self.fits("Gluten Free", line)

    def test_dairy(self):
        for line in ("4 tablespoons butter", "1/2 cup milk", "15 ounces ricotta cheese", "1 cup half and half",
                     "1 cup chocolate chips", "1 cup coconut milk or whole milk", "2 cups buttermilk"):
            self.wrong("Dairy Free", line)
        for line in ("1 can coconut milk", "1/2 cup peanut butter", "1 tsp cream of tartar", "1 butternut squash",
                     "2 tbsp vegan butter", "1/4 cup cocoa powder", "1 cup almond or coconut milk"):
            self.fits("Dairy Free", line)

    def test_meat_and_animal_products(self):
        for line in ("1 pound ground beef", "2 cups chicken stock", "1 packet gelatin", "1 tsp fish sauce",
                     "2 cups broth", "1 cup mini marshmallows", "3 anchovies"):
            self.wrong("Vegetarian", line)
            self.wrong("Vegan", line)
        for line in ("2 cups vegetable broth", "8 oz oyster mushrooms", "2 ribs celery", "1 egg", "1 cup milk"):
            self.fits("Vegetarian", line)
        for line in ("1 egg", "1 tbsp honey", "1 cup milk", "2 tbsp mayonnaise"):
            self.wrong("Vegan", line)
        self.fits("Vegan", "1 eggplant", "1 cup oat milk", "1 flax egg", "2 tbsp vegan mayo")

    def test_alcohol(self):
        for line in ("2 oz gin", "1 cup red wine", "1 tbsp Grand Marnier", "2 dashes bitters"):
            self.wrong("Alcohol Free", line)
        for line in ("1 tbsp red wine vinegar", "1 cup ginger ale", "6 oz ginger beer", "1 lime", "non-alcoholic wine"):
            self.fits("Alcohol Free", line)
        self.wrong("Alcohol Free", "1 lime", steps=["Add a shot of vodka if you like."])

    def test_steps(self):
        self.wrong("Gluten Free", "2 eggs", steps=["Serve with crusty bread."])
        self.wrong("Dairy Free", "2 eggs", steps=["Butter the pan."])
        # A word judged in the ingredients, the dish's own name and a pan are not problems.
        self.fits("Gluten Free", "2 cups almond flour", "2 eggs",
                  steps=["Whisk the flour and eggs.", "Pour into a bread pan.", "Cool the bread."])

    def test_unclear_is_left_off(self):
        self.assertIn("no ingredients", diet_problem("Vegan", recipe(), self.s))
        self.assertIn("can't check", diet_problem("Nut-Free", recipe("1 lime"), self.s))
        self.assertEqual(diet_problem("Freezer Friendly", recipe("1 cup flour"), self.s), "")

    def test_renamed_by_the_owner(self):
        s = ts.parse({"merge": {"Gluten Free": "GF"}, "keep": ["GF"]})
        self.assertEqual(s.canonical("Gluten Free"), "GF")
        self.assertNotEqual(diet_problem("GF", recipe("1 cup flour"), s), "")

    def test_dropped_before_the_tag_limit_and_as_a_new_name(self):
        reply = {"categories": [], "tags": ["Gluten Free", "Italian"], "time": None,
                 "newNames": [{"name": "Nut Free", "kind": "tag", "why": "no nuts"}]}
        p = check_picks(reply, recipe("1 cup flour"), ts.parse({"max_tags": 1}))
        self.assertEqual((p.tags, p.new_names), (["Italian"], []))
        self.assertEqual(p.dropped, ["Gluten Free: the ingredients have flour",
                                     "Nut Free: Companion can't check this diet"])


class ManyIngredients(unittest.TestCase):
    """Several hundred real-world lines: none may slip through, and plain food must pass."""

    def test_lines(self):
        tags = {"G": ["Gluten Free"], "D": ["Dairy Free", "Vegan"], "M": ["Vegetarian", "Vegan"], "E": ["Vegan"],
                "A": ["Alcohol Free"]}
        every = sorted({t for names in tags.values() for t in names})
        s, slipped, strict = ts.TagSettings(), [], []
        for row in (Path(__file__).parent / "diet_lines.txt").read_text(encoding="utf-8").splitlines():
            if row.startswith("#"):
                continue
            kinds, line = row.split("|", 1)
            if kinds == "-":
                strict += [(t, line) for t in every if diet_problem(t, recipe(line), s)]
            else:
                slipped += [(t, line) for k in kinds for t in tags[k] if not diet_problem(t, recipe(line), s)]
        self.assertEqual(slipped, [])
        self.assertEqual(strict, [])

    def test_unknown_words(self):
        for line in ("1 cup Zorblax", "2 cups farine", "1 cup potato Zorblax", "a"):
            with self.subTest(line):
                self.assertIn("not sure about", diet_problem("Gluten Free", recipe(line), ts.TagSettings()))


class MakeAhead(unittest.TestCase):
    def problem(self, *steps, times=None, **extra):
        return make_ahead_problem("Make Ahead", times, recipe("1 egg", steps=steps, **extra), ts.TagSettings())

    def test_needs_support_in_the_text(self):
        for step in ("Mash and serve.", "Let it rest 10 minutes.", "Chill 30 minutes.", "Bake for 2 hours.",
                     "Use store-bought crust on the day.", "Leftovers keep 3 days in the fridge.",
                     "Do not make this ahead."):
            with self.subTest(step):
                self.assertNotEqual(self.problem(step), "")
        for step in ("Refrigerate at least 4 hours.", "Store in an airtight container up to 5 days.",
                     "Can be made a day ahead.", "Freeze for up to 3 months.", "Assemble the night before."):
            with self.subTest(step):
                self.assertEqual(self.problem(step), "")
        self.assertEqual(self.problem("Serve.", notes=[{"title": "Tip", "text": "Make it in advance."}]), "")
        self.assertEqual(self.problem("Let rise.", times=Times(5, 800, 60, True)), "")

    def test_other_tags_are_not_touched(self):
        self.assertEqual(make_ahead_problem("Easy", None, recipe("1 egg"), ts.TagSettings()), "")


@unittest.skipUnless(EVAL.exists(), "the eval recipes are not here")
class EvalRecipes(unittest.TestCase):
    """The wrong picks of the eval run of 2026-12-15, on the same recipes."""

    def test_wrong_picks_are_gone(self):
        kept = {}
        for r in json.loads(EVAL.read_text(encoding="utf-8")):
            steps = [x["text"] for s in r["recipeInstructions"] for x in s.get("itemListElement", [s])]
            rec = recipe(*r["recipeIngredient"], steps=steps)
            kept[r["name"][7:]] = [t for t in ("Gluten Free", "Dairy Free", "Vegetarian")
                                   if not diet_problem(t, rec, ts.TagSettings())]
            overnight = "Bread" in r["name"]
            problem = make_ahead_problem("Make Ahead", Times(5, 800, 60, overnight), rec, ts.TagSettings())
            self.assertEqual(problem == "", overnight, r["name"])
        self.assertEqual(kept, {"Weeknight Lasagna": [], "Crusty Country Bread": ["Dairy Free", "Vegetarian"],
                                "Chicken Rice Soup": ["Gluten Free", "Dairy Free"],
                                "Banana Oat Muffins": ["Vegetarian"],
                                "Garlic Mashed Potatoes": ["Gluten Free", "Vegetarian"]})


if __name__ == "__main__":
    unittest.main()
