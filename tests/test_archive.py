"""ARCHIVE_TAG: a tag for old or failed recipes. Companion leaves them alone, and a person puts the tag on or takes it off on the page of the recipe."""

import dataclasses
import html
import re
import unittest
from pathlib import Path
from unittest import mock

from companion import easy
from companion.config import Config, ConfigError, load_config, save_changes
from companion.mealie import LeaveAlone, MealieClient
from companion.merge import _use
from companion.people import APPROVE, NO_ACCESS, PERMISSIONS, SEE, person_mark
from companion.state import stop_writes
from companion.store import SnapshotStore, utc_now
from companion.tag_cleanup import look_for_unused, plan_recipe
from companion.tagging import Picks, TagSuggestionStore, request_data, save_suggestion
from companion.waiting import list_waiting
from companion.web import links_page, missing_page, older_page, recipe_page, same_page
from companion.writer import ARCHIVE, UNARCHIVE, EditedMeanwhile, LeftAlone, apply_change, left_alone_by, undo
from companion import tagsettings as ts
from tests import test_leave_alone, test_web_recipe
from tests.fake_ai import FakeAI
from tests.test_web import NOW

TAG = "Old Recipes"


class ServiceTests(unittest.TestCase):
    """As with LEAVE_ALONE_TAG, but with the other tag."""
    make, companion, recipe, live = test_leave_alone.LeaveAlone.make, test_leave_alone.LeaveAlone.companion, test_leave_alone.LeaveAlone.recipe, test_leave_alone.LeaveAlone.live

    def setUp(self):
        test_leave_alone.LeaveAlone.setUp(self)
        self.alone, self.tag = self.tag, self.fake.add_tag(TAG)
        self.config = dataclasses.replace(self.config, archive_tag="old recipes")
        self.client = self.make(self.config)

    def test_which_tag(self):
        both = LeaveAlone("hands off", "old-recipes")
        self.assertEqual(left_alone_by({"tags": [self.tag]}, both), "old-recipes")
        self.assertEqual(left_alone_by({"tags": [self.tag, self.alone]}, both), "hands off")
        self.assertEqual(left_alone_by({"tags": [self.tag, self.alone]}, LeaveAlone()), "")

    def test_no_path_that_only_knows_the_old_tag(self):
        for path in Path("companion").rglob("*.py"):
            if path.name != "config.py":
                self.assertIsNone(re.search(r"\bleave_alone_tag\b", path.read_text()), path)

    def test_the_service_leaves_it_alone_until_the_tag_is_gone(self):
        comp = self.companion()
        comp.cycle()
        mine, other = self.recipe(tags=[self.tag]), self.recipe("Pie")
        before = self.live(mine)
        comp.cycle(), comp.cycle()
        self.assertEqual(self.live(mine), before)
        self.assertTrue(self.live(other)["recipeIngredient"][0].get("food"))
        self.client.patch_recipe(before["slug"], {"tags": []})
        comp.cycle()
        self.assertTrue(self.live(mine)["recipeIngredient"][0].get("food"))

    def test_off_it_is_a_tag_like_any_other(self):
        comp = self.companion(archive_tag="")
        comp.cycle()
        mine = self.recipe(tags=[self.tag])
        comp.cycle()
        self.assertTrue(self.live(mine)["recipeIngredient"][0].get("food"))

    def test_a_changed_setting_counts_at_once(self):
        comp = self.companion(archive_tag="")
        comp._use(self.config, None)
        self.assertEqual(comp.client.leave_alone, self.config.leave_alone_tags)

    def test_no_ai_for_it(self):
        with FakeAI() as ai:
            comp = self.companion(ai_base_url=ai.url, ai_model="m", ai_tags=True, cleanup=True)
            comp.cycle()
            r = self.recipe(tags=[self.tag])
            before = self.live(r)
            comp._queue_for_ai(r["id"], "Cake", before["updatedAt"])
            comp.cycle(), comp.cycle()
            self.assertEqual((ai.requests, comp.state.ai_waiting, self.live(r)), ([], {}, before))

    def test_one_of_companions_own_tags(self):
        settings, own = ts.parse({"remove": [TAG], "sorting": "reviewed"}), self.config.own_tags
        self.assertFalse([u for u in look_for_unused(self.client, settings, own_tags=own) if u.name == TAG])
        r = self.live(self.recipe(tags=[self.tag]))
        self.assertTrue(plan_recipe(r, settings, own_tags=own).empty)
        self.assertNotIn(TAG, str(request_data(r, settings, own_tags=own)))
        self.assertIn(TAG, str(request_data(r, settings, own_tags=dataclasses.replace(self.config, archive_tag="").own_tags)))

    def test_a_merge_sees_it_as_left_alone(self):
        r = self.live(self.recipe(tags=[self.tag]))
        self.assertTrue(_use(r, self.config.leave_alone_tags)["alone"])
        self.assertFalse(_use(r, LeaveAlone("hands off"))["alone"])

    def test_older_recipes_pass_it_over(self):
        self.recipe(tags=[self.tag]), self.recipe("Pie")
        self.companion().cycle()
        for config, names in ((self.config, ["Pie"]), (dataclasses.replace(self.config, archive_tag=""), ["Cake", "Pie"])):
            self.assertEqual([r["name"] for r in older_page.wanted(config, self.client, older_page.Book(config))], names)

    # --- the door ---

    def test_only_the_tag_itself_gets_out(self):
        other = self.fake.add_tag("Dinner")
        base, store = self.live(self.recipe(tags=[other, self.tag])), SnapshotStore(self.data)
        out = [t for t in base["tags"] if t["name"] != TAG]
        for changes in ({"tags": []}, {"tags": [*out, self.alone]}, {"tags": base["tags"]}, {"tags": out, "name": "Other"}, {"tags": out, "extras": {}},
                        {"recipeIngredient": []}, {"recipeInstructions": []}, {"name": "Other"}):
            for dry in (False, True):
                with self.assertRaises(LeftAlone, msg=changes):
                    apply_change(self.client, store, base, changes, feature=UNARCHIVE, dry_run=dry)
        for feature in (ARCHIVE, "tags", "tidy", "parse", "cleanup", "easy", "easy-sync", "measure"):
            with self.assertRaises(LeftAlone, msg=feature):
                apply_change(self.client, store, base, {"tags": out}, feature=feature)
        self.assertEqual((self.live(base), self.fake.count("PATCH")), (base, 0))
        done = apply_change(self.client, store, base, {"tags": out}, feature=UNARCHIVE)
        self.assertEqual([t["name"] for t in done.recipe["tags"]], ["Dinner"])
        undo(self.client, store, base["slug"])
        self.assertEqual({t["name"] for t in self.live(base)["tags"]}, {"Dinner", TAG})

    def test_the_door_is_for_archived_recipes_only(self):
        store = SnapshotStore(self.data)
        plain, both = self.live(self.recipe()), self.live(self.recipe("Pie", tags=[self.tag, self.alone]))
        with self.assertRaises(EditedMeanwhile):
            apply_change(self.client, store, plain, {"name": "Other"}, feature=UNARCHIVE)
        with self.assertRaisesRegex(LeftAlone, "hands OFF"):
            apply_change(self.client, store, both, {"tags": [self.alone]}, feature=UNARCHIVE)
        off = self.make(dataclasses.replace(self.config, archive_tag=""))
        with self.assertRaises(EditedMeanwhile):
            apply_change(off, store, self.live(self.recipe("Tart", tags=[self.tag])), {"tags": []}, feature=UNARCHIVE)
        self.assertEqual(self.fake.count("PATCH"), 0)

    def test_undo_of_an_earlier_change_still_works(self):
        r, store = self.recipe(), SnapshotStore(self.data)
        done = apply_change(self.client, store, self.live(r), {"name": "Cake 2"}, feature="titles").recipe
        apply_change(self.client, store, done, {"tags": [self.tag]}, feature=ARCHIVE)
        undo(self.client, store, r["id"])
        self.assertEqual(self.live(r)["tags"], [])
        undo(self.client, store, r["id"])
        self.assertEqual(self.live(r)["name"], "Cake")


class SettingTests(unittest.TestCase):
    BASE = {"MEALIE_URL": "http://m:1", "MEALIE_TOKEN": "a"}

    def test_off_by_default_and_not_among_the_own_tags(self):
        c = load_config(self.BASE)
        self.assertEqual((c.archive_tag, c.leave_alone_tags), ("", LeaveAlone()))
        self.assertEqual(c.own_tags, dataclasses.replace(c, archive_tag="").own_tags)
        self.assertIn("Archive", load_config({**self.BASE, "ARCHIVE_TAG": " Archive "}).own_tags)

    def test_the_same_as_another_own_tag(self):
        with self.assertRaisesRegex(ConfigError, "ARCHIVE_TAG must be a tag of its own: it is the same as LEAVE_ALONE_TAG"):
            load_config({**self.BASE, "ARCHIVE_TAG": "hands-off", "LEAVE_ALONE_TAG": "Hands off"})


class PageTests(test_web_recipe.RecipeWeb):
    def start(self, **env):
        return super().start(ai=False, **{"ARCHIVE_TAG": TAG, "DRY_RUN": "false", **env})

    def stored(self):
        return self.fake.recipes[self.r["slug"]]

    def tags(self):
        return [t["name"] for t in self.stored()["tags"]]

    def text(self, b, path=""):
        return html.unescape(b.get(path or self.path).text)

    def form(self, page):
        part = page[page.index('name="inside"'):]
        return {k: re.search(f'name="{k}" value="([^"]*)"', part)[1] for k in ("inside", "seen")}

    def press(self, b, form=None):
        """The button and Yes. The question itself writes nothing."""
        form, before = form or self.form(self.text(b)), self.writes()
        asked = b.post(self.path, {**form, "archive": "ask"}, page="/waiting")
        self.assertEqual(self.writes(), before)
        if asked.status_code == 200:
            self.asked = html.unescape(asked.text)
            self.assertEqual(self.form(self.asked), form)
        b.post(self.path, {**form, "archive": "yes"}, page="/waiting")
        return self.text(b)

    def test_the_setting_is_under_advanced_options(self):
        main, more = self.text(self.start(), "/settings/running").split('<details class="adv"')
        for name in ("Archive tag", "Only recipes with this tag"):
            self.assertNotIn(f">{name}<", main)
            self.assertIn(name, more)
        self.assertIn("Leave recipes alone", main)

    def test_in_and_out_and_undo(self):
        b = self.start()
        dinner = self.fake.add_tag("Dinner")
        self.stored()["tags"] = [dinner]
        before = {k: v for k, v in self.stored().items() if k not in ("tags", "updatedAt", "dateUpdated", "recipeInstructions")}  # (each step gets a new id on every save)
        self.assertIn("For an old or failed recipe", self.text(b))
        page = self.press(b)
        self.assertIn("Archive Butter Cookies?", self.asked)
        self.assertIn("Butter Cookies is in the archive now.", page)
        self.assertIn("Take out of the archive", page)
        self.assertIn("This recipe is archived, so Companion leaves it alone", page)
        self.assertEqual(self.tags(), ["Dinner", TAG])
        self.assertEqual([t["name"] for t in self.fake.tags].count(TAG), 1)
        self.assertIn("Put in the archive", self.text(b, "/history?kind=tags"))
        page = self.press(b)
        self.assertIn("Take Butter Cookies out of the archive?", self.asked)
        self.assertIn("out of the archive now", page)
        self.assertEqual(self.tags(), ["Dinner"])
        self.assertIn("Taken out of the archive", self.text(b, "/history?kind=tags"))
        undo(self.page_client(), SnapshotStore(self.data), self.r["id"])
        self.assertEqual(self.tags(), ["Dinner", TAG])
        self.assertEqual({k: v for k, v in self.stored().items() if k in before}, before)

    def page_client(self):
        c = self.page.config()
        return MealieClient(c.mealie_url, c.token, leave_alone=c.leave_alone_tags)

    def test_a_tag_that_is_written_otherwise_in_mealie(self):
        b = self.start(ARCHIVE_TAG="old-recipes")
        self.fake.add_tag("OLD recipes")
        self.press(b)
        self.assertEqual((self.tags(), len(self.fake.tags)), (["OLD recipes"], 1))
        self.press(b)
        self.assertEqual(self.tags(), [])

    def test_dry_run(self):
        b = self.start(DRY_RUN="true")
        posts = self.fake.count("POST")
        page = self.press(b)
        self.assertIn("The dry run is on, so this only shows", self.asked)
        self.assertIn(f"Butter Cookies would get the tag “{TAG}”", page)
        self.stored()["tags"] = [self.fake.add_tag(TAG)]
        self.assertIn("would lose the tag", self.press(b))
        self.assertEqual((self.writes(), self.fake.count("POST"), self.tags()), (0, posts, [TAG]))
        self.assertEqual(SnapshotStore(self.data).history(self.r["id"]), [])

    def test_dry_run_makes_no_tag(self):
        self.press(self.start(DRY_RUN="true"))
        self.assertEqual(self.fake.tags, [])

    def test_changed_since(self):
        b = self.start()
        form = self.form(self.text(b))
        self.stored().update(description="new", updatedAt="2030-01-01T00:00:00+00:00")
        self.assertIn("Nothing was changed: this is different now", self.press(b, form))
        self.stored()["tags"] = [self.fake.add_tag(TAG)]  # someone else archived it: the same version, so only the tag tells
        self.assertIn("Nothing was changed: this is different now", self.press(b, {**self.form(self.text(b)), "inside": ""}))
        self.assertEqual((self.writes(), self.tags()), (0, [TAG]))

    def test_another_tag_name_since(self):
        b = self.start()
        form = self.form(self.text(b))
        save_changes(self.data, {"ARCHIVE_TAG": "Attic"})
        self.assertIn("Nothing was changed", self.press(b, form))
        self.assertEqual((self.writes(), self.tags()), (0, []))

    def test_both_tags(self):
        b = self.start(LEAVE_ALONE_TAG="Hands off")
        form = self.form(self.text(b))
        for tags in (["Hands off"], ["Hands off", TAG]):
            self.stored()["tags"] = [self.fake.add_tag(t) for t in tags]
            page = self.text(b)
            self.assertIn("This recipe has the tag “Hands off”, and that goes first", page)
            self.assertNotIn('name="archive"', page)
            card = recipe_page.archive_card(self.page.config(), self.page_client().get_recipe(self.r["id"]))
            self.assertIn("and that goes first", self.press(b, {"inside": "yes" if TAG in tags else "", "seen": card["seen"]}))
        self.assertEqual((self.writes(), bool(form)), (0, True))

    def test_an_easy_copy_has_no_button(self):
        b = self.start()
        easy.EasyStore(self.data).set_pair("5b6e7c1e-0000-4000-8000-000000000000", {"copyId": self.r["id"]})
        page = self.text(b)
        self.assertIn("Companion does not change those here", page)
        self.assertNotIn('name="archive"', page)
        self.assertIn("Nothing was changed.", self.press(b, self.form(page)))
        self.assertEqual(self.writes(), 0)

    def test_locked_and_stopped(self):
        b = self.start()
        with mock.patch("companion.web.author_page.is_locked_for", return_value=True):
            self.assertIn("locked this recipe", self.press(b))
        stop_writes(self.data, "odd answer", utc_now())
        self.assertIn("has stopped changing recipes", self.press(b))
        self.assertEqual((self.writes(), self.fake.tags), (0, []))

    def test_off(self):
        b = self.start(ARCHIVE_TAG="")
        self.stored()["tags"] = [self.fake.add_tag("Archive")]
        page = self.text(b)
        self.assertNotIn('name="archive"', page)
        self.assertNotIn("rchive", page)
        self.assertIn("Nothing was changed", self.press(b, {"inside": "", "seen": ""}))
        self.assertEqual(self.writes(), 0)

    def test_token_and_permission(self):
        b = self.start()
        form = {**self.form(self.text(b)), "archive": "yes"}
        self.assertEqual(b.raw_post(self.path, form).status_code, 400)
        robin = self.signed_in("robin")
        who = next(p["user"]["id"] for p in self.fake.people if p["user"]["username"] == "robin")
        for can, status in (((SEE,), 403), ((SEE, APPROVE), 303)):
            self.page.people.save_person(who, NO_ACCESS, {p: p in can for p in PERMISSIONS}, person_mark(self.page.people.load(), who))
            self.assertEqual(robin.post(self.path, form, page="/").status_code, status)
            self.assertEqual(self.tags(), [TAG] if status == 303 else [])

    def test_what_waits_says_that_it_is_archived(self):
        b = self.start()
        self.fake.add_tag("Easy")
        save_suggestion(TagSuggestionStore(self.data), self.page_client().get_recipe(self.r["id"]), Picks(tags=["Easy"]), "m")
        self.assertIn('value="approve"', self.text(b, "/waiting"))
        self.press(b)
        page = self.text(b, "/waiting")
        self.assertIn("This recipe is archived, so this can't be approved now", page)
        self.assertNotIn('value="approve"', page)
        self.assertEqual(len(list_waiting(self.data)), 1)
        self.fake.fail_next("GET", "/api/recipes", 500, times=5)
        page = self.text(b, "/waiting")  # without Mealie the page is there as before
        self.assertIn('value="approve"', page)
        seen = re.search(r'name="seen" value="([^"]+)"', page)[1]
        writes = self.writes()
        b.post("/waiting", {"do": "approve", "id": f"tags:{self.r['id']}", "seen": seen})
        self.assertIn("is archived: it has the tag", self.text(b, "/waiting"))
        self.assertEqual((self.writes(), self.tags()), (writes, [TAG]))

    def test_waiting_does_not_ask_mealie_when_it_is_off(self):
        b = self.start(ARCHIVE_TAG="")
        save_suggestion(TagSuggestionStore(self.data), self.page_client().get_recipe(self.r["id"]), Picks(tags=["Easy"]), "m")
        self.fake.requests.clear()
        self.text(b, "/waiting")
        self.assertFalse([r for r in self.fake.requests if r["path"].startswith("/api/recipes")])

    def test_off_the_lists(self):
        b = self.start()
        self.recipe("Butter Cookies (1)")
        config, client = self.page.config(), self.page_client()
        self.stored().update(orgURL="http://a.example.com/x")

        def look():
            for page in (missing_page, same_page):
                page.look(config, client, mock.Mock(about={}, done=0), lambda: NOW)
            return ({x["name"] for x in missing_page.load(self.data)["found"]}, len(same_page.load(self.data)["pairs"]))
        both, one = ({"Butter Cookies", "Butter Cookies (1)"}, 1), ({"Butter Cookies (1)"}, 0)
        self.assertEqual(look(), both)
        links = {"at": "2026-12-01T00:00:00Z", "copies": [], "pages": {"http://a.example.com/x": {"at": "2026-12-01T00:00:00Z", "result": links_page.GONE, "why": "", "sure": True}}}
        with mock.patch.object(links_page, "load", return_value=links):
            count = lambda: links_page.build(config, client, kind="", shown=9, at=str, link=str)["gone"]  # noqa: E731
            self.assertEqual(count(), 1)
            self.press(b)
            self.assertEqual(count(), 0)
        self.assertEqual(({x["name"] for x in missing_page.load(self.data)["found"]}, len(same_page.load(self.data)["pairs"])), one)  # at once
        self.assertEqual(look(), one)
        self.press(b)
        self.assertEqual(look(), both)


if __name__ == "__main__":
    unittest.main()
