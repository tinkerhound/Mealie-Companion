"""The page Repair an import: it lists, shows a recipe before and after, and writes just that after a yes. Nothing is repaired by itself."""

import copy
import html
import re
import time
import uuid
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


class EasyCopyTests(RepairTest):
    """The Easy to follow copy of a badly imported recipe is repaired with it, or later."""

    STEPS = ["Preheat oven to 375.", "Add the coconut milk, pesto, chicken broth and garlic to a deep dish.", "Stir together.", "Push the ravioli under the sauce.", "Bake for 25 minutes.",
             "Garnish with basil.", "Garnish with pine nuts and chives.", "Serve with asparagus and potatoes."]

    def pair(self, **more):
        """The recipe and its copy, as Companion and Mealie make one."""
        b = self.start()
        self.bad()
        live = self.live()
        self.other = copy.deepcopy(live)
        self.other.update(id="0c0c0c0c-0000-4000-8000-000000000001", slug=slugify(f"{OLD_TITLE} (Easy to follow)"), name=f"{OLD_TITLE} (Easy to follow)", extras={MARKERS["easy"]: self.id}, createdAt=self.fake.now())
        for x in self.other["recipeIngredient"]:
            x["referenceId"] = str(uuid.uuid4())
        a = [x["referenceId"] for x in self.other["recipeIngredient"]]
        self.other["recipeInstructions"] = [{"id": f"00000000-0000-4000-8000-00000000000{n}", "title": "", "summary": "", "text": t, "noteReferences": [], "durationSeconds": None,
                                             "ingredientReferences": [{"referenceId": r} for r in {1: a[:4], 5: a[4:], 6: a[4:]}.get(n, [])]} for n, t in enumerate(self.STEPS)]
        self.other.update(more)
        self.fake.recipes[self.other["slug"]] = self.other
        items = [{"from": 1 if n < 5 else 2, "kind": "", "text": t} for n, t in enumerate(self.STEPS)]
        easy.EasyStore(self.data).set_pair(self.id, {"copyId": self.other["id"], "copySlug": self.other["slug"], "at": NOW.isoformat(), "names": [OLD_TITLE, self.other["name"]],
                                                     "sync": test_easy_sync.easy_sync.first_baseline(self.live(), self.other, items)})
        self.fake.add_food("Marinara sauce")
        return b

    def copied(self):
        return next(r for r in self.fake.recipes.values() if r["id"] == self.other["id"])

    def edit_copy(self, **changes):
        self.copied().update(changes, updatedAt=self.fake.now())

    def form(self, page):
        return {**super().form(page), **({"copy": "yes"} if re.search(r'name="copy" value="yes" checked', page) else {})}

    def hidden(self, page):
        return {**super().hidden(page), **dict(re.findall(r'<input type="hidden" name="(copy|again)" value="([^"]*)"', page))}

    def again(self, b, **changes):
        r = b.post(self.path, {"key": [], "title": "", "again": "1", "copy": "yes", "do": "ask", **changes})
        self.assertEqual(r.status_code, 200)
        return html.unescape(r.text)

    def notes(self, recipe):
        return [x["note"] for x in recipe["recipeIngredient"]]

    def whole(self):
        """The copy has all of the repair, its own steps, and its links go to the right lines."""
        there, live = self.copied(), self.live()
        self.assertEqual(there["name"], f"{TITLE} (Easy to follow)")
        self.assertEqual((self.notes(there), there["description"]), (self.notes(live), live["description"]))
        self.assertEqual([x["substitutions"] for x in there["recipeIngredient"]], [x["substitutions"] for x in live["recipeIngredient"]])
        self.assertEqual([s["text"] for s in there["recipeInstructions"]], self.STEPS)
        at = {x["referenceId"]: x["note"] for x in there["recipeIngredient"]}
        self.assertEqual(len(at), 8)
        links = [[at[x["referenceId"]] for x in s["ingredientReferences"]] for s in there["recipeInstructions"]]
        self.assertEqual(links[1], self.notes(there)[1:5])
        self.assertEqual(links[5:7], [["Basil for garnish"], ["pine nuts for garnish", "chives for garnish"]])
        self.assertFalse({x["referenceId"] for x in live["recipeIngredient"]} & at.keys())
        self.assertEqual(there["extras"][MARKERS["easy"]], self.id)
        # the pair knows each line of the one in the other, and sees no change
        pair = easy.EasyStore(self.data).pair(self.id)
        for a, c in zip(live["recipeIngredient"], there["recipeIngredient"]):
            self.assertEqual(pair["sync"]["refs"].get(a["referenceId"], c["referenceId"] if a["note"] == OLD_TITLE else None), c["referenceId"])
        self.assertNotIn("mixed", pair["sync"])
        for side, r in (("original", live), ("copy", there)):
            self.assertEqual(test_easy_sync.easy_sync.differences(pair["sync"][side], test_easy_sync.easy_sync.snap(r)), [])

    def test_both_with_one_yes_and_each_its_undo(self):
        b = self.pair()
        before = copy.deepcopy((self.live(), self.copied()))
        question = self.ask(b, title=TITLE)
        self.assertIn("Its Easy to follow copy is repaired too", question)
        self.assertEqual(self.writes(), [])
        page = self.yes(b, question)
        self.assertIn("Its Easy to follow copy is repaired too, with an Undo of its own", page)
        patched = [path for m, path in self.writes() if m == "PATCH"]
        self.assertEqual(len(patched), 2)
        self.assertNotIn("easy-to-follow", patched[0])  # the original first
        self.whole()
        self.assertEqual(b.post(self.path, {**self.hidden(question), "do": "yes"}).status_code, 303)  # pressed twice
        self.assertEqual(len([1 for m, _ in self.writes() if m == "PATCH"]), 2)
        self.assertNotIn("error", re.findall(r'class="(error|good)"', self.text(b, PAGE)))
        # one undone: the other stays, and that is said
        for rid, said in ((self.id, "Its Easy to follow copy is still repaired"), (self.other["id"], None)):
            [(path, _)] = [(p, s) for p, s in SnapshotStore(self.data).history(rid) if s["feature"] == "repair"]
            b.post("/history", {"do": "undo", "id": f"{rid}/{path.name}"})
            page = self.text(b, "/history")
            self.assertEqual("is still repaired" in page, said is not None)
            if said:
                self.assertIn(said, page)
                self.assertIn("/history?find=", page)
                self.assertEqual(self.copied()["name"], f"{TITLE} (Easy to follow)")
        self.same(self.live(), before[0])
        self.same(self.copied(), before[1])

    def test_undo_of_the_copy_only_and_again(self):
        b = self.pair()
        self.yes(b, self.ask(b, title=TITLE))
        [(path, _)] = SnapshotStore(self.data).history(self.other["id"])
        b.post("/history", {"do": "undo", "id": f"{self.other['id']}/{path.name}"})
        self.assertIn("The original recipe is still repaired", self.text(b, "/history"))
        self.assertIn("copy does not have all of that repair yet", self.text(b))
        self.yes(b, self.again(b))
        self.whole()

    def test_without_the_tick_the_copy_stays_and_can_follow_later(self):
        b = self.pair()
        before = copy.deepcopy(self.copied())
        question = self.ask(b, title=TITLE, copy="")
        self.assertIn("That one stays as it is", question)
        self.yes(b, question)
        self.assertEqual(self.copied(), before)
        page = self.text(b)
        self.assertIn("Run again", page)
        self.assertIn(self.path, self.text(b, f"{PAGE}?kind=repaired"))
        page = self.text(b, f"{self.path}?again=1")
        self.assertIn("Nothing is left to repair in the recipe itself", page)
        live = copy.deepcopy(self.live())
        self.assertIn("is repaired", self.yes(b, self.again(b)))
        self.whole()
        self.assertEqual(self.live(), live)
        self.assertIn("There is nothing left to repair", self.text(b, f"{self.path}?again=1"))
        self.assertIn("so there is nothing to repair", self.again(b))

    def test_in_two_goes(self):
        """First a part for both, then what was left out: nothing twice."""
        b = self.pair()
        self.yes(b, self.ask(b, title="", key=["lost"], make=[]))
        self.assertEqual(self.notes(self.copied()), [OLD_TITLE, *LINES])
        self.assertEqual(self.notes(self.live()), [OLD_TITLE, *LINES])
        self.assertEqual(b.get(self.path).status_code, 200)
        page = self.text(b, f"{self.path}?again=1")
        self.assertIn("Below is what was left out then", page)
        form = self.form(page)
        r = b.post(self.path, {**form, "title": TITLE, "again": "1", "do": "ask"})
        self.assertIn("is repaired", self.yes(b, html.unescape(r.text)))
        self.assertEqual(self.live()["name"], TITLE)
        self.whole()

    def test_what_a_person_changed_in_the_copy_is_only_told(self):
        for what in ("amount", "line", "title", "description"):
            with self.subTest(what):
                self.fake.recipes.clear()
                b = self.pair()
                if what == "amount":
                    lines = copy.deepcopy(self.copied()["recipeIngredient"])
                    lines[2].update(note="1 cup chicken broth", display="1 cup chicken broth")
                    self.edit_copy(recipeIngredient=lines)
                elif what == "line":
                    self.edit_copy(recipeIngredient=[*self.copied()["recipeIngredient"], {**self.fake.text_line("parsley")}])
                elif what == "title":
                    self.edit_copy(name="Ravioli, the easy way")
                else:
                    self.edit_copy(description="My own words")
                before = copy.deepcopy(self.copied())
                question = self.ask(b, title=TITLE)
                self.assertIn("To change in the copy yourself", question)
                self.assertIn("Open the copy in Mealie", question)
                self.yes(b, question)
                now = self.copied()
                mine = {"amount": "recipeIngredient", "line": "recipeIngredient", "title": "name", "description": "description"}[what]
                self.assertEqual(now[mine], before[mine])
                self.assertEqual([s["text"] for s in now["recipeInstructions"]], self.STEPS)
                self.assertEqual(now["name"] == before["name"], what == "title")  # the rest is repaired
                self.assertEqual(self.live()["name"], TITLE)

    def test_the_copy_is_edited_after_the_question(self):
        b = self.pair()
        question = self.ask(b, title=TITLE)
        self.edit_copy(description="New words")
        self.refused(b, question, "different")

    def test_saving_the_copy_fails(self):
        b = self.pair()
        before = copy.deepcopy(self.copied())
        question = self.ask(b, title=TITLE)
        real = repair_page.repair_copy.apply_change
        with mock.patch.object(repair_page.repair_copy, "apply_change", side_effect=repair_page.HttpError(repair_page.NETWORK, "no answer")):
            page = self.yes(b, question)
        self.assertIn("is repaired", page)
        self.assertIn("Easy to follow copy could not be repaired", page)
        self.assertIn(f"{self.path}?again=1", page)
        self.assertEqual((self.live()["name"], self.copied()), (TITLE, before))
        self.assertIs(repair_page.repair_copy.apply_change, real)
        self.yes(b, self.again(b))
        self.whole()

    def test_dry_run_writes_neither(self):
        b = self.pair()
        save_changes(self.data, {"DRY_RUN": "true"})
        before = copy.deepcopy(self.fake.recipes)
        self.assertIn("dry run is on", self.yes(b, self.ask(b, title=TITLE)))
        self.assertEqual((self.fake.recipes, [w for w in self.writes() if w[0] == "PATCH"]), (before, []))

    def test_left_alone_locked_or_deleted(self):
        b = self.pair()
        self.edit_copy(tags=[self.fake.add_tag("Mine")])
        save_changes(self.data, {"LEAVE_ALONE_TAG": "Mine"})
        before = copy.deepcopy(self.copied())
        page = self.text(b)
        self.assertIn("That one stays as it is: it has the tag", page)
        question = self.ask(b, title=TITLE, copy="yes")
        self.assertIn("Companion does not change", question)
        self.assertIn("A new ingredient line: " + OLD_TITLE, question)
        self.yes(b, question)
        self.assertEqual(self.copied(), before)
        self.fake.recipes.pop(self.copied()["slug"])
        self.assertNotIn("Easy to follow copy", self.text(b, f"{self.path}?again=1"))

    def test_a_copy_made_after_the_repair_has_it_already(self):
        b = self.start()
        self.bad()
        self.fake.add_food("Marinara sauce")
        self.yes(b, self.ask(b, title=TITLE))
        there = copy.deepcopy(self.live())
        there.update(id="0c0c0c0c-0000-4000-8000-000000000002", slug="late", name=f"{TITLE} (Easy to follow)", createdAt="2099-01-01T00:00:00Z")
        self.fake.recipes["late"] = there
        easy.EasyStore(self.data).set_pair(self.id, {"copyId": there["id"], "copySlug": "late"})
        self.assertIn("There is nothing left to repair", self.text(b, f"{self.path}?again=1"))

    def test_later_edits_are_still_handed_on(self):
        b = self.pair()
        self.yes(b, self.ask(b, title=TITLE))
        sync, store = test_easy_sync.easy_sync, easy.EasyStore(self.data)
        queue = sync.SyncStore(self.data)
        look = lambda: sync.look(store, queue, self.client().get_recipe(self.id), self.client().get_recipe(self.other["id"]), ai=None, style="standard")  # noqa: E731
        self.assertEqual(look(), [])
        lines = copy.deepcopy(self.live()["recipeIngredient"])
        lines[6].update(note="almonds for garnish", display="almonds for garnish")  # one of the new lines
        self.edit(recipeIngredient=lines)
        [item] = look()
        self.assertEqual(sync.ready_ways(item), ["to-copy"])
        sync.approve(self.client(), SnapshotStore(self.data), store, queue, item["key"])
        self.assertEqual(self.notes(self.copied()), self.notes(self.live()))

    def test_only_the_original_undone_and_repaired_again(self):
        """The copy has it all: nothing to tell, and the pair knows the new lines of the original."""
        b = self.pair()
        self.yes(b, self.ask(b, title=TITLE))
        there = copy.deepcopy(self.copied())
        undo(self.client(), SnapshotStore(self.data), self.id)
        question = self.ask(b, title=TITLE)
        self.assertNotIn("To change in the copy yourself", question)
        self.yes(b, question)
        self.assertEqual(self.copied(), there)
        self.whole()

    def test_the_original_was_changed_and_not_the_copy(self):
        b = self.pair()
        self.edit(recipeIngredient=[*self.live()["recipeIngredient"], self.fake.text_line("parsley")])
        question = self.ask(b, title=TITLE)
        self.assertIn("the copy and the original were not the same before the repair", question)
        self.assertNotIn("Someone changed", question)

    def test_a_step_that_names_none_of_the_split_foods_keeps_them_all(self):
        b = self.pair()
        steps = copy.deepcopy(self.copied()["recipeInstructions"])
        steps[5]["text"], steps[6]["text"] = "Toast the pine nuts.", "Scatter the garnishes over the top."
        self.edit_copy(recipeInstructions=steps)
        self.yes(b, self.ask(b, title=TITLE))
        at = {x["referenceId"]: x["note"].split(" for")[0] for x in self.copied()["recipeIngredient"]}
        links = [[at[x["referenceId"]] for x in s["ingredientReferences"]] for s in self.copied()["recipeInstructions"]]
        self.assertIn("pine nuts", links[5])
        self.assertEqual(links[6], ["Basil", "pine nuts", "chives"])
