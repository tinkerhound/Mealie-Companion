"""Own tags in tags.yml: the AI adds them, asks first, or leaves them alone."""

import tempfile
import unittest
from dataclasses import replace
from pathlib import Path

from companion import tagsettings as ts
from companion.diets import DIETS
from companion.tag_cleanup import tag_swap
from companion.tag_names import NameRefused, _with_name
from companion.tag_sorting import sort_tags
from companion.tagging import check_picks, request_data
from tests.test_tagging import recipe, reply


def settings(**more):
    return ts.parse({"tags": {"effort": ["Easy"], "own": ["Sunday Dinner", "Nut Free", "Grandma", "Maybe"]},
                     "meanings": {"Sunday Dinner": "a big roast", "Nut Free": "no nuts in it"},
                     "by_hand": ["Grandma"], "ask_first": ["Maybe"], "version": ts.VERSION, **more})


class OwnTags(unittest.TestCase):
    def test_survives_the_file(self):
        with tempfile.TemporaryDirectory() as d:
            ts.save(Path(d), settings())
            self.assertEqual(ts.load(Path(d)), settings())

    def test_what_counts_as_a_claim(self):
        for name in ("Nut Free", "nut-free", "Sugar-Free", "Keto", "Low Carb", "Diabetic", "Allergy Safe", "Halal",
                     "No Added Sugar", "Plant-Based", "Celiac", "Eggless", "FODMAP", "Without Nuts"):
            self.assertTrue(ts.claims_diet(name), name)
        for name in ("Freezer Friendly", "Kid Friendly", "No Bake", "Sunday Dinner", "Vegetables", "Boneless",
                     "One Pot", *ts.CHECKED_DIETS):
            self.assertFalse(ts.claims_diet(name), name)
        self.assertTrue(ts.claims_diet("For Sam", "has no nuts at all"))
        self.assertTrue(ts.claims_diet("For Sam", "nut-free dishes"))
        self.assertFalse(ts.claims_diet("Fridays", "for a free evening"))
        self.assertEqual(set(ts.CHECKED_DIETS), {d.name for d in DIETS})
        listed = [n for names in ts.DEFAULT_TAGS.values() for n in names]
        self.assertEqual([n for n in listed if ts.TagSettings().asks_first(n)], [])

    def test_the_ai_never_writes_a_claim_by_itself(self):
        p = check_picks(reply(tags=["Sunday Dinner", "Nut Free", "Maybe", "Grandma"]), recipe(), settings())
        self.assertEqual((p.tags, p.ask), (["Sunday Dinner"], ["Nut Free", "Maybe"]))
        self.assertTrue(any("Grandma" in d and "only by hand" in d for d in p.dropped), p.dropped)
        self.assertEqual(p.all_asked().tags, ["Sunday Dinner", "Nut Free", "Maybe"])
        only = check_picks(reply(tags=["Nut Free"]), recipe(), settings())
        self.assertEqual((only.writes, only.empty), (False, False))

    def test_what_a_meaning_rules_out(self):
        def picked(meaning, course="Dessert"):
            s = settings(meanings={"Sunday Dinner": meaning})
            p = check_picks(reply(categories=[course], tags=["Sunday Dinner"]), recipe("Peanut Butter Cookies"), s)
            return p.tags
        for meaning in ("warm, filling food. Not desserts", "warm food, not for drinks or desserts.", "cosy (not a dessert)",
                        "not soups, desserts and drinks", "NOT DESSERTS"):
            self.assertEqual(picked(meaning), [], meaning)
            self.assertEqual(picked(meaning, "Main"), ["Sunday Dinner"], meaning)
        for meaning in ("not only desserts", "not too heavy desserts", "desserts, not breakfast", "a big roast"):
            self.assertEqual(picked(meaning), ["Sunday Dinner"], meaning)

    def test_a_new_claim_is_never_created(self):
        s = settings(new_names="auto")
        p = check_picks(reply(new=[("Keto", "tag", "low carbs"), ("Egg Free", "tag", "")]), recipe(), s, auto_left=3)
        self.assertEqual((p.auto, [n["name"] for n in p.new_names]), ([], ["Keto"]))

    def test_by_hand_is_left_alone(self):
        s = settings()
        self.assertNotIn("Grandma", request_data(recipe(), s)["tagList"])
        for other in (s, replace(s, merge={"Grandma": "Easy"}), replace(s, remove=("Grandma",))):
            self.assertIsNone(tag_swap("Grandma", other))
            self.assertIsNone(tag_swap("grandma", other))
        result = sort_tags(None, [{"id": "1", "name": "Grandma"}], [], s)
        self.assertEqual((result.skipped, result.decisions), (["Grandma"], []))
        with self.assertRaises(NameRefused):
            _with_name(s, "Grandma", "tag")


if __name__ == "__main__":
    unittest.main()
