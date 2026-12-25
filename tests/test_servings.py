"""Servings from a recipe's own words."""

import unittest

from companion.servings import stated


def recipe(text="", **more):
    return {"description": text, **more}


class StatedTests(unittest.TestCase):
    def test_it_says_them(self):
        for text, want in {
            "Serves 4": 4, "Serves: 6": 6, "A classic. Serves 4-6 people.": 4, "Serves about 8": 8, "This serves four.": 4, "Feeds 10 to 12": 10,
            "Servings: 4": 4, "Makes 6 servings": 6, "Makes 4 generous servings.": 4, "Yield: 8 portions": 8, "Yields 4 to 6 servings": 4,
            "Enough for 2 people": 2, "Serves up to 12": 12, "**Serves 5**": 5, "<p>Serves 3</p>": 3, "Serves 4 as a main or 6 as a side.": 4,
            "The recipe is for 4 people": 4,
        }.items():
            self.assertEqual((stated(recipe(text)) or (None,))[0], want, text)

    def test_it_does_not_or_not_for_certain(self):
        for text in ("", None, "Serve with 2 lemons.", "Serve 4 slices on each plate", "Makes 12 cookies", "Yields 2 loaves", "Double it to serve 8",
                     "If it serves 8 use a bigger pan", "2 servings of vegetables", "Calories per serving: 300",
                     "Serving size: 100 g", "Serving size: 2 cookies", "Serves 4.5", "Serves 1/2", "Serves 0", "Serves 400", "Serves 2½",
                     "Halve this one: serves 2", "Bake for 4 people-pleasing cookies"):
            self.assertIsNone(stated(recipe(text)), text)

    def test_the_number_has_to_count_people(self):
        for text in ("Serves 2 dozen.", "Serves 3-4 dozen.", "Servings: 4 dozen", "Makes enough for 2 dozen people.", "Serving size: 1 bar.", "Serving size: 2",
                     "This serves 2 purposes.", "The dip serves 2 functions", "Serves 2 families of 4.", "Serves 1 1/2.", "Serves 1 and 1/2", "Serves 2 and a half",
                     "Servings: 1 1/2 cups", "Serves 1 and a 1/2", "Serves 1 and a 1/2 people", "Serves 1 **and 1/2**", "This serves 3 purposes.", "Serves 100+."):
            self.assertIsNone(stated(recipe(text)), text)
        for text, want in (("Feeds 4 to 6 hungry adults.", 4), ("Serves 4 generously, 6 modestly.", 4), ("Serves: 4 (as a side, 8)", 4), ("Serves 4 - easy!", 4),
                           ("Serves 6, or 12 as a starter.", 6), ("Serves 2 for lunch", 2), ("Servings: 4", 4)):
            self.assertEqual((stated(recipe(text)) or (None,))[0], want, text)

    def test_what_may_stand_behind_it(self):
        for text, want in (("Serves 4 | 30 min", 4), ("Serves: 4 Prep: 10 min", 4), ("Serves 4 Cook time: 1 hour", 4), ("Serves 2 kids", 2), ("Serves 6 big eaters", 6), ("Serves 4 / 6", 4),
                           ("Serves 4 / 30 min", 4), ("Serves 4 to 6 children", 4)):
            self.assertEqual((stated(recipe(text)) or (None,))[0], want, text)
        for text in ("Serves 3 / 4", "Serves 1 / 2", "Serves 6 / 4", "Serves 2 dozen kids", "Serves 2 purposes: taste and colour", "Serves 2 big families", "Serves 2 adults and 2 kids", "Serves 4 | Serves 6"):
            self.assertIsNone(stated(recipe(text)), text)

    def test_where_it_looks(self):
        self.assertEqual(stated(recipe(recipeYield="4 servings")), (4, "4 servings"))
        self.assertIsNone(stated(recipe(recipeYield="12 cookies")))
        self.assertEqual(stated(recipe(notes=[{"title": "Serves 6", "text": ""}])), (6, "Serves 6"))
        self.assertEqual(stated(recipe(recipeInstructions=[{"text": "Slice it. Serves 8."}])), (8, "Serves 8"))
        self.assertEqual(stated(recipe("Serves 4.", notes=[{"title": "", "text": "Serves 4 to 5"}])), (4, "Serves 4"))
        self.assertIsNone(stated(recipe("Serves 4.", notes=[{"title": "", "text": "Serves 6"}])))
        self.assertIsNone(stated(recipe(notes=None, recipeInstructions=None, recipeYield=None)))


if __name__ == "__main__":
    unittest.main()
