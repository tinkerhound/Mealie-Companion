import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from companion.__main__ import main
from companion.ai import AiClient
from companion.history import TAGS_SORTED, ActivityLog
from companion.tag_sorting import KEEP, MERGE, REMOVE, apply_to_settings, describe, sort_tags
from companion import tag_sorting as sorting_mod
from companion import tagsettings as ts
from tests.fake_ai import FakeAI
from tests.fake_mealie import TOKEN, FakeMealie

try:
    import yaml  # noqa: F401
    HAVE_YAML = True
except ImportError:
    HAVE_YAML = False


def reply(*items):
    return json.dumps({"tags": [{"name": n, "action": a, "into": i, "why": w} for n, a, i, w in items]})


def tag(name, n=1, id_=None):
    return {"id": id_ or name.lower(), "name": name, "slug": name.lower(), "recipeCount": n}


class SortTags(unittest.TestCase):
    def setUp(self):
        self.ai_server = FakeAI().__enter__()
        self.addCleanup(self.ai_server.__exit__)
        self.ai = AiClient(self.ai_server.url, "fake-model", timeout=5)
        self.settings = ts.TagSettings()

    def test_plain_matching_needs_no_ai(self):
        r = sort_tags(None, [tag("Easy"), tag("summer"), tag("AI enhanced"), tag("Needs review")], [],
                      self.settings, own_tags=("AI enhanced", "Needs review"))
        self.assertEqual([(d.name, d.action, d.into, d.by) for d in r.decisions],
                         [("summer", MERGE, "Summer", "match")])
        self.assertEqual(r.skipped, ["AI enhanced", "Needs review"])
        self.assertEqual(self.ai_server.requests, [])

    def test_without_an_ai_other_spellings_are_joined(self):
        s = ts.parse({"categories": ["Main Dish"]})
        names = [("Kohlrabis", 1), ("Potatoes", 5), ("Potato", 1), ("tomato", 4), ("Tomatoes", 2), ("GlutenFree", 1), ("Gluten Free", 3), ("Quick & Easy", 2), ("Quick and Easy", 1),
                 ("Crème", 1), ("Creme", 2), ("MainDish", 9), ("Main Dish", 1), ("Shoes", 1), ("Show", 1), ("Pot", 1), ("Pate", 1), ("Creamed", 1)]
        r = sort_tags(None, [tag(n, c) for n, c in names], [], s)
        self.assertEqual({(d.name, d.into) for d in r.of(MERGE)}, {("Potatoes", "Potato"), ("Tomatoes", "tomato"), ("GlutenFree", "Gluten Free"),
                                                                 ("Quick and Easy", "Quick & Easy"), ("Crème", "Creme")})
        self.assertEqual({d.name for d in r.unsorted}, {"Kohlrabis", "MainDish", "Shoes", "Show", "Pot", "Pate", "Creamed"})

    def test_without_an_ai_only_the_rules(self):
        s = ts.parse({"categories": ["Main", "Drink"], "merge": {"Beverage": "Drink"}, "remove": ["Coal"], "keep": ["Pie"], "never": ["Secret"]})
        r = sort_tags(None, [tag("summer"), tag("Shrub", 1), tag("shrubs", 5), tag("Lavender", 2), tag("Recipe"), tag("Pies"), tag("Coal"), tag("Beverage"),
                             tag("Secret"), tag("Drinks"), tag("Main")], [], s)
        self.assertEqual({(d.name, d.action, d.into) for d in r.decisions}, {
            ("summer", MERGE, "Summer"), ("Shrub", MERGE, "shrubs"), ("shrubs", KEEP, ""), ("Pies", MERGE, "Pie"), ("Drinks", MERGE, "Drink")})
        self.assertEqual(([d.name for d in r.unsorted], sorted(r.before), r.skipped), (["Lavender", "Recipe"], ["Beverage", "Coal"], ["Secret"]))
        self.assertEqual([(d.name, "makes it that category" in d.why) for d in r.left_alone], [("Main", True)])
        new = apply_to_settings(s, r)
        self.assertEqual((new.remove, new.merge["Beverage"], new.sorting), (("Coal",), "Drink", "proposed"))  # what was chosen stays
        self.assertNotIn("Lavender", (*new.keep, *new.merge, *new.remove))
        self.assertIn("Not sorted, stays as it is (2):", describe(r))

    def test_ai_sorting_and_checks(self):
        tags = [tag("Recipe", 1), tag("Coal", 1), tag("Shrub", 2), tag("Drinks", 1), tag("Beverage", 1),
                tag("Fruity", 1), tag("Lavender", 1), tag("Odd", 1)]
        recipes = [{"name": "Oreo Lumps of Coal", "tags": [{"id": "coal"}]}]
        self.ai_server.replies.append(reply(
            ("recipe", REMOVE, "", "website word"),       # other case: still matched
            ("Coal", REMOVE, "", "part of a title"),
            ("Shrub", KEEP, "", "useful"),
            ("Drinks", MERGE, "Drink", "plural of a category"),
            ("Beverage", MERGE, "drinks", "synonym"),     # loose spelling: resolves to the category
            ("Fruity", MERGE, "Fruit", "same idea"),
            ("Lavender", MERGE, "Nowhere", "made up"),     # target not known: left alone
        ))                                                # "Odd" not answered: left alone
        r = sort_tags(self.ai, tags, recipes, self.settings)
        got = {d.name: (d.action, d.into) for d in r.decisions}
        self.assertEqual(got, {"Recipe": (REMOVE, ""), "Coal": (REMOVE, ""), "Shrub": (KEEP, ""),
                               "Drinks": (MERGE, "Drink"), "Beverage": (MERGE, "Drink"),
                               "Fruity": (MERGE, "Fruit")})
        self.assertEqual({d.name for d in r.left_alone}, {"Lavender", "Odd"})
        sent = json.loads(self.ai_server.requests[0]["body"]["messages"][1]["content"])["data"]
        coal = next(t for t in sent["existingTags"] if t["name"] == "Coal")
        self.assertEqual(coal["examples"], ["Oreo Lumps of Coal"])
        self.assertIn("Drink", sent["categories"])

        new = apply_to_settings(self.settings, r)
        self.assertEqual(new.sorting, "proposed")
        self.assertIn("Shrub", new.keep)
        self.assertIn("Drink", new.keep)  # a category used as a merge target becomes a tag
        self.assertEqual(new.merge, {"Drinks": "Drink", "Beverage": "Drink", "Fruity": "Fruit"})
        self.assertEqual(set(new.remove), {"Recipe", "Coal"})
        self.assertEqual(ts.parse(new.to_data()), new)  # passes the file checks
        self.assertTrue(any("Left alone (2)" in line for line in describe(r)))

    def test_merge_target_is_never_removed(self):
        self.ai_server.replies.append(reply(("Lemony", MERGE, "Lemonade", "x"), ("Lemonade", KEEP, "", "y")))
        r = sort_tags(self.ai, [tag("Lemony"), tag("Lemonade")], [], self.settings)
        self.assertEqual({d.name: d.action for d in r.decisions}, {"Lemony": MERGE, "Lemonade": KEEP})
        self.ai_server.replies.append(reply(("Lemony", MERGE, "Lemonade", "x"), ("Lemonade", REMOVE, "", "y")))
        r = sort_tags(self.ai, [tag("Lemony"), tag("Lemonade")], [], self.settings)
        # Lemonade was not kept, so nothing may merge into it; Lemony is left alone instead
        self.assertEqual({d.name: d.action for d in r.decisions}, {"Lemonade": REMOVE})

    def test_real_run_near_duplicates_are_folded(self):
        # From a real run: the AI kept Drink, Drinks and Beverage.
        tags = [tag("Beverage"), tag("Drink"), tag("Drinks"), tag("Easy"), tag("Cookie", 2), tag("cookies", 1),
                tag("Sippy")]
        self.ai_server.replies.append(reply(("Beverage", KEEP, "", ""), ("Drink", KEEP, "", ""),
                                            ("Drinks", KEEP, "", ""), ("Cookie", KEEP, "", ""),
                                            ("cookies", KEEP, "", ""), ("Sippy", MERGE, "Drinks", "")))
        r = sort_tags(self.ai, tags, [], self.settings)
        got = {d.name: (d.action, d.into) for d in r.decisions}
        self.assertEqual(got["Drinks"], (MERGE, "Drink"))   # category spelling wins
        self.assertEqual(got["Drink"], (KEEP, ""))
        self.assertEqual(got["cookies"], (MERGE, "Cookie"))  # more recipes wins
        self.assertEqual(got["Sippy"], (MERGE, "Drink"))    # no chain via Drinks
        self.assertEqual(got["Beverage"], (KEEP, ""))       # a synonym is the AI's call
        self.assertEqual(r.clean, ["Easy"])
        self.assertIn("Already on the word list: Easy", describe(r))
        new = apply_to_settings(self.settings, r)
        self.assertEqual(ts.parse(new.to_data()), new)
        self.assertEqual(new.canonical("drinks"), "Drink")

    def test_never_list_is_skipped(self):
        s = ts.parse({"never": ["Junk Food"]})
        r = sort_tags(None, [tag("Junk Food")], [], s)
        self.assertEqual(r.skipped, ["Junk Food"])

    def test_batches(self):
        import companion.tag_sorting as mod
        old = mod.BATCH
        mod.BATCH = 2
        self.addCleanup(setattr, mod, "BATCH", old)
        names = ["Aa", "Bb", "Cc"]
        self.ai_server.replies += [reply(("Aa", KEEP, "", ""), ("Bb", KEEP, "", "")), reply(("Cc", KEEP, "", ""))]
        r = sort_tags(self.ai, [tag(n) for n in names], [], self.settings)
        self.assertEqual(len(self.ai_server.requests), 2)
        self.assertEqual(sorted(d.name for d in r.of(KEEP)), names)

    def test_earlier_entries_for_other_names_stay(self):
        s = ts.parse({"keep": ["Handmade"], "remove": ["Old Junk"], "merge": {"Bevvy": "Drink"}})
        self.ai_server.replies.append(reply(("Handmade", REMOVE, "", "junk now")))
        new = apply_to_settings(s, sort_tags(self.ai, [tag("Handmade")], [], s))
        self.assertEqual(new.keep, ("Drink",))  # Handmade left keep; the merge target joined it
        self.assertEqual(set(new.remove), {"Old Junk", "Handmade"})
        self.assertEqual(new.merge, {"Bevvy": "Drink"})


@unittest.skipUnless(HAVE_YAML, "PyYAML not installed")
class SortCommand(unittest.TestCase):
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
        coal = self.fake.add_tag("Coal")
        self.fake.add_tag("Easy")
        self.fake.add_tag("AI enhanced")
        r = self.fake.add_recipe("Oreo Lumps of Coal", ["1 cup oreos"], steps=["Mix."])
        self.fake.recipes[r["slug"]]["tags"] = [coal]

    def cli(self, *argv, **env):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            code = main(list(argv), {**self.env, **env})
        return code, out.getvalue()

    def test_sort_writes_proposal_and_changes_nothing(self):
        self.ai.replies.append(reply(("Coal", REMOVE, "", "part of a title")))
        code, out = self.cli("tags", "sort")
        self.assertEqual(code, 0, out)
        self.assertIn("Remove (1):", out)
        self.assertIn("Coal  (1 recipe; part of a title)", out)
        self.assertEqual(self.fake.count("PATCH") + self.fake.count("POST") + self.fake.count("DELETE"), 0)
        s = ts.load(self.data)
        self.assertEqual((s.sorting, s.remove), ("proposed", ("Coal",)))
        text = (self.data / ts.TAGS_FILE).read_text()
        self.assertIn("# Categories", text)  # comments kept
        self.assertEqual(ActivityLog(self.data).recent()[0]["kind"], TAGS_SORTED)
        sent = self.ai.requests[0]["body"]["messages"][1]["content"]
        self.assertNotIn("AI enhanced", sent)

    def test_reviewed_needs_again(self):
        ts.save(self.data, ts.parse({"sorting": "reviewed"}))
        code, out = self.cli("tags", "sort")
        self.assertEqual(code, 3, out)
        self.assertIn("--again", out)
        self.ai.replies.append(reply(("Coal", KEEP, "", "fine")))
        code, out = self.cli("tags", "sort", "--again")
        self.assertEqual(code, 0, out)
        self.assertEqual(ts.load(self.data).sorting, "proposed")

    def test_edits_made_while_the_ai_was_sorting(self):
        real = sorting_mod.sort_tags

        def sort_and_edit(sorting, max_tags):
            def run(*a, **kw):
                result = real(*a, **kw)
                ts.save(self.data, ts.parse({"sorting": sorting, "max_tags": max_tags}))  # the owner, meanwhile
                return result
            return mock.patch.object(sorting_mod, "sort_tags", run)

        self.ai.replies.append(reply(("Coal", REMOVE, "", "part of a title")))
        with sort_and_edit("not-sorted", 9):
            code, out = self.cli("tags", "sort")
        self.assertEqual(code, 0, out)
        s = ts.load(self.data)
        self.assertEqual((s.max_tags, s.remove, s.sorting), (9, ("Coal",), "proposed"))
        self.ai.replies.append(reply(("Coal", KEEP, "", "fine")))
        with sort_and_edit("reviewed", 8):
            code, out = self.cli("tags", "sort")
        self.assertEqual(code, 3, out)
        self.assertIn("set to reviewed in the meantime", out)
        self.assertEqual(ts.load(self.data).sorting, "reviewed")

    def test_no_ai_sorts_by_the_rules(self):
        self.fake.add_tag("summer"), self.fake.add_tag("Lavender")
        code, out = self.cli("tags", "sort", AI_BASE_URL="", AI_MODEL="")
        self.assertEqual(code, 0, out)
        self.assertIn("No AI is set up.", out)
        self.assertIn("Lavender", out[out.index("Not sorted, stays as it is"):])
        s = ts.load(self.data)
        self.assertEqual((s.merge["summer"], s.sorting, s.remove), ("Summer", "proposed", ()))
        self.assertEqual((self.ai.requests, self.fake.count("PATCH")), ([], 0))

    def test_an_ai_that_is_down_is_not_replaced_by_the_rules(self):
        self.ai.down = True
        code, out = self.cli("tags", "sort")
        self.assertEqual(code, 1, out)
        self.assertIn("Not now", out)
        self.assertEqual(ts.load(self.data).sorting, "not-sorted")

    def test_broken_file_refused(self):
        (self.data / ts.TAGS_FILE).write_text("max_tags: [\n")
        code, out = self.cli("tags", "sort")
        self.assertEqual(code, 3, out)
        self.assertEqual((self.data / ts.TAGS_FILE).read_text(), "max_tags: [\n")


if __name__ == "__main__":
    unittest.main()
