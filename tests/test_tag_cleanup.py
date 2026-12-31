"""Tag clean-up: junk and duplicate tags, unused tags, the commands and the service."""

import contextlib
import dataclasses
import io
import json
import tempfile
import unittest
from pathlib import Path

from companion import tag_cleanup as tc
from companion import tagsettings as ts
from companion.__main__ import main
from companion.ai import AiClient
from companion.cleanup_feature import SuggestionStore
from companion.config import Config
from companion.history import TAG_DELETED, ActivityLog
from companion.loop import TIDY_PER_CYCLE, Companion
from companion.mealie import MealieClient
from companion.store import SnapshotStore
from companion.tagging import Picks, TagSuggestionStore, save_suggestion, write_picks
from companion.waiting import TagQueue
from companion.writer import UndoRefused, undo
from tests.fake_ai import FakeAI
from tests.fake_mealie import TOKEN, FakeMealie
from tests.test_loop import Clock, Recorder

try:
    import yaml  # noqa: F401
    HAVE_YAML = True
except ImportError:
    HAVE_YAML = False

OWN = ("AI enhanced", "Needs review")
DATA = {"sorting": "reviewed", "keep": ["Lavender"], "merge": {"Beverage": "Drink", "Drinks": "Drink", "Simple": "Easy"},
        "remove": ["Coal", "Recipe"], "category_merge": {"Beverages": "Drink"},
        "category_to_tag": {"Cocktail": "Drink", "Cookies": "Dessert", "Italian": ""}, "category_remove": ["Recipes"]}


def settings(**changes):
    return ts.parse({**DATA, **changes})


def named(*names):
    return [{"id": f"id-{n}", "name": n, "slug": n.lower()} for n in names]


class Rules(unittest.TestCase):
    def swap(self, name, **changes):
        s = tc.tag_swap(name, settings(**changes), own_tags=OWN)
        return None if s is None else (s.tag, s.category)

    def cat(self, name, **changes):
        s = tc.category_swap(name, settings(**changes))
        return None if s is None else (s.tag, s.category)

    def test_tags(self):
        self.assertEqual(self.swap("coal"), ("", ""))
        self.assertEqual(self.swap("Simple"), ("Easy", ""))
        self.assertEqual(self.swap("Italians"), ("Italian", ""))  # another spelling of a list name
        self.assertEqual(self.swap("Beverage"), ("", "Drink"))  # merge target is a course: the category
        self.assertEqual(self.swap("Drink"), ("", "Drink"))
        for stays in ("Easy", "easy", "gluten-free", "Lavender", "Grandma", "AI enhanced", "Needs review", ""):
            self.assertIsNone(self.swap(stays), stays)

    def test_owner_choices_win(self):
        self.assertIsNone(self.swap("Bread", tags={"mine": ["Bread"]}))  # put there as a tag on purpose
        self.assertIsNone(self.swap("Simple", never=["Simple"]))
        self.assertIsNone(self.swap("Simple", never=["Easy"]))  # its clean name is not allowed
        self.assertIsNone(self.swap("AI enhanced", remove=["AI enhanced"]))

    def test_categories(self):
        self.assertEqual(self.cat("Beverages"), ("", "Drink"))
        self.assertEqual(self.cat("Cocktail"), ("Cocktail", "Drink"))
        self.assertEqual(self.cat("Italian"), ("Italian", ""))
        self.assertEqual(self.cat("Desserts"), ("", "Dessert"))
        self.assertEqual(self.cat("Recipes"), ("", ""))
        for stays in ("Drink", "drink", "Family"):
            self.assertIsNone(self.cat(stays), stays)

    def test_plan_adds_each_name_once_and_is_stable(self):
        recipe = {"tags": named("Drinks", "Beverage", "Simple", "Easy", "Coal", "Mine", "Cocktails"),
                  "recipeCategory": named("Beverages", "Cocktail", "Snack", "Dessert")}
        plan = tc.plan_recipe(recipe, settings(), own_tags=OWN)
        self.assertEqual([t["name"] for t in plan.keep_tags], ["Easy", "Mine"])
        self.assertEqual(plan.add_tags, ["Cocktail"])
        self.assertEqual([c["name"] for c in plan.keep_categories], ["Snack", "Dessert"])
        self.assertEqual(plan.add_categories, ["Drink"])
        again = {"tags": plan.keep_tags + named(*plan.add_tags),
                 "recipeCategory": plan.keep_categories + named(*plan.add_categories)}
        self.assertTrue(tc.plan_recipe(again, settings(), own_tags=OWN).empty)

    def test_find_item_prefers_the_exact_name_and_avoids_old_ones(self):
        avoid = tc.avoid_old("tag", settings(merge={"Berries": "Berry"}, keep=["Berry"]))
        self.assertEqual(tc.find_item(named("Berries", "Berry"), "berry")["name"], "Berry")
        self.assertIsNone(tc.find_item(named("Berries"), "Berry", avoid=avoid))
        self.assertEqual(tc.find_item(named("highball"), "Highballs", avoid=avoid)["name"], "highball")


class Base(unittest.TestCase):
    def setUp(self):
        self.fake = FakeMealie().start()
        self.addCleanup(self.fake.stop)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.data = Path(tmp.name)
        self.client = MealieClient(self.fake.url, TOKEN, timeout=2, retries=0, sleep=lambda s: None)
        self.store = SnapshotStore(self.data)
        self.queue = TagQueue(self.data)
        ts.save(self.data, settings())

    def tag(self, name):
        return next((t for t in self.fake.tags if t["name"] == name), None) or self.fake.add_tag(name)

    def category(self, name):
        return next((c for c in self.fake.categories if c["name"] == name), None) or self.fake.add_category(name)

    def recipe(self, name, tags=(), categories=(), **kw):
        r = self.fake.add_recipe(name, kw.pop("lines", []), steps=["Mix."], **kw)
        stored = self.fake.recipes[r["slug"]]
        stored["tags"] = [self.tag(t) for t in tags]
        stored["recipeCategory"] = [self.category(c) for c in categories]
        return r["slug"]

    def on(self, slug):
        r = self.fake.recipes[slug]
        return sorted(t["name"] for t in r["tags"]), sorted(c["name"] for c in r["recipeCategory"])

    def mealie_tags(self):
        return sorted(t["name"] for t in self.fake.tags)

    def tidy(self, slug):
        r = self.client.get_recipe(slug)
        s = ts.load(self.data)
        return tc.write_plan(self.client, self.data, r, tc.plan_recipe(r, s, own_tags=OWN), s)


@unittest.skipUnless(HAVE_YAML, "PyYAML not installed")
class Writing(Base):
    def test_write_and_undo(self):
        slug = self.recipe("Fizz", ["Drinks", "Coal", "Mine", "AI enhanced"], ["Cocktail"])
        self.tidy(slug)
        self.assertEqual(self.on(slug), (["AI enhanced", "Cocktail", "Mine"], ["Drink"]))
        undo(self.client, self.store, slug)
        self.assertEqual(self.on(slug), (["AI enhanced", "Coal", "Drinks", "Mine"], ["Cocktail"]))
        self.assertTrue(tc.was_undone(self.client.get_recipe(slug)))

    def test_waiting_suggestions_stay_valid(self):
        slug = self.recipe("Fizz", ["Coal"])
        before = self.client.get_recipe(slug)
        save_suggestion(TagSuggestionStore(self.data), before, Picks(tags=["Easy"]), "m")
        steps = SuggestionStore(self.data)
        steps.save({"recipeId": before["id"], "basedOnUpdatedAt": before["updatedAt"]})
        self.tidy(slug)
        after = self.client.get_recipe(slug)
        self.assertEqual(steps.get(before["id"])["basedOnUpdatedAt"], after["updatedAt"])
        self.assertEqual(TagSuggestionStore(self.data).get(before["id"])["basedOnTags"], [])

    def test_suggestion_already_out_of_date_stays_so(self):
        slug = self.recipe("Fizz", ["Coal"])
        rid = self.client.get_recipe(slug)["id"]
        SuggestionStore(self.data).save({"recipeId": rid, "basedOnUpdatedAt": "older"})
        self.tidy(slug)
        self.assertEqual(SuggestionStore(self.data).get(rid)["basedOnUpdatedAt"], "older")

    def test_tagging_does_not_use_an_old_name(self):
        ts.save(self.data, settings(merge={"Berries": "Berry"}, keep=["Berry"]))
        self.tag("Berries")
        slug = self.recipe("Pie")
        write_picks(self.client, self.store, self.client.get_recipe(slug), Picks(tags=["Berry"]),
                    settings=ts.load(self.data))
        self.assertEqual(self.on(slug)[0], ["Berry"])


@unittest.skipUnless(HAVE_YAML, "PyYAML not installed")
class Commands(Base):
    def run_cli(self, *args, **env):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            code = main(list(args), {"MEALIE_URL": self.fake.url, "MEALIE_TOKEN": TOKEN, "DATA_DIR": str(self.data),
                                     "DRY_RUN": "false", "LOG_LEVEL": "ERROR", **env})
        return code, out.getvalue()

    def writes(self):
        return sum(self.fake.count(m) for m in ("PATCH", "POST", "DELETE"))

    def test_the_done_tag_is_never_tidied_away(self):
        ts.save(self.data, dataclasses.replace(ts.load(self.data), remove=("Parsed",)))
        parsed = self.tag("Parsed")  # on no recipe yet
        self.run_cli("tags", "tidy", "--apply", DONE_TAG="parsed")
        self.assertNotIn(parsed["id"], self.queue.deletes())
        slug = self.recipe("Fizz", ["Parsed"])
        self.run_cli("tags", "tidy", "--apply", DONE_TAG="parsed")
        self.assertIn("Parsed", self.on(slug)[0])
        self.run_cli("tags", "tidy", "--apply")  # without the setting it is a tag like any other
        self.assertNotIn("Parsed", self.on(slug)[0])

    def test_preview_changes_nothing(self):
        self.recipe("Fizz", ["Drinks", "Coal"])
        self.recipe("Plain", ["Easy"])
        for args, env in ((("tags", "tidy"), {}), (("tags", "tidy", "--apply"), {"DRY_RUN": "true"})):
            code, out = self.run_cli(*args, **env)
            self.assertEqual(code, 0, out)
            self.assertIn("tag Coal -> off", out)
            self.assertIn("tag Drinks -> category Drink", out)
            self.assertIn("Coal (tag), Drinks (tag)", out)  # what could be deleted after it
            self.assertNotIn("Plain", out)
        self.assertEqual(self.writes(), 0)
        self.assertEqual(self.queue.deletes(), {})

    def test_apply_then_approve_the_deletes_then_undo(self):
        a = self.recipe("Fizz", ["Drinks", "Coal", "Mine"], ["Beverages"])
        b = self.recipe("Punch", ["Coal"])
        code, out = self.run_cli("tags", "tidy", "--apply")
        self.assertEqual(code, 0, out)
        self.assertIn("Tidied 2 recipes", out)
        self.assertEqual((self.on(a), self.on(b)), ((["Mine"], ["Drink"]), ([], [])))
        self.assertIn("Coal", self.mealie_tags())  # approve mode: nothing deleted by itself
        code, out = self.run_cli("tags", "approve")
        self.assertIn("Beverages (category): another name for Drink", out)
        code, out = self.run_cli("tags", "reject", "Drinks")
        self.assertIn("stays in Mealie", out)
        code, out = self.run_cli("tags", "approve", "--deletes")
        self.assertEqual(code, 0, out)
        self.assertEqual(self.mealie_tags(), ["Drinks", "Mine"])
        self.assertEqual([c["name"] for c in self.fake.categories], ["Drink"])
        self.assertEqual(self.queue.deletes(), {})
        self.assertEqual({e["name"] for e in ActivityLog(self.data).recent(kind=TAG_DELETED)}, {"Coal", "Beverages"})
        code, out = self.run_cli("undo", a)
        self.assertEqual(code, 0, out)
        self.assertEqual(self.on(a), (["Coal", "Drinks", "Mine"], ["Beverages"]))
        code, out = self.run_cli("undo", b)  # the tag made again by the first undo is reused
        self.assertEqual(self.on(b)[0], ["Coal"])
        self.assertEqual(self.mealie_tags().count("Coal"), 1)
        code, out = self.run_cli("tags", "tidy", "--apply")  # undone recipes are left alone
        self.assertIn("you undid this before", out)
        self.assertEqual(self.on(b)[0], ["Coal"])
        code, out = self.run_cli("tags", "tidy", b, "--apply")  # unless asked for by name
        self.assertEqual(self.on(b)[0], [])

    def test_second_run_finds_nothing(self):
        self.recipe("Fizz", ["Drinks", "Simple"], ["Cocktail", "Cookies"])
        self.run_cli("tags", "tidy", "--apply")
        patches = self.fake.count("PATCH")
        code, out = self.run_cli("tags", "tidy", "--apply")
        self.assertIn("Nothing to tidy", out)
        self.assertEqual(self.fake.count("PATCH"), patches)

    def test_undo_still_refuses_when_someone_else_deleted_the_tag(self):
        slug = self.recipe("Fizz", ["Coal"])
        self.tidy(slug)
        self.fake.tags = [t for t in self.fake.tags if t["name"] != "Coal"]
        with self.assertRaises(UndoRefused):
            undo(self.client, self.store, slug, deleted=tc.deleted_names(self.data))

    def test_tag_used_again_is_not_deleted(self):
        coal = self.tag("Coal")
        self.run_cli("tags", "tidy", "--apply")
        self.assertIn(coal["id"], self.queue.deletes())
        self.recipe("New Import", ["Coal"])
        code, out = self.run_cli("tags", "approve", "coal")
        self.assertIn("Skipped: tag Coal", out)
        self.assertEqual(self.mealie_tags(), ["Coal"])
        self.assertEqual(self.fake.count("DELETE"), 0)

    def test_a_tag_that_got_another_name_is_not_deleted_on_the_old_yes(self):
        coal = self.tag("Coal")
        self.run_cli("tags", "tidy", "--apply")
        coal["name"] = "Recipe"  # on the list of junk too, but nobody was asked about it
        for dry, waits in (("true", True), ("false", False)):
            code, out = self.run_cli("tags", "approve", "coal", DRY_RUN=dry)
            self.assertIn("Skipped: tag Coal: it is called “Recipe” in Mealie now", out)
            self.assertEqual((self.mealie_tags(), self.fake.count("DELETE"), coal["id"] in self.queue.deletes()), (["Recipe"], 0, waits))
        self.run_cli("tags", "tidy", "--apply")
        self.assertEqual(self.queue.deletes()[coal["id"]]["name"], "Recipe")
        coal["name"] = "Coal"  # and back, without a No or a Yes in between, as in a dry run
        self.run_cli("tags", "tidy", "--apply")
        self.assertEqual(self.queue.deletes()[coal["id"]]["name"], "Coal")
        coal["name"] = "Recipe"
        self.run_cli("tags", "tidy", "--apply")
        coal["name"] = "RECIPE"  # the same name
        self.assertIn("Deleted", self.run_cli("tags", "approve", "recipe")[1])
        self.assertEqual(self.mealie_tags(), [])

    def test_mealie_count_must_agree(self):
        tags = [{"id": "1", "name": "Coal", "slug": "coal", "recipeCount": 1}]
        self.assertEqual(tc.find_unused(tags, [], [], settings()), [])
        self.assertEqual(len(tc.find_unused([{**tags[0], "recipeCount": 0}], [], [], settings())), 1)

    def test_delete_dry_run_and_failure(self):
        self.tag("Coal")
        self.run_cli("tags", "tidy", "--apply")
        code, out = self.run_cli("tags", "approve", "--deletes", DRY_RUN="true")
        self.assertIn("Would delete: tag Coal", out)
        self.assertEqual((self.mealie_tags(), len(self.queue.deletes())), (["Coal"], 1))
        self.fake.fail_next("DELETE", "/api/organizers/tags", 403)
        code, out = self.run_cli("tags", "approve", "--deletes")
        self.assertEqual((code, len(self.queue.deletes())), (1, 1), out)
        self.assertEqual(ActivityLog(self.data).recent(kind=TAG_DELETED), [])

    def test_refusals(self):
        self.recipe("Fizz", ["Coal"])
        code, out = self.run_cli("tags", "tidy", "--apply", TAG_CLEANUP="off")
        self.assertEqual((code, "TAG_CLEANUP=off" in out), (3, True))
        self.assertEqual(self.run_cli("tags", "approve", "--deletes", TAG_CLEANUP="recipes")[0], 3)
        ts.save(self.data, settings(existing_recipes="never"))
        self.assertEqual(self.run_cli("tags", "tidy", "--apply")[0], 3)
        self.assertEqual(self.run_cli("tags", "tidy", "fizz")[0], 0)
        ts.save(self.data, settings(sorting="proposed"))
        code, out = self.run_cli("tags", "tidy", "--apply")
        self.assertEqual((code, "not reviewed" in out), (3, True))
        self.assertEqual(self.writes(), 0)

    def test_one_failure_does_not_stop_the_rest(self):
        self.recipe("Aaa", ["Coal"])
        b = self.recipe("Bbb", ["Coal"])
        self.fake.fail_next("PATCH", "/api/recipes", 403)
        code, out = self.run_cli("tags", "tidy", "--apply")
        self.assertEqual((code, self.on(b)[0]), (1, []))
        self.assertIn("1 failed", out)


@unittest.skipUnless(HAVE_YAML, "PyYAML not installed")
class Service(Base):
    def setUp(self):
        super().setUp()
        self.ai = FakeAI().__enter__()
        self.addCleanup(self.ai.__exit__)
        self.clock = Clock()
        self.notes = Recorder()
        self.fake.add_unit("cup", "cups", standard=(1, "cup"))
        self.fake.add_food("flour")
        self.config = Config(dry_run=False, mealie_url=self.fake.url, token=TOKEN, data_dir=self.data, settle_seconds=0,
                             stale_seconds=1800, poll_seconds=120, ai_tags=True, ai_base_url=self.ai.url,
                             ai_model="fake-model", notify_level="review")

    def companion(self, **changes):
        config = dataclasses.replace(self.config, **changes)
        return Companion(config, self.client, notifier=self.notes, now=self.clock,
                         ai=AiClient(config.ai_base_url, config.ai_model, timeout=2))

    def reply(self, categories=(), tags=()):
        self.ai.replies.append(json.dumps({
            "time": {"handsOnMinutes": 20, "totalMinutes": 60, "eveningMinutes": 60, "overnight": False},
            "categories": list(categories), "tags": list(tags), "newNames": []}))

    def chats(self):
        return sum(1 for r in self.ai.requests if r["path"] == "/v1/chat/completions")

    def titles(self):
        return [n[0] for n in self.notes.sent]

    def test_new_recipe_is_tidied_then_tagged(self):
        comp = self.companion()
        comp.cycle()
        slug = self.recipe("Fizz", ["Coal", "Drinks"], lines=["2 cups flour"])
        self.reply(["Snack"], ["Easy"])
        comp.cycle()
        self.assertEqual(self.on(slug), (["AI enhanced", "Easy"], ["Drink", "Snack"]))
        self.assertEqual({d["name"] for d in self.queue.deletes().values()}, {"Coal", "Drinks"})
        self.assertEqual(self.titles().count("Mealie Companion: unused tags"), 1)
        chats = self.chats()
        for _ in range(3):
            self.clock.advance(3700)
            comp.cycle()
        self.assertEqual(self.chats(), chats)
        self.assertEqual(self.titles().count("Mealie Companion: unused tags"), 1)  # told once
        self.assertEqual(self.fake.count("DELETE"), 0)

    def test_off_dry_run_unreviewed_or_tags_off_change_nothing(self):
        self.recipe("Old", ["Coal"])
        ts.save(self.data, settings(existing_recipes="auto"))
        for changes in ({"tag_cleanup": "off"}, {"dry_run": True}, {"ai_tags": False}):
            self.companion(**changes).cycle()
        ts.save(self.data, settings(existing_recipes="auto", sorting="proposed"))
        self.companion(tag_cleanup="auto").cycle()
        self.assertEqual([self.fake.count(m) for m in ("PATCH", "DELETE")], [0, 0])
        self.assertEqual(self.queue.deletes(), {})

    def test_existing_recipes_only_with_auto(self):
        slugs = [self.recipe(f"Old {i}", ["Coal"], lines=["2 cups flour"]) for i in range(TIDY_PER_CYCLE + 2)]
        for mode in ("command", "never"):
            ts.save(self.data, settings(existing_recipes=mode))
            self.companion().cycle()
            self.assertEqual(self.fake.count("PATCH"), 0, mode)
        ts.save(self.data, settings(existing_recipes="auto"))
        comp = self.companion()
        comp.cycle()
        self.assertEqual(self.fake.count("PATCH"), TIDY_PER_CYCLE)
        self.assertEqual(self.queue.deletes(), {})
        comp.cycle()
        self.assertTrue(all(self.on(s)[0] == [] for s in slugs))
        comp.cycle()
        self.assertEqual([d["name"] for d in self.queue.deletes().values()], ["Coal"])
        self.assertEqual(self.chats(), 0)  # older recipes are tidied, not sent to the AI
        self.assertEqual(self.fake.recipes[slugs[0]]["recipeIngredient"][0]["food"], None)  # nor parsed
        undo(self.client, self.store, slugs[0])
        self.clock.advance(3700)
        comp.cycle()
        self.assertEqual(self.on(slugs[0])[0], ["Coal"])  # an undo is not undone

    def without(self, **changes):
        return self.companion(**{"ai_tags": False, "ai_base_url": "", "ai_model": "", "tidy_without_ai_tags": True, **changes})

    def test_without_ai_tags_a_new_recipe_is_tidied_once(self):
        old = self.recipe("Old", ["Coal"])
        comp = self.without()
        comp.cycle()
        slug = self.recipe("Fizz", ["Coal", "Drinks"], lines=["2 cups flour"])
        for _ in range(3):
            self.clock.advance(61)
            comp.cycle()
        self.assertEqual((self.on(slug), self.on(old)[0]), (([], ["Drink"]), ["Coal"]))  # (existing_recipes: command)
        self.assertEqual((comp.state.to_tidy, self.chats()), ({}, 0))
        undo(self.client, self.store, slug)
        for _ in range(3):
            self.clock.advance(3700)
            comp.cycle()
        self.assertEqual(self.on(slug)[0], ["Coal", "Drinks"])

    def test_without_ai_tags_older_ones_only_with_auto(self):
        slug = self.recipe("Old", ["Coal"])
        ts.save(self.data, settings(existing_recipes="auto"))
        self.without(tidy_without_ai_tags=False).cycle()  # as it was
        self.assertEqual(self.on(slug)[0], ["Coal"])
        comp = self.without()
        comp.cycle(), comp.cycle()
        self.assertEqual((self.on(slug)[0], self.mealie_tags()), ([], ["Coal"]))  # it asks before it deletes
        self.assertEqual([d["name"] for d in self.queue.deletes().values()], ["Coal"])

    def test_without_ai_tags_the_same_things_stop_it(self):
        for n, changes in enumerate(({"tag_cleanup": "off"}, {"dry_run": True}, {"dry_run_parts": "tags"}, {"only_tag": "Companion"}, {"leave_alone_tag": "Mine"}, {"sorting": "proposed"})):
            with self.subTest(changes):
                ts.save(self.data, settings(sorting=changes.pop("sorting", "reviewed")))
                comp = self.without(**changes)
                comp.cycle()
                slug = self.recipe(f"New {n}", ["Coal", "Mine"], lines=["2 cups flour"])
                for _ in range(3):
                    self.clock.advance(61)
                    comp.cycle()
                self.assertIn("Coal", self.on(slug)[0])
                comp.state.data["tidy"].clear()
                comp.state.save()
        self.assertEqual(self.fake.count("DELETE"), 0)

    def test_without_ai_tags_a_new_one_waits_for_the_end_of_its_dry_run(self):
        comp = self.without(dry_run_parts="tags")
        comp.cycle()
        slug = self.recipe("Fizz", ["Coal"], lines=["2 cups flour"])
        comp.cycle(), comp.cycle()
        self.assertEqual((self.on(slug)[0], list(comp.state.to_tidy.values())), (["Coal"], ["Fizz"]))
        self.clock.advance(61)
        comp = self.without()
        comp.cycle(), comp.cycle()
        self.assertEqual(self.on(slug)[0], [])

    def test_auto_deletes_unused_junk_only(self):
        for name in ("Coal", "Simple", "Mine", "Easy", "AI enhanced"):
            self.tag(name)
        self.recipe("Old", ["Simple"])
        comp = self.companion(tag_cleanup="auto")
        comp.cycle()
        self.assertEqual(self.mealie_tags(), ["AI enhanced", "Easy", "Mine", "Simple"])
        self.assertIn("Mealie Companion: unused tags deleted", self.titles())
        self.assertEqual(ActivityLog(self.data).recent()[0]["by"], "service")

    def test_auto_keeps_a_rejected_one(self):
        coal = self.tag("Coal")
        self.queue.keep_tag(coal["id"], "Coal")
        self.companion(tag_cleanup="auto").cycle()
        self.assertEqual(self.mealie_tags(), ["Coal"])

    def test_a_damaged_keep_list_stops_auto_deleting_until_someone_looked(self):
        coal = self.tag("Coal")
        self.queue.keep_tag(coal["id"], "Coal")
        self.queue.path.write_text(self.queue.path.read_text()[:25])  # half a file
        comp = self.companion(tag_cleanup="auto")
        for _ in range(2):
            comp.cycle()
            self.clock.advance(3700)
        self.assertEqual(self.mealie_tags(), ["Coal"])
        self.assertEqual([d["name"] for d in self.queue.deletes().values()], ["Coal"])  # asked, not done
        self.assertIn("tag_queue_damaged", comp.problems)
        [aside] = self.queue.put_aside()
        aside.unlink()  # someone looked
        self.clock.advance(3700)
        comp.cycle()
        self.assertEqual((self.mealie_tags(), "tag_queue_damaged" in comp.problems), ([], False))

    def test_recipes_mode_never_lists_or_deletes(self):
        coal = self.tag("Coal")
        self.queue.want_delete(coal, reason="left from another mode")
        self.companion(tag_cleanup="recipes").cycle()
        self.assertEqual((self.queue.deletes(), self.mealie_tags()), ({}, ["Coal"]))

    def test_wrong_save_stops_writing(self):
        comp = self.companion()
        comp.cycle()
        slug = self.recipe("Fizz", ["Coal"])
        self.fake.patch_mutator = lambda r: r.update(description="changed")
        comp.cycle()
        self.assertIsNotNone(comp.state.writes_stopped)
        self.fake.patch_mutator = None
        patches = self.fake.count("PATCH")
        comp.cycle()
        self.assertEqual(self.fake.count("PATCH"), patches)
        undo(self.client, self.store, slug)
        self.assertEqual(self.on(slug)[0], ["Coal"])


if __name__ == "__main__":
    unittest.main()
