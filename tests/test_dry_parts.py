"""DRY_RUN_PARTS: some parts stay in a dry run while DRY_RUN is off. It can only make Companion do less, on every way a part writes.
Easy copies: test_easy_sync.test_easy_copies_in_a_dry_run_of_their_own."""

import dataclasses
import html
import json
import unittest
from unittest import mock

from companion import tagsettings as ts, waiting
from companion.commands import measure_cmd, process
from companion.config import Config, load_config
from companion.loop import Companion
from companion.options import DRY_PARTS
from companion.store import SnapshotStore, utc_now
from companion.web import older_page, waiting_page
from companion.web.waiting_page import saved_item
from companion.writer import DryPart, MARKERS, apply_change, undo
from tests import test_everything, test_preview, test_tag_cleanup, test_web, test_web_older

BASE = {"MEALIE_URL": "http://m.test", "MEALIE_TOKEN": "t"}


class Settings(unittest.TestCase):
    def test_the_setting(self):
        self.assertEqual(Config("u", "t", dry_run=False).dry_parts, ())
        c = load_config({**BASE, "DRY_RUN": "false", "DRY_RUN_PARTS": "Tags, ingredients,,tags"})
        self.assertEqual((c.dry_run_parts, c.dry_parts), ("ingredients, tags", ("ingredients", "tags")))
        self.assertEqual([p for p in DRY_PARTS if c.part(p).dry_run], ["ingredients", "tags"])
        with self.assertRaisesRegex(Exception, "DRY_RUN_PARTS can have"):
            load_config({**BASE, "DRY_RUN_PARTS": "ingredients, soup"})

    def test_the_whole_dry_run_is_never_weaker(self):
        for parts in ("", "tags"):
            c = load_config({**BASE, "DRY_RUN": "true", "DRY_RUN_PARTS": parts})
            self.assertEqual(c.dry_parts, tuple(DRY_PARTS))
            self.assertTrue(all(c.part(p).dry_run for p in DRY_PARTS))


def answers(body, smart=test_everything.smart):
    """With the tags in the form that is asked for now."""
    if body["response_format"]["json_schema"]["name"] != "recipe_tags":
        return smart(body)
    return {"time": {"handsOnMinutes": 20, "totalMinutes": 60, "eveningMinutes": 60, "overnight": False}, "categories": [], "tags": ["Easy"], "newNames": []}


@mock.patch.object(test_everything, "smart", answers)
class Everything(test_everything.AllOnTest):
    """The service with every feature that writes by itself, for each part."""

    def everything(self, clock=None, **changes):
        self.setUp()
        self.clock = clock or self.clock
        self.fake.pages["https://example.com/1"] = {"@type": "Recipe", "author": {"@type": "Person", "name": "Jane"}}
        comp = self.all_on(**{"cleanup_auto": True, "keep_author": True, "easy": False, **changes})
        comp.cycle()
        self.r = self.fake.recipes[self.fake.add_recipe("The Best Cake", ["1 cup butter", "2 cups flour"], steps=test_everything.STEPS)["slug"]]
        self.r["orgURL"] = "https://example.com/1"
        return comp

    def written(self):
        return {json.loads(p.read_text())["feature"] for p in SnapshotStore(self.data).root.glob("*/*.json")}

    def test_every_part(self):
        self.rounds(self.everything(), 12)
        self.assertEqual(self.written(), {"parse", "measure", "cleanup", "titles", "tags", "author"})  # the features that this test covers
        waits = {"ingredients": {"measure"}, "steps": {"measure"}}  # the measurements come after these
        for part in ("ingredients", "measurements", "steps", "titles", "tags", "author"):
            comp = self.everything(dry_run_parts=part)
            self.rounds(comp, 12)
            gone = {"parse", "measure", "cleanup", "titles", "tags", "author"} - self.written()
            self.assertLessEqual(set(DRY_PARTS[part]) & {"parse", "measure", "cleanup", "titles", "tags", "author"}, gone, part)
            self.assertLessEqual(gone, set(DRY_PARTS[part]) | waits.get(part, set()), part)
            self.quiet(comp)
            comp._use(dataclasses.replace(comp.config, dry_run_parts=""), comp.alerts.notifier)  # done once it is off
            self.rounds(comp, 8)
            if part in ("ingredients", "measurements"):
                self.assertLessEqual(set(DRY_PARTS[part]) - {"words"}, self.written(), part)  # "words" is only written by a person's answer

    def test_the_last_look_also_stops_a_way_that_was_missed(self):
        """As if none of the stages looked at the setting."""
        for part in ("measurements", "steps", "titles", "tags", "author"):
            comp = self.everything(dry_run_parts=part)
            with mock.patch.object(Companion, "_dry", return_value=False):
                self.rounds(comp, 8)
            self.assertFalse(self.written() & set(DRY_PARTS[part]), part)

    def test_only_for_the_service_and_undo_works(self):
        real = type("Now", (), {"__call__": lambda s: utc_now(), "advance": lambda s, n: None})()  # undo goes by the order of the saves
        comp = self.everything(real, dry_run_parts="titles, measurements")
        self.rounds(comp, 8)
        store, recipe = SnapshotStore(self.data), comp.client.get_recipe(self.r["id"])
        with self.assertRaises(DryPart):
            apply_change(comp.client, store, recipe, {"name": "X"}, feature="titles")
        undo(comp.client, store, self.r["id"])
        self.assertNotEqual(comp.client.get_recipe(self.r["id"])["updatedAt"], recipe["updatedAt"])

    def test_approving_only_shows_it(self):
        comp = self.everything(cleanup_auto=False, title_apply="ask", easy=True, dry_run_parts="steps, titles, tags, easy")
        ts.save(self.data, dataclasses.replace(ts.TagSettings(), write="suggest"))
        self.rounds(comp, 12)
        items, seen = waiting.list_waiting(self.data), set()
        for item in items:
            before = self.marks()[0], self.fake.count("POST", "/api/recipes")
            card = waiting_page.mark(saved_item(self.data, item.id))
            for said in (waiting_page.approve(comp.config, self.make_client(comp), item.id, card),
                         waiting_page.approve_all(comp.config, self.make_client(comp), [(item.id, card)], lambda: None, str)):
                self.assertIn("Dry run is on, so nothing was changed.", said["text"], item.id)
            self.assertEqual((self.marks()[0], self.fake.count("POST", "/api/recipes")), before, item.id)
            self.assertIsNotNone(saved_item(self.data, item.id))
            seen.add(item.kind)
        self.assertLessEqual({"steps", "titles", "tags"}, seen)
        free = dataclasses.replace(comp.config, dry_run_parts="")
        [title] = [i.id for i in items if i.kind == "titles"]
        self.assertIn("is now called Cake", waiting_page.approve(free, self.make_client(comp), title, waiting_page.mark(saved_item(self.data, title)))["text"])

    def make_client(self, comp):
        """What a person presses has a client of its own."""
        from companion.commands import client_for
        return client_for(comp.config)


class Tidy(unittest.TestCase):
    def test_tidying_and_deleting(self):
        class Case(test_tag_cleanup.Service):
            def runTest(case):
                case.recipe("Old", ["Coal"])
                case.tag("Drinks")
                ts.save(case.data, test_tag_cleanup.settings(existing_recipes="auto"))
                for parts, changed in (("tags", False), ("ingredients", True)):
                    comp = case.companion(tag_cleanup="auto", dry_run_parts=parts)
                    comp.cycle(), comp.cycle(), comp.cycle()
                    case.assertEqual(bool(case.fake.count("PATCH") and case.fake.count("DELETE")), changed, parts)
                    case.assertEqual(bool(case.fake.count("PATCH") or case.fake.count("DELETE")), changed, parts)
        result = unittest.TestResult()
        Case().run(result)
        self.assertEqual((result.testsRun, [t for _, t in result.errors + result.failures]), (1, []))


class DryRunPage(test_web.WebTest):
    recipe, marked, button, press = (getattr(test_preview.DryRunPageTests, n) for n in ("recipe", "marked", "button", "press"))

    def start(self, **env):
        return test_preview.DryRunPageTests.start(self, DRY_RUN="false", **env)

    def test_one_for_real(self):
        b = self.start(DRY_RUN_PARTS="ingredients, measurements")
        slug, other = self.recipe(), self.recipe("Pie")
        self.loop.cycle()
        self.assertEqual(self.fake.count("PATCH"), 0)
        home = html.unescape(b.get("/").text)
        self.assertIn("Still in a dry run: Ingredients, Other measurements and step times.", home)
        self.assertIn('href="/dry-run"', home)
        page = b.get("/dry-run").text
        self.assertIn("2 recipes would change", page)
        self.press(b, do="real", **self.button(page))
        self.assertEqual(sorted((self.marked(slug), self.marked(other))), [False, True])
        self.assertEqual(self.fake.count("PATCH"), 1)

    def test_commands(self):
        import io
        b = self.start(DRY_RUN_PARTS="ingredients, measurements", MEASURE_LINES="amount", MEASURE_LINES_ALWAYS="true")  # noqa: F841
        slug, out = self.recipe(), io.StringIO()
        config = test_web.load_saved(self.data)
        process(config, slug, out), measure_cmd(config, slug, out)
        self.assertEqual(self.fake.count("PATCH"), 0)
        process(config, slug, out, for_real=True)
        self.assertEqual(self.fake.count("PATCH"), 1)

    def test_ending_it_asks_first(self):
        b = self.start(DRY_RUN_PARTS="tags, titles")
        form = lambda: test_web.SettingsTests.form(self, b, "running")  # noqa: E731
        saved = lambda: test_web.load_saved(self.data).dry_run_parts  # noqa: E731
        page = b.raw_post("/settings/running", {**form(), "DRY_RUN_PARTS": ["", "titles"]})
        self.assertIn("End the dry run for: Tags?", page.text)
        self.assertEqual(saved(), "titles, tags")
        self.assertEqual(b.raw_post("/settings/running", {**form(), "DRY_RUN_PARTS": ["", "titles", "tags", "steps"]}).status_code, 303)  # more: no question
        self.assertEqual(saved(), "steps, titles, tags")
        b.raw_post("/settings/running", {**form(), "DRY_RUN_PARTS": ["", "titles"], "confirm": "yes"})
        self.assertEqual(saved(), "titles")
        self.assertIn("→ Titles", html.unescape(b.get("/history").text))

    def test_turning_the_dry_run_off_says_what_stays_in_one(self):
        """Issue #184: the parts as they are in the same save."""
        b = test_preview.DryRunPageTests.start(self, CREATE_FOODS="true", DRY_RUN_PARTS="tags")
        self.recipe(), self.recipe("Pie")
        self.loop.cycle()
        first, second = self.loop.previews.all()
        self.loop.previews.save({**first, "foods": ["turnips"]})
        self.loop.previews.save({**second, "of": 0, "lines": []})  # only its other measurements are left
        form = {k: v for k, v in test_web.SettingsTests.form(self, b, "running").items() if k != "DRY_RUN"}

        def ask(*parts):
            page = b.raw_post("/settings/running", {**form, "DRY_RUN_PARTS": ["", *parts]})
            return " ".join(html.unescape(page.text).split('<div class="ask"')[1].split("<button")[0].split())
        names = lambda text: [n for n in (first["name"], second["name"], "turnips", "new foods stay", "starts with", "not found any") if n in text]  # noqa: E731
        text = ask(*DRY_PARTS)
        self.assertIn("Every part stays in a dry run, so Companion changes no recipe by itself.", text)
        self.assertNotIn("really changes", text)
        self.assertEqual(names(text), [])
        text = ask("ingredients", "tags")
        self.assertIn("really changes recipes in Mealie, but only for: Other measurements and step times, Clearer steps and step names, Titles, Easy copies, From the recipe's page.", text)
        self.assertIn("These stay in a dry run: Ingredients, Tags.", text)
        self.assertEqual(names(text), [])
        text = ask("tags", "measurements")
        self.assertIn("These stay in a dry run: Other measurements and step times, Tags.", text)
        self.assertEqual(names(text), [first["name"], "turnips", "new foods stay", "starts with"])
        text = ask()
        self.assertNotIn("stay in a dry run", text)
        self.assertIn("starts with 2 recipes", text)
        r = b.raw_post("/settings/running", {**form, "DRY_RUN_PARTS": ["", *DRY_PARTS], "confirm": "yes"})
        self.assertEqual((r.status_code, test_web.load_saved(self.data).dry_parts), (303, tuple(DRY_PARTS)))
        self.loop.cycle()
        self.assertEqual(self.fake.count("PATCH"), 0)


class OlderPage(test_web.WebTest):
    service, recipe, live, marked, finish, text, press, seen = (getattr(test_web_older.OlderTests, n) for n in (
        "service", "recipe", "live", "marked", "finish", "text", "press", "seen"))

    def start(self, **env):
        return test_web_older.OlderTests.start(self, older=1, DRY_RUN="false", MEASURE_LINES="amount", MEASURE_LINES_ALWAYS="true", **env)

    def features(self):
        extras = self.live(self.old[0]).get("extras") or {}
        return [f for f in ("parse", "measure") if MARKERS[f] in extras]

    def test_ingredients_go_on_the_list(self):
        b = self.start(DRY_RUN_PARTS="ingredients")
        self.press(b, "look")
        self.press(b, "change", seen="x")
        self.assertEqual((self.features(), self.fake.count("PATCH")), ([], 0))
        self.assertIn("Old 1", self.text(b, "/dry-run"))

    def test_measurements_are_left_out(self):
        for parts, features in (("measurements", ["parse"]), ("", ["parse", "measure"])):
            self.setUp()
            b = self.start(DRY_RUN_PARTS=parts)
            page = self.press(b, "look")
            self.press(b, "change", seen=self.seen(page))
            self.assertEqual(self.features(), features, parts)

    def test_a_question_from_before_the_setting_is_refused(self):
        b = self.start()
        page = self.press(b, "look")
        self.page.save_settings({"DRY_RUN_PARTS": "ingredients"}, self.page.mark())
        self.press(b, "change", seen=self.seen(page))
        self.assertEqual(self.fake.count("PATCH"), 0)
        self.assertTrue(older_page.settings_mark(test_web.load_saved(self.data)))


if __name__ == "__main__":
    unittest.main()
