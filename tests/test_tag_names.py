"""tags approve / tags reject for new names the AI asked for."""

import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path

from companion import tagsettings as ts
from companion.__main__ import main
from companion.history import NAME_APPROVED, NAME_REJECTED, ActivityLog
from companion.mealie import MealieClient
from companion.tag_names import APPROVED_GROUP, NameRefused, approve_name, reject_name
from companion.tagging import Picks, TagSuggestionStore, save_suggestion
from companion.waiting import TagQueue
from tests.fake_mealie import TOKEN, FakeMealie

try:
    import yaml  # noqa: F401
    HAVE_YAML = True
except ImportError:
    HAVE_YAML = False


@unittest.skipUnless(HAVE_YAML, "PyYAML not installed")
class Names(unittest.TestCase):
    def setUp(self):
        self.fake = FakeMealie().start()
        self.addCleanup(self.fake.stop)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.data = Path(tmp.name)
        self.client = MealieClient(self.fake.url, TOKEN, timeout=2, retries=0, sleep=lambda s: None)
        ts.save(self.data, ts.TagSettings())
        self.queue = TagQueue(self.data)
        self.a = self.fake.add_recipe("Gin Fizz", ["2 oz gin"], steps=["Shake."])
        self.b = self.fake.add_recipe("Whisky Sour", ["2 oz whisky"], steps=["Shake."])
        self.fake.recipes[self.b["slug"]]["tags"] = [self.fake.add_tag("highball")]

    def want(self, name, kind="tag", recipes=None):
        for r in recipes or (self.a, self.b):
            self.queue.want_name(name, kind=kind, recipe_id=r["id"], recipe_name=r["name"])

    def tags_of(self, r):
        return sorted(t["name"] for t in self.fake.recipes[r["slug"]]["tags"])

    def approve(self, name, **kw):
        kw.setdefault("write_mode", "direct")
        return approve_name(self.client, self.data, name, ai_tag="AI enhanced", **kw)

    def test_a_diet_that_is_not_true_any_more_is_left_out(self):
        self.want("Alcohol Free")
        r = self.approve("Alcohol Free")
        self.assertEqual((r.written, sorted(r.skipped)), ([], ["Gin Fizz: the ingredients have gin", "Whisky Sour: the ingredients have whisky"]))
        self.assertEqual(self.tags_of(self.a), [])

    def test_approve_adds_to_list_and_recipes(self):
        self.want("Highball")
        self.queue.want_name("Highball", kind="tag", recipe_id="gone-id", recipe_name="Deleted Drink")
        r = self.approve("highball")  # any spelling finds it
        self.assertEqual((r.name, r.kind, r.added_to_list), ("Highball", "tag", True))
        self.assertEqual(r.written, ["Gin Fizz"])
        self.assertEqual(r.skipped, ["Whisky Sour: already has it", "Deleted Drink: deleted"])
        self.assertEqual(self.tags_of(self.a), ["AI enhanced", "highball"])  # Mealie's existing tag reused
        self.assertEqual(ts.load(self.data).tags[APPROVED_GROUP], ("Highball",))
        self.assertIn("Highball", ts.load(self.data).vocabulary())
        self.assertEqual(self.queue.new_names(), {})
        entry = ActivityLog(self.data).recent()[0]
        self.assertEqual((entry["kind"], entry["name"]), (NAME_APPROVED, "Highball"))

    def test_dry_run_changes_nothing(self):
        self.want("Highball")
        before = (self.data / ts.TAGS_FILE).read_text()
        r = self.approve("Highball", dry_run=True)
        self.assertEqual(r.written, ["Gin Fizz"])
        self.assertEqual((self.data / ts.TAGS_FILE).read_text(), before)
        self.assertEqual(list(self.queue.new_names()), ["highball"])
        self.assertEqual(self.fake.count("PATCH") + self.fake.count("POST", "/api/organizers"), 0)

    def test_category_respects_the_limit(self):
        drink, snack = self.fake.add_category("Drink"), self.fake.add_category("Snack")
        self.fake.recipes[self.b["slug"]]["recipeCategory"] = [drink, snack]
        self.want("Appetizer", kind="category")
        r = self.approve("Appetizer")
        self.assertEqual(r.written, ["Gin Fizz"])
        self.assertEqual(r.skipped, ["Whisky Sour: already has 2 categories (max_categories)"])
        self.assertIn("Appetizer", ts.load(self.data).categories)
        self.assertEqual([c["name"] for c in self.fake.recipes[self.a["slug"]]["recipeCategory"]], ["Appetizer"])

    def test_suggest_mode_and_waiting_suggestion(self):
        save_suggestion(TagSuggestionStore(self.data), self.client.get_recipe(self.a["slug"]),
                        Picks(tags=["Easy"]), "m")
        self.want("Shrub", recipes=(self.a,))
        r = self.approve("Shrub")  # write_mode direct, but a suggestion is waiting: added to it
        self.assertEqual(r.suggested, ["Gin Fizz"])
        self.assertEqual(TagSuggestionStore(self.data).get(self.a["id"])["tags"], ["Easy", "Shrub"])
        self.assertEqual(self.fake.count("PATCH"), 0)
        self.want("Fizzy", recipes=(self.b,))
        r = self.approve("Fizzy", write_mode="suggest")
        self.assertEqual(r.suggested, ["Whisky Sour"])
        self.assertEqual(TagSuggestionStore(self.data).get(self.b["id"])["tags"], ["Fizzy"])

    def test_name_already_on_the_list_or_never(self):
        self.want("cocktails", recipes=(self.a,))
        r = self.approve("cocktails")
        self.assertEqual((r.name, r.added_to_list), ("Cocktail", False))
        self.assertEqual(self.tags_of(self.a), ["AI enhanced", "Cocktail"])
        ts.save(self.data, ts.parse({"never": ["Boozy"]}))
        self.want("Boozy", recipes=(self.a,))
        with self.assertRaises(NameRefused):
            self.approve("Boozy")
        with self.assertRaises(NameRefused):
            self.approve("Not Waiting")

    def test_failed_write_keeps_only_that_recipe_waiting(self):
        c = self.fake.add_recipe("Tom Collins", ["2 oz gin"], steps=["Stir."])
        self.want("Highball", recipes=(self.a, c))
        self.fake.fail_next("PATCH", "/api/recipes/", 400)
        r = self.approve("Highball")  # the first write fails (recipes go in id order)
        self.assertEqual((len(r.failed), len(r.written)), (1, 1))
        failed = {self.a["name"]: self.a, c["name"]: c}[r.failed[0].split(":")[0]]
        self.assertEqual(list(self.queue.new_names()["highball"]["wantedBy"]), [failed["id"]])
        r = self.approve("Highball")  # retry: only the one that failed
        self.assertEqual(r.written, [failed["name"]])
        self.assertEqual(self.queue.new_names(), {})

    def test_reject_goes_on_never(self):
        self.want("Boozy")
        reject_name(self.data, "boozy")
        s = ts.load(self.data)
        self.assertTrue(s.is_blocked("Boozy"))
        self.assertEqual(self.queue.new_names(), {})
        self.assertEqual(ActivityLog(self.data).recent()[0]["kind"], NAME_REJECTED)
        self.assertEqual(self.fake.count("PATCH"), 0)


@unittest.skipUnless(HAVE_YAML, "PyYAML not installed")
class NameCommands(unittest.TestCase):
    def setUp(self):
        self.fake = FakeMealie().start()
        self.addCleanup(self.fake.stop)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.data = Path(tmp.name)
        self.env = {"MEALIE_URL": self.fake.url, "MEALIE_TOKEN": TOKEN, "DRY_RUN": "false", "DATA_DIR": str(self.data),
                    "LOG_LEVEL": "WARNING"}
        self.r = self.fake.add_recipe("Gin Fizz", ["2 oz gin"], steps=["Shake."])
        TagQueue(self.data).want_name("Brunch Drinks", kind="tag", recipe_id=self.r["id"], recipe_name="Gin Fizz")

    def cli(self, *argv, **env):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            code = main(list(argv), {**self.env, **env})
        return code, out.getvalue()

    def test_list_approve_and_reject(self):
        code, out = self.cli("tags", "approve")
        self.assertEqual(code, 0, out)
        self.assertIn("Brunch Drinks (tag), wanted by: Gin Fizz", out)
        code, out = self.cli("tags", "approve", "Brunch", "Drinks", DRY_RUN="true")  # words without quotes
        self.assertEqual(code, 0, out)
        self.assertIn("DRY_RUN is on", out)
        self.assertEqual(self.fake.count("PATCH"), 0)
        code, out = self.cli("tags", "approve", "brunch drinks")
        self.assertEqual(code, 0, out)
        self.assertIn("Added it to the 'approved' tag group", out)
        self.assertIn("Written to (undo works): Gin Fizz", out)
        TagQueue(self.data).want_name("Boozy", kind="tag", recipe_id=self.r["id"], recipe_name="Gin Fizz")
        code, out = self.cli("tags", "reject", "Boozy")
        self.assertEqual(code, 0, out)
        self.assertIn("never list", out)
        code, out = self.cli("tags", "reject", "Boozy")  # not waiting any more: treated as a recipe slug
        self.assertNotEqual(code, 0, out)

    def test_reject_still_rejects_a_tag_suggestion(self):
        recipe = MealieClient(self.fake.url, TOKEN, retries=0).get_recipe(self.r["slug"])
        save_suggestion(TagSuggestionStore(self.data), recipe, Picks(tags=["Easy"]), "m")
        code, out = self.cli("tags", "reject", self.r["slug"])
        self.assertEqual(code, 0, out)
        self.assertIn("tag suggestion", out)


if __name__ == "__main__":
    unittest.main()
