"""Category sorting (tags sort), keep-apart groups and the new tags.yml keys."""

import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path

from companion.__main__ import main
from companion.ai import AiClient
from companion.tag_sorting import (KEEP, MERGE, REMOVE, TO_TAG, apply_categories, describe_categories,
                                   sort_categories, sort_tags)
from companion import tagsettings as ts
from tests.fake_ai import FakeAI
from tests.fake_mealie import TOKEN, FakeMealie

try:
    import yaml  # noqa: F401
    HAVE_YAML = True
except ImportError:
    HAVE_YAML = False


def cat_reply(*items):
    return json.dumps({"categories": [{"name": n, "action": a, "into": i, "why": w} for n, a, i, w in items]})


def tag_reply(*items):
    return json.dumps({"tags": [{"name": n, "action": a, "into": i, "why": w} for n, a, i, w in items]})


def cat(name, id_=None):
    return {"id": id_ or name.lower(), "name": name, "slug": name.lower()}


class NewSettings(unittest.TestCase):
    def test_defaults(self):
        s = ts.TagSettings()
        self.assertIn("Alcohol Optional", s.vocabulary())
        self.assertIn("Craft Soda", s.tags["drink"])
        self.assertTrue(s.kept_apart("Cocktail", "Drink"))
        self.assertTrue(s.kept_apart("alcoholic", "Alcohol Free"))
        self.assertFalse(s.kept_apart("Drinks", "Drink"))  # same name, other spelling
        self.assertFalse(s.kept_apart("Cocktail", "Dessert"))
        self.assertEqual(s.meanings["Alcohol Optional"], "can be made with or without alcohol")
        self.assertEqual(s.version, ts.VERSION)

    def test_parse_new_keys(self):
        s = ts.parse({"separate": [["Cake", "Dessert"]], "one_of": [["Hot", "Cold"]],
                      "meanings": {"Shrub": "a vinegar drink syrup"},
                      "category_merge": {"Beverages": "Drink"}, "category_to_tag": {"Cocktail": "Drink",
                                                                                     "Odd": ""},
                      "category_remove": ["Recipes"], "version": ts.VERSION})
        self.assertEqual(s.separate, (("Cake", "Dessert"),))
        self.assertEqual(s.canonical_category("beverage"), "Drink")
        self.assertIsNone(s.canonical_category("Cocktail"))  # becomes a tag, not a course
        self.assertEqual(s.tag_for_category("cocktails"), "Cocktail")
        self.assertEqual(s.tag_for_category("Odd"), "Odd")
        self.assertEqual(ts.parse(s.to_data()), s)

    def test_bad_new_keys(self):
        for data, words in [({"separate": ["Drink"]}, "groups of names"),
                            ({"separate": [["Drink"]]}, "at least two"),
                            ({"meanings": ["x"]}, "must pair"),
                            ({"category_merge": {"Beverages": "Drinkies"}}, "not in categories"),
                            ({"category_to_tag": {"Cocktail": "Booze"}}, "not in categories"),
                            ({"version": "two"}, "whole number")]:
            with self.subTest(data=data), self.assertRaises(ts.TagSettingsError) as cm:
                ts.parse(data)
            self.assertIn(words, " ".join(cm.exception.problems))

    def test_old_file_gets_the_drink_group_once(self):
        old = ts.TagSettings().to_data()
        del old["version"]
        old["tags"] = {"mine": ["Mocktail", "Picnic"]}
        old["never"] = ["Craft Soda"]
        s = ts.parse(old)
        self.assertEqual(s.version, ts.VERSION)
        self.assertEqual(s.tags["mine"], ("Mocktail", "Picnic"))  # the owner's groups stay
        # already on the list (Mocktail) or on never (Craft Soda): not added again
        self.assertEqual(s.tags["drink"], ("Alcoholic", "Alcohol Optional", "Cocktail"))
        # a file that has the version is left as it is
        self.assertNotIn("drink", ts.parse({"tags": {"mine": ["Picnic"]}, "version": 2}).tags)

    @unittest.skipUnless(HAVE_YAML, "PyYAML not installed")
    def test_file_round_trip(self):
        with tempfile.TemporaryDirectory() as tmp:
            s = ts.parse({"category_merge": {"Beverages": "Drink"}, "category_to_tag": {"Cocktail": "Drink"},
                          "separate": [["Drink", "Cocktail"]], "meanings": {'Say "hi"': "a: b"}})
            ts.save(Path(tmp), s)
            self.assertEqual(ts.load(Path(tmp)), s)
            text = (Path(tmp) / ts.TAGS_FILE).read_text()
            self.assertIn("category_to_tag:", text)
            self.assertIn(f"version: {ts.VERSION}", text)


class SortCategories(unittest.TestCase):
    def setUp(self):
        self.ai_server = FakeAI().__enter__()
        self.addCleanup(self.ai_server.__exit__)
        self.ai = AiClient(self.ai_server.url, "fake-model", timeout=5)
        self.settings = ts.TagSettings()

    def test_plain_matching_needs_no_ai(self):
        r = sort_categories(None, [cat("Dessert"), cat("desserts"), cat("Snack")], [], self.settings)
        self.assertEqual(r.clean, ["Dessert", "Snack"])
        self.assertEqual([(d.name, d.action, d.into, d.by) for d in r.decisions],
                         [("desserts", MERGE, "Dessert", "match")])
        self.assertEqual(self.ai_server.requests, [])

    def test_ai_sorting_and_checks(self):
        cats = [cat("Beverages"), cat("Cocktail"), cat("Cookies"), cat("Appetizer"), cat("Recipes"),
                cat("Italian"), cat("Odd"), cat("Weird"), cat("Unanswered")]
        recipes = [{"name": "Gin Fizz", "recipeCategory": [{"id": "cocktail"}]},
                   {"name": "Sour", "recipeCategory": [{"id": "cocktail"}, {"id": "beverages"}]}]
        self.ai_server.replies.append(cat_reply(
            ("Beverages", MERGE, "drinks", "synonym"),           # loose spelling of a course
            ("Cocktail", MERGE, "Drink", "a drink"),             # kept apart: becomes a tag
            ("Cookies", TO_TAG, "Dessert", "a kind of dessert"),
            ("Appetizer", KEEP, "Main", "a course"),             # keep: course ignored
            ("Recipes", REMOVE, "", "website word"),
            ("Italian", TO_TAG, "", "a cuisine"),                # no course fits
            ("Odd", MERGE, "Brunch", "?"),                       # not a course: left alone
            ("Weird", MERGE, "", "?"),                           # merge without a course: left alone
        ))
        r = sort_categories(self.ai, cats, recipes, self.settings)
        got = {d.name: (d.action, d.into) for d in r.decisions}
        self.assertEqual(got, {"Beverages": (MERGE, "Drink"), "Cocktail": (TO_TAG, "Drink"),
                               "Cookies": (TO_TAG, "Dessert"), "Appetizer": (KEEP, ""),
                               "Recipes": (REMOVE, ""), "Italian": (TO_TAG, "")})
        self.assertEqual(sorted(d.name for d in r.left_alone), ["Odd", "Unanswered", "Weird"])
        self.assertEqual({d.name: d.recipes for d in r.decisions}["Cocktail"], 2)
        sent = json.loads(self.ai_server.requests[0]["body"]["messages"][1]["content"])["data"]
        self.assertIn(["Drink", "Cocktail", "Mocktail", "Craft Soda"], sent["keepApart"])
        self.assertIn("Alcohol Optional", sent["meanings"])
        self.assertEqual({c["name"]: c["examples"] for c in sent["existingCategories"]}["Cocktail"], ["Gin Fizz", "Sour"])

        new = apply_categories(self.settings, r)
        self.assertEqual(new.sorting, "proposed")
        self.assertEqual(new.category_merge, {"Beverages": "Drink"})
        self.assertEqual(new.category_to_tag, {"Cocktail": "Drink", "Cookies": "Dessert", "Italian": ""})
        self.assertEqual(new.category_remove, ("Recipes",))
        self.assertIn("Appetizer", new.categories)
        self.assertIn("Cookies", new.keep)          # a new tag the AI may use
        self.assertNotIn("Cocktail", new.keep)      # already on the list (drink group)
        self.assertNotIn("Italian", new.keep)       # already on the list (cuisine)
        self.assertEqual(ts.parse(new.to_data()), new)  # passes the file checks
        text = "\n".join(describe_categories(r))
        self.assertIn("Cocktail  (recipes get the course Drink; 2 recipes;", text)
        self.assertIn("Italian  (recipes get the course none;", text)

    def test_sorting_again_replaces_only_those_names(self):
        s = ts.parse({"category_merge": {"Beverages": "Drink", "Pop": "Drink"}})
        self.ai_server.replies.append(cat_reply(("Beverages", TO_TAG, "Drink", "changed mind")))
        new = apply_categories(s, sort_categories(self.ai, [cat("Beverages")], [], s))
        self.assertEqual(new.category_merge, {"Pop": "Drink"})
        self.assertEqual(new.category_to_tag, {"Beverages": "Drink"})

    def test_tag_merge_between_kept_apart_names_is_a_keep(self):
        self.ai_server.replies.append(tag_reply(("Cocktails Hour", MERGE, "Mocktail", "similar"),
                                                ("Spritz", MERGE, "Drink", "a drink")))
        s = ts.parse({"separate": [["Cocktails Hour", "Mocktail"]]})
        r = sort_tags(self.ai, [{"id": "a", "name": "Cocktails Hour", "slug": "a"},
                                {"id": "b", "name": "Spritz", "slug": "b"}], [], s)
        got = {d.name: (d.action, d.into) for d in r.decisions}
        self.assertEqual(got, {"Cocktails Hour": (KEEP, ""), "Spritz": (MERGE, "Drink")})
        sent = json.loads(self.ai_server.requests[0]["body"]["messages"][1]["content"])["data"]
        self.assertEqual(sent["keepApart"], [["Cocktails Hour", "Mocktail"]])


@unittest.skipUnless(HAVE_YAML, "PyYAML not installed")
class SortCommandWithCategories(unittest.TestCase):
    def setUp(self):
        self.fake = FakeMealie().start()
        self.addCleanup(self.fake.stop)
        self.ai = FakeAI().__enter__()
        self.addCleanup(self.ai.__exit__)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.data = Path(tmp.name)
        self.env = {"MEALIE_URL": self.fake.url, "MEALIE_TOKEN": TOKEN, "DRY_RUN": "false", "DATA_DIR": str(self.data),
                    "LOG_LEVEL": "WARNING", "AI_BASE_URL": self.ai.url, "AI_MODEL": "fake-model"}
        self.fake.add_tag("Easy")
        for name in ("Drink", "Beverages", "Cocktail"):
            self.fake.add_category(name)

    def cli(self, *argv):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            code = main(list(argv), self.env)
        return code, out.getvalue()

    def test_sort_writes_both_and_changes_nothing(self):
        self.ai.replies.append(cat_reply(("Beverages", MERGE, "Drink", "synonym"),
                                         ("Cocktail", TO_TAG, "Drink", "a kind of drink")))
        code, out = self.cli("tags", "sort")
        self.assertEqual(code, 0, out)
        self.assertIn("3 categories and 1 tags", out)
        self.assertIn("Beverages -> Drink", out)
        self.assertIn("Becomes a tag (1):", out)
        self.assertIn("Already courses: Drink", out)
        self.assertEqual(self.fake.count("PATCH") + self.fake.count("POST") + self.fake.count("DELETE"), 0)
        s = ts.load(self.data)
        self.assertEqual((s.sorting, s.category_merge, s.category_to_tag),
                         ("proposed", {"Beverages": "Drink"}, {"Cocktail": "Drink"}))


if __name__ == "__main__":
    unittest.main()
