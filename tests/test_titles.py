"""Title clean-up (TITLE_REMOVE_WORDS): the rules, apply and undo, new addresses, and the loop."""

import dataclasses
import io
import json
import unittest

from companion import commands, titles
from companion.cleanup_feature import CleanupRefused, Outdated, SuggestionStore, apply_suggestion, suggest
from companion.config import Config
from companion.history import browse, recipe_changes, timeline
from companion.options import BY_KEY, check
from companion.step_names import NameSuggestionStore
from companion.step_names import apply as apply_names
from companion.store import Renames, SnapshotStore
from companion.tagging import Picks, TagSuggestionStore, apply_suggestion as apply_tags, save_suggestion
from companion.titles import TitleStore, clean_title
from companion.waiting import TagQueue, list_waiting
from companion.writer import MARKERS, UndoRefused, slugify, take_back_undo, undo
from tests.test_loop import LoopTest

WORDS = ["Recipe", "Recipes", "Easy", "The Best", "Best", "Homemade"]


class CleanTitleTest(unittest.TestCase):
    def check_all(self, rows, phrases=WORDS, where="ends"):
        for old, new in rows:
            with self.subTest(old=old, where=where):
                self.assertEqual(clean_title(old, phrases, where), new)

    def test_ends(self):
        self.check_all([
            ("Rhubarb Blueberry Basil Mocktail Recipe", "Rhubarb Blueberry Basil Mocktail"),
            ("The Best Easy Pancakes Recipe", "Pancakes"),
            ("Homemade Easy Pancakes", "Pancakes"),
            ("easy pancakes recipe", "pancakes"),
            ("Easy pancakes", "Pancakes"),
            ("EASY Pancakes RECIPE", "Pancakes"),
            ("Recipe Box Cookies", "Recipe Box Cookies"),
            ("Easy Recipe Box Cookies", "Recipe Box Cookies"),
            ("Recipe for Pancakes", "Pancakes"),
            ("Recipe of Champions Chili", "Champions Chili"),
            ("Recipe: Pancakes", "Pancakes"),
            ("Recipe - Pancakes", "Pancakes"),
            ("Recipe | Pancakes", "Pancakes"),
            ("Recipe – Pancakes", "Pancakes"),
            ("Recipe — Pancakes", "Pancakes"),
            ("The Best", "The Best"),
            ("Easy", "Easy"),
            ("Easy Recipe", "Easy Recipe"),
            ("The Best Recipe", "The Best Recipe"),
            ("Best-Ever Brownies", "Best-Ever Brownies"),
            ("Easy-Peel Eggs", "Easy-Peel Eggs"),
            ("Mom's Easy Pie", "Mom's Easy Pie"),
            ("Pancakes (Easy Recipe)", "Pancakes"),
            ("Pancakes [Recipe]", "Pancakes"),
            ("Mocktail Recipe!", "Mocktail!"),
            ("Mocktail Recipe.", "Mocktail."),
            ("Pancakes Recipe 🥞", "Pancakes 🥞"),
            ("🎄 Easy Cookies", "🎄 Cookies"),
            ('"Easy" Pancakes', "Pancakes"),
            ('"Grandma\'s Pie" Recipe', '"Grandma\'s Pie"'),
            ('"Pancakes Recipe"', '"Pancakes"'),
            ("Pancakes - Easy Recipe", "Pancakes"),
            ("Pancakes, Easy", "Pancakes"),
            ("Pancakes: The  Best  Recipe", "Pancakes"),
            ("Pancakes | Easy Recipe | Blog", "Pancakes | Easy Recipe | Blog"),
            ("Recipes", "Recipes"),
            ("Ox Recipe", "Ox Recipe"),
            ("2024 Recipe", "2024 Recipe"),
            ("Easy  Pancakes", "Pancakes"),
            ("Pancakes  with  syrup", "Pancakes  with  syrup"),
            ("Uneasy Recipeless Stew", "Uneasy Recipeless Stew"),
        ])

    def test_anywhere(self):
        self.check_all([
            ("Mom's Easy Pie", "Mom's Pie"),
            ("Grandma's Best Ever Pie", "Grandma's Ever Pie"),
            ("Pancakes | Easy Recipe | Blog", "Pancakes | Blog"),
            ("Chicken Recipe with Rice", "Chicken with Rice"),
            ("Recipe Box Cookies", "Recipe Box Cookies"),
            ("Best-Ever Brownies", "Best-Ever Brownies"),
            ("Easy-Peel Eggs", "Easy-Peel Eggs"),
            ("Soup (Easy) for Two", "Soup for Two"),
        ], where="anywhere")

    def test_other_languages_and_accents(self):
        words = ["Rezept", "Recette", "Einfaches", "Facile", "Le meilleur", "Crème"]
        self.check_all([
            ("Einfaches Apfelkuchen Rezept", "Apfelkuchen"),
            ("Rezept Box Kekse", "Rezept Box Kekse"),
            ("Rezept: Käsespätzle", "Käsespätzle"),
            ("Le Meilleur gâteau facile", "Gâteau"),
            ("Recette de crêpes", "Recette de crêpes"),
            ("CRÈME Brûlée", "Brûlée"),
            ("Cre\u0300me Bru\u0302le\u0301e", "Brûlée"),
        ], phrases=words)
        self.check_all([("Süße Suppe", "Suppe")], phrases=["SÜSSE"])

    def test_no_words_changes_nothing(self):
        self.check_all([("Easy Pancakes Recipe", "Easy Pancakes Recipe")], phrases=[])
        self.check_all([("", "")])

    def test_the_setting(self):
        option = BY_KEY["TITLE_REMOVE_WORDS"]
        self.assertEqual(check(option, " Recipe,, The  Best , recipe,"), "Recipe, The Best")
        self.assertEqual(check(option, ""), "")
        self.assertEqual(Config.title_remove_words, "")
        for bad in ("Recipe\nEasy", "x" * 61, ",".join(f"w{n}" for n in range(51))):
            with self.assertRaises(ValueError):
                check(option, bad)

    def test_slugify(self):
        self.assertEqual(slugify("Crème Brûlée, the Best!"), "creme-brulee-the-best")
        self.assertEqual(slugify("Mom's 1,000 Island"), "mom-s-1000-island")
        self.assertEqual(slugify("麻婆豆腐"), "")


class TitleTest(LoopTest):
    """With the service and the fake Mealie, without any AI."""

    def setUp(self):
        super().setUp()
        self.config = dataclasses.replace(self.config, title_remove_words="Recipe, Easy",
                                          notify_level="activity")
        self.titles = TitleStore(self.data)
        self.snapshots = SnapshotStore(self.data)

    def made(self, name="Pancakes Recipe", **changes):
        comp = self.companion(**changes)
        comp.cycle()
        slug = self.recipe(name, steps=["Mix.", "Bake."])
        self.settle(comp)
        return comp, slug

    def live(self, comp, key):
        return comp.client.get_recipe(key)

    def apply(self, comp, rid, **more):
        return titles.apply(comp.client, self.snapshots, self.titles, self.live(comp, rid), self.titles.get(rid), **more)

    def test_ask_saves_a_suggestion_then_apply_undo_and_put_back(self):
        comp, slug = self.made()
        rid = self.fake.recipes[slug]["id"]
        [saved] = self.titles.waiting()
        self.assertEqual((saved["name"], saved["newName"]), ("Pancakes Recipe", "Pancakes"))
        self.assertEqual(comp.totals["titleSuggestions"], 1)
        self.assertEqual(self.fake.recipes[slug]["name"], "Pancakes Recipe")
        self.assertIn("Shorter title waiting: Pancakes Recipe -> Pancakes", " ".join(m for _, m, _ in self.notes.sent))
        result = self.apply(comp, rid)
        self.assertEqual((result.recipe["name"], result.recipe["slug"]), ("Pancakes", "pancakes"))
        self.assertIn(MARKERS["titles"], result.recipe["extras"])
        self.assertEqual(self.titles.waiting(), [])
        [change] = [c for c in recipe_changes(self.data) if c.feature == "titles"]
        self.assertEqual((change.slug, change.detail), ("pancakes", "Pancakes Recipe -> Pancakes"))
        self.assertEqual(len(browse(self.data, features=("titles",))), 1)
        for key in (slug, "pancakes"):
            self.assertTrue(timeline(self.data, slug=key)[0], key)
        undone = undo(comp.client, self.snapshots, slug)  # by the old address
        self.assertEqual((undone.recipe["name"], undone.recipe["slug"]), ("Pancakes Recipe", slug))
        back = take_back_undo(comp.client, self.snapshots, "pancakes")  # by the address it had in between
        self.assertEqual(back.recipe["slug"], "pancakes")
        undo(comp.client, self.snapshots, "pancakes")
        self.settle(comp, 3)  # it has the marker: not asked again, also after undo
        self.assertEqual(self.titles.waiting(), [])
        self.assertEqual(Renames(self.data).current()[rid], slug)

    def test_auto_writes_and_is_not_looked_at_again(self):
        comp, slug = self.made(title_apply="auto")
        self.assertIn("pancakes", self.fake.recipes)
        self.assertEqual((comp.totals["titlesApplied"], self.titles.waiting()), (1, []))
        self.assertIn("Pancakes Recipe is now called Pancakes (undo with: undo pancakes)",
                      " ".join(m for _, m, _ in self.notes.sent))
        patches = self.fake.count("PATCH")
        self.settle(comp, 3)
        self.assertEqual(self.fake.count("PATCH"), patches)

    def test_auto_in_a_dry_run_only_shows_it(self):
        comp = self.companion(title_apply="auto", dry_run=True, backfill=True)
        slug = self.recipe("Pancakes Recipe")
        self.settle(comp, 2)
        self.assertEqual(self.fake.count("PATCH"), 0)
        self.assertEqual([s["newName"] for s in self.titles.waiting()], ["Pancakes"])
        self.assertEqual(self.fake.recipes[slug]["name"], "Pancakes Recipe")

    def test_off_and_leave_alone_ask_nothing_more(self):
        def reads(**changes):
            self.fake.requests.clear()
            comp, slug = self.made(f"Waffles Recipe {len(self.fake.recipes)}", **changes)
            return comp, self.gets_of(slug)

        comp, off = reads(title_remove_words="")
        self.assertEqual((self.titles.waiting(), comp.state.to_title), ([], {}))
        _, on = reads(data_dir=self.data / "other")
        self.assertGreater(on, off)
        comp = self.companion(leave_alone_tag="Hands off", data_dir=self.data / "third", title_apply="auto")
        comp.cycle()
        recipe = self.fake.add_recipe("Kept Recipe Cake Recipe")
        self.fake.recipes[recipe["slug"]]["tags"] = [self.fake.add_tag("Hands off")]
        self.settle(comp)
        self.assertEqual(self.fake.recipes[recipe["slug"]]["name"], "Kept Recipe Cake Recipe")
        self.assertEqual(TitleStore(self.data / "third").waiting(), [])

    def test_a_taken_name_is_not_suggested_and_refused_at_apply(self):
        self.recipe("Pancakes")
        comp, slug = self.made()
        self.assertEqual(self.titles.waiting(), [])
        self.recipe("Waffles Recipe")
        self.settle(comp)
        [saved] = self.titles.waiting()
        self.recipe("Waffles")  # made after the suggestion
        with self.assertRaisesRegex(CleanupRefused, "already a recipe with that name"):
            self.apply(comp, saved["recipeId"])
        self.assertEqual(len(self.titles.waiting()), 1)

    def test_undo_refuses_when_the_old_name_is_taken_meanwhile(self):
        comp, slug = self.made(title_apply="auto")
        self.recipe("Pancakes Recipe")
        with self.assertRaisesRegex(UndoRefused, "already a recipe with that name"):
            undo(comp.client, self.snapshots, "pancakes")

    def test_renamed_meanwhile_and_rejected_until_the_name_changes(self):
        comp, slug = self.made()
        recipe = self.live(comp, slug)
        self.fake.recipes[slug]["name"] = "Fluffy Pancakes Recipe"
        with self.assertRaises(Outdated):
            self.apply(comp, recipe["id"])
        self.fake.recipes[slug]["name"] = "Pancakes Recipe"
        titles.reject(self.titles, recipe)
        self.assertTrue(self.titles.was_rejected(recipe["id"], "Pancakes Recipe"))
        self.assertFalse(self.titles.was_rejected(recipe["id"], "Fluffy Pancakes Recipe"))
        comp.state.title_later(recipe["id"], "Pancakes Recipe")
        self.settle(comp)
        self.assertEqual((self.titles.waiting(), comp.state.to_title), ([], {}))

    def test_what_else_waits_can_still_be_approved_after_the_new_name(self):
        comp, slug = self.made()
        recipe = self.live(comp, slug)
        rid = recipe["id"]
        steps, tags, names = SuggestionStore(self.data), TagSuggestionStore(self.data), NameSuggestionStore(self.data)
        base = {"recipeId": rid, "slug": slug, "name": recipe["name"]}
        old = [{"title": "", "summary": "", "text": s["text"]} for s in recipe["recipeInstructions"]]
        steps.save({**base, "basedOnUpdatedAt": recipe["updatedAt"], "oldSteps": old,
                    "newSteps": [{**s, "text": s["text"] + " Now."} for s in old]})
        names.save({**base, "oldSteps": old, "names": {"1": "Mix"}, "sections": {}})
        save_suggestion(tags, recipe, Picks([], ["Easy"]), "m")
        TagQueue(self.data).want_name("Brunch", kind="tag", recipe_id=rid, recipe_name=recipe["name"])
        self.apply(comp, rid)
        self.assertEqual({i.target for i in list_waiting(self.data) if i.target != "Brunch"}, {"pancakes"})
        self.assertEqual(TagQueue(self.data).new_names()["brunch"]["wantedBy"], {rid: "Pancakes"})
        apply_names(comp.client, self.snapshots, names, self.live(comp, rid), dry_run=True)
        self.fake.add_tag("Easy")
        apply_tags(comp.client, self.snapshots, tags, self.live(comp, rid))
        apply_suggestion(comp.client, self.snapshots, steps, self.live(comp, rid))
        self.assertEqual([t["name"] for t in self.live(comp, rid)["tags"]], ["Easy"])
        self.assertIn("Now.", self.live(comp, rid)["recipeInstructions"][0]["text"])

    def test_a_waiting_title_survives_another_write(self):
        comp, slug = self.made()
        rid = self.fake.recipes[slug]["id"]
        self.fake.recipes[slug]["updatedAt"] = self.fake.now()
        self.assertEqual(self.apply(comp, rid).recipe["name"], "Pancakes")

    def test_commands(self):
        comp = self.companion()
        old = self.recipe("Old Stew Recipe")
        self.recipe("Plain Bread")
        config, out = comp.config, io.StringIO()
        self.assertEqual(commands.titles_check_cmd(config, None, out, comp.client), commands.OK)
        self.assertIn(f"{old}: Old Stew Recipe -> Old Stew", out.getvalue())
        self.assertIn("1 name would change", out.getvalue())
        self.assertEqual((self.fake.count("PATCH"), self.titles.waiting()), (0, []))
        self.assertEqual(commands.titles_check_cmd(config, "plain-bread", out, comp.client), commands.OK)
        self.assertEqual(commands.titles_apply_cmd(config, "plain-bread", out, comp.client), commands.REFUSED)
        self.assertEqual(commands.titles_reject_cmd(config, old, out, comp.client), commands.REFUSED)
        self.assertEqual(commands.titles_apply_cmd(config, old, out, comp.client), commands.OK)
        self.assertIn("Undo with: undo old-stew", out.getvalue())
        self.assertEqual(commands.undo_cmd(config, old, False, out, comp.client), commands.OK)
        self.assertEqual(json.dumps(sorted(self.fake.recipes)), json.dumps([old, "plain-bread"]))


# the tests of the loop are not run a second time from here
for _name in [n for n in dir(LoopTest) if n.startswith("test_")]:
    if _name not in TitleTest.__dict__:
        setattr(TitleTest, _name, None)
del LoopTest

if __name__ == "__main__":
    unittest.main()
