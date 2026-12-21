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
        # 40 + 20 minutes one after the other: an hour, so not for a weeknight either (was kept before)
        soup = recipe("Boil then cook 40 minute.", "Add rice, cook 20 minute.")
        self.assertEqual(self.tags(soup, tags=["Quick", "Weeknight"], hands_on=20, total=25), [])
        self.assertIn("Quick: does not fit the times", self.picks.dropped[0])
        self.assertEqual(self.picks.dropped[1], "Weeknight: 60 min on the evening itself (weeknight_minutes: 45)")
        bread = recipe("Stir.", "Leave 12 to 18 hours, or overnight.", "Shape. Let rise 1-2 hours.", "Bake 30 minutes.")
        self.assertEqual(self.tags(bread, tags=["Easy", "Weeknight"], hands_on=15, total=900, evening=30),
                         ["Quick Prep", "Overnight", "Easy"])
        self.assertEqual(self.picks.times.evening, 90)  # rise 60 + bake 30 after the night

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


def times(rec, *, hands_on, total, evening=None, overnight=False):
    return read_times(answer(hands_on=hands_on, total=total, evening=evening, overnight=overnight)["time"], rec)


class StepsAddUp(unittest.TestCase):
    """The times in the steps one after the other, the work on top, and an AI total far too high.
    The recipes are the TEST recipes on the demo server, with what the real AI said (2026-12-20)."""

    def setUp(self):
        self.s = ts.TagSettings()

    def tags(self, rec, **kw):
        self.picks = check_picks(answer(**kw), rec, self.s)
        return self.picks.tags

    LASAGNA = recipe(
        "heat the oil in big pan on medium high",
        "add the onion and cook it til soft about 5 minutes, then the garlic 1 minute more",
        "Add beef, break it up and brown it, 8-10 minutes. drain fat if theres alot.",
        "pour in tomato sauce, oregano and salt and let simmer 15 minutes stirring sometimes",
        "Meanwhile cook noodles in salted boiling water for 8 minutes, drain and lay them flat on a towel.",
        "mix ricotta, egg and half the parmesan in bowl", "Preheat oven 375F",
        "In a 9x13 dish spread a little sauce on bottom. Layer 4 noodles, 1/3 of ricotta mix. Repeat two more times.",
        "sprinkle the rest of the parmesan on top",
        "Cover with foil and bake 25 minutes. Take foil off and bake 10 minutes more until bubbly.",
        "let it rest 10 minutes before cutting or it will fall apart.", ingredients=12)
    BREAD = recipe(
        "Stir flour, salt and yeast together in a large bowl. Add the water and mix until a shaggy dough forms, "
        "about 1 minute. No kneading needed.",
        "Cover the bowl and leave at room temperature 12 to 18 hours, or overnight, until bubbly and doubled.",
        "Turn dough out on a floured counter, fold it over itself a few times and shape into a ball. "
        "Let rise 1-2 hours on parchment paper.",
        "30 minutes before baking put a dutch oven with its lid in the oven and preheat to 450°F.",
        "Carefully lower the dough into the hot pot, cover and bake 30 minutes. Remove the lid, lower the oven "
        "to 425°F and bake 15 minutes more until deep golden.",
        "Cool on a rack at least 1 hour before slicing.", ingredients=4)
    MUFFINS = recipe(
        "Preheat oven to 350 degrees F and line a 12 cup muffin tin with liners.",
        "Mash bananas in a bowl with fork. Stir in melted butter, then sugar, egg and vanilla.",
        "Sprinkle baking soda and salt over and mix in. Add flour, oats and cinnamon and stir just until no dry "
        "flour left, dont overmix.",
        "Fill cups about 3/4 full. Bake 18-20 minutes, until a toothpick comes out clean.",
        "cool in the pan 5 minutes then move to a rack.", ingredients=10)
    ROASTED_SOUP = recipe(
        "Roast the tomatoes, onion and garlic with the oil at 425F for 30 minutes.",
        "Simmer with the broth and salt for 15 minutes.",
        "Blend until smooth. Can be made 2 days ahead and reheated.", ingredients=6)
    STIR_FRY = recipe(
        "Heat the oil in a wok on high.", "Fry the tofu 6 minutes until golden, then take it out.",
        "Cook the broccoli, pepper and garlic 5 minutes.",
        "Add the tofu and soy sauce, stir 1 minute and serve over the rice.", ingredients=8)
    COOKIES = recipe(
        "Heat the oven to 350F.", "Mix everything in one bowl.", "Scoop 12 balls on a tray and press them flat.",
        "Bake 10 minutes. Cool 10 minutes on the tray.", ingredients=6)
    POTATOES = recipe(
        "peel potatoes (or dont, skins are fine) and cut in chunks. put in pot with the garlic, cover with cold "
        "water and add a pinch of salt.",
        "bring to boil and cook about 15-20 minutes till a fork slides in easy.",
        "drain well and mash with the butter. add milk a splash at a time til its as creamy as you want.",
        "season with salt and pepper to taste.", ingredients=7)

    def test_muffins_far_too_high_come_down(self):
        # bake 18 + cool 5 + 15 work = 38; the AI said 235
        self.assertEqual(times(self.MUFFINS, hands_on=15, total=235), Times(15, 38, 38, False))

    def test_bread_evening_is_everything_after_the_night(self):
        # rise 60 + bake 30 + 15 + cool 60; the head start of the pot overlaps the rise
        t = times(self.BREAD, hands_on=15, total=900, evening=60, overnight=True)
        self.assertEqual((t.evening, t.overnight), (165, True))
        self.assertGreaterEqual(t.total, 900)

    def test_roasted_soup_work_comes_on_top(self):
        # roast 30 + simmer 15 + 10 work = 55, so not for a weeknight (limit 45)
        self.assertEqual(self.tags(self.ROASTED_SOUP, tags=["Weeknight", "Make Ahead"], hands_on=10, total=45),
                         ["Quick Prep", "Make Ahead"])
        self.assertEqual(self.picks.times.total, 55)
        self.assertEqual(self.picks.dropped, ["Weeknight: 55 min on the evening itself (weeknight_minutes: 45)"])

    def test_numbers_that_were_right_stay(self):
        # lasagna: all times + all work = 117, the AI's 180 is under twice that
        self.assertEqual(times(self.LASAGNA, hands_on=35, total=180).total, 180)
        # stir fry: frying is the work itself, so 12 min of steps + 3 more of work, under the AI's 16
        self.assertEqual(times(self.STIR_FRY, hands_on=15, total=16).total, 16)
        self.assertEqual(times(self.POTATOES, hands_on=10, total=25).total, 25)
        self.assertEqual(self.tags(self.STIR_FRY, hands_on=15, total=16), ["Quick"])

    def test_cookies_get_their_mixing_time_too(self):
        # bake 10 + cool 10 + 10 of mixing and scooping: 30, still Quick
        self.assertEqual(times(self.COOKIES, hands_on=10, total=20).total, 30)
        self.assertEqual(self.tags(self.COOKIES, hands_on=10, total=20), ["Quick"])

    def test_timed_work_is_not_counted_twice(self):
        self.assertEqual(times(recipe("Fry 10 minutes."), hands_on=15, total=12).total, 15)
        self.assertEqual(times(recipe("Bake 30 minutes."), hands_on=15, total=30).total, 45)
        # "simmer, stirring" is waiting, not work
        self.assertEqual(times(recipe("Simmer 20 minutes, stirring now and then."), hands_on=10, total=20).total, 30)

    def test_what_does_not_add_up(self):
        def total(*steps):
            return times(recipe(*steps), hands_on=1, total=1).total - 1  # minus the 1 minute of work
        self.assertEqual(total("Simmer the sauce 20 minutes.", "Meanwhile, boil the pasta 10 minutes."), 20)
        self.assertEqual(total("Bake 20 minutes. While it bakes, whisk the glaze 5 minutes."), 20)
        self.assertEqual(total("Simmer 30 minutes, stirring once in a while."), 30)
        # a head start isn't added, though nothing is shorter than its longest time
        self.assertEqual(times(recipe("30 minutes before baking, heat the oven.", "Bake 25 minutes."),
                               hands_on=1, total=1).total, 30)
        self.assertEqual(total("Bake 25 minutes.", "Let it rest 10 minutes before cutting."), 35)
        self.assertEqual(total("Simmer 30 minutes, stirring every 5 minutes."), 30)
        self.assertEqual(total("Bake 25-30 minutes, checking after 20 minutes."), 25)
        self.assertEqual(total("Mix. Keeps 2 hours in the fridge.", "Bake 10 minutes."), 10)
        # an optional overnight wait counts with its stated minimum; grilling is itself the work
        self.assertEqual(times(recipe("Marinate 2 hours or overnight.", "Grill 15 minutes."),
                               hands_on=15, total=20).total, 135)

    def test_too_high_stays_when_the_text_cant_tell(self):
        def total(*steps, **more):
            return times(recipe(*steps, **more), hands_on=15, total=240).total
        self.assertEqual(total("Mix.", "Bake 20 minutes."), 35)  # all times + all work
        self.assertEqual(total("Mix. Let rise until doubled.", "Bake 20 minutes."), 240)
        self.assertEqual(total("Mix.", "Chill.", "Bake 20 minutes."), 240)
        self.assertEqual(total("Mix.", "Bake until golden.", "Cool 10 minutes."), 240)
        self.assertEqual(total("Mix.", "Bake 20 minutes.", totalTime="3 hours"), 240)  # its own total is longer
        self.assertEqual(total("Mix and bake."), 240)  # no times at all
        self.assertEqual(total("Mix.", "Chill overnight.", "Bake 20 minutes."), 360)  # never under a night
        self.assertEqual(total("Put it in the slow cooker 2 hours."), 240)
        self.assertEqual(times(recipe("Bake 20 minutes."), hands_on=15, total=69).total, 69)  # under twice 35
        self.assertEqual(times(recipe("Bake 20 minutes."), hands_on=15, total=70).total, 35)
        # "bring to a boil" and "baking soda" are no waits without a time
        self.assertEqual(total("Add the baking soda.", "Bring to a boil, then simmer 20 minutes."), 35)

    def test_evening_after_the_night_leaves_out_the_day_before(self):
        r = recipe("Simmer the stew 2 hours.", "Chill overnight.", "Reheat 15 minutes.", "Bake 20 minutes.")
        t = times(r, hands_on=20, total=900, evening=10, overnight=True)
        self.assertEqual((t.evening, t.overnight), (35, True))
        r = recipe("Brown the meat 10 minutes.", "Cook in the slow cooker on low 8 hours.", "Stir in cream, cook 5 minutes.")
        self.assertEqual(times(r, hands_on=20, total=500, evening=10).evening, 10)
        self.assertEqual(times(r, hands_on=20, total=500, evening=2).evening, 5)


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
