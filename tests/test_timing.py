"""Tags about time: Quick, Quick Prep, Overnight, Easy, Weeknight."""

import dataclasses
import unittest

from companion import tagsettings as ts
from companion.tagging import Picks, check_picks, describe, request_data
from companion.timing import Times, durations, read_times


def recipe(*steps, name="Dish", ingredients=5, **more):
    return {"id": "r1", "slug": "r", "name": name, "tags": [], "recipeCategory": [], "extras": {},
            "recipeIngredient": [{"display": f"{n + 1} cups thing"} for n in range(ingredients)],
            "recipeInstructions": [{"text": s} for s in steps], **more}


def answer(tags=(), *, hands_on, total, evening=None, overnight=False, new=()):
    return {"time": {"handsOnMinutes": hands_on, "totalMinutes": total, "overnight": overnight,
                     "eveningMinutes": total if evening is None else evening},
            "categories": [], "tags": list(tags),
            "newNames": [{"name": n, "kind": "tag", "why": ""} for n in new]}


class Durations(unittest.TestCase):
    def test_low_end_in_minutes(self):
        for text, want in [("bake 18-20 minutes", [18]), ("12 to 18 hours, or overnight", [720]), ("1 1/2 hours", [90]),
                           ("1½ hours", [90]), ("½ hour", [30]), ("half an hour", [30]), ("an hour", [60]),
                           ("simmer 40 minute", [40]), ("2 hrs then 5 mins", [120, 5]), ("a 30-minute rest", [30]),
                           ("350 degrees, 12 cup tin, 3/4 full", []), ("", [])]:
            self.assertEqual(durations(text), want, text)


class Scenarios(unittest.TestCase):
    def setUp(self):
        self.s = ts.TagSettings()

    def tags(self, rec, **kw):
        self.picks = check_picks(answer(**kw), rec, self.s)
        return self.picks.tags

    def test_overnight_oats(self):
        r = recipe("Stir oats, milk and yogurt in a jar.", "Cover and chill overnight.", "Eat cold.")
        self.assertEqual(self.tags(r, tags=["Easy", "Make Ahead"], hands_on=5, total=485, evening=2, overnight=True),
                         ["Quick Prep", "Overnight", "Easy", "Make Ahead"])
        self.assertIn("sits overnight", "\n".join(describe("Oats", self.picks)))

    def test_overnight_even_if_the_ai_misses_it(self):
        r = recipe("Mix.", "Refrigerate for at least 8 hours.")
        self.assertEqual(self.tags(r, hands_on=5, total=10), ["Quick Prep", "Overnight"])

    def test_optional_overnight_is_the_ais_call(self):
        r = recipe("Marinate 2 hours or overnight.", "Grill 15 minutes.")
        self.assertEqual(self.tags(r, tags=["Weeknight"], hands_on=15, total=500, evening=25, overnight=True),
                         ["Quick Prep", "Overnight", "Weeknight"])
        self.assertEqual(self.tags(r, tags=["Weeknight"], hands_on=15, total=140, evening=25),
                         ["Quick Prep", "Weeknight"])

    def test_no_overnight_without_a_sign_of_it(self):
        self.assertEqual(self.tags(recipe("Fry 10 minutes."), hands_on=15, total=20, overnight=True), ["Quick"])
        # how long it keeps is not how long it takes
        r = recipe("Mix.", "Keeps in the fridge for 12 hours. Store leftovers overnight in a jar.")
        self.assertEqual(self.tags(r, hands_on=5, total=5, overnight=True), ["Quick"])

    def test_slow_cooker_on_a_weeknight(self):
        r = recipe("Put everything in the slow cooker.", "Cook in the slow cooker on low 8 hours.")
        self.assertEqual(self.tags(r, tags=["Slow Cooker", "Weeknight"], hands_on=10, total=490, evening=10),
                         ["Quick Prep", "Slow Cooker", "Weeknight"])

    def test_soup_is_not_quick_and_bread_is_not_for_a_weeknight(self):
        soup = recipe("Boil then cook 40 minute.", "Add rice, cook 20 minute.")
        self.assertEqual(self.tags(soup, tags=["Quick", "Weeknight"], hands_on=20, total=25), ["Weeknight"])
        self.assertIn("Quick: does not fit the times", self.picks.dropped[0])
        bread = recipe("Stir.", "Leave 12 to 18 hours, or overnight.", "Shape. Let rise 1-2 hours.", "Bake 30 minutes.")
        self.assertEqual(self.tags(bread, tags=["Easy", "Weeknight"], hands_on=15, total=900, evening=30),
                         ["Quick Prep", "Overnight", "Easy"])

    def test_lasagna_is_not_easy_or_weeknight(self):
        r = recipe("Cook 10 minutes.", "Bake 25 minutes.", ingredients=12)
        self.assertEqual(self.tags(r, tags=["Easy", "Weeknight"], hands_on=30, total=95, evening=30), [])
        self.assertEqual(self.picks.dropped, ["Easy: 12 ingredients (easy_ingredients: 10)",
                                              "Weeknight: 95 min on the evening itself (weeknight_minutes: 45)"])

    def test_mealies_own_total_time_counts(self):
        r = recipe("Cook it.", totalTime="1 hour 15 minutes")
        self.assertEqual(self.tags(r, hands_on=20, total=25), [])
        self.assertEqual(self.picks.times.total, 75)

    def test_limits_are_settings(self):
        self.s = dataclasses.replace(self.s, quick_minutes=60, easy_ingredients=20)
        r = recipe("Bake 45 minutes.", ingredients=12)
        self.assertEqual(self.tags(r, tags=["Easy"], hands_on=10, total=55), ["Quick", "Easy"])

    def test_owner_took_the_names_off(self):
        self.s = ts.parse({"never": ["Quick", "Overnight"]})
        self.assertEqual(self.tags(recipe("Chill overnight."), hands_on=5, total=500, overnight=True), ["Quick Prep"])
        self.assertEqual(self.tags(recipe("Mix."), hands_on=5, total=5), [])

    def test_no_estimate_changes_nothing(self):
        self.assertEqual(self.tags(recipe("Mix."), tags=["Easy", "Weeknight"], hands_on=0, total=0),
                         ["Easy", "Weeknight"])
        self.assertIsNone(read_times(None, recipe("Mix.")))

    def test_a_picked_name_also_asked_for_as_new_is_not_left_out(self):
        self.assertEqual(self.tags(recipe("Mix."), tags=["Christmas"], new=["Christmas"], hands_on=20, total=60),
                         ["Christmas"])
        self.assertEqual(self.picks.dropped, [])

    def test_what_the_ai_sees_and_what_is_saved(self):
        d = request_data(recipe("Mix.", totalTime="20 minutes"), self.s)
        for name in ("Quick", "Quick Prep", "Overnight"):
            self.assertNotIn(name, d["tagList"])
            self.assertNotIn(name, d["meanings"])
        self.assertIn("Easy", d["meanings"])
        self.assertEqual(d["recipe"]["times"], {"totalTime": "20 minutes"})
        p = Picks(tags=["Easy"], times=Times(5, 10, 10, False))
        self.assertEqual(Picks.from_data(p.to_data()), p)
        self.assertIsNone(Picks.from_data({"tags": ["Easy"]}).times)  # a suggestion saved by an older version


class Upgrade(unittest.TestCase):
    def old(self, **change):
        data = ts.TagSettings().to_data()
        data["tags"]["effort"] = ["Easy", "Quick", "Make Ahead", "Slow Cooker", "One Pot", "Freezer Friendly"]
        data["meanings"] = {"Easy": "my own words"}
        data["separate"] = [["Drink", "Cocktail"]]
        for key in ("quick_minutes", "quick_prep_minutes", "easy_minutes", "easy_ingredients", "weeknight_minutes"):
            del data[key]
        return ts.parse({**data, "version": 2, **change})

    def test_version_2_file(self):
        s = self.old(sorting="reviewed")
        self.assertEqual(s.version, ts.VERSION)
        self.assertEqual(s.tags["effort"][-2:], ("Quick Prep", "Overnight"))
        self.assertEqual(s.meanings["Easy"], "my own words")  # the owner's text stays
        self.assertIn("slow cooker", s.meanings["Weeknight"])
        self.assertTrue(s.kept_apart("Quick", "Quick Prep"))
        self.assertEqual((s.quick_minutes, s.sorting), (30, "reviewed"))
        self.assertEqual(ts.parse(s.to_data()), s)

    def test_names_the_owner_removed_or_merged_stay_that_way(self):
        s = self.old(remove=["Overnight"], merge={"Quick Prep": "Quick"})
        self.assertNotIn("Overnight", s.vocabulary())
        self.assertNotIn("Quick Prep", s.vocabulary())


if __name__ == "__main__":
    unittest.main()
