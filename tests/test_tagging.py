"""AI tags: the checks, writing with undo, suggestions, the commands and the loop pass."""

import contextlib
import dataclasses
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from companion import tagsettings as ts
from companion.__main__ import main
from companion.ai import AiClient
from companion.config import Config
from companion.loop import Companion
from companion.mealie import MealieClient
from companion.store import SnapshotStore
from companion.tagging import (MAX_STEP_CHARS, NothingToAdd, Picks, TagsRefused, TagSuggestionStore,
                               apply_suggestion, check_picks, is_tagged, reject_suggestion, request_data,
                               save_suggestion, write_picks)
from companion.waiting import TAGS, TagQueue, list_waiting
from companion.writer import undo
from companion.waiting import count_waiting
from tests.fake_ai import FakeAI
from tests.fake_mealie import TOKEN, FakeMealie
from tests.test_loop import Clock, Recorder

try:
    import yaml  # noqa: F401
    HAVE_YAML = True
except ImportError:
    HAVE_YAML = False


def time(hands_on=20, total=60, evening=60, overnight=False):
    return {"handsOnMinutes": hands_on, "totalMinutes": total, "eveningMinutes": evening, "overnight": overnight}


def reply(categories=(), tags=(), new=(), **times):
    return {"time": time(**times), "categories": list(categories), "tags": list(tags),
            "newNames": [{"name": n, "kind": k, "why": w} for n, k, w in new]}


def recipe(name="Gin Fizz", tags=(), categories=()):
    return {"id": "r1", "slug": "r", "name": name, "updatedAt": "u1",
            "tags": [{"id": t.lower(), "name": t, "slug": t.lower()} for t in tags],
            "recipeCategory": [{"id": c.lower(), "name": c, "slug": c.lower()} for c in categories],
            "recipeIngredient": [{"display": "2 oz gin"}], "recipeInstructions": [{"text": "Shake."}],
            "extras": {}}


class CheckPicks(unittest.TestCase):
    def setUp(self):
        self.s = ts.parse({"category_merge": {"Beverages": "Drink"}, "keep": ["Lavender"],
                           "remove": ["Recipe"], "never": ["Boozy"]})

    def check(self, r, rec=None, **kw):
        return check_picks(r, rec or recipe(), self.s, own_tags=("AI enhanced", "Needs review"), **kw)

    def test_list_names_spelled_as_on_the_list(self):
        p = self.check(reply(["drinks"], ["cocktails", "summer", "alcoholic"]))
        self.assertEqual((p.categories, p.tags), (["Drink"], ["Cocktail", "Summer", "Alcoholic"]))
        self.assertEqual(p.dropped, [])

    def test_category_merge_and_tag_given_as_category(self):
        p = self.check(reply(["Beverages", "Cocktail"], []))
        self.assertEqual((p.categories, p.tags), (["Drink"], ["Cocktail"]))

    def test_category_limit_counts_courses_already_on_the_recipe(self):
        p = self.check(reply(["Drink", "Snack", "Dessert"]), recipe(categories=["Snack", "Cocktail"]))
        # Snack is on it (1 course; Cocktail is not a course): room for one more
        self.assertEqual(p.categories, ["Drink"])
        self.assertEqual(p.dropped, ["Dessert: more than 2 categories"])

    def test_tag_limit_one_of_and_course_as_tag(self):
        self.s = dataclasses.replace(self.s, max_tags=2)
        p = self.check(reply([], ["Drink", "Alcoholic", "Alcohol Optional", "Summer", "Easy"]))
        self.assertEqual(p.tags, ["Alcoholic", "Summer"])
        self.assertEqual(p.dropped, ["Drink: is a category (the course says it)",
                                     "Alcohol Optional: only one of Alcoholic, Alcohol Free, Alcohol Optional",
                                     "Easy: more than 2 tags"])

    def test_tags_that_contradict_the_recipe(self):
        def tags(rec, courses, *names):
            return self.check(reply(courses, names, hands_on=10, total=40, evening=40), rec).tags

        plain = {**recipe("Corn"), "recipeIngredient": [{"display": "1 cup corn"}]}
        self.assertEqual(tags(plain, ["Dessert"], "Weeknight", "Brunch"), ["Quick Prep"])
        self.assertEqual(tags(plain, ["Main"], "Weeknight"), ["Quick Prep", "Weeknight"])
        self.assertEqual(tags(plain, ["Breakfast"], "Brunch"), ["Quick Prep", "Brunch"])
        self.assertEqual(tags({**plain, "description": "Great for brunch."}, ["Bread"], "Brunch"),
                         ["Quick Prep", "Brunch"])
        self.assertEqual(tags(plain, ["Drink"], "Cocktail", "Alcoholic", "Mocktail"), ["Quick Prep", "Mocktail"])
        self.assertEqual(tags(recipe(), ["Drink"], "Mocktail", "Cocktail"), ["Quick Prep", "Cocktail"])

    def test_one_of_counts_tags_already_on_the_recipe(self):
        p = self.check(reply([], ["Alcohol Optional", "Lavender"]), recipe(tags=["alcohol-free"]))
        self.assertEqual(p.tags, ["Lavender"])
        self.assertIn("Alcohol Optional: only one of", p.dropped[0])

    def test_never_remove_own_and_already_there(self):
        p = self.check(reply([], ["Boozy", "Recipe", "AI enhanced", "needs review", "summers", "Easy"]),
                       recipe(tags=["Summer"]))
        self.assertEqual(p.tags, ["Easy"])
        self.assertEqual(p.dropped, ["Boozy: on the never list", "Recipe: on the remove list"])
        self.assertEqual(p.new_names, [])

    def test_a_new_name_with_markup_or_a_link_is_not_asked_about(self):
        for name in ("<b>Brunch</b>", "**Brunch**", "[Brunch](x)", "`Brunch`", "www.brunch.com", "http://brunch", "Brunch<br>", "<!-- x -->", "<img src=x onerror=a", "javascript:alert", "[Brunch][1]",
                     "__Brunch__", "# Brunch", "evil.com/brunch", "mailto:a@b.test"):
            p = self.check(reply([], [], [(name, "tag", "x")]))
            self.assertEqual((p.new_names, p.dropped), ([], [f"{name}: not a usable name"]))
        for name in ("Mom's Best", "Mac & Cheese", "30-Minute", "Crème Brûlée", "Sweet/Sour", "#Brunch", "Under <30 Min", "Low_Carb", "BBQ [Smoker]"):
            self.assertEqual([n["name"] for n in self.check(reply([], [], [(name, "tag", "x")])).new_names], [name])

    def test_new_names_wait_and_are_checked(self):
        p = self.check(reply([], ["Fizz"], [("Brunch Drinks", "tag", "x"), ("Gin Fizz", "tag", "title"),
                                            ("Desserts", "category", "dupe"), ("Gin", "tag", "spirit"),
                                            ("Highball", "tag", "style"), ("Sour", "tag", "one too many")]))
        # "Fizz" (a tag not on the list) is a new name too; "Gin" is one word of the title: fine
        self.assertEqual([n["name"] for n in p.new_names], ["Fizz", "Brunch Drinks"])
        self.assertEqual(p.dropped, ["Gin Fizz: taken from the recipe's title",
                                     "Desserts: a different spelling of a list name",
                                     "Gin: more than 2 new names", "Highball: more than 2 new names",
                                     "Sour: more than 2 new names"])
        self.assertTrue(p.empty)

    def test_reasons_saved_by_an_earlier_version_in_plain_words(self):
        self.assertEqual(Picks.from_data({"dropped": ["Easy: 13 ingredients (easy_ingredients: 10)", "Fizz: more than 2 new names"]}).dropped,
                         ["Easy: 13 ingredients, and the limit is 10", "Fizz: more than 2 new names"])

    def test_new_names_never_and_auto(self):
        self.s = dataclasses.replace(self.s, new_names="never")
        p = self.check(reply([], ["Fizz"], [("Highball", "tag", "style")]))
        self.assertEqual((p.new_names, p.auto), ([], []))
        self.assertEqual(p.dropped, ["Fizz: not on your list, and new names are switched off"])
        self.s = dataclasses.replace(self.s, new_names="auto")
        p = self.check(reply([], [], [("Highball", "tag", "style"), ("Shrub", "tag", "x")]), auto_left=1)
        self.assertEqual([a["name"] for a in p.auto], ["Highball"])
        self.assertEqual([n["name"] for n in p.new_names], ["Shrub"])  # over today's cap: waits
        self.assertFalse(p.empty)

    def test_request_data(self):
        r = recipe(tags=["AI enhanced", "Summer"])
        r["recipeInstructions"] = [{"text": "x" * 1000}, {"text": "y" * 1000}, {"text": "never sent"}]
        d = request_data(r, self.s, own_tags=("AI enhanced",))
        self.assertEqual(d["hasTags"], ["Summer"])
        self.assertIn("Craft Soda", d["tagList"])
        self.assertNotIn("Boozy", d["tagList"])
        self.assertIn("Drink", d["courses"])
        self.assertEqual(d["oneOf"], [["Alcoholic", "Alcohol Free", "Alcohol Optional"]])
        self.assertIn("Cocktail", d["meanings"])
        self.assertEqual(sum(map(len, d["recipe"]["steps"])), MAX_STEP_CHARS)
        self.assertEqual((d["maxCategories"], d["maxTags"], d["newNamesAllowed"]), (2, 6, True))


class Writing(unittest.TestCase):
    def setUp(self):
        self.fake = FakeMealie().start()
        self.addCleanup(self.fake.stop)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.data = Path(tmp.name)
        self.client = MealieClient(self.fake.url, TOKEN, timeout=2, retries=0, sleep=lambda s: None)
        self.store = SnapshotStore(self.data)
        self.drink = self.fake.add_category("Drink")
        self.summer = self.fake.add_tag("Summer")
        r = self.fake.add_recipe("Gin Fizz", ["2 oz gin"], steps=["Shake."])
        self.fake.recipes[r["slug"]]["tags"] = [self.summer]
        self.slug = r["slug"]

    def get(self):
        return self.client.get_recipe(self.slug)

    def test_write_creates_missing_names_adds_ai_tag_and_undo_restores(self):
        before = self.get()
        picks = Picks(categories=["Drink"], tags=["Cocktail", "Summer"])
        result = write_picks(self.client, self.store, before, picks, ai_tag="AI enhanced")
        after = self.get()
        self.assertEqual(sorted(t["name"] for t in after["tags"]), ["AI enhanced", "Cocktail", "Summer"])
        self.assertEqual([c["name"] for c in after["recipeCategory"]], ["Drink"])
        self.assertEqual(len(self.fake.categories), 1)  # Drink existed: not created again
        self.assertTrue(is_tagged(after))
        snap = json.loads(result.snapshot.read_text())
        self.assertEqual(snap["createdNames"], ["Cocktail", "AI enhanced"])
        undo(self.client, self.store, self.slug)
        back = self.get()
        self.assertEqual([t["name"] for t in back["tags"]], ["Summer"])
        self.assertEqual(back["recipeCategory"], [])
        self.assertTrue(is_tagged(back))  # the marker stays: not tagged again by itself

    def test_dry_run_creates_nothing(self):
        result = write_picks(self.client, self.store, self.get(), Picks(categories=["Main"], tags=["Easy"]),
                             dry_run=True, ai_tag="AI enhanced")
        self.assertTrue(result.dry_run)
        self.assertEqual(self.fake.count("POST") + self.fake.count("PATCH"), 0)
        self.assertEqual([c["name"] for c in result.body["recipeCategory"]], ["Main"])

    def test_nothing_to_add(self):
        with self.assertRaises(NothingToAdd):
            write_picks(self.client, self.store, self.get(), Picks(new_names=[{"name": "X", "kind": "tag"}]))

    def test_suggestion_apply_and_reject(self):
        sugg = TagSuggestionStore(self.data)
        save_suggestion(sugg, self.get(), Picks(categories=["Drink"]), "m")
        self.fake.recipes[self.slug]["tags"] = []  # someone changed the tags meanwhile
        with self.assertRaises(TagsRefused):
            apply_suggestion(self.client, self.store, sugg, self.get())
        self.fake.recipes[self.slug]["tags"] = [self.summer]
        self.fake.recipes[self.slug]["description"] = "edited"  # other edits don't matter
        apply_suggestion(self.client, self.store, sugg, self.get(), ai_tag="")
        self.assertEqual([c["name"] for c in self.get()["recipeCategory"]], ["Drink"])
        self.assertIsNone(sugg.get(self.get()["id"]))
        save_suggestion(sugg, self.get(), Picks(tags=["Easy"]), "m")
        reject_suggestion(sugg, self.get())
        self.assertTrue(sugg.was_rejected(self.get()["id"]))
        with self.assertRaises(NothingToAdd):
            save_suggestion(sugg, self.get(), Picks(), "m")

    def test_a_tag_that_is_not_true_any_more_is_refused(self):
        sugg, recipe = TagSuggestionStore(self.data), self.fake.recipes[self.slug]
        def lines(*texts):
            recipe["recipeIngredient"] = [{**recipe["recipeIngredient"][0], "referenceId": str(n), "note": t, "originalText": t, "display": t} for n, t in enumerate(texts)]
        for tags, added, why in ((["Vegan", "Easy"], "200 g bacon", "Vegan: the ingredients have bacon"), (["Alcohol Free"], "2 oz white rum", "Alcohol Free: the ingredients have rum"),
                                 (["Mocktail"], "2 oz white rum", "Mocktail: the ingredients have rum")):
            with self.subTest(tags):
                lines("2 cups rice", "1 tbsp olive oil")
                save_suggestion(sugg, self.get(), Picks(categories=["Side"], tags=tags), "m")
                lines("2 cups rice", "1 tbsp olive oil", added)
                writes = self.fake.count("PATCH") + self.fake.count("POST")
                for dry in (True, False):
                    with self.assertRaisesRegex(TagsRefused, why):
                        apply_suggestion(self.client, self.store, sugg, self.get(), dry_run=dry)
                self.assertEqual(self.fake.count("PATCH") + self.fake.count("POST"), writes)
                self.assertIsNotNone(sugg.get(self.get()["id"]))  # still waits
        save_suggestion(sugg, self.get(), Picks(categories=["Side"], tags=["Vegan", "Easy"]), "m")
        apply_suggestion(self.client, self.store, sugg, self.get(), only=["Side", "Easy"])  # the wrong one left out
        self.assertEqual(sorted(t["name"] for t in self.get()["tags"]), ["Easy", "Summer"])

    def test_a_name_on_never_since_is_refused(self):
        sugg = TagSuggestionStore(self.data)
        save_suggestion(sugg, self.get(), Picks(tags=["Easy"]), "m")
        with self.assertRaisesRegex(TagsRefused, "Easy: on the never list"):
            apply_suggestion(self.client, self.store, sugg, self.get(), settings=ts.TagSettings(never=("Easy",)))


@unittest.skipUnless(HAVE_YAML, "PyYAML not installed")
class Commands(unittest.TestCase):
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
        self.slug = self.fake.add_recipe("Gin Fizz", ["2 oz gin"], steps=["Shake."])["slug"]

    def cli(self, *argv, **env):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            code = main(list(argv), {**self.env, **env})
        return code, out.getvalue()

    # --- eval tags ---

    def test_eval_tags_reports_and_changes_nothing(self):
        toast = self.fake.add_recipe("Plain Toast", ["1 slice bread"], steps=["Toast."])["slug"]
        self.ai.replies += [json.dumps(reply(["Drink"], ["Easy", "Drink"], [("Highball", "tag", "style")])),
                            json.dumps(reply([], ["Easy"]))]
        f, report = self.data / "list.txt", self.data / "r.md"
        f.write_text(f"{self.slug}\nhttps://mealie.example/g/home/r/{toast}\nno-such-recipe\n")
        code, out = self.cli("eval", "tags", str(f), "--out", str(report), DRY_RUN="false")
        self.assertEqual(code, 0, out)
        for text in (out, report.read_text()):
            self.assertIn("would be tagged: 2, without a category: 1, could not be read: 1", text)
            self.assertIn("Names in use after this: Easy 2x, Drink 1x", text)
            self.assertIn("New names the AI asked for: Highball (tag) 1x", text)
            self.assertIn("Drink: is a category", text)
            self.assertIn("CHECK: no category", text)
        self.assertEqual(self.fake.count("PATCH") + self.fake.count("POST", "/api/organizers"), 0)
        self.assertEqual(list_waiting(self.data), [])
        self.assertFalse((self.data / "snapshots").exists())

    def test_eval_tags_without_a_file_takes_the_newest(self):
        for n in range(3):
            self.fake.add_recipe(f"Soup {n}", ["1 cup water"], steps=["Boil."])
        self.ai.replies += [json.dumps(reply(["Soup"], []))] * 2
        with mock.patch("companion.commands.EVAL_TAGS_MAX", 2):
            code, out = self.cli("eval", "tags")
        self.assertEqual(code, 0, out)
        self.assertIn("Only the newest 2 of 4 recipes", out)
        self.assertIn("Soup 1 (", out)
        self.assertIn("Soup 2 (", out)
        self.assertNotIn("Gin Fizz", out)
        self.assertTrue(list((self.data / "eval").glob("tags-*.md")))

    def test_eval_tags_tidies_first_only_in_memory(self):
        ts.save(self.data, ts.parse({"sorting": "reviewed", "remove": ["Coal"], "category_to_tag": {"Cocktail": "Drink"}}))
        rec = self.fake.recipes[self.slug]
        rec["tags"] = [self.fake.add_tag("Coal"), self.fake.add_tag("AI enhanced")]
        rec["recipeCategory"] = [self.fake.add_category("Cocktail")]
        before = json.dumps(rec, sort_keys=True)
        self.ai.replies.append(json.dumps(reply(["Drink"], ["Easy"])))
        code, out = self.cli("eval", "tags", DRY_RUN="false")
        self.assertEqual(code, 0, out)
        self.assertIn("Tidied first:", out)
        self.assertIn("Already has:       Drink, Cocktail\n", out)
        self.assertIn("Categories to add: none", out)
        asked = json.loads(self.ai.requests[0]["body"]["messages"][-1]["content"])["data"]
        self.assertEqual((asked["hasCategories"], asked["hasTags"]), (["Drink"], ["Cocktail"]))
        self.assertEqual(json.dumps(self.fake.recipes[self.slug], sort_keys=True), before)
        self.ai.replies.append(json.dumps(reply([], [])))
        self.assertNotIn("Tidied first", self.cli("eval", "tags", TAG_CLEANUP="off")[1])

    def test_eval_tags_ai_down_bad_reply_and_usage(self):
        self.ai.replies += ["not json", "not json", "not json"]
        code, out = self.cli("eval", "tags")
        self.assertEqual(code, 0, out)
        self.assertIn("unusable reply: 1", out)
        self.ai.down = True
        code, out = self.cli("eval", "tags")
        self.assertEqual(code, 1, out)
        self.assertIn("AI unreachable: 1", out)
        self.assertEqual(self.cli("eval", "tags", AI_BASE_URL="", AI_MODEL="")[0], 3)
        code, out = self.cli("eval", "cleanup")
        self.assertEqual(code, 2)
        self.assertIn("needs a list file", out)

    def test_suggest_show_apply(self):
        self.ai.replies.append(json.dumps(reply(["Drink"], ["Cocktail", "Alcoholic"], [("Highball", "tag", "style")])))
        code, out = self.cli("tags", "suggest", self.slug)
        self.assertEqual(code, 0, out)
        self.assertIn("Categories to add: Drink", out)
        self.assertIn("Tags to add:       Cocktail, Alcoholic", out)
        self.assertIn("New names waiting for your OK: Highball (tag: style)", out)
        self.assertEqual(self.fake.count("PATCH") + self.fake.count("POST"), 0)
        self.assertEqual(list(TagQueue(self.data).new_names()), ["highball"])
        self.assertIn(TAGS, [i.kind for i in list_waiting(self.data)])
        code, out = self.cli("tags", "show")
        self.assertIn("gin-fizz: Gin Fizz (Drink, Cocktail, Alcoholic)", out)
        code, out = self.cli("tags", "apply", self.slug, DRY_RUN="true")
        self.assertEqual(code, 0, out)
        self.assertIn("Dry run is on", out)
        self.assertEqual(self.fake.count("PATCH"), 0)
        code, out = self.cli("tags", "apply", self.slug)
        self.assertEqual(code, 0, out)
        r = self.fake.recipes[self.slug]
        self.assertEqual(sorted(t["name"] for t in r["tags"]), ["AI enhanced", "Alcoholic", "Cocktail"])
        self.assertEqual([c["name"] for c in r["recipeCategory"]], ["Drink"])
        code, out = self.cli("undo", self.slug)
        self.assertEqual(code, 0, out)
        self.assertEqual(self.fake.recipes[self.slug]["tags"], [])

    def test_damaged_files_stop_nothing(self):
        self.ai.replies.append(json.dumps(reply(["Drink"], ["Cocktail"])))
        self.cli("tags", "suggest", self.slug)
        store = TagSuggestionStore(self.data)
        [good] = store.waiting()
        rid = good["recipeId"]
        for damaged in ("{broken", "[]", '{"name": "x"}', json.dumps({**good, "tags": 5}),
                        json.dumps({**good, "auto": [{}]})):
            with self.subTest(damaged=damaged[:30]):
                store.path(rid).write_text(damaged)
                self.assertEqual(count_waiting(self.data), 0)
                self.assertEqual(list_waiting(self.data), [])
                code, out = self.cli("tags", "show")
                self.assertEqual(code, 0, out)
        self.assertEqual(len(list(store.root.glob("*.damaged*"))), 5)

    def test_edit_during_tags_apply_is_refused_in_words(self):
        self.ai.replies.append(json.dumps(reply(["Drink"], ["Cocktail"])))
        self.cli("tags", "suggest", self.slug)
        real = MealieClient.get_recipe

        def edited_right_after(client, slug):
            out = real(client, slug)
            MealieClient.get_recipe = real
            self.fake.recipes[self.slug]["updatedAt"] = "2030-01-01T00:00:00+00:00"
            return out

        with mock.patch.object(MealieClient, "get_recipe", edited_right_after):
            code, out = self.cli("tags", "apply", self.slug)
        self.assertEqual((code, self.fake.count("PATCH")), (3, 0), out)
        self.assertIn("Refused", out)
        self.assertEqual(len(TagSuggestionStore(self.data).waiting()), 1)

    def test_reject_nothing_and_missing_slug(self):
        self.ai.replies.append(json.dumps(reply([], ["Nope"])))  # only a new name: nothing to add
        code, out = self.cli("tags", "suggest", self.slug)
        self.assertEqual(code, 0, out)
        self.assertIn("Nothing to add", out)
        code, out = self.cli("tags", "reject", self.slug)
        self.assertEqual(code, 3, out)
        code, out = self.cli("tags", "apply")
        self.assertEqual(code, 2, out)
        code, out = self.cli("tags", "suggest", self.slug, AI_BASE_URL="", AI_MODEL="")
        self.assertEqual(code, 3, out)

    def test_broken_tags_file_refused(self):
        (self.data / ts.TAGS_FILE).write_text("max_tags: 0\n")
        code, out = self.cli("tags", "suggest", self.slug)
        self.assertEqual(code, 3, out)
        self.assertIn("max_tags", out)
        self.assertEqual(self.ai.requests, [])


@unittest.skipUnless(HAVE_YAML, "PyYAML not installed")
class LoopTagging(unittest.TestCase):
    def setUp(self):
        self.fake = FakeMealie().start()
        self.addCleanup(self.fake.stop)
        self.ai = FakeAI().__enter__()
        self.addCleanup(self.ai.__exit__)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.data = Path(tmp.name)
        self.clock = Clock()
        self.fake.add_unit("cup", "cups", standard=(1, "cup"))
        self.fake.add_food("flour")
        self.config = Config(dry_run=False, mealie_url=self.fake.url, token=TOKEN, data_dir=self.data, settle_seconds=0,
                             stale_seconds=1800, poll_seconds=120, ai_tags=True, ai_base_url=self.ai.url,
                             ai_model="fake-model")

    def companion(self, **changes):
        config = dataclasses.replace(self.config, **changes)
        client = MealieClient(self.fake.url, TOKEN, timeout=2, retries=0, sleep=lambda s: None)
        return Companion(config, client, notifier=Recorder(), now=self.clock,
                         ai=AiClient(config.ai_base_url, config.ai_model, timeout=2))

    def new_recipe(self, comp):
        comp.cycle()
        return self.fake.add_recipe("Flour Drink", ["2 cups flour"], steps=["Mix."])["slug"]

    def test_direct_write(self):
        comp = self.companion()
        slug = self.new_recipe(comp)
        self.ai.replies.append(json.dumps(reply(["Drink"], ["Easy"], [("Weird", "tag", "x")])))
        comp.cycle()
        r = self.fake.recipes[slug]
        self.assertEqual(sorted(t["name"] for t in r["tags"]), ["AI enhanced", "Easy"])
        self.assertEqual([c["name"] for c in r["recipeCategory"]], ["Drink"])
        self.assertIn("weird", TagQueue(self.data).new_names())
        self.assertEqual(json.loads((self.data / "state.json").read_text())["aiWaiting"], {})
        chats = len(self.ai.requests)
        comp.cycle()
        comp.cycle()
        self.assertEqual(len(self.ai.requests), chats)  # not asked again after its own write

    def test_own_tag_that_asks_first_waits_and_the_rest_is_written(self):
        ts.save(self.data, ts.parse({"tags": {"effort": ["Easy"], "own": ["Nut Free"]}, "version": ts.VERSION}))
        comp = self.companion()
        comp.cycle()
        for tags, written in ((["Easy", "Nut Free"], ["AI enhanced", "Easy"]), (["Nut Free"], [])):
            with self.subTest(tags=tags):
                slug = self.fake.add_recipe("Flour Drink", ["2 cups flour"], steps=["Mix."])["slug"]
                self.ai.replies.append(json.dumps(reply([], tags)))
                comp.cycle()
                recipe = self.fake.recipes[slug]
                self.assertEqual(sorted(t["name"] for t in recipe["tags"]), written)
                self.assertEqual(TagSuggestionStore(self.data).get(recipe["id"])["tags"], ["Nut Free"])
                chats = len(self.ai.requests)
                comp.cycle()
                self.assertEqual(len(self.ai.requests), chats)  # not asked again
                client = MealieClient(self.fake.url, TOKEN, timeout=2, retries=0)
                apply_suggestion(client, SnapshotStore(self.data), TagSuggestionStore(self.data),
                                 client.get_recipe(slug), ai_tag="AI enhanced")
                self.assertIn("Nut Free", [t["name"] for t in self.fake.recipes[slug]["tags"]])
                comp.cycle()
                self.assertEqual(len(self.ai.requests), chats)
                self.fake.recipes.pop(slug)

    def test_dry_run_and_suggest_mode_save_a_suggestion(self):
        for changes, write in (({"dry_run": True}, "direct"), ({}, "suggest")):
            with self.subTest(changes=changes, write=write):
                ts.save(self.data, ts.parse({"write": write}))
                comp = self.companion(**changes)
                slug = self.new_recipe(comp)
                self.ai.replies.append(json.dumps(reply(["Drink"], [])))
                comp.cycle()
                self.assertEqual(self.fake.recipes[slug]["recipeCategory"], [])
                rid = self.fake.recipes[slug]["id"]
                self.assertEqual(TagSuggestionStore(self.data).get(rid)["categories"], ["Drink"])
                self.fake.recipes.pop(slug)

    def test_ai_down_recipe_waits(self):
        comp = self.companion()
        slug = self.new_recipe(comp)
        self.ai.down = True
        comp.cycle()
        self.assertEqual(len(json.loads((self.data / "state.json").read_text())["aiWaiting"]), 1)
        self.ai.down = False
        self.ai.replies.append(json.dumps(reply(["Drink"], [])))
        self.clock.advance(11 * 60)
        comp.cycle()
        self.assertEqual([c["name"] for c in self.fake.recipes[slug]["recipeCategory"]], ["Drink"])

    def test_auto_new_names_are_created_listed_and_counted(self):
        ts.save(self.data, ts.parse({"new_names": "auto", "new_names_per_day": 1}))
        comp = self.companion()
        slug = self.new_recipe(comp)
        self.ai.replies.append(json.dumps(reply(["Drink"], [], [("Highball", "tag", "style"),
                                                                ("Shrub", "tag", "over the cap")])))
        comp.cycle()
        self.assertEqual(sorted(t["name"] for t in self.fake.recipes[slug]["tags"]), ["AI enhanced", "Highball"])
        s = ts.load(self.data)
        self.assertIn("Highball", s.keep)
        self.assertEqual(TagQueue(self.data).auto_left(1, self.clock()), 0)
        self.assertEqual(list(TagQueue(self.data).new_names()), ["shrub"])  # over today's cap: waits
        from companion.history import TAG_CREATED, ActivityLog
        entry = ActivityLog(self.data).recent()[0]
        self.assertEqual((entry["kind"], entry["name"], entry["nameKind"]), (TAG_CREATED, "Highball", "tag"))

    def test_broken_tags_file_skips_tagging(self):
        comp = self.companion()
        slug = self.new_recipe(comp)
        (self.data / ts.TAGS_FILE).write_text("max_tags: 0\n")
        comp.cycle()
        self.assertEqual(self.ai.requests, [])
        self.assertEqual(self.fake.recipes[slug]["tags"], [])
        self.assertTrue(comp.status()["healthy"])

    def test_tags_then_cleanup_suggestion_on_the_new_version(self):
        comp = self.companion(cleanup=True)
        slug = self.new_recipe(comp)
        self.ai.replies.append(json.dumps(reply(["Drink"], [])))
        self.ai.replies.append(json.dumps({"steps": [{"text": "Mix well.", "from": [1]}], "additions": ["well"]}))
        comp.cycle()
        r = self.fake.recipes[slug]
        self.assertEqual([c["name"] for c in r["recipeCategory"]], ["Drink"])
        saved = json.loads(next((self.data / "suggestions").glob("*.json")).read_text())
        self.assertEqual(saved["basedOnUpdatedAt"], r["updatedAt"])  # made after the tag write


if __name__ == "__main__":
    unittest.main()
