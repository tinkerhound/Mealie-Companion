"""The check for a real Mealie (tests/real_merge.py) works: it passes on the fake one, and fails when that merges wrong."""

import unittest

from companion.mealie import MealieClient
from tests.fake_mealie import TOKEN, FakeMealie
from tests.real_merge import check


class RealMergeTests(unittest.TestCase):
    def setUp(self):
        self.fake = FakeMealie().start()
        self.addCleanup(self.fake.stop)
        self.fake.user["householdSlug"] = "home"
        self.client = MealieClient(self.fake.url, TOKEN, retries=0)

    def test_it_passes(self):
        self.assertEqual(check(self.client), ["food: a rating is set, and compared", "food: on hand is kept when it is saved", "food: merging one that is not there gives 500",
                                              "food: a merge leaves the time a recipe was edited", "shopping list: not checked", "food: a save with the id that is gone makes it again",
                                              "unit: a rating is set, and compared", "unit: merging one that is not there gives 500", "unit: a merge leaves the time a recipe was edited",
                                              "unit: a save with the id that is gone makes it again"])

    def test_it_sees_a_wrong_merge(self):
        def wrong(first, second):
            self.fake.really_merge(first, second)
            self.fake.recipes["both-food"]["recipeIngredient"][0]["quantity"] = 1
        self.fake.merge_does = wrong
        with self.assertRaises(AssertionError):
            check(self.client)

    def test_it_sees_what_else_changed(self):
        for change in (lambda: self.fake.foods[0].update(name="x"), lambda: self.fake.units[0].update(aliases=[{"name": "x"}]), lambda: self.fake.recipes["without-food"].update(rating=1)):
            self.fake.foods.clear(), self.fake.units.clear(), self.fake.recipes.clear()

            def wrong(first, second, change=change):
                self.fake.really_merge(first, second)
                other = next(x for x in self.fake.foods if x is not second)
                self.fake.foods.remove(other)
                self.fake.foods.insert(0, other)
                change()
            self.fake.merge_does = wrong
            with self.assertRaises(AssertionError):
                check(self.client)

    def test_it_sees_a_time_that_does_not_move(self):
        real = self.fake._patch

        def patch(recipe, body):
            was = recipe["updatedAt"]
            out = real(recipe, body)
            recipe["updatedAt"] = recipe["dateUpdated"] = was
            return out
        self.fake._patch = patch
        with self.assertRaises(AssertionError):
            check(self.client)

    def test_never_where_there_are_recipes(self):
        self.fake.add_recipe("Mine")
        with self.assertRaises(SystemExit):
            check(self.client)
        self.assertEqual({r["method"] for r in self.fake.requests}, {"GET"})


if __name__ == "__main__":
    unittest.main()
