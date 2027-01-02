"""The page Repair an import: it lists, shows a recipe before and after, and writes just that after a yes. Nothing is repaired by itself."""

import copy
import html
import re
import time
from unittest import mock

from companion import easy, repair, server
from companion.config import load_saved, save_changes
from companion.loop import Companion
from companion.mealie import MealieClient
from companion.people import APPROVE, NO_ACCESS, PERMISSIONS, SEE, person_mark
from companion.state import stop_writes, writes_stopped
from companion.store import SnapshotStore
from companion.web import history_page, repair_page
from companion.writer import MARKERS, apply_change, slugify, take_back_undo, undo
from tests import test_easy, test_easy_sync
from tests.fake_mealie import TOKEN
from tests.test_bad_import import LINES, bad
from tests.test_loop import Clock
from tests.test_web import NOW, WebTest

PAGE = "/bad-imports"
TITLE = "Creamy Pesto Ravioli"
OLD_TITLE = "Frozen cheese ravioli (I got mine at the corner store)"


class RepairTest(WebTest):
    def start(self, name="alex", **env):
        self.connected(**env)
        return self.signed_in(name)

    def bad(self, **more):
        """A badly imported recipe in Mealie."""
        like = bad()
        made = self.fake.add_recipe(like["name"], LINES, steps=[s["text"] for s in like["recipeInstructions"]])
        live = self.fake.recipes[made["slug"]]
        for step, old, links in zip(live["recipeInstructions"], like["recipeInstructions"], ([0, 1, 2, 3], [4])):
            step.update(summary=old["summary"], ingredientReferences=[{"referenceId": live["recipeIngredient"][n]["referenceId"]} for n in links])
        live.update(more)
        self.path, self.id = f"{PAGE}/{live['id']}", live["id"]
        return live

    def live(self):
        return next(r for r in self.fake.recipes.values() if r["id"] == self.id)

    def edit(self, **changes):
        self.live().update(changes, updatedAt=self.fake.now())

    def client(self):
        return MealieClient(self.fake.url, TOKEN, timeout=2, retries=0)

    def writes(self):
        return [(r["method"], r["path"]) for r in self.fake.requests if r["method"] in ("PATCH", "PUT", "DELETE") or r["method"] == "POST" and r["path"].startswith(("/api/foods", "/api/recipes"))]

    def text(self, b, path=""):
        r = b.get(path or self.path)
        self.assertEqual(r.status_code, 200)
        return html.unescape(r.text)

    def look(self, b):
        self.assertEqual(b.post(PAGE, {"do": "look"}).status_code, 303)
        end = time.monotonic() + 15
        while self.page.jobs.busy():
            self.assertLess(time.monotonic(), end)
            time.sleep(0.01)
        return self.text(b, PAGE)

    def form(self, page):
        """What a browser sends when nothing was touched."""
        return {"key": [html.unescape(x) for x in re.findall(r'name="key" value="([^"]*)" checked', page)],
                "make": re.findall(r'name="make" value="([^"]*)" checked', page), "title": re.findall(r'name="title" value="([^"]*)"', page)[0]}

    def ask(self, b, **changes):
        """The question page, after the form with these changes to it."""
        r = b.post(self.path, {**self.form(self.text(b)), "do": "ask", **changes})
        self.assertEqual(r.status_code, 200)
        return html.unescape(r.text)

    def hidden(self, page):
        out = {}
        for name, value in re.findall(r'<input type="hidden" name="(key|make|title|seen)" value="([^"]*)"', page):
            out.setdefault(name, []).append(value)
        return out

    def yes(self, b, question):
        """Press yes, and what the page says then."""
        r = b.post(self.path, {**self.hidden(question), "do": "yes"})
        self.assertEqual(r.status_code, 303)
        return html.unescape(b.get(r.headers["Location"]).text)

    def refused(self, b, question, words):
        before, n = copy.deepcopy(self.fake.recipes), len(self.writes())
        self.assertIn(words, self.yes(b, question))
        self.assertEqual((self.fake.recipes, len(self.writes())), (before, n))

    def same(self, a, b):
        """Just as before: the words, lines, links and the rest. Mealie gives each step a new id at every save."""
        def plain(r):
            r = {k: v for k, v in r.items() if k not in ("updatedAt", "dateUpdated", "extras")}
            return {**r, "recipeInstructions": [{k: v for k, v in s.items() if k != "id"} for s in r["recipeInstructions"]]}
        self.assertEqual(plain(a), plain(b))


class ListTests(RepairTest):
    def test_it_lists_only_what_looks_wrong_and_only_reads(self):
        b = self.start(LEAVE_ALONE_TAG="Mine")
        self.assertIn(f'href="{PAGE}"', b.get("/").text)
        self.fake.add_recipe("Pancakes", ["2 cups flour", "1 cup milk"], steps=["Mix the flour and milk.", "Bake in a pan."])
        self.bad(name="Left alone", tags=[self.fake.add_tag("mine")])
        self.bad(extras={MARKERS["easy"]: "x"}, name="A copy")
        self.fake.recipes["other"] = self.fake.recipes.pop(self.live()["slug"])
        self.fake.recipes["other"]["slug"] = "other"
        self.bad()
        self.assertIn("Nobody looked yet", self.text(b, PAGE))
        self.assertEqual(self.writes(), [])
        page = self.look(b)
        self.assertEqual(re.findall(r'<a class="b" href="/bad-imports/([^"]*)"', page), [self.id])
        self.assertIn("The title is an ingredient, a step has its own text as its name", page)
        self.assertEqual(self.writes(), [])
        self.fake.requests.clear()  # what was not changed is not read again
        self.look(b)
        self.assertEqual([r for r in self.fake.requests if re.match(r"/api/recipes/.", r["path"])], [])

    def test_a_garnish_line_in_a_fine_recipe(self):
        """A list of its own, no word on the recipe's page, and only after a yes."""
        b = self.start()
        made = self.fake.add_recipe("Tacos", ["1 lb beef", "Basil, pine nuts & chives for garnish"], steps=["Fry the beef.", "Top with basil, pine nuts and chives."])
        self.id, self.path = made["id"], f"{PAGE}/{made['id']}"
        before = copy.deepcopy(self.live())
        self.assertNotIn(self.path, self.look(b))
        page = self.text(b, f"{PAGE}?kind=garnish")
        self.assertIn(self.path, page)
        self.assertIn("These recipes are fine", page)
        self.assertNotIn(self.path, self.text(b, f"/recipe/{self.id}"))
        page = self.text(b)
        self.assertIn("Nothing looks wrong with this recipe. An ingredient line has a few foods", page)
        self.assertEqual(self.writes(), [])
        r = b.post(self.path, {"key": ["split-line 2"], "do": "ask"})
        self.assertIn("is repaired", self.yes(b, html.unescape(r.text)))
        self.assertEqual([x["note"] for x in self.live()["recipeIngredient"]], ["1 lb beef", "Basil for garnish", "pine nuts for garnish", "chives for garnish"])
        self.assertNotIn(self.path, self.look(b) + self.text(b, f"{PAGE}?kind=garnish"))
        undo(self.client(), SnapshotStore(self.data), self.id)
        self.same(self.live(), before)

    def test_stop_and_mealie_not_answering(self):
        b = self.start()
        self.bad()
        real = repair_page.look_at
        with mock.patch.object(repair_page, "look_at", side_effect=lambda *a: (self.page.stop_bad_imports(), real(*a))[1]):
            self.fake.add_recipe("Second", ["1 egg"], steps=["Boil the egg."])
            self.assertIn("Stopped, as you asked", self.look(b))
        self.fake.fail_next("GET", "/api/recipes", 500, times=20)
        self.assertIn('class="error"', self.look(b))
        self.fake.faults.clear()
        self.assertIn(f"{PAGE}/{self.id}", self.look(b))
        self.fake.fail_next("GET", "/api/recipes", 500, times=20)
        self.assertEqual(b.get(self.path).status_code, 503)

    def test_fine_as_it_is_and_taken_back(self):
        b = self.start()
        self.bad()
        self.look(b)
        page = self.text(b)
        self.assertEqual(b.post(self.path, {"do": "fine", "fine": "old"}).headers["Location"], self.path)
        self.assertIn("different now", self.text(b))
        seen = re.search(r'name="fine" value="(\w+)"', page)[1]
        b.post(self.path, {"do": "fine", "fine": seen})
        page = self.text(b, PAGE)
        self.assertIn("is fine as it is", page)
        self.assertNotIn(self.path, page)
        self.assertIn(self.path, self.text(b, f"{PAGE}?kind=fine"))
        self.assertNotIn(self.path, self.look(b))
        self.assertIn("You said that this recipe is fine", self.text(b))
        b.post(self.path, {"do": "again"})
        self.assertIn(self.path, self.text(b, PAGE))
        b.post(self.path, {"do": "fine", "fine": seen})
        # Companion's own change keeps it, a person's does not
        recipe = self.client().get_recipe(self.id)
        lines = copy.deepcopy(recipe["recipeIngredient"])
        lines[2]["note"] = "chicken broth"
        apply_change(self.client(), SnapshotStore(self.data), recipe, {"recipeIngredient": lines}, feature="parse")
        self.assertNotIn(self.path, self.look(b))
        self.edit(description="New words")
        self.assertIn(self.path, self.look(b))
        self.assertEqual(self.fake.count("PATCH"), 1)

    def test_a_deleted_recipe_is_forgotten(self):
        b = self.start()
        self.bad()
        repair.FineStore(self.data).add(self.live(), NOW)
        self.fake.recipes.clear()
        self.look(b)
        self.assertEqual(repair.FineStore(self.data).all(), {})
        self.assertEqual(b.get(self.path).status_code, 404)

    def test_rights(self):
        self.connected()
        self.bad()
        robin = next(p["user"]["id"] for p in self.fake.people if p["user"]["username"] == "robin")
        self.signed_in("robin")
        for can, status in ([p for p in PERMISSIONS if p != APPROVE], 403), ([SEE, APPROVE], 200):
            self.page.people.save_person(robin, NO_ACCESS, {k: k in can for k in PERMISSIONS}, person_mark(self.page.people.load(), robin))
            b = self.signed_in("robin")
            with self.subTest(can):
                self.assertEqual([b.get(p).status_code for p in (PAGE, self.path)], [status] * 2)
                self.assertEqual(b.post(self.path, {"do": "yes"}, page="/").status_code, 403 if status == 403 else 303)
        self.assertEqual(self.writes(), [])


class OneTests(RepairTest):
    def test_repair_and_undo(self):
        b = self.start()
        old = copy.deepcopy(self.bad(description="From a video."))
        self.fake.add_food("marinara sauce")
        self.look(b)
        page = self.text(b)
        self.assertIn("Leave it empty to keep the title", page)
        self.assertIn("Substitute: marinara sauce, if you don't like basil", page)
        self.assertNotIn('name="key" value="title"', page)
        for box in re.findall(r"<input type=\"checkbox\"[^>]*>", page):
            self.assertIn("checked", box)
        question = self.ask(b, title=TITLE)
        self.assertIn(f"Repair {OLD_TITLE}?", question)
        now, after = question.split("After the repair")
        self.assertIn(OLD_TITLE, now)
        self.assertIn(TITLE, after)
        self.assertEqual(self.writes(), [])
        self.assertIn(f"{TITLE} is repaired", self.yes(b, question))
        new = self.live()
        self.assertEqual((new["name"], new["slug"]), (TITLE, slugify(TITLE)))
        for x in (*[i["note"] for i in new["recipeIngredient"]], *[s["text"] for s in new["recipeInstructions"]]):
            self.assertIn(x, after)  # written as shown
        self.assertEqual(new["recipeIngredient"][0]["note"], OLD_TITLE)
        self.assertEqual(new["recipeIngredient"][2]["substitutions"][0]["substituteFoodId"], self.fake.foods[0]["id"])
        self.assertGreater(len(new["recipeInstructions"]), 4)
        self.assertIn("make those before the recipe is finished", new["description"])
        linked = {x["referenceId"] for s in new["recipeInstructions"] for x in s["ingredientReferences"]}
        self.assertLessEqual({i["referenceId"] for i in old["recipeIngredient"]}, linked)
        self.assertEqual(len(self.writes()), 1)
        self.assertNotIn(self.path, self.text(b, PAGE))
        self.assertNotIn(self.path, self.look(b))
        # the old address still finds it, and Undo puts all of it back
        history = self.text(b, "/history")
        self.assertIn("bad import repaired", history.lower().replace("a bad", "bad"))
        change = re.search(r'name="id" value="([^"]*)"', history)[1]
        self.assertIn("description", b.post("/history", {"do": "ask", "id": change}).text)
        b.post("/history", {"do": "undo", "id": change})
        self.same(self.live(), old)
        self.assertIn(self.path, self.look(b))
        take_back_undo(self.client(), SnapshotStore(self.data), self.id)
        self.same(self.live(), new)
        undo(self.client(), SnapshotStore(self.data), old["slug"])
        self.same(self.live(), old)

    def test_only_what_is_ticked(self):
        b = self.start()
        old = copy.deepcopy(self.bad())
        self.look(b)
        question = self.ask(b, key=["split-line 5"], title="", make=[])
        self.assertIn("is repaired", self.yes(b, question))
        new = self.live()
        self.assertEqual([x["note"] for x in new["recipeIngredient"][4:]], ["Basil for garnish", "pine nuts for garnish", "chives for garnish"])
        self.assertEqual([x["originalText"] for x in new["recipeIngredient"][4:]], [LINES[4]] * 3)
        self.assertEqual((new["name"], new["description"], [s["text"] for s in new["recipeInstructions"]]),
                         (old["name"], old["description"], [s["text"] for s in old["recipeInstructions"]]))
        self.assertNotIn(self.path, self.look(b))  # what was not wanted is not asked again
        self.assertIn("This recipe was repaired", self.text(b))

    def test_what_can_not_be_chosen(self):
        b = self.start()
        self.bad()
        page = self.text(b)
        self.assertIn("Only together with change", page)
        every = self.form(page)["key"]
        for changes, words in (({"key": [k for k in every if k != "lost"], "title": TITLE}, "only works together with"), ({"key": ["split-step 9"]}, "different now"),
                               ({"key": [], "title": ""}, "Nothing was chosen"), ({"title": "!!"}, "can't be a title"), ({"title": "x" * 201}, "can't be a title")):
            with self.subTest(words):
                self.assertIn(words, self.ask(b, **changes))
        self.fake.add_recipe(TITLE, ["1 egg"])
        self.assertIn("another recipe in Mealie has this title", self.ask(b, title=TITLE))
        self.assertIn(f'value="{TITLE}"', self.ask(b, key=["split-line 5"], title=TITLE))  # what was typed stays
        self.assertEqual(self.writes(), [])

    def test_a_food_that_is_missing(self):
        b = self.start()
        self.bad()
        page = self.text(b)
        self.assertIn("Mealie does not have the food “marinara sauce” yet", page)
        self.assertEqual(self.form(page)["make"], [])
        key = re.search(r'name="make" value="([^"]*)"', page)[1]
        self.assertIn("you did not choose to add it", self.ask(b, key=[key]))
        question = self.ask(b, title="", make=[key])
        self.assertIn("Mealie also gets a new food: marinara sauce", question)
        self.assertEqual(self.writes(), [])
        self.fake.fail_next("POST", "/api/foods", 403)
        self.assertIn("does not let Companion", self.yes(b, question))
        self.assertEqual(self.fake.count("PATCH"), 0)
        self.assertIn("is repaired", self.yes(b, question))
        food, = self.fake.foods
        self.assertEqual((food["name"], self.live()["recipeIngredient"][2]["substitutions"][0]["substituteFoodId"]), ("marinara sauce", food["id"]))
        self.assertEqual(undo(self.client(), SnapshotStore(self.data), self.id).foods_left, ("marinara sauce",))

    def test_without_the_food_the_words_stay(self):
        b = self.start()
        self.bad()
        self.yes(b, self.ask(b, title=""))
        self.assertEqual(self.live()["recipeIngredient"][2]["note"], LINES[1])
        self.assertEqual(self.fake.foods, [])

    def test_a_blocked_food_and_a_mealie_without_substitutes(self):
        b = self.start()
        live = self.bad()
        with mock.patch("companion.known_foods.KnownFoods.is_blocked", return_value=True):
            page = self.text(b)
        self.assertIn("This can't be done now: you blocked", page)
        self.assertNotIn("substitute 2", page)
        for line in live["recipeIngredient"]:
            del line["substitutions"]
        self.assertNotIn("substitute", self.text(b))

    def test_changed_meanwhile(self):
        b = self.start()
        self.bad()
        question = self.ask(b, title=TITLE)
        self.edit(description="Someone else was here")
        self.refused(b, question, "different now from what you saw")
        question = self.ask(b, title=TITLE)
        self.refused(b, question.replace(f'name="title" value="{TITLE}"', 'name="title" value="Another"'), "different now from what you saw")
        make = re.search(r'name="make" value="([^"]*)"', self.text(b))[1]
        question = self.ask(b, title="", make=[make])
        self.fake.add_food("marinara sauce")
        self.refused(b, question, "different now from what you saw")
        question = self.ask(b, title=TITLE)
        save_changes(self.data, {"DRY_RUN": "true"})
        self.refused(b, question, "different now from what you saw")

    def test_edited_at_the_same_moment(self):
        b = self.start()
        self.bad()
        question = self.ask(b, title=TITLE)
        real = repair.apply_change
        with mock.patch.object(repair, "apply_change", side_effect=lambda *a, **k: (self.edit(description="Now"), real(*a, **k))[1]):
            self.assertIn("at the same moment", self.yes(b, question))
            make = re.search(r'name="make" value="([^"]*)"', self.text(b))[1]
            self.assertIn("The food marinara sauce was added to Mealie before that", self.yes(b, self.ask(b, make=[make])))
        self.assertEqual((self.live()["name"], self.fake.count("PATCH")), (OLD_TITLE, 0))

    def test_dry_run(self):
        for env, make in ({"DRY_RUN": "true"}, True), ({"DRY_RUN_PARTS": "steps"}, False):
            with self.subTest(env):
                b = self.start(**env)
                self.fake.recipes.clear()
                self.bad()
                key = re.search(r'name="make" value="([^"]*)"', self.text(b))[1]
                question = self.ask(b, title=TITLE, make=[key] if make else [])
                self.assertIn("The dry run is on, so this only shows", question)
                self.refused(b, question, "The dry run is on, so nothing was changed")
                self.assertEqual(self.fake.foods, [])
                self.assertEqual(SnapshotStore(self.data).history(self.id), [])

    def test_left_alone_narrowed_locked_and_stopped(self):
        b = self.start(LEAVE_ALONE_TAG="Mine")
        self.bad()
        question = self.ask(b, title=TITLE)
        tag = self.fake.add_tag("mine")
        self.live()["tags"] = [tag]  # Mealie may leave the time as it was
        self.refused(b, question, "leaves this recipe alone")
        self.assertIn("leaves this recipe alone", self.text(b))
        self.live()["tags"] = []
        for setting, value in ("ONLY_TAG", "Try"), ("ONLY_USERS", "00000000-0000-4000-8000-000000000000"):
            save_changes(self.data, {setting: value})
            self.refused(b, question, "only works on some recipes now")
            self.assertNotIn(self.path, self.look(b))
            save_changes(self.data, {setting: ""})
        self.live().update(userId="someone", settings={**self.live()["settings"], "locked": True})
        self.refused(b, question, "locked this recipe")
        self.live().update(userId=self.fake.user["id"])
        stop_writes(self.data, "a test", NOW)
        self.refused(b, question, "has stopped changing recipes")

    def test_a_wrong_save_stops_all_writing(self):
        b = self.start()
        old = copy.deepcopy(self.bad())
        question = self.ask(b, title="")
        self.fake.patch_mutator = lambda r: r.update(description="Something else")
        self.assertIn("Something went wrong", self.yes(b, question))
        self.assertTrue(writes_stopped(self.data))
        self.fake.patch_mutator = None
        undo(self.client(), SnapshotStore(self.data), self.id, force=True)
        self.same(self.live(), old)

    def test_double_click_form_token_and_another_mealie(self):
        b = self.start()
        self.bad()
        question = self.ask(b, title=TITLE)
        self.assertEqual(b.raw_post(self.path, {**self.hidden(question), "do": "yes"}).status_code, 400)
        self.assertEqual(self.writes(), [])
        with mock.patch.object(server, "confirm", return_value="Another Mealie"):
            self.refused(b, question, "Another Mealie")
        for _ in range(2):
            self.assertIn(f"{TITLE} is repaired", self.yes(b, question))
        self.assertEqual(self.fake.count("PATCH"), 1)

    def test_an_answer_that_got_lost_can_be_undone(self):
        b = self.start()
        old = copy.deepcopy(self.bad())
        question = self.ask(b, title="")
        real = MealieClient.patch_recipe

        def lost(client, slug, changes, **more):
            real(client, slug, changes)
            raise repair_page.HttpError("timeout", "no answer")
        with mock.patch.object(MealieClient, "patch_recipe", lost):
            self.yes(b, question)
        self.assertNotEqual(len(self.live()["recipeInstructions"]), 2)
        undo(self.client(), SnapshotStore(self.data), self.id)
        self.same(self.live(), old)

    def test_the_recipes_own_page_links_here(self):
        b = self.start()
        self.bad()
        own = f"/recipe/{self.id}"
        self.assertIn(self.path, self.text(b, own))
        self.yes(b, self.ask(b, title=TITLE))
        self.assertNotIn(self.path, self.text(b, own))

    def test_with_the_service_at_work_before_and_after(self):
        for first in (True, False):  # does the service get to the recipe before the repair, or after it?
            with self.subTest(first=first):
                self.fake.recipes.clear()
                b, clock = self.start(CREATE_FOODS="true", LINK_STEPS="true", MEASURE_STEPS="true", MEASURE_LINES="amount", STEP_TIMES="true"), Clock()
                comp = Companion(load_saved(self.data), self.client(), now=clock)

                def cycles():
                    for _ in range(4):
                        clock.advance(3601)
                        comp.cycle()
                comp.cycle()  # what comes after this one is new
                self.bad()
                if first:
                    cycles()
                    self.assertIn(MARKERS["parse"], self.live()["extras"])
                    self.assertNotIn(MARKERS["repair"], self.live()["extras"])
                    self.assertEqual((self.live()["name"], len(self.live()["recipeInstructions"])), (OLD_TITLE, 2))
                before = copy.deepcopy(self.live())
                self.assertIn("is repaired", self.yes(b, self.ask(b, title=TITLE)))
                repaired = copy.deepcopy(self.live())
                self.assertNotIn(MARKERS["parse"], repaired["extras"])  # the new lines are still to be read
                seen = len(self.fake.requests)
                cycles()
                self.assertTrue([r for r in self.fake.requests[seen:] if "/parser/ingredients" in r["path"] and "pine nuts" in str(r.get("body"))], first)
                new = self.live()
                self.assertIn(MARKERS["parse"], new["extras"])
                plain = lambda r: [re.sub(r"\s*\([^()]*\)", "", s["text"]) for s in r["recipeInstructions"]]  # noqa: E731
                self.assertEqual((plain(new), new["name"], new["description"]), (plain(repaired), TITLE, repaired["description"]))
                self.assertEqual([x["referenceId"] for x in new["recipeIngredient"]], [x["referenceId"] for x in repaired["recipeIngredient"]])
                self.assertNotRegex(" ".join(s["text"] for s in new["recipeInstructions"]), r"\([^()]*\)\s*\(")
                settled = copy.deepcopy(new)
                cycles()
                self.assertEqual(self.live(), settled)
                while self.live()["name"] != OLD_TITLE:
                    undo(comp.client, SnapshotStore(self.data), self.id)
                self.same(self.live(), before)

    def test_an_undone_reading_stays_undone(self):
        b = self.start()
        self.bad(extras={MARKERS["parse"]: "2026-12-30 undone"})
        self.look(b)
        self.assertIn("is repaired", self.yes(b, self.ask(b, title=TITLE)))
        self.assertEqual(self.live()["extras"][MARKERS["parse"]], "2026-12-30 undone")

    def test_the_question_says_that_a_copy_stays(self):
        b = self.start()
        self.bad()
        self.assertNotIn("has an Easy to follow copy", self.ask(b))
        easy.EasyStore(self.data).set_pair(self.id, {"copyId": "x", "copySlug": "x"})
        self.assertIn("has an Easy to follow copy. That one stays as it is", self.ask(b))

    def test_history_shows_the_description(self):
        b = self.start()
        self.bad()
        self.yes(b, self.ask(b, title=""))
        store = SnapshotStore(self.data)
        path, snap = store.history(self.id)[0]
        change = history_page.change_and_snapshot(self.data, f"{path.parent.name}/{path.name}")[0]
        self.assertEqual([p["name"] for p in history_page.before_after(change, snap)], ["Description", "Ingredients", "Steps"])


class CopyTests(test_easy.EasyTest):
    """With an Easy to follow copy beside it."""

    locals().update({n: None for n in dir(test_easy.EasyTest) if n.startswith("test_")})  # those run in test_easy

    def setUp(self):
        super().setUp()
        self.queue = test_easy_sync.easy_sync.SyncStore(self.data)

    pair_up, original, copied, texts, saved, set_step, set_flour, item, look, quiet = (
        getattr(test_easy_sync.SyncTest, n) for n in ("pair_up", "original", "copied", "texts", "saved", "set_step", "set_flour", "item", "look", "quiet"))

    def test_the_copy_stays_and_is_still_followed(self):
        comp = self.pair_up()
        store, copied = SnapshotStore(self.data), copy.deepcopy(self.copied())
        before = copy.deepcopy(self.original())
        recipe = comp.client.get_recipe(self.id)
        step = recipe["recipeInstructions"][1]
        a, _, z = step["text"].partition("then ")
        lines = [*recipe["recipeIngredient"], self.fake.text_line("parsley")]
        steps = [recipe["recipeInstructions"][0], {**step, "text": a}, {**{k: v for k, v in step.items() if k != "id"}, "text": "then " + z}, *recipe["recipeInstructions"][2:]]
        extras = {**recipe["extras"], MARKERS["repair"]: "1 change"}
        apply_change(comp.client, store, recipe, {"recipeIngredient": lines, "recipeInstructions": steps, "extras": extras}, feature="repair", now=self.clock)
        self.quiet(comp)
        self.assertEqual(self.copied(), copied)
        self.set_flour(self.original(), 3)
        self.assertIsNotNone(self.look(comp))  # a person's edit after it is still handed on
        self.set_flour(self.original(), 2)
        self.assertIsNone(self.look(comp))
        undo(comp.client, store, self.id, force=True, now=self.clock)
        self.assertEqual(self.texts(self.original()), self.texts(before))
        self.quiet(comp)
