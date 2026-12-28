"""What a dry run found: the file, the Dry run page, and one recipe for real."""

import html
import json
import re
from unittest import mock

from companion.config import save_changes
from companion.health import HARD
from companion.httpclient import HttpError
from companion.loop import Companion
from companion.mealie import MealieClient
from companion.preview import MAX_RECIPES, PreviewStore
from companion.state import stop_writes, writes_stopped
from companion.store import write_json
from companion.writer import MARKERS
from tests.test_loop import Recorder
from tests.test_web import NOW, WebTest, load_saved

MARK = MARKERS["parse"]


class DryRunPageTests(WebTest):
    def start(self, **env):
        self.connected(**{"DRY_RUN": "true", "SETTLE_SECONDS": "0", "BACKFILL": "true", **env})
        self.fake.add_unit("cup", "cups", standard=(1, "cup"))
        self.fake.add_food("flour")
        config = load_saved(self.data)
        self.loop = Companion(config, self.page._client(self.fake.url, config.token), notifier=Recorder(), now=lambda: NOW)
        return self.signed_in()

    def recipe(self, name="Oat Muffins", lines=("2 cups flour",)):
        return self.fake.add_recipe(name, list(lines), steps=["Mix."])["slug"]

    def marked(self, slug):
        return MARK in (self.fake.recipes[slug].get("extras") or {})

    def button(self, page):
        found = re.search(r'name="id" value="([^"]+)"><input type="hidden" name="seen" value="([^"]+)"', page)
        return {"id": found[1], "seen": found[2]}

    def press(self, b, **data):
        r = b.post("/dry-run", data)
        return html.unescape(b.get("/dry-run").text) if r.status_code == 303 else html.unescape(r.text)

    def test_nothing_yet(self):
        b = self.start()
        self.assertIn("Nothing yet", b.get("/dry-run").text)
        self.assertNotIn("have a look first", b.get("/").text)

    def test_shows_every_line_and_changes_nothing(self):
        b = self.start(CREATE_FOODS="true")
        slug = self.recipe("Pot <b>Roast</b>", ["2 cups flour", "1 cup zorbles", "a bit of love"])
        self.loop.cycle()
        self.assertFalse(self.marked(slug))
        self.assertEqual(self.fake.count("PATCH"), 0)
        self.assertIn("Companion would change 1 recipe: have a look first.", b.get("/").text)
        page = b.get("/dry-run").text
        self.assertNotIn("<b>Roast", page)
        for words in ("1 recipe would change.", "2 | cup | flour", "a bit of love", "Stays as it is", "Do this one for real"):
            self.assertIn(words, page)

    def test_some_lines_stay_text(self):
        b = self.start(CREATE_FOODS="true")
        slug = self.recipe(lines=["2 cups flour", "1 cup zorbles", "a bit of love"])
        self.loop.cycle()
        before = self.fake.recipes[slug]["recipeIngredient"][1].copy()
        button = self.button(b.get("/dry-run").text)
        page = self.press(b, do="ask", **button)
        self.assertEqual(re.findall(r'name="on" value="(\d+)" checked', page), ["0", "1"])  # not the line that stays text anyway
        for on, words in (([], "every line was switched off"), (["0", "2"], "different now from what you saw")):
            self.assertIn(words, self.press(b, do="real", choose="yes", on=on, **button))
        self.assertEqual(self.fake.count("PATCH"), 0)
        page = self.press(b, do="real", choose="yes", on=["0"], **button)
        self.assertIn("1 line stays as text", page)
        lines = self.fake.recipes[slug]["recipeIngredient"]
        self.assertEqual((lines[0]["food"]["name"], lines[1]), ("flour", before))
        self.assertNotIn("zorbles", [f["name"] for f in self.fake.foods])
        self.loop.cycle()  # and it is not asked again
        self.assertEqual(PreviewStore(self.data).all(), [])
        self.assertTrue(self.marked(slug))

    def test_all_lines_on_is_the_same_as_before(self):
        b = self.start(CREATE_FOODS="true")
        slug = self.recipe(lines=["2 cups flour", "1 cup zorbles"])
        self.loop.cycle()
        self.press(b, do="real", choose="yes", on=["0", "1"], **self.button(b.get("/dry-run").text))
        self.assertEqual([x["food"]["name"] for x in self.fake.recipes[slug]["recipeIngredient"]], ["flour", "zorbles"])

    def test_amounts_are_fractions(self):
        b = self.start()
        slug = self.recipe(lines=["1.25 cups flour"])
        self.loop.cycle()
        page = b.get("/dry-run").text
        self.assertIn("1 1/4 | cup | flour", page)
        self.assertIn("Amounts are shown as fractions", page)
        self.press(b, do="real", **self.button(page))
        self.assertEqual(self.fake.recipes[slug]["recipeIngredient"][0]["quantity"], 1.25)  # Mealie gets the decimal
        self.assertIn("1 1/4 | cup | flour", b.get("/history").text)

    def test_the_other_measurements_are_in_the_list_and_in_the_question(self):
        b = self.start(MEASURE_LINES="amount", MEASURE_LINES_ALWAYS="true")
        slug = self.recipe()
        self.loop.cycle()
        page = b.get("/dry-run").text
        self.assertIn("2 cups flour (480 ml)", page)
        self.assertIn("2 cups flour (480 ml)", self.press(b, do="ask", **self.button(page)))
        self.press(b, do="real", **self.button(page))
        self.assertEqual(self.fake.recipes[slug]["recipeIngredient"][0]["note"], "(480 ml)")
        self.assertIn("2 cups flour (480 ml)", b.get("/history?kind=measurements").text)

    def test_only_what_the_recipe_gets_is_named_and_a_dough_without_percentages_says_why(self):
        b = self.start(MEASURE_LINES="amount", MEASURE_LINES_ALWAYS="true", STEP_TIMES="true", BAKERS_PERCENT="true")
        self.fake.add_food("water")
        self.recipe("Weekend Bread", ["4 cups flour", "1 cup water", "1 teaspoon dry yeast"])
        self.loop.cycle()
        page = html.unescape(b.get("/dry-run").text)
        question = self.press(b, do="ask", **self.button(page))
        for text in (page, question):
            self.assertIn("With the other measurements</span>", text)
            self.assertEqual(text.count("No baker's percentages: “"), 1)
            self.assertIn("yeast” is not linked to a food.", text)
        self.recipe("Muffins", ["2 cups flour", "1 cup water"])
        self.loop.cycle()
        self.assertEqual(html.unescape(b.get("/dry-run").text).count("No baker's percentages"), 1)  # that is no dough

    def test_the_question_says_that_measurements_wait_for_new_steps(self):
        b = self.start(MEASURE_LINES="amount", MEASURE_LINES_ALWAYS="true")
        slug = self.recipe()
        self.loop.cycle()
        page = b.get("/dry-run").text
        with mock.patch("companion.web.preview_page.steps_wait", return_value=True), \
                mock.patch("companion.measure_feature.steps_wait", return_value=True):
            question = self.press(b, do="ask", **self.button(page))
            self.assertIn("Not yet: the other measurements.", question)
            self.assertNotIn("2 cups flour (480 ml)", question)
            self.assertIn("Yes, change this one", question)
            self.assertIn("are not in it yet", self.press(b, do="real", **self.button(page)))
        self.assertTrue(self.marked(slug))
        self.assertNotIn("480", self.fake.recipes[slug]["recipeIngredient"][0].get("note") or "")

    def test_nothing_to_do_yet_is_not_called_changed(self):
        b = self.start(MEASURE_LINES="amount", MEASURE_LINES_ALWAYS="true")
        self.recipe()
        self.loop.cycle()
        [entry] = self.loop.previews.all()
        self.loop.previews.save({**entry, "of": 0, "lines": []})
        which = self.button(b.get("/dry-run").text)
        with mock.patch("companion.web.preview_page.steps_wait", return_value=True):
            for do in ("ask", "real"):
                text = self.press(b, do=do, **which)
                self.assertIn("only the other measurements are left", text)
                self.assertNotIn("is changed in Mealie now", text)
        self.assertEqual(self.fake.count("PATCH"), 0)

    def test_turning_it_off_names_what_comes(self):
        b = self.start(CREATE_FOODS="true")
        self.recipe()
        self.loop.cycle()
        [entry] = self.loop.previews.all()
        self.loop.previews.save({**entry, "foods": ["turnips"]})
        page = b.get("/settings/running").text
        seen = re.search(r'name="seen" value="([^"]+)"', page)[1]
        r = b.post("/settings/running", {"seen": seen, "POLL_SECONDS": "120"}, page="/settings/running")
        for words in ("Turn the dry run off?", "1 recipe: Oat Muffins.", "New foods for Mealie: turnips.",
                      "new foods stay in Mealie", 'href="/dry-run"'):
            self.assertIn(words, r.text)

    def test_one_for_real_after_a_question(self):
        b = self.start()
        first, second = self.recipe(), self.recipe("Bran Loaf")
        self.loop.cycle()
        entry = next(e for e in self.loop.previews.all() if e["slug"] == first)
        page = b.get("/dry-run").text
        which = next({"id": i, "seen": s} for i, s in re.findall(
            r'name="id" value="([^"]+)"><input type="hidden" name="seen" value="([^"]+)"', page) if i == entry["recipeId"])
        question = self.press(b, do="ask", **which)
        self.assertIn("Do Oat Muffins for real?", question)
        self.assertEqual(self.fake.count("PATCH"), 0)
        after = self.press(b, do="real", **which)
        self.assertIn("Oat Muffins is changed in Mealie now.", after)
        self.assertNotIn("Nothing has been changed", after)
        self.assertIn("changes nothing in Mealie by itself", after)
        self.assertEqual((self.marked(first), self.marked(second)), (True, False))
        self.assertTrue(load_saved(self.data).dry_run)
        self.assertEqual([e["slug"] for e in self.loop.previews.all()], [second])
        self.loop.cycle()
        self.assertEqual([e["slug"] for e in self.loop.previews.all()], [second])  # it does not come back
        self.assertIn("Ingredients parsed", b.get("/history").text)
        self.assertIn("not on this list any more", self.press(b, do="real", **which))  # pressed twice

    def test_the_done_tag(self):
        b = self.start(DONE_TAG="Parsed <b>")
        slug, second = self.recipe(), self.recipe("Bran Loaf")
        self.loop.cycle()
        page = b.get("/dry-run").text
        self.assertIn("Recipes whose ingredients are done also get the tag “Parsed &lt;b&gt;”.", page)
        self.assertFalse(any(t["name"].startswith("Parsed") for t in self.fake.tags))
        b.post("/dry-run", data={"do": "ask", **self.button(page)})
        self.assertIn("It has the tag “Parsed <b>”.", self.press(b, do="real", **self.button(page)))
        done = [s for s in (slug, second) if self.marked(s)]
        self.assertEqual([[t["name"] for t in self.fake.recipes[s]["tags"]] for s in done], [["Parsed <b>"]])
        with mock.patch.object(MealieClient, "list_tags", side_effect=HttpError("forbidden", "no", status=403)):  # then it has no tag
            after = self.press(b, do="real", **self.button(b.get("/dry-run").text))
        self.assertIn("is changed in Mealie now", after)
        self.assertNotIn("It has the tag", after)

    def test_two_recipes_with_the_same_new_food(self):
        b = self.start(CREATE_FOODS="true")
        slugs = [self.recipe("Turnip Pie", ["1 cup turnips"]), self.recipe("Turnip Soup", ["2 cups turnips"])]
        self.loop.cycle()
        self.assertEqual([e["foods"] for e in self.loop.previews.all()], [["turnips"], ["turnips"]])
        self.press(b, do="real", **self.button(b.get("/dry-run").text))
        [left] = self.loop.previews.all()
        self.assertEqual((left["foods"], "new food" in json.dumps(left)), ([], False))
        self.assertIn("is changed in Mealie now", self.press(b, do="real", **self.button(b.get("/dry-run").text)))
        self.assertEqual([self.marked(s) for s in slugs], [True, True])
        self.assertEqual(sum(f["name"] == "turnips" for f in self.loop.client.list_foods()), 1)

    def test_edited_or_different_is_not_written(self):
        b = self.start()
        slug = self.recipe()
        self.loop.cycle()
        which = self.button(b.get("/dry-run").text)
        self.assertIn("different now from what you saw", self.press(b, do="real", id=which["id"], seen="x"))
        with mock.patch("companion.preview.describe", return_value="3 | cup | flour"):
            self.assertIn("result would be different now", self.press(b, do="real", **which))
        self.loop.cycle()
        which = self.button(b.get("/dry-run").text)
        self.loop.client.patch_recipe(slug, {"description": "edited"})
        self.assertIn("edited in Mealie in the meantime", self.press(b, do="real", **which))
        self.assertFalse(self.marked(slug))

    def test_not_while_something_is_wrong(self):
        b = self.start()
        slug = self.recipe()
        self.loop.cycle()
        which = self.button(b.get("/dry-run").text)
        status = json.loads((self.data / "status.json").read_text())
        write_json(self.data / "status.json", {**status, "problems": [
            {"code": "self_test", "level": HARD, "message": "Self-test failed"}]})
        self.assertIn("Self-test failed", self.press(b, do="real", **which))
        write_json(self.data / "status.json", {**status, "problems": []})
        stop_writes(self.data, "a test", NOW)
        self.assertIn("stopped changing recipes: a test", self.press(b, do="real", **which))
        self.assertFalse(self.marked(slug))

    def test_wrong_result_stops_writing(self):
        b = self.start()
        self.recipe()
        self.loop.cycle()
        which = self.button(b.get("/dry-run").text)
        from companion.writer import VerifyError
        with mock.patch("companion.preview.after_real", side_effect=VerifyError("not what was sent")):
            self.assertIn("Something went wrong", self.press(b, do="real", **which))
        self.assertTrue(writes_stopped(self.data))

    def test_mealie_away(self):
        b = self.start()
        self.recipe()
        self.loop.cycle()
        which = self.button(b.get("/dry-run").text)
        with mock.patch("companion.mealie.MealieClient.get_recipe", side_effect=HttpError("network", "gone")):
            self.press(b, do="real", **which)
        self.assertEqual(self.fake.count("PATCH"), 0)

    def test_dry_run_off_clears_the_list(self):
        b = self.start()
        slug = self.recipe()
        self.loop.cycle()
        save_changes(self.data, {"DRY_RUN": "false"})
        self.loop.cycle()
        self.assertTrue(self.marked(slug))
        self.assertEqual(PreviewStore(self.data).all(), [])
        self.assertNotIn("While the dry run is on", b.get("/dry-run").text)

    def test_damaged_file(self):
        b = self.start()
        self.recipe()
        (self.data / "dry-run.json").write_text("{ broken")
        self.assertIn("can't be read", b.get("/dry-run").text.replace("&#39;", "'"))
        self.assertEqual(b.get("/").status_code, 200)
        self.loop.cycle()
        self.assertIn("Oat Muffins", b.get("/dry-run").text)

    def test_only_the_newest_are_kept(self):
        self.start()
        store = PreviewStore(self.data)
        with mock.patch("companion.preview.MAX_RECIPES", 3):
            for n in range(5):
                store.save({"recipeId": f"r{n}", "at": f"2026-12-0{n + 1}"})
        self.assertEqual([e["recipeId"] for e in store.all()], ["r4", "r3", "r2"])
        self.assertGreater(MAX_RECIPES, 100)
