"""The page What's missing: it looks when a person asks, keeps what it found, and never changes a recipe."""

import html
import json
import re
import time
import unittest
from unittest import mock

from companion import server
from companion.config import load_saved, save_changes
from companion.health import HARD
from companion.history import recipe_changes
from companion.people import APPROVE, NO_ACCESS, PERMISSIONS, SEE, person_mark
from companion.state import stop_writes
from companion.store import Renames, read_json, write_json
from companion.web import missing_page
from companion.writer import MARKERS
from tests.fake_mealie import SUMMARY_FIELDS
from tests.test_web import NOW, WebTest

PAGE = "/whats-missing"


class MissingTests(WebTest):
    def start(self, **env):
        self.connected(**env)
        self.flour, self.dinner = self.fake.add_food("flour"), self.fake.add_category("Dinner")
        return self.signed_in()

    def recipe(self, name, text=0, **more):
        """Complete, but for ``text`` lines that are only text and what is in ``more``."""
        made = self.fake.add_recipe(name, [f"{n + 2} cups flour" for n in range(text)])
        live = self.fake.recipes[made["slug"]]
        live["recipeIngredient"].append({**self.fake.text_line(""), "quantity": 1, "food": self.flour})
        live.update({"image": "abcd", "recipeCategory": [self.dinner], **more})
        return live

    def edit(self, live, **changes):
        live.update(changes, updatedAt=self.fake.now())

    def finish(self):
        for _ in range(500):
            if not self.page.jobs.busy():
                return
            time.sleep(0.02)
        self.fail("the job did not end")

    def text(self, b, path=PAGE):
        r = b.get(path)
        self.assertEqual(r.status_code, 200)
        return html.unescape(r.text)

    def look(self, b):
        self.assertEqual(b.post(PAGE, {"do": "look"}).status_code, 303)
        self.finish()
        return self.text(b)

    def rows(self, page):
        return dict(re.findall(r'<div><div class="strong">(?:<a [^>]*>)?([^<]*)(?:</a>)?</div><div class="sm">([^<]*)</div>', page))

    def reads(self):
        """Single recipes that were read since the last time this was asked."""
        n = sum(r["method"] == "GET" and r["path"].startswith("/api/recipes/") for r in self.fake.requests)
        self.fake.requests.clear()
        return n

    def test_it_lists_what_each_recipe_lacks(self):
        b = self.start()
        self.recipe("Complete")
        self.recipe("Bare", 3, recipeServings=0, image=None, recipeCategory=[])
        self.recipe("One line", 1)
        self.recipe("Cookies", recipeServings=0, recipeYieldQuantity=12, recipeYield="cookies", image="no image")
        titled = self.recipe("Sections")
        titled["recipeIngredient"] += [self.fake.text_line("", "For the sauce"), self.fake.text_line("  ")]
        before = json.dumps(self.fake.recipes)
        self.assertIn(f'href="{PAGE}"', b.get("/").text)
        self.fake.requests.clear()
        page = self.text(b)
        self.assertIn("Nobody looked yet", page)
        self.assertFalse([r for r in self.fake.requests if r["path"].startswith("/api/recipes")])  # opening it reads nothing
        page = self.look(b)
        self.assertEqual(self.rows(page), {"Bare": "No servings, no photo, no category, 3 lines are only text",
                                           "Cookies": "No photo", "One line": "1 line is only text"})
        self.assertIn("Looked at today, 18:00", page)
        self.assertIn("3 of 5 recipes lack something", page)
        self.assertIn(f'href="{self.fake.url}/g/home/r/bare" target="_blank"', page)
        self.assertEqual(re.findall(r'>([^<>]+) <span class="sm">(\d+)</span></a>', page),
                         [("All", "3"), ("No servings", "1"), ("No photo", "2"), ("No category", "1"), ("Lines that are only text", "2")])
        self.assertEqual(set(self.rows(self.text(b, f"{PAGE}?kind=photo"))), {"Bare", "Cookies"})
        self.assertEqual(len(self.rows(self.text(b, f"{PAGE}?kind=nonsense"))), 3)
        self.assertEqual(json.dumps(self.fake.recipes), before)
        self.assertEqual({r["method"] for r in self.fake.requests}, {"GET"})

    def test_a_second_look_only_reads_what_changed(self):
        b = self.start()
        recipes = [self.recipe(f"Soup {n}", 1) for n in range(4)]
        self.look(b)
        self.assertEqual(self.reads(), 4)
        self.assertEqual(self.rows(self.look(b)), {f"Soup {n}": "1 line is only text" for n in range(4)})
        self.assertEqual(self.reads(), 0)
        self.edit(recipes[0], recipeIngredient=[])
        recipes[1]["image"] = None  # in the list, so it is seen without reading the recipe
        del self.fake.recipes["soup-2"]
        page = self.look(b)
        self.assertEqual(self.reads(), 1)
        self.assertEqual(self.rows(page), {"Soup 1": "No photo, 1 line is only text", "Soup 3": "1 line is only text"})
        self.assertNotIn("Soup 2", (self.data / missing_page.FILE).read_text())
        with mock.patch.object(missing_page, "RULE", 99):
            self.look(b)
        self.assertEqual(self.reads(), 3)

    def test_what_the_list_does_not_say_comes_from_the_recipe(self):
        b = self.start()
        self.recipe("Bare", recipeServings=0, image=None, recipeCategory=[])
        fields = tuple(f for f in SUMMARY_FIELDS if f not in ("image", "recipeServings", "recipeCategory"))
        with mock.patch("tests.fake_mealie.SUMMARY_FIELDS", fields):
            for _ in range(2):
                self.assertEqual(self.rows(self.look(b)), {"Bare": "No servings, no photo, no category"})
        self.assertEqual(self.reads(), 1)

    def test_copies_are_left_out_and_left_alone_ones_are_not(self):
        b = self.start(LEAVE_ALONE_TAG="Hands off")
        self.recipe("Stew", image=None)
        by_marker = self.recipe("Stew (Easy to follow)", image=None)
        by_marker["extras"] = {MARKERS["easy"]: "v1"}
        paired = self.recipe("Stew 2", image=None)
        write_json(self.data / "easy-pairs.json", {"x": {"copyId": paired["id"]}})
        self.recipe("Mine", image=None, tags=[self.fake.add_tag("Hands off")])
        for _ in range(2):
            page = self.look(b)
            self.assertEqual(set(self.rows(page)), {"Stew", "Mine"})
            self.assertIn("2 of 2 recipes lack something", page)

    def test_mealie_away_half_way_keeps_the_last_result(self):
        b = self.start()
        recipes = [self.recipe(f"Soup {n}", 1) for n in range(3)]
        self.look(b), self.reads()
        for r in recipes:
            self.edit(r, recipeIngredient=[])
        self.fake.fail_next("GET", f"/api/recipes/{recipes[1]['id']}", "drop", times=4)
        page = self.look(b)
        self.assertIn("can't reach Mealie. Is it running, and is the address right? Below is what the last look found.", page)
        self.assertEqual(len(self.rows(page)), 3)
        self.reads()
        self.assertIn("Nothing is missing in 3 recipes.", self.look(b))
        self.assertEqual(self.reads(), 2)  # the first one was read already
        self.fake.fail_next("GET", "/api/recipes", 401)
        self.assertIn("did not expect (401)", self.look(b))

    def test_stop(self):
        b = self.start()
        for n in range(3):
            self.recipe(f"Soup {n}", 1)
        real = missing_page.select_lines

        def then_stop(lines):
            self.page.stop_missing()
            return real(lines)
        with mock.patch.object(missing_page, "select_lines", then_stop):
            page = self.look(b)
        self.assertIn("Stopped, as you asked.", page)
        self.assertIn("Nobody looked yet", page)
        self.assertEqual(self.reads(), 1)
        self.assertEqual(len(self.rows(self.look(b))), 3)
        self.assertEqual(self.reads(), 2)

    def test_while_it_runs(self):
        b = self.start()
        job = self.page.jobs
        job.start(missing_page.JOB, lambda job: time.sleep(0.5) or {"text": ""}, stop=False)
        page = self.text(b)
        for words in ('http-equiv="refresh"', "Looking at your recipes", 'value="stop"'):
            self.assertIn(words, page)
        b.post(PAGE, {"do": "stop"})
        self.assertIn("Stopping after this recipe", self.text(b))
        b.post(PAGE, {"do": "look"})
        self.assertIn("still busy", self.text(b))
        self.finish()

    def test_one_that_can_not_be_read_does_not_stop_the_others(self):
        b = self.start()
        odd, gone, fine = self.recipe("Odd", image=None), self.recipe("Gone", 1), self.recipe("Fine", 1)
        odd["recipeIngredient"] = ["not a line"]
        self.fake.fail_next("GET", f"/api/recipes/{gone['id']}", 404)  # deleted just now
        page = self.look(b)
        self.assertEqual(self.rows(page), {"Odd": "No photo", "Fine": "1 line is only text"})
        self.assertIn("could not read 1 recipe, so the ingredient lines were not checked there: Odd.", page)
        self.edit(odd, recipeIngredient=[])
        self.assertNotIn("could not read", self.look(b))

    def test_it_gives_up_when_mealie_gives_none(self):
        b = self.start()
        for n in range(8):
            self.recipe(f"Soup {n}", 1)
        self.fake.fail_next("GET", "/api/recipes/", 500, times=100)
        page = self.look(b)
        self.assertIn("did not expect (500)", page)
        self.assertIn("Nobody looked yet", page)
        self.assertEqual(self.reads(), missing_page.GIVE_UP * 4)

    def test_another_mealie(self):
        b = self.start()
        self.recipe("Soup", 1)
        self.look(b)
        path = self.data / server.SERVER_FILE
        write_json(path, {**read_json(path), "other": {"id": "another", "at": "2026-12-15T00:00:00Z"}})
        page = self.text(b)
        self.assertIn("looks like another Mealie", page)
        self.assertNotIn("Soup", page)
        self.assertIn(missing_page.FILE, server.BELONGS)
        before = (self.data / missing_page.FILE).read_text()
        with mock.patch.object(self.fake, "user", {**self.fake.user, "groupId": "another group"}):
            self.look(b)
        self.assertEqual((self.data / missing_page.FILE).read_text(), before)
        self.assertIn("looks like another Mealie", self.page.jobs.of(missing_page.JOB).error)

    def test_another_mealie_half_way(self):
        b = self.start()
        self.recipe("Soup", 1)
        real, path = missing_page.select_lines, self.data / server.SERVER_FILE

        def then_other(lines):
            write_json(path, {**read_json(path), "fresh": "new"})
            return real(lines)
        with mock.patch.object(missing_page, "select_lines", then_other):
            self.assertIn("another Mealie in the meantime", self.look(b))
        self.assertFalse((self.data / missing_page.FILE).exists())

    def test_damaged_file(self):
        b = self.start()
        self.recipe("Soup", 1)
        good = {"rule": missing_page.RULE, "at": "2026-12-15T00:00:00Z", "count": 1, "found": [], "unread": [], "read": {}}
        for broken in ("{ broken", "[]", "{}", json.dumps({**good, "found": [{"id": "x"}]}), json.dumps({**good, "read": {"x": 1}}),
                       json.dumps({**good, "unread": None})):
            (self.data / missing_page.FILE).write_text(broken)
            self.assertIn("Nobody looked yet", self.text(b))
            self.assertEqual(self.rows(self.look(b)), {"Soup": "1 line is only text"})

    def test_empty_library(self):
        page = self.look(self.start())
        self.assertIn("There are no recipes in Mealie yet.", page)
        self.assertNotIn('class="filters"', page)

    def test_names_are_only_text(self):
        b = self.start()
        self.recipe("<script>alert(1)</script> & co", image=None)
        self.look(b)
        page = b.get(PAGE).text
        self.assertIn("&lt;script&gt;alert(1)&lt;/script&gt; &amp; co", page)
        self.assertNotIn("<script>alert", page)

    def test_a_long_list_and_a_new_address(self):
        b = self.start()
        for n in range(25):
            self.recipe(f"Soup {n:02}", image=None)
        page = self.look(b)
        self.assertEqual(len(self.rows(page)), 20)
        more = re.search(r'href="([^"]+)">Show more \(5 left\)', self.text(b, f"{PAGE}?kind=photo"))[1]
        self.assertEqual(len(self.rows(self.text(b, more))), 25)
        Renames(self.data).add(self.fake.recipes["soup-00"]["id"], "soup-00", "good-soup")
        self.assertIn("/r/good-soup", self.text(b))

    def button(self, page):
        return re.findall(r'name="id" value="([^"]+)"><input type="hidden" name="field" value="servings"><input type="hidden" name="number" value="(\d+)"', page)

    def press(self, b, page, n=0):
        rid, number = self.button(page)[n]
        self.assertEqual(b.post(PAGE, {"do": "fill", "field": "servings", "id": rid, "number": number}).status_code, 303)
        return self.text(b)

    def test_servings_from_the_recipes_own_words(self):
        b = self.start()
        live = self.recipe("Soup", recipeServings=0, description="A warm soup. Serves 4 to 6.")
        self.recipe("Stew", recipeServings=0)
        before = {k: v for k, v in live.items() if k not in ("updatedAt", "dateUpdated", "recipeServings")}
        page = self.look(b)
        self.assertIn("It says “Serves 4 to 6”.", page)
        self.assertIn("Fill in 4 servings", page)
        self.assertEqual(len(self.button(page)), 1)
        self.assertEqual(self.fake.count("PATCH"), 0)
        page = self.press(b, page)
        self.assertIn("Soup has 4 servings now.", page)
        self.assertEqual(live["recipeServings"], 4)
        self.assertEqual({k: v for k, v in live.items() if k in before}, before)
        self.assertEqual(self.rows(page), {"Stew": "No servings"})
        history = html.unescape(b.get("/history").text)
        self.assertIn("Servings: 4 (was 0)", history)
        [change] = recipe_changes(self.data)
        b.post("/history", {"do": "undo", "id": change.id})
        self.assertEqual(live["recipeServings"], 0)
        self.assertIn("Fill in 4 servings", self.look(b))

    def test_what_changed_since_is_not_filled_in(self):
        b = self.start()
        for change, said in (({"recipeServings": 8}, "has servings by now"), ({"description": "Serves 6"}, "does not say this any more"),
                             ({"tags": [self.fake.add_tag("Leave alone")]}, "leave it alone")):
            with self.subTest(said):
                save_changes(self.data, {"LEAVE_ALONE_TAG": "Leave alone"})
                self.fake.recipes.clear()
                live = self.recipe("Soup", recipeServings=0, description="Serves 4.")
                page = self.look(b)
                self.edit(live, **change)
                self.fake.requests.clear()
                self.assertIn(said, self.press(b, page))
                self.assertEqual(self.fake.count("PATCH"), 0)
        self.fake.recipes.clear()
        self.assertIn("not in Mealie any more", self.press(b, page))
        self.assertEqual(b.post(PAGE, {"do": "fill", "field": "servings", "id": self.button(page)[0][0], "number": "9"}).status_code, 303)
        self.assertIn("different now from what you saw", self.text(b))

    def test_servings_wait_for_the_dry_run_and_stopped_writes(self):
        b = self.start(DRY_RUN="true")
        live = self.recipe("Soup", recipeServings=0, description="Serves 4.")
        page = self.look(b)
        self.assertIn("Do this one for real", page)
        self.assertNotIn("Fill in 4 servings", page)
        b.post(PAGE, {"do": "fill", "field": "servings", "id": live["id"], "number": "4"})
        self.assertIn("the dry run is on", self.text(b))
        save_changes(self.data, {"DRY_RUN": "false"})
        stop_writes(self.data, "test", NOW)
        self.assertIn("has stopped changing recipes", self.press(b, self.text(b)))
        self.assertEqual((live["recipeServings"], self.fake.count("PATCH")), (0, 0))

    def ask(self, b, page):
        """The question "Do this one for real?", and what its Yes sends."""
        rid, number = self.button(page)[0]
        r = b.post(PAGE, {"do": "ask", "field": "servings", "id": rid, "number": number, "kind": "servings"})
        self.assertEqual(r.status_code, 200)
        card = html.unescape(r.text)
        return card, {"do": "fill", **{k: re.search(rf'name="{k}" value="([^"]*)"', card)[1] for k in ("id", "field", "number", "seen", "sure", "kind")}}

    def send(self, b, data):
        self.assertEqual(b.post(PAGE, data).status_code, 303)
        return self.text(b)

    def test_one_for_real_in_a_dry_run(self):
        b = self.start(DRY_RUN="true")
        live, other = (self.recipe(n, recipeServings=0, description="Serves 4 to 6.") for n in ("Soup", "Stew"))
        before = {k: v for k, v in live.items() if k not in ("updatedAt", "dateUpdated", "recipeServings")}
        card, yes = self.ask(b, self.look(b))
        for words in ("Do Soup for real?", "it gets 4 servings", "“Serves 4 to 6”", "The dry run stays on for all others", "Yes, change this one"):
            self.assertIn(words, card)
        self.assertEqual((self.fake.count("PATCH"), recipe_changes(self.data)), (0, []))
        r = b.post(PAGE, yes)
        self.assertIn("kind=servings", r.headers["Location"])
        page = self.text(b)
        for words in ("Soup has 4 servings now.", "The dry run is still on for all other recipes."):
            self.assertIn(words, page)
        self.assertEqual(self.rows(page), {"Stew": "No servings"})
        self.assertEqual((live["recipeServings"], other["recipeServings"], self.fake.count("PATCH")), (4, 0, 1))
        self.assertEqual({k: v for k, v in live.items() if k in before}, before)
        self.assertTrue(load_saved(self.data).dry_run)
        self.send(b, yes)  # pressed twice
        self.assertEqual(self.fake.count("PATCH"), 1)
        [change] = recipe_changes(self.data)
        b.post("/history", {"do": "undo", "id": change.id})  # also in a dry run
        self.assertEqual(live["recipeServings"], 0)
        self.look(b)
        self.assertIn("different now from what you saw", self.send(b, yes))  # the old question, from before the undo
        self.assertEqual(live["recipeServings"], 0)

    def test_for_real_only_as_the_question_said(self):
        b = self.start(DRY_RUN="true", LEAVE_ALONE_TAG="Leave alone")
        live = self.recipe("Soup", recipeServings=0, description="Serves 4.")
        other = self.recipe("Stew", recipeServings=0, description="Serves 4.")
        page = self.look(b)
        _, yes = self.ask(b, page)
        self.assertIn("the dry run is on", self.send(b, {**yes, "sure": ""}))  # no question
        for change in ({"sure": "x"}, {"sure": self.page.forms.make("x")}, {"seen": "x"}, {"number": "6"}, {"id": other["id"]}):
            self.assertIn("different now from what you saw", self.send(b, {**yes, **change}), change)
        self.assertIn("different now from what you saw", self.send(self.signed_in(), yes))  # another browser
        old = dict(live)
        self.edit(live, name="Good soup")  # it still says 4, but it is not what the question was about
        self.assertIn("different now from what you saw", self.send(b, yes))
        live.update(old)
        ask = {**yes, "do": "ask"}
        for change, said in (({"description": "Serves 6"}, "does not say this any more"), ({"tags": [self.fake.add_tag("Leave alone")]}, "leave it alone")):
            live.update(change)
            for data in (ask, yes):  # no question about it either
                self.assertIn(said, self.send(b, data))
            live.update({k: old[k] for k in change})
        with mock.patch.object(self.page.jobs, "busy", return_value=True):
            for data in (ask, yes):
                self.send(b, data)
        self.assertEqual((self.fake.count("PATCH"), recipe_changes(self.data)), (0, []))
        self.assertIn("Soup has 4 servings now", self.send(b, yes))  # nothing else was in the way

    def test_for_real_not_while_something_is_wrong(self):
        b = self.start(DRY_RUN="true")
        live = self.recipe("Soup", recipeServings=0, description="Serves 4.")
        _, yes = self.ask(b, self.look(b))
        ask = {**yes, "do": "ask"}
        write_json(self.data / "status.json", {"problems": [{"code": "self_test", "level": HARD, "message": "Self-test failed"}]})
        for data in (ask, yes):
            self.assertIn("Self-test failed", self.send(b, data))
        write_json(self.data / "status.json", {"problems": []})
        save_changes(self.data, {"DRY_RUN": "false"})
        for data in (ask, yes):  # the card said that it stays on
            self.assertIn("the dry run is off now", self.send(b, data))
        save_changes(self.data, {"DRY_RUN": "true"})
        stop_writes(self.data, "a test", NOW)
        for data in (ask, yes):
            self.assertIn("stopped changing recipes: a test", self.send(b, data))
        self.assertEqual((live["recipeServings"], self.fake.count("PATCH")), (0, 0))

    def offers(self, page):
        return re.findall(r'name="id" value="([^"]+)"><input type="hidden" name="field" value="([^"]+)"><input type="hidden" name="number" value="([^"]+)"', page)

    def fill(self, b, offer):
        return self.send(b, {"do": "fill", **dict(zip(("id", "field", "number"), offer))})

    def test_times_from_the_recipes_own_words(self):
        b = self.start()
        live = self.recipe("Soup", description="A warm soup.\nPrep time: 15 min\nCook time: 1 hour 10 minutes", prepTime=None, performTime=None, totalTime="2 hours")
        self.recipe("Stew", description="Stir and bake for 25 minutes.")  # no times, and it does not say them: not on the list
        before = {k: v for k, v in live.items() if k not in ("updatedAt", "dateUpdated", "prepTime", "performTime")}
        page = self.look(b)
        self.assertEqual(self.rows(page), {"Soup": "No prep time, no cook time"})
        for words in ("It says “Prep time: 15 min”.", "Fill in prep time 15 minutes", "It says “Cook time: 1 hour 10 minutes”.", "Times to fill in"):
            self.assertIn(words, page)
        self.assertEqual(set(self.rows(self.text(b, f"{PAGE}?kind=times"))), {"Soup"})
        prep, cook = self.offers(page)
        self.assertEqual((prep[1:], cook[1:], self.fake.count("PATCH")), (("prepTime", "15 minutes"), ("performTime", "1 hour 10 minutes"), 0))
        page = self.fill(b, prep)
        self.assertIn("Soup has prep time 15 minutes now.", page)
        self.assertEqual((live["prepTime"], live["performTime"], self.rows(page)), ("15 minutes", None, {"Soup": "No cook time"}))
        self.fill(b, cook)
        self.assertEqual((live["prepTime"], live["performTime"]), ("15 minutes", "1 hour 10 minutes"))
        self.assertEqual({k: v for k, v in live.items() if k in before}, before)
        self.assertEqual([p["body"] for p in self.fake.requests if p["method"] == "PATCH"], [{"prepTime": "15 minutes"}, {"performTime": "1 hour 10 minutes"}])
        self.assertIn("Nothing is missing", self.look(b))
        self.assertIn("Cook time: 1 hour 10 minutes (was empty)", html.unescape(b.get("/history").text))
        changes = recipe_changes(self.data)
        b.post("/history", {"do": "undo", "id": max(changes, key=lambda c: c.at).id})
        self.assertEqual((live["prepTime"], live["performTime"]), ("15 minutes", None))

    def test_times_that_changed_since_are_not_filled_in(self):
        b = self.start(LEAVE_ALONE_TAG="Leave alone")
        tag = self.fake.add_tag("Leave alone")
        for change, said in (({"prepTime": "5 minutes"}, "has a prep time by now"), ({"description": "Prep time: 20 minutes"}, "does not say this any more"),
                             ({"tags": [tag]}, "leave it alone")):
            with self.subTest(said):
                self.fake.recipes.clear()
                live = self.recipe("Soup", description="Prep time: 15 minutes")
                [offer] = self.offers(self.look(b))
                for other in ((offer[0], "performTime", offer[2]), (offer[0], "prepTime", "9 minutes"), (offer[0], "servings", offer[2]), (offer[0], "name", offer[2]), ("x", *offer[1:])):
                    self.assertIn("different now from what you saw", self.fill(b, other))
                self.edit(live, **change)
                self.assertIn(said, self.fill(b, offer))
                self.assertEqual(self.fake.count("PATCH"), 0)
        self.fake.recipes.clear()
        self.recipe("Soup", description="Prep time: 15 minutes")
        [offer] = self.offers(self.look(b))
        stop_writes(self.data, "test", NOW)
        self.assertIn("has stopped changing recipes", self.fill(b, offer))
        self.assertEqual(self.fake.count("PATCH"), 0)

    def test_one_time_for_real_in_a_dry_run(self):
        b = self.start(DRY_RUN="true")
        live = self.recipe("Soup", description="Prep time: 15 minutes\nCook time: 1 hour")
        page = self.look(b)
        self.assertNotIn(">Fill in", page.replace(">Fill in the blanks<", ""))
        prep, cook = self.offers(page)
        self.assertIn("the dry run is on", self.fill(b, prep))
        card = html.unescape(b.post(PAGE, {"do": "ask", **dict(zip(("id", "field", "number"), prep))}).text)
        for words in ("Do Soup for real?", "it gets prep time 15 minutes.", "“Prep time: 15 minutes”"):
            self.assertIn(words, card)
        yes = {"do": "fill", **{k: re.search(rf'name="{k}" value="([^"]*)"', card)[1] for k in ("id", "field", "number", "seen", "sure", "kind")}}
        self.assertIn("different now from what you saw", self.send(b, {**yes, "field": cook[1], "number": cook[2]}))
        self.assertEqual(self.fake.count("PATCH"), 0)
        self.assertIn("The dry run is still on", self.send(b, yes))
        self.assertEqual((live["prepTime"], live.get("performTime"), self.fake.count("PATCH")), ("15 minutes", None, 1))
        self.assertTrue(load_saved(self.data).dry_run)

    def test_in_a_dry_run_and_with_stopped_writes(self):
        b = self.start(DRY_RUN="true")
        self.recipe("Soup", 1)
        stop_writes(self.data, "test", NOW)
        self.assertEqual(self.rows(self.look(b)), {"Soup": "1 line is only text"})
        save_changes(self.data, {"DRY_RUN": "false"})
        self.assertEqual(self.rows(self.look(b)), {"Soup": "1 line is only text"})
        self.assertFalse((self.data / "snapshots").exists())

    def test_the_right_permission(self):
        self.start()
        robin = next(p["user"]["id"] for p in self.fake.people if p["user"]["username"] == "robin")
        b = self.signed_in("robin")
        self.page.people.save_person(robin, NO_ACCESS, {k: k in (SEE, APPROVE) for k in PERMISSIONS}, person_mark(self.page.people.load(), robin))
        self.assertEqual(b.get(PAGE).status_code, 403)
        for do in ("look", "ask", "fill"):
            self.assertEqual(b.post(PAGE, {"do": do}, page="/").status_code, 403)
        self.assertNotIn(PAGE, b.get("/").text)
        self.assertEqual(self.signed_in().raw_post(PAGE, {"do": "look"}).status_code, 400)  # no token
        self.assertIsNone(self.page.jobs.of(missing_page.JOB))


if __name__ == "__main__":
    unittest.main()
