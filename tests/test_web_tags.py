"""The Tags pages."""

import html
import json
import re
import threading
import time
import unittest

from companion import tagsettings as ts
from companion.tag_cleanup import plan_recipe
from companion.tag_sorting import sorting_notes
from companion.web.tags_page import MENU, SHOWN, rows, tag_groups
from tests.fake_ai import FakeAI
from tests.test_tagging import reply
from tests.test_web import WebTest, load_saved


class TagsTests(WebTest):
    def form(self, b, path, **changes):
        """The page's first form that can be saved, as a browser sends it. A list: several values."""
        text = b.get(path).text
        text = text[text.index("data-settings"):]
        data = {}
        for tag in re.findall(r"<input[^>]*>", text[:text.index("</form>")]):
            a = dict(re.findall(r'([\w-]+)="([^"]*)"', tag))
            if a.get("type") in ("radio", "checkbox") and not re.search(r"\schecked>", tag):
                continue
            if "name" in a:
                data.setdefault(a["name"], []).append(html.unescape(a.get("value", "")))
        data.update(changes)
        return {k: v for k, v in data.items() if v is not None}

    def save(self, b, path, **changes):
        return b.raw_post(path, self.form(b, path, **changes))

    def tags(self):
        return ts.load(self.data, create=False)

    def with_ai(self, **env):
        self.ai = FakeAI()
        self.ai.__enter__()
        self.addCleanup(self.ai.__exit__)
        self.connected(AI_BASE_URL=self.ai.url, AI_MODEL="m", **env)
        return self.signed_in()

    def wait(self):
        end = time.monotonic() + 10
        while self.page.jobs.busy():
            self.assertLess(time.monotonic(), end)
            time.sleep(0.02)

    def stop_during_the_first_question(self, b, path, replies):
        """Presses Stop while the AI answers. The page after it."""
        inside, go = threading.Event(), threading.Event()
        self.addCleanup(go.set)

        class Slow(list):
            def pop(self, index=-1):
                inside.set()
                go.wait(10)
                return super().pop(index)

        self.ai.replies = Slow(replies)
        yield
        self.assertTrue(inside.wait(10))
        self.assertIn('value="stop">Stop', b.get(path).text)
        self.assertEqual(b.post(path, {"do": "stop"}).status_code, 303)
        self.assertIn("Stopping after this", b.get(path).text)
        go.set()
        self.wait()
        self.assertEqual(sum(r["path"].endswith("/chat/completions") for r in self.ai.requests), 1)

    def test_a_stopped_sort_saves_nothing(self):
        for category in (True, False):  # stopped before the second question, and during the last one
            with self.subTest(category=category):
                self.setUp()
                b = self.with_ai()
                self.fake.add_tag("Lavender")
                if category:
                    self.fake.add_category("Beverages")
                keep = [{"name": "Lavender", "action": "keep", "into": "", "why": "a flavour"}]
                steps = self.stop_during_the_first_question(b, "/tags/existing", [json.dumps(
                    {"categories": [{"name": "Beverages", "action": "merge", "into": "Drink", "why": "same"}]} if category else {"tags": keep})])
                next(steps)
                b.post("/tags/existing", {"do": "sort"})
                self.assertIsNone(next(steps, None))
                page = b.get("/tags/existing").text
                self.assertIn("Stopped. Nothing was saved or changed.", page)
                self.assertIn("Not sorted yet", page)
                self.assertFalse((self.data / "tags.yml").exists())

    def test_a_stopped_try_shows_what_was_tried(self):
        b = self.with_ai()
        for name in ("Pie", "Jam", "Cake"):
            self.fake.add_recipe(name, ["2 cups flour"], steps=["Bake."])
        steps = self.stop_during_the_first_question(b, "/tags/custom", [json.dumps({
            "time": {"handsOnMinutes": 20, "totalMinutes": 60, "eveningMinutes": 60, "overnight": False}, "categories": [], "tags": ["Roast"], "newNames": []})])
        next(steps)
        self.save(b, "/tags/custom", name="Roast", meaning="meat from the oven", mode="auto", do="try")
        self.assertIsNone(next(steps, None))
        page = b.get("/tags/custom").text
        self.assertIn("1 of 1 recipes would get it", page)
        self.assertIn("Stopped: 1 of 3 recipes were tried.", page)

    def test_menu_and_only_admins(self):
        self.connected()
        b = self.signed_in()
        for m in MENU:
            path = f"/tags/{m['slug']}"
            text = b.get(path).text
            self.assertIn(f'<h1>{m["name"]}</h1>', text)
            self.assertIn('aria-current="page"', text)
            self.assertIn(f'href="{path}"', b.get("/tags").text)
            self.assertEqual(self.signed_in("robin").get(path).status_code, 403)
            self.assertEqual(self.browser().get(path).headers["Location"], "/sign-in")
            self.assertEqual(b.raw_post(path, {"do": "sort"}).status_code, 400)  # no form token
        self.assertFalse((self.data / "tags.yml").exists())  # looking makes no file

    def test_options_from_both_files(self):
        b = self.with_ai()
        shown = re.findall(r'<div class="f(?: wide)?" id="(\w+)"', b.get("/tags/options").text)
        self.assertCountEqual(shown, ["AI_TAGS", "TAG_CLEANUP", "TIDY_WITHOUT_AI_TAGS", *(o.key for o in SHOWN)])
        r = self.save(b, "/tags/options", AI_TAGS="true", max_tags="4", cuisine_as_categories="true", new_names="never")
        self.assertEqual((r.status_code, r.headers["Location"]), (303, "/tags/options?saved=1"))
        self.assertTrue(load_saved(self.data).ai_tags)
        self.assertEqual(self.tags(), ts.parse({"max_tags": 4, "cuisine_as_categories": True, "new_names": "never"}))
        self.save(b, "/tags/options", cuisine_as_categories=None)
        self.assertFalse(self.tags().cuisine_as_categories)

    def test_options_with_mistakes_save_nothing(self):
        b = self.with_ai()
        r = self.save(b, "/tags/options", AI_TAGS="true", max_tags="lots", quick_minutes="999")
        self.assertEqual(r.status_code, 400)
        self.assertIn('id="e-max_tags"', r.text)
        self.assertIn('id="e-quick_minutes"', r.text)
        self.assertIn('value="lots"', r.text)
        self.assertIn('<details class="adv" open>', r.text)
        self.assertFalse(load_saved(self.data).ai_tags)
        self.assertFalse((self.data / "tags.yml").exists())

    def test_ai_tags_need_the_ai(self):
        self.connected()
        b = self.signed_in()
        r = self.save(b, "/tags/options", AI_TAGS="true", max_tags="4")
        self.assertEqual(r.status_code, 400)
        self.assertIn('id="e-AI_TAGS"', r.text)
        self.assertFalse((self.data / "tags.yml").exists())

    def test_changed_meanwhile(self):
        self.connected()
        b = self.signed_in()
        for path in ("/tags/options", "/tags/list"):
            form = self.form(b, path)
            ts.save(self.data, ts.parse({"max_tags": 3 if path == "/tags/list" else 2}))
            form["max_tags"] = "9"
            r = b.raw_post(path, form)
            self.assertEqual(r.status_code, 409, path)
            self.assertIn("changed somewhere else", r.text)
            self.assertNotEqual(self.tags().max_tags, 9)

    def test_switch_tags_off_and_on(self):
        ts.save(self.data, ts.parse({"keep": ["Lavender"], "never": ["Boozy"], "tags": {
            **{g: list(n) for g, n in ts.DEFAULT_TAGS.items()}, "own": ["Sunday Dinner"]}, "version": ts.VERSION}))
        self.connected()
        b = self.signed_in()
        form = self.form(b, "/tags/list")
        self.assertGreater(len(form["on"]), 50)  # more fields than Flask allows in a file upload
        self.assertNotIn("Sunday Dinner", form["on"])
        self.assertEqual(self.save(b, "/tags/list", on=[n for n in form["on"] if n not in ("Cajun", "Lavender")]).status_code, 303)
        self.assertEqual(self.tags().never, ("Boozy", "Cajun", "Lavender"))
        self.assertNotIn("Cajun", self.tags().vocabulary())
        self.assertIn("Sunday Dinner", self.tags().vocabulary())
        page = b.get("/tags/list").text
        self.assertRegex(page, r'value="Cajun"><span>')
        self.save(b, "/tags/list", on=form["on"])
        self.assertEqual(self.tags().never, ("Boozy",))

    def test_own_tag_add_change_remove(self):
        ts.save(self.data, ts.parse({"keep": ["Roast"], "never": ["Sunday dinners"]}))
        self.connected()
        b = self.signed_in()
        new = {"name": " Sunday  Dinner ", "meaning": 'a "big" roast: <b>', "mode": "auto", "do": "save"}
        r = self.save(b, "/tags/custom", **new)
        self.assertEqual(r.headers.get("Location"), "/tags/custom?saved=1", r.text)
        t = self.tags()
        self.assertEqual((t.own(), t.own_meaning("Sunday Dinner"), t.never), (("Sunday Dinner",), 'a "big" roast: <b>', ()))
        self.assertIn("&lt;b&gt;", b.get("/tags/custom").text)
        self.assertIn("You already have", self.save(b, "/tags/custom", **new).text)
        seen = self.form(b, "/tags/custom")
        edit = {"form_token": seen["form_token"], "seen_tags": seen["seen_tags"], "name": "Sunday Dinner", "meaning": ""}
        self.assertEqual(b.raw_post("/tags/custom", {**edit, "mode": "hand", "do": "save"}).status_code, 303)
        self.assertEqual((self.tags().by_hand, self.tags().meanings.get("Sunday Dinner")), (("Sunday Dinner",), None))
        self.assertEqual(b.raw_post("/tags/custom", {**edit, "do": "remove"}).status_code, 409)
        edit["seen_tags"] = self.form(b, "/tags/custom")["seen_tags"]
        self.assertEqual(b.raw_post("/tags/custom", {**edit, "do": "remove"}).headers["Location"], "/tags/custom?removed=1")
        self.assertEqual((self.tags().own(), self.tags().by_hand), ((), ()))
        # a tag the AI sorted as "keep" can become an own one
        self.save(b, "/tags/custom", name="Roast", meaning="meat from the oven", mode="ask", do="save")
        self.assertEqual((self.tags().keep, self.tags().own(), self.tags().ask_first), ((), ("Roast",), ("Roast",)))

    def test_own_tag_mistakes(self):
        self.connected()
        b = self.signed_in()
        for name, meaning, mode, said in (("", "x", "auto", "a name"), ("Fun", "", "auto", "when the tag fits"),
                                          ("Vegan", "x", "auto", "already on the tag list"), ("desserts", "x", "auto", "a category"),
                                          ("AI enhanced", "x", "auto", "uses the tag"), ("x" * 31, "x", "auto", "too long")):
            r = self.save(b, "/tags/custom", name=name, meaning=meaning, mode=mode, do="save")
            self.assertEqual(r.status_code, 400, name)
            self.assertIn(said, r.text)
        self.assertFalse((self.data / "tags.yml").exists())

    def test_a_diet_claim_asks_first(self):
        self.connected()
        b = self.signed_in()
        self.save(b, "/tags/custom", name="Nut Free", meaning="no nuts", mode="auto", do="save")
        self.assertEqual(self.tags().ask_first, ("Nut Free",))
        self.assertIn("the AI always asks first", b.get("/tags/custom").text)

    def test_try_it_changes_nothing(self):
        b = self.with_ai()
        for i in range(12):
            self.fake.add_recipe(f"Dish {i}", ["1 cup flour"], steps=["Mix."])
        before = json.dumps(self.fake.recipes, sort_keys=True, default=str)
        self.ai.replies = [json.dumps(reply(tags=["Sunday Dinner"] if i < 3 else ["Easy"])) for i in range(10)]
        r = self.save(b, "/tags/custom", name="Sunday Dinner", meaning="a roast", mode="auto", do="try")
        self.assertEqual(r.headers.get("Location"), "/tags/custom", r.text)
        self.wait()
        page = b.get("/tags/custom").text
        self.assertIn("3 of 10 recipes would get it", page)
        self.assertIn('value="Sunday Dinner"', page)  # still in the form, to add it
        self.assertIn("Dish 11", page)
        self.assertNotIn("Dish 1<", page)
        self.assertIn("a roast", json.dumps(self.ai.requests))
        self.assertFalse((self.data / "tags.yml").exists())
        self.assertEqual(json.dumps(self.fake.recipes, sort_keys=True, default=str), before)
        self.save(b, "/tags/custom", name="Sunday Dinner", meaning="a roast", mode="auto", do="save")
        self.assertNotIn("would get it", b.get("/tags/custom").text)

    def test_try_it_when_the_ai_is_down(self):
        b = self.with_ai()
        self.fake.add_recipe("Dish", ["1 cup flour"])
        self.ai.down = True
        self.save(b, "/tags/custom", name="Sunday Dinner", meaning="a roast", mode="auto", do="try")
        self.wait()
        self.assertIn("The AI server answered with an error (HTTP 503): model not loaded.", b.get("/tags/custom").text)

    def test_one_question_at_a_time(self):
        b = self.with_ai()
        self.page.jobs.start("other", lambda job: time.sleep(0.5))
        r = self.save(b, "/tags/custom", name="Sunday Dinner", meaning="a roast", mode="auto", do="try")
        self.assertEqual(r.status_code, 409)
        self.assertIn("still busy", r.text)
        self.wait()

    def test_sorting_without_an_ai(self):
        self.connected()
        b = self.signed_in()
        for name in ("summer", "Lavender", "Flowers", "Website", "Choc"):
            self.fake.add_tag(name)
        self.fake.add_category("Beverages")
        self.assertIn("No AI is set up", b.get("/tags/existing").text)
        self.assertEqual(b.post("/tags/existing", {"do": "sort"}).status_code, 303)
        self.wait()
        page = b.get("/tags/existing").text
        self.assertIn("This list was made without the AI", page)
        self.assertNotIn("AI's proposal", page)
        self.assertIn("Not sorted", page)
        notes = sorting_notes(self.data)
        ids = {r["name"]: r["id"] for r in rows(self.tags(), notes) if r["do"] == "leave"}
        self.assertEqual(set(ids), {"Lavender", "Flowers", "Website", "Choc", "Beverages"})
        form = self.form(b, "/tags/existing")
        self.assertEqual(form[f"{ids['Lavender']}.do"], ["leave"])  # nothing is decided for you
        form.update({f"{ids['Website']}.do": "remove", f"{ids['Flowers']}.do": "merge", f"{ids['Flowers']}.into": "lavender",
                     f"{ids['Beverages']}.do": "merge", f"{ids['Beverages']}.into": "Drink", "do": "reviewed"})
        r = b.raw_post("/tags/existing", form)
        self.assertEqual(r.status_code, 303, r.text)
        t = self.tags()
        self.assertEqual((t.cleanup_allowed, t.remove, t.merge, t.category_merge, t.keep),
                         (True, ("Website",), {"summer": "Summer", "Flowers": "Lavender"}, {"Beverages": "Drink"}, ("Lavender",)))
        self.assertEqual([r["name"] for r in rows(t, notes) if r["do"] == "leave"], ["Choc"])
        recipe = {"tags": [{"name": n} for n in ("Choc", "Lavender", "Website")], "recipeCategory": []}
        self.assertEqual([x["name"] for x in plan_recipe(recipe, t).keep_tags], ["Choc", "Lavender"])
        self.fake.add_tag("Newer")  # again: what was chosen stays, and it is checked again
        b.post("/tags/existing", {"do": "sort"})
        self.wait()
        t = self.tags()
        self.assertEqual((t.remove, t.merge["Flowers"], t.sorting), (("Website",), "Lavender", "proposed"))
        self.assertEqual({r["name"] for r in rows(t, sorting_notes(self.data)) if r["do"] == "leave"}, {"Choc", "Newer"})

    def test_an_ai_that_is_away_is_not_replaced_by_the_rules(self):
        b = self.with_ai()
        self.fake.add_tag("Lavender")
        self.ai.down = True
        b.post("/tags/existing", {"do": "sort"})
        self.wait()
        self.assertIn("Not sorted yet", b.get("/tags/existing").text)
        self.assertFalse((self.data / "tags.yml").exists())

    def test_sort_check_and_use(self):
        b = self.with_ai()
        for name in ("Drinks", "Recipe", "Lavender"):
            self.fake.add_tag(name)
        self.fake.add_category("Beverages")
        self.assertIn("Not sorted yet", b.get("/tags/existing").text)
        self.ai.replies = [
            json.dumps({"categories": [{"name": "Beverages", "action": "merge", "into": "Drink", "why": "same"}]}),
            json.dumps({"tags": [{"name": "Drinks", "action": "keep", "into": "", "why": "fits"},
                                 {"name": "Recipe", "action": "remove", "into": "", "why": "website word"},
                                 {"name": "Lavender", "action": "keep", "into": "", "why": "a flavour"}]})]
        r = b.post("/tags/existing", {"do": "sort"})
        self.assertEqual(r.status_code, 303, r.text)
        self.wait()
        page = b.get("/tags/existing").text
        self.assertIn("Please check this list", page)
        self.assertIn("Website word", page)
        self.assertFalse(self.tags().cleanup_allowed)
        shown = {r["name"]: r["id"] for r in rows(self.tags(), {})}
        form = self.form(b, "/tags/existing")
        form.update({f"{shown['Lavender']}.do": "merge", f"{shown['Lavender']}.into": "Nowhere", "do": "reviewed"})
        r = b.raw_post("/tags/existing", form)
        self.assertEqual(r.status_code, 400)
        self.assertIn("Nowhere is not on the tag list", r.text)
        self.assertFalse(self.tags().cleanup_allowed)
        form[f"{shown['Lavender']}.into"] = "fruit"
        r = b.raw_post("/tags/existing", form)
        self.assertEqual(r.status_code, 303, r.text)
        t = self.tags()
        self.assertTrue(t.cleanup_allowed)
        self.assertEqual((t.merge["Lavender"], t.remove, t.category_merge), ("Fruit", ("Recipe",), {"Beverages": "Drink"}))
        self.assertIn("You checked this list", b.get("/tags/existing").text)

    def test_saving_the_list_unchanged_changes_nothing(self):
        before = ts.parse({"keep": ["Lavender", "Cocktail Hour"], "merge": {"Drinks": "Cocktail", "Xmas": "Christmas"},
                           "remove": ["Recipe"], "categories": [*ts.DEFAULT_CATEGORIES, "Appetizer"],
                           "category_merge": {"Beverages": "Drink"}, "category_to_tag": {"Lavender": "Dessert", "BBQ": ""},
                           "category_remove": ["Blog"], "sorting": "reviewed"})
        ts.save(self.data, before)
        self.connected()
        b = self.signed_in()
        self.assertEqual(self.save(b, "/tags/existing", do="save").status_code, 303)
        self.assertEqual(self.tags(), before)

    def test_a_broken_file_is_shown_not_overwritten(self):
        self.connected()
        b = self.signed_in()
        (self.data / "tags.yml").write_text("tags: [oops")
        for m in MENU:
            r = b.get(f"/tags/{m['slug']}")
            self.assertEqual(r.status_code, 500)
            self.assertIn("mistake in tags.yml", r.text)
        self.assertEqual((self.data / "tags.yml").read_text(), "tags: [oops")

    def test_every_default_tag_can_be_switched(self):
        shown = [t["name"] for g in tag_groups(ts.TagSettings()) for t in g["tags"]]
        self.assertCountEqual(shown, ts.TagSettings().vocabulary())


del WebTest  # only its helpers here

if __name__ == "__main__":
    unittest.main()
