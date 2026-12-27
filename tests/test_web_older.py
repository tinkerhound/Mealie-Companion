"""Older recipes from the page, 10 at a time: on the Dry run list, or really changed after a question."""

import dataclasses
import html
import json
import re
import time
import unittest
from datetime import datetime, timezone
from unittest import mock

from companion import ai_foods
from companion.as_is import AsIsStore
from companion.config import load_saved, save_changes
from companion.health import HARD
from companion.loop import Companion
from companion.people import APPROVE, NO_ACCESS, PERMISSIONS, SEE, person_mark
from companion.preview import PreviewStore
from companion.state import stop_writes, write_lock, writes_stopped
from companion.store import SnapshotStore, read_json, write_json
from companion.web import older_page
from companion.writer import MARKERS, VerifyError
from tests.fake_ai import FakeAI
from tests.test_loop import Recorder
from tests.test_web import NOW, WebTest

MARK, MEASURED = MARKERS["parse"], MARKERS["measure"]


class OlderTests(WebTest):
    def start(self, older=1, new=0, **env):
        """``older`` recipes from before the first check, ``new`` ones after it."""
        self.connected(**{"DRY_RUN": "true", "SETTLE_SECONDS": "0", **env})
        self.fake.add_unit("cup", "cups", standard=(1, "cup"))
        self.fake.add_food("flour")
        self.old = [self.recipe(f"Old {n + 1}") for n in range(older)]
        self.loop = self.service()
        self.loop.cycle()
        self.new = [self.recipe(f"New {n + 1}") for n in range(new)]
        if new:
            self.loop.cycle()
        return self.signed_in()

    def service(self):
        config = load_saved(self.data)
        return Companion(config, self.page._client(self.fake.url, config.token), notifier=Recorder(), now=lambda: NOW)

    def recipe(self, name, lines=("2 cups flour",), **more):
        return self.fake.add_recipe(name, list(lines), steps=["Mix."], **more)["slug"]

    def live(self, slug):
        return self.fake.recipes[slug]

    def marked(self, *slugs):
        return [MARK in (self.live(s).get("extras") or {}) for s in slugs]

    def finish(self):
        for _ in range(500):
            if not self.page.jobs.busy():
                return
            time.sleep(0.02)
        self.fail("the job did not end")

    def text(self, b, path="/older-recipes"):
        return html.unescape(b.get(path).text)

    def press(self, b, do, **data):
        r = b.post("/older-recipes", {"do": do, **data})
        self.assertEqual(r.status_code, 303)
        self.finish()
        return self.text(b)

    def seen(self, page):
        return re.search(r'name="seen" value="(\w+)"', page)[1]

    def do_next(self, b):
        """Both steps: the question and yes."""
        return self.press(b, "change", seen=self.seen(self.press(b, "look")))

    def previews(self):
        return {e["slug"]: e for e in PreviewStore(self.data).all()}

    # --- the dry run is on ---

    def test_a_dry_run_only_fills_the_list(self):
        b = self.start(older=12, new=1)
        self.assertIn('href="/older-recipes"', b.get("/").text)
        self.assertIn('href="/older-recipes"', b.get("/dry-run").text)
        self.assertIn("Count them", self.text(b))
        self.assertIn("12 recipes left", self.text(b, "/older-recipes?count=1"))
        before = json.dumps(self.fake.recipes)
        page = self.press(b, "look")
        self.assertIn("10 recipes added to the Dry run list. Nothing is changed in Mealie.", page)
        self.assertIn("2 recipes left", page)
        self.assertIn("2 recipes added", self.press(b, "look"))
        self.assertEqual(set(self.previews()), {*self.old, *self.new})
        self.assertEqual((json.dumps(self.fake.recipes), self.fake.count("PATCH")), (before, 0))
        self.assertEqual(SnapshotStore(self.data).size(), 0)
        page = self.text(b)
        self.assertIn("No older recipe is left that is not on the Dry run list", page)
        self.assertNotIn('href="/older-recipes"', b.get("/").text)  # Home does not keep asking

    def test_a_food_chosen_by_the_ai(self):
        """AI_FOODS, through the page: the dry run shows it and does not ask again; without a dry run it is written."""
        ai_foods._silent.clear()
        reply = json.dumps({"lines": [{"line": 1, "is": "lavender", "same": True, "food": 1, "sure": True}]})
        with FakeAI() as ai:
            b = self.start(older=1, AI_FOODS="true", AI_BASE_URL=ai.url, AI_MODEL="fake-model")
            self.fake.add_food("lavender")
            slug = self.old[0]
            self.live(slug)["recipeIngredient"][0]["note"] = "1 cup dry lavender buds"
            ai.replies = [reply] * 2
            self.press(b, "look")
            self.assertIn("food chosen by the AI", self.previews()[slug]["lines"][0]["result"])
            self.assertEqual((self.live(slug)["recipeIngredient"][0]["food"], len(ai.requests)), (None, 1))
            PreviewStore(self.data).clear()
            save_changes(self.data, {"DRY_RUN": "false"})
            self.do_next(b)
            line = self.live(slug)["recipeIngredient"][0]
            self.assertEqual((line["food"]["name"], line["note"], len(ai.requests)), ("lavender", "dry, buds", 2))

    def test_the_service_keeps_them_and_does_not_do_them(self):
        b = self.start(older=2, new=1)
        self.press(b, "look")
        self.loop.cycle(), self.service().cycle()  # also after a restart
        self.assertEqual(set(self.previews()), {*self.old, *self.new})
        page = self.text(b, "/dry-run")
        for words in ("1 recipe would change.", "2 older recipes are on this list because someone asked"):
            self.assertIn(words, page)
        self.assertIn("Companion would change 1 recipe:", b.get("/").text)
        settings = b.get("/settings/running").text
        asked = html.unescape(b.post("/settings/running", {"seen": re.search(r'name="seen" value="([^"]+)"', settings)[1], "POLL_SECONDS": "120"},
                                     page="/settings/running").text)
        self.assertIn("it starts with 1 recipe: New 1.", asked)
        self.assertIn("The older recipes on the Dry run list (2) are not changed by this", asked)
        previews = PreviewStore(self.data)
        for entry in [e for e in previews.all() if not e.get("older")]:  # only older ones left: they are still examples
            previews.remove(entry["recipeId"])
        settings = b.get("/settings/running").text
        asked = html.unescape(b.post("/settings/running", {"seen": re.search(r'name="seen" value="([^"]+)"', settings)[1], "POLL_SECONDS": "120"},
                                     page="/settings/running").text)
        self.assertIn("You can see examples of changes on the", asked)
        self.assertNotIn("you have not seen an example", asked)
        self.loop.cycle()
        save_changes(self.data, {"DRY_RUN": "false"})
        self.service().cycle()
        self.assertEqual(self.marked(*self.old, *self.new), [False, False, True])
        self.assertEqual(self.previews(), {})

    def test_counted_right_after_include_older_recipes_goes_off(self):
        b = self.start(older=3, BACKFILL="true")
        self.assertEqual(set(self.previews()), set(self.old))
        save_changes(self.data, {"BACKFILL": "false"})
        self.assertIn("3 recipes left", self.text(b, "/older-recipes?count=1"))  # before the next check takes them off
        self.press(b, "look")
        self.service().cycle()
        self.assertEqual({s for s, e in self.previews().items() if e.get("older")}, set(self.old))

    def test_an_older_one_on_the_list_can_be_done_for_real(self):
        b = self.start(older=2, MEASURE_LINES="amount", MEASURE_LINES_ALWAYS="true")
        done = self.old[0]
        self.live(done)["extras"] = {MARK: "v1 1/1 2026-12-01"}  # its ingredients were done before: only measurements
        self.live(done)["recipeIngredient"][0].update(quantity=2, unit=self.fake.units[0], food=self.fake.foods[0], note="")
        self.press(b, "look")
        self.assertEqual({s: e["of"] for s, e in self.previews().items()}, {self.old[0]: 0, self.old[1]: 1})
        for slug in self.old:
            page = self.text(b, "/dry-run")
            which = next({"id": i, "seen": s} for i, s in re.findall(
                r'name="id" value="([^"]+)"><input type="hidden" name="seen" value="([^"]+)"', page) if i == self.live(slug)["id"])
            b.post("/dry-run", {"do": "real", **which})
            self.assertIn("is changed in Mealie now", self.text(b, "/dry-run"))
            self.assertEqual(self.live(slug)["recipeIngredient"][0]["note"], "(480 ml)")
        self.assertEqual(self.previews(), {})
        self.assertIn("added", self.press(b, "look"))  # and they are not found again
        self.assertEqual(self.previews(), {})

    def test_an_edited_or_deleted_one_leaves_the_list_and_is_found_again(self):
        b = self.start(older=3)
        self.press(b, "look")
        old = self.previews()
        self.loop.client.patch_recipe(self.old[0], {"description": "edited"})
        self.fake.recipes.pop(self.old[1])
        page = self.press(b, "look")
        self.assertIn("1 recipe added", page)
        self.assertEqual(set(self.previews()), {self.old[0], self.old[2]})
        self.assertNotEqual(self.previews()[self.old[0]]["updatedAt"], old[self.old[0]]["updatedAt"])

    def test_a_full_list_pushes_no_new_recipe_off(self):
        b = self.start(older=3, new=1)
        with mock.patch("companion.web.older_page.MAX_RECIPES", 2):
            self.assertIn("1 recipe added", self.press(b, "look"))
            self.assertIn("The Dry run list is full", self.press(b, "look"))
        self.assertIn(self.new[0], self.previews())

    # --- the dry run is off ---

    def test_a_question_with_the_names_and_then_the_same_as_the_service(self):
        b = self.start(older=11, new=1, DRY_RUN="false", MEASURE_LINES="amount", MEASURE_LINES_ALWAYS="true")
        self.loop.cycle()
        page = self.press(b, "look")
        self.assertIn("Change these 10 recipes?", page)
        self.assertIn("Back up Mealie now", page)
        self.assertEqual([f"<li>Old {n}</li>" in page for n in (1, 10, 11)], [True, True, False])
        self.assertEqual(self.marked(*self.old), [False] * 11)
        page = self.press(b, "change", seen=self.seen(page))
        self.assertIn("10 recipes are changed in Mealie now.", page)
        self.assertIn("1 recipe left", page)
        self.assertEqual(self.marked(*self.old), [True] * 10 + [False])

        def shape(slug):
            r = self.live(slug)
            return [(x["quantity"], (x["unit"] or {}).get("name"), (x["food"] or {}).get("name"), x["note"]) for x in r["recipeIngredient"]], sorted(r["extras"])
        self.assertEqual(shape(self.old[0]), shape(self.new[0]))
        self.assertEqual(shape(self.old[0]), ([(2, "cup", "flour", "(480 ml)")], sorted([MARK, MEASURED])))
        self.assertIn("1 recipe is changed", self.do_next(b))
        self.assertIn("No older recipe is left.", self.text(b))

    def test_history_says_who_and_undo_works(self):
        b = self.start(older=2, DRY_RUN="false")
        before = self.live(self.old[0])["recipeIngredient"]
        before = json.dumps([(x["quantity"], x["note"]) for x in before])
        self.do_next(b)
        page = self.text(b, "/history")
        self.assertIn("Alex", page)
        for name in ("Old 1", "Old 2"):
            self.assertIn(name, page)
        from companion.writer import undo
        for slug in self.old:
            undo(self.loop.client, SnapshotStore(self.data), slug)
        self.assertEqual(json.dumps([(x["quantity"], x["note"]) for x in self.live(self.old[0])["recipeIngredient"]]), before)
        self.assertIn("no older recipe with something to do", self.press(b, "look"))  # undone is a choice: not again

    def test_only_what_the_question_showed(self):
        b = self.start(older=2, DRY_RUN="false")
        page = self.press(b, "look")
        self.assertIn("not the question you saw", self.press(b, "change", seen="x"))
        self.loop.client.patch_recipe(self.old[0], {"description": "edited"})
        page = self.press(b, "change", seen=self.seen(page))
        self.assertIn("Old 1: not changed, because someone edited it in the meantime.", page)
        self.assertEqual(self.marked(*self.old), [False, True])
        page = self.press(b, "look")
        save_changes(self.data, {"RANGES": "low"})
        self.assertNotIn("Change this recipe?", self.text(b))
        self.assertIn("not the question you saw", self.press(b, "change", seen=self.seen(page)))
        self.assertEqual(self.marked(*self.old), [False, True])

    def test_which_ones_to_check(self):
        b = self.start(older=2, DRY_RUN="false")
        self.live(self.old[1])["recipeIngredient"].append(self.fake.text_line("a bit of love"))
        self.assertIn("With the tag “Needs review”, to check: Old 2.", self.do_next(b))

    def test_cancel(self):
        b = self.start(DRY_RUN="false")
        self.press(b, "look")
        self.assertNotIn("Change this recipe?", self.press(b, "cancel"))
        self.assertEqual(self.marked(*self.old), [False])

    def test_the_backup_starts_nothing(self):
        b = self.start(DRY_RUN="false")
        self.fake.user["admin"] = True
        self.press(b, "look")
        b.post("/older-recipes", {"backup": "now", "do": "change", "seen": self.seen(self.text(b))})
        for _ in range(200):
            if not self.page.backup_jobs.busy():
                break
            time.sleep(0.02)
        page = self.text(b)
        self.assertIn("made one in the last 24 hours", page)
        self.assertIn("Change this recipe?", page)
        self.assertEqual((len(self.fake.backups), self.marked(*self.old)), (1, [False]))

    # --- what is left out ---

    def test_left_alone_done_locked_and_nothing_to_do(self):
        b = self.start(older=1, DRY_RUN="false", LEAVE_ALONE_TAG="Hands off")
        tag = self.fake.add_tag("Hands off")
        names = {n: self.recipe(n, **more) for n, more in {
            "Alone": {}, "Done": {"extras": {MARK: "v1 1/1"}}, "Locked": {"owner": "someone", "locked": True}, "Empty": {"lines": ()}}.items()}
        self.live(names["Alone"])["tags"] = [tag]
        self.last = self.recipe("Good")
        state = read_json(self.data / "state.json")
        write_json(self.data / "state.json", {**state, "cutoff": self.live(self.last)["createdAt"].rstrip("Z")})
        page = self.press(b, "look")
        self.assertIn("Change these 2 recipes?", page)
        self.assertIn("Locked: locked by its owner", page)
        self.press(b, "change", seen=self.seen(page))
        self.assertEqual(self.marked(self.old[0], self.last, names["Alone"], names["Locked"], names["Empty"]), [True, True, False, False, False])
        self.assertEqual(self.fake.count("PATCH"), 2)
        self.assertIn("1 recipe left", self.text(b))  # the locked one: it is tried again, after all others
        reads = self.fake.count("GET", f"/api/recipes/{self.live(names['Done'])['id']}")
        self.press(b, "look")
        self.assertEqual(self.fake.count("GET", f"/api/recipes/{self.live(names['Done'])['id']}"), reads)  # known now

    def test_only_tag(self):
        b = self.start(older=2, DRY_RUN="false", ONLY_TAG="Try this")
        self.live(self.old[1])["tags"] = [self.fake.add_tag("Try this")]
        self.assertIn("Only recipes with the tag “Try this”", self.text(b, "/"))
        page = self.press(b, "look")
        self.assertIn("Change this recipe?", page)
        self.press(b, "change", seen=self.seen(page))
        self.assertEqual(self.marked(*self.old), [False, True])

    def test_only_users(self):
        b = self.start(older=3, DRY_RUN="false")
        robin = self.fake.add_person("wren", "pw")["id"]
        for slug in self.old[1:]:
            self.live(slug)["userId"] = robin
        self.page.save_settings({"ONLY_USERS": robin}, self.page.mark())
        page = self.press(b, "look")
        self.assertIn("2 recipes", page)
        self.live(self.old[2])["userId"] = self.fake.user["id"]  # after the question
        page = self.press(b, "change", seen=self.seen(page))
        self.assertIn("nobody you chose", page)
        self.assertEqual(self.marked(*self.old), [False, True, False])

    def test_left_as_it_is(self):
        b = self.start(older=3, DRY_RUN="false")
        left = AsIsStore(self.data)
        left.leave(self.live(self.old[0]), NOW)
        page = self.press(b, "look")
        self.assertNotIn("Old 1", page)
        left.leave(self.live(self.old[1]), NOW)  # after the question
        page = self.press(b, "change", seen=self.seen(page))
        self.assertIn("Old 2: not changed, because someone chose “Leave as is” for it.", page)
        self.assertEqual(self.marked(*self.old), [False, False, True])
        for slug in self.old[:2]:
            left.ask_again(self.live(slug)["id"])
        self.do_next(b)
        self.assertEqual(self.marked(*self.old), [True, True, True])

    def test_other_settings_look_at_the_done_ones_again(self):
        b = self.start(older=1, DRY_RUN="false")
        self.do_next(b)
        self.assertIn("no older recipe with something to do", self.press(b, "look"))
        save_changes(self.data, {"MEASURE_LINES": "amount", "MEASURE_LINES_ALWAYS": "true"})
        self.assertIn("1 recipe is changed", self.do_next(b))
        self.assertEqual(self.live(self.old[0])["recipeIngredient"][0]["note"], "(480 ml)")

    def test_just_edited_is_not_done_yet(self):
        b = self.start(older=1, DRY_RUN="false", SETTLE_SECONDS="120")
        saved = datetime.fromisoformat(self.live(self.old[0])["updatedAt"].replace("Z", "+00:00"))
        with mock.patch.object(self.page, "now", lambda: saved):
            self.assertIn("someone edited it a moment ago", self.press(b, "look"))
        self.assertIn("Change this recipe?", self.press(b, "look"))

    def test_measurements_wait_for_new_steps(self):
        b = self.start(older=1, DRY_RUN="false", MEASURE_LINES="amount", MEASURE_LINES_ALWAYS="true")
        with mock.patch("companion.web.older_page.steps_wait", return_value=True):
            page = self.do_next(b)
            self.assertIn("its other measurements wait until you have said yes or no to its new steps", page)
            self.assertEqual(self.marked(*self.old), [True])
            self.assertNotIn(MEASURED, self.live(self.old[0])["extras"])
            self.assertIn("no older recipe with something to do", self.press(b, "look"))
        self.assertIn("1 recipe is changed", self.do_next(b))
        self.assertIn(MEASURED, self.live(self.old[0])["extras"])

    # --- when something is wrong ---

    def test_a_wrong_result_stops_everything(self):
        b = self.start(older=3, DRY_RUN="false")
        self.fake.patch_mutator = lambda r: r["recipeIngredient"][0].update(quantity=99) if r["slug"] == self.old[1] else None
        page = self.do_next(b)
        self.assertIn("1 recipe is changed in Mealie now. It stopped at Old 2: Something went wrong", page)
        self.assertTrue(writes_stopped(self.data))
        self.assertEqual(self.marked(self.old[2]), [False])
        page = self.press(b, "look")
        self.assertIn("stopped changing recipes", self.press(b, "change", seen=self.seen(page)))
        self.assertEqual(self.marked(self.old[2]), [False])

    def test_changed_is_said_when_the_measurements_went_wrong(self):
        for trouble in ("wrong result", "network"):
            with self.subTest(trouble):
                self.setUp()
                b = self.start(older=2, DRY_RUN="false", CREATE_FOODS="true", MEASURE_LINES="amount", MEASURE_LINES_ALWAYS="true")
                self.live(self.old[0])["recipeIngredient"].append(self.fake.text_line("1 cup zorbles"))
                if trouble == "network":
                    fault = mock.patch("companion.web.older_page.measure_feature.write", side_effect=older_page.HttpError("network", "gone"))
                    fault.start(), self.addCleanup(fault.stop)
                else:
                    self.fake.patch_mutator = lambda r: r["recipeIngredient"][0].update(quantity=99) if MEASURED in r["extras"] else None
                page = self.do_next(b)
                self.assertIn("1 recipe is changed in Mealie now. It stopped at Old 1:", page)
                self.assertNotIn("?.", page)
                self.assertIn("Changed: Old 1.", page)
                self.assertIn("Old 1: its ingredients are done, but adding the other measurements did not work.", page)
                self.assertIn("Old 1: new foods in Mealie: zorbles.", page)
                self.assertEqual(self.marked(*self.old), [True, False])
                self.doCleanups()

    def test_stop_before_anything_is_found(self):
        for dry in ("false", "true"):
            self.setUp()
            b, real = self.start(older=2, DRY_RUN=dry), older_page._next

            def stopped(config, client, job, *more):
                job.about["stop"] = True
                return real(config, client, job, *more)
            with mock.patch("companion.web.older_page._next", side_effect=stopped):
                page = self.press(b, "look")
            self.assertIn("Stopped, as you asked.", page)
            self.assertNotIn("no older recipe with something to do", page)
            self.doCleanups()

    def test_the_words_when_older_ones_are_included_after_all(self):
        """The service then does what is on the list, also what was put there as older."""
        b = self.start(older=2, new=1, MEASURE_LINES="amount", MEASURE_LINES_ALWAYS="true")
        self.live(self.old[0])["extras"] = {MARK: "v1 1/1"}
        self.live(self.old[0])["recipeIngredient"][0].update(quantity=2, unit=self.fake.units[0], food=self.fake.foods[0], note="")
        self.press(b, "look")
        for backfill, count in (("true", 3), ("false", 1), ("true", 3)):
            save_changes(self.data, {"BACKFILL": backfill})
            for cycle in (False, True) if backfill == "true" else (True,):  # right away, and when the service has seen it
                if cycle:
                    self.loop = self.service()
                    self.loop.cycle(), self.loop.cycle()
                    if backfill == "false":
                        self.press(b, "look")
                page, on = self.text(b, "/dry-run"), backfill == "true"
                self.assertIn(f"{count} recipe{'s' if count > 1 else ''} would change.", page)
                self.assertEqual(["because someone asked" in page, ">Older</span>" in page, "are not on this list by themselves" in page], [not on] * 3)
                self.assertIn(f"Companion would change {count} recipe", b.get("/").text)
                settings = b.get("/settings/running").text
                asked = html.unescape(b.post("/settings/running", {"seen": re.search(r'name="seen" value="([^"]+)"', settings)[1], "POLL_SECONDS": "120"},
                                             page="/settings/running").text)
                self.assertIn(f"it starts with {count} recipe", asked)
                self.assertEqual("are not changed by this" in asked, not on)
        save_changes(self.data, {"DRY_RUN": "false"})
        self.loop = self.service()
        self.loop.cycle(), self.loop.cycle()
        self.assertEqual([self.live(s)["recipeIngredient"][0]["note"] for s in (*self.old, *self.new)], ["(480 ml)"] * 3)

    def test_an_edited_one_leaves_the_list_of_the_service_too(self):
        b = self.start(older=1, MEASURE_LINES="amount", MEASURE_LINES_ALWAYS="true")
        self.live(self.old[0])["extras"] = {MARK: "v1 1/1"}
        self.live(self.old[0])["recipeIngredient"][0].update(quantity=2, unit=self.fake.units[0], food=self.fake.foods[0], note="")
        self.press(b, "look")
        save_changes(self.data, {"BACKFILL": "true"})
        self.loop.client.patch_recipe(self.old[0], {"extras": {MARK: "v1 1/1", MEASURED: "v1 undone"}})
        self.service().cycle()
        self.assertEqual(self.previews(), {})

    def test_not_while_something_else_is_wrong(self):
        b = self.start(DRY_RUN="false")
        page = self.press(b, "look")
        status = read_json(self.data / "status.json")
        write_json(self.data / "status.json", {**status, "problems": [{"code": "self_test", "level": HARD, "message": "Self-test failed"}]})
        self.assertIn("Self-test failed", self.press(b, "change", seen=self.seen(page)))
        write_json(self.data / "status.json", status)
        page = self.press(b, "look")
        with write_lock(self.data), mock.patch("companion.web.waiting_page.LOCK_WAIT", 0):
            r = b.post("/older-recipes", {"do": "change", "seen": self.seen(page)})
            self.finish()
        self.assertIn("busy with another recipe", self.text(b))
        self.assertEqual(self.marked(*self.old), [False])

    def test_mealie_refuses_one_or_goes_away(self):
        b = self.start(older=3, DRY_RUN="false")
        self.fake.fail_next("PATCH", f"/api/recipes/{self.old[0]}", 403)
        page = self.do_next(b)
        self.assertIn("Old 1: not changed, because Mealie did not take the change.", page)
        self.assertEqual(self.marked(*self.old), [False, True, True])
        page = self.press(b, "look")  # the one that did not work comes last, and again
        with mock.patch("companion.web.older_page.process_recipe", side_effect=older_page.HttpError("network", "gone")):
            self.assertIn("It stopped at Old 1: Companion can't reach Mealie", self.press(b, "change", seen=self.seen(page)))

    def test_another_mealie(self):
        b = self.start(older=2, DRY_RUN="false")
        page = self.press(b, "look")
        for part in ({"other": {"id": "x", "at": "2026-12-15T00:00:00Z"}}, {"fresh": "new"}):
            data = read_json(self.data / "mealie-server.json")
            with mock.patch("companion.web.older_page._start", side_effect=lambda *a, part=part: None), \
                    mock.patch("companion.web.older_page.server.fresh_mark", side_effect=["", *["new" if "fresh" in part else ""] * 5]), \
                    mock.patch("companion.web.older_page.server.question", return_value="other" if "other" in part else ""):
                self.assertIn("another Mealie in the meantime", self.press(b, "change", seen=self.seen(page)))
            self.assertEqual(self.marked(*self.old), [False, False])
            write_json(self.data / "mealie-server.json", data)
            page = self.press(b, "look")
        with mock.patch("companion.web.older_page.server.confirm", return_value="This looks like another Mealie"):
            self.assertIn("looks like another Mealie", self.press(b, "look"))

    def test_settings_changed_or_stop_pressed_half_way(self):
        b = self.start(older=3, DRY_RUN="false")
        real, turns = older_page._one, []  # (what happens right after a recipe is done)

        def then(what):
            def one(*args):
                out = real(*args)
                what()
                return out
            return mock.patch("companion.web.older_page._one", side_effect=one)
        with then(lambda: turns or turns.append(1) or save_changes(self.data, {"DRY_RUN": "true"})):
            self.assertIn("It stopped at Old 2: the settings were changed in the meantime", self.do_next(b))
        self.assertEqual(self.marked(*self.old), [True, False, False])
        save_changes(self.data, {"DRY_RUN": "false"})
        with then(self.page.stop_older):
            self.assertIn("1 recipe is changed in Mealie now. Stopped, as you asked.", self.do_next(b))
        self.assertEqual(self.marked(*self.old), [True, True, False])

    # --- who and when ---

    def test_not_when_the_service_does_them_itself(self):
        b = self.start(DRY_RUN="false")
        for changes, words in (({"BACKFILL": "true"}, "does the older ones by itself"), ({"BACKFILL": "false"}, "Count them")):
            save_changes(self.data, changes)
            self.assertIn(words, self.text(b))
        save_changes(self.data, {"BACKFILL": "true"})
        self.assertIn("does the older ones by itself", self.press(b, "look"))
        (self.data / "state.json").unlink()
        save_changes(self.data, {"BACKFILL": "false"})
        self.assertIn("does not know yet which recipes are older", self.press(b, "look"))
        self.assertEqual(self.marked(*self.old), [False])

    def test_one_job_at_a_time(self):
        b = self.start()
        with mock.patch.object(self.page.jobs, "busy", return_value=True):
            r = b.post("/older-recipes", {"do": "look"})
            self.assertIn("still busy", self.text(b))
        self.assertEqual(self.previews(), {})

    def test_the_right_permission(self):
        self.start(DRY_RUN="false")
        robin = next(p["user"]["id"] for p in self.fake.people if p["user"]["username"] == "robin")
        b = self.signed_in("robin")
        self.page.people.save_person(robin, NO_ACCESS, {k: k in (SEE, APPROVE) for k in PERMISSIONS}, person_mark(self.page.people.load(), robin))
        self.assertEqual(b.get("/older-recipes").status_code, 403)
        self.assertEqual(b.post("/older-recipes", {"do": "look"}, page="/").status_code, 403)
        self.assertNotIn("/older-recipes", b.get("/").text + b.get("/dry-run").text)
        self.assertEqual(self.signed_in().raw_post("/older-recipes", {"do": "look"}).status_code, 400)  # no token

    def test_damaged_files(self):
        b = self.start()
        (self.data / older_page.FILE).write_text("{ broken")
        (self.data / "dry-run.json").write_text("{ broken")
        self.assertEqual(b.get("/").status_code, 200)
        self.assertIn("1 recipe added", self.press(b, "look"))


if __name__ == "__main__":
    unittest.main()
