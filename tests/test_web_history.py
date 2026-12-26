"""The History page: look, filter, find, and Undo."""

import errno
import html
import re
from datetime import timedelta
from unittest import mock

from companion.history import TAG_DELETED, ActivityLog, browse, undoable
from companion.state import stop_writes, write_lock, writes_stopped
from companion.store import FAILED, PENDING, UNDONE, WRITTEN, SnapshotStore
from companion.web import history_page
from companion.writer import MARKERS, apply_change
from tests.test_web import NOW, WebTest, load_saved

OLD = ["Mix.", "Bake."]


class HistoryTests(WebTest):
    def start(self, **env):
        self.connected(**env)
        self.config = load_saved(self.data)
        self.client = self.page._client(self.fake.url, self.config.token)
        self.store = SnapshotStore(self.data)
        return self.signed_in()

    def recipe(self, name="Oat Muffins"):
        self.fake.add_recipe(name, ["2 cups flour"], steps=OLD)
        return next(self.client.get_recipe(r["id"]) for r in self.client.iter_recipes() if r["name"] == name)

    def live(self, recipe):
        return self.client.get_recipe(recipe["id"])

    def texts(self, recipe):
        return [s["text"] for s in self.live(recipe)["recipeInstructions"]]

    def new_steps(self, recipe, *texts, minutes=0):
        r = self.live(recipe)
        steps = [{**r["recipeInstructions"][0], "text": t} for t in texts]
        extras = {**(r.get("extras") or {}), MARKERS["cleanup"]: f"x {minutes}"}
        apply_change(self.client, self.store, r, {"recipeInstructions": steps, "extras": extras}, feature="cleanup",
                     now=lambda: NOW + timedelta(minutes=minutes))

    def snapshot(self, rid, name, at=NOW, feature="parse", status=WRITTEN, **more):
        return self.store.save({"recipeId": rid, "slug": name.lower().replace(" ", "-"), "name": name,
                                "feature": feature, "status": status, "old": {}, "sent": {}, **more}, now=at)

    def buttons(self, page):
        return [html.unescape(x) for x in re.findall(r'name="id" value="([^"]+)"><button class="b" name="do" value="ask"', page)]

    def undo(self, b, change_id, **more):
        """Press Yes on the question; returns the answer (a redirect, or the question again)."""
        return b.post("/history", {"do": "undo", "id": change_id, **more})

    def after(self, b, r):
        self.assertEqual(r.status_code, 303, r.text)
        return html.unescape(b.get(r.headers["Location"]).text)

    # --- look ---

    def test_nothing_yet(self):
        self.assertIn("has not changed anything yet", self.start().get("/history").text)

    def test_undo_says_that_new_foods_stay(self):
        b = self.start()
        r = self.recipe()
        apply_change(self.client, self.store, r, {"extras": {MARKERS["parse"]: "x"}}, feature="parse",
                     note={"createdFoods": ["turnips"]}, now=lambda: NOW)
        change = self.buttons(b.get("/history").text)[0]
        self.assertIn("New foods stay in Mealie: turnips.", b.post("/history", {"do": "ask", "id": change}).text)
        self.assertIn("These new foods stay in Mealie: turnips.", self.after(b, self.undo(b, change)))

    def test_taking_an_undo_back(self):
        b = self.start()
        r = self.recipe()
        self.new_steps(r, "Stir.")
        first = self.buttons(b.get("/history").text)[0]
        self.client.patch_recipe(r["slug"], {"recipeInstructions": [
            {**s, "text": s["text"] + " My own edit."} for s in self.live(r)["recipeInstructions"]]})
        self.assertIn("Undone for", self.after(b, self.undo(b, first, force="yes")))
        self.assertEqual(self.texts(r), OLD)
        page = b.get("/history").text
        self.assertIn(">Put back</button>", page)
        [back] = self.buttons(page)
        question = b.post("/history", {"do": "ask", "id": back}).text
        self.assertIn("Take back the undo for Oat Muffins?", question)
        self.assertIn("Put back for Oat Muffins", self.after(b, self.undo(b, back)))
        self.assertEqual(self.texts(r), ["Stir. My own edit."])  # the edit is not lost
        page = b.get("/history").text
        self.assertIn("Undo taken back", page)
        self.assertEqual(self.buttons(page), [first])  # the change itself can be undone again ...
        again = self.undo(b, first)
        self.assertEqual(again.status_code, 409)  # ... and it asks about the edit again
        self.assertEqual(self.texts(r), ["Stir. My own edit."])

    def test_an_undo_that_a_full_disk_kept_from_being_noted(self):
        b = self.start()
        recipe = self.recipe()
        self.new_steps(recipe, "Stir.")
        [change] = self.buttons(b.get("/history").text)
        with mock.patch.object(SnapshotStore, "update", side_effect=OSError(errno.ENOSPC, "No space left on device")):
            page = self.after(b, self.undo(b, change))
        self.assertIn("could not note that in its data folder (No space left on device). Make room there", page)
        self.assertEqual(self.texts(recipe), OLD)
        page = self.after(b, self.undo(b, change))
        self.assertIn("is already as it was before that change", page)
        self.assertNotIn(change, self.buttons(page))

    def test_an_undo_is_not_taken_back_over_a_later_edit(self):
        b = self.start()
        r = self.recipe()
        self.new_steps(r, "Stir.")
        self.after(b, self.undo(b, self.buttons(b.get("/history").text)[0]))
        back = self.buttons(b.get("/history").text)[0]
        self.client.patch_recipe(r["slug"], {"description": "newer"})
        self.assertIn("edited after the undo", self.after(b, self.undo(b, back)))
        self.assertEqual(self.texts(r), OLD)

    def test_which_lines_need_a_look(self):
        b = self.start()
        look = [{"text": f"line {n}", "reason": "unclear"} for n in range(7)]
        self.snapshot("r1", "Lemon Orzo", needsLook=look)
        for page in (b.get("/history").text, b.get("/").text):
            self.assertIn("Needs a look: line 0 (unclear)", page)
            self.assertIn("And 2 more.", page)
            self.assertNotIn("line 6", page)

    def test_rows_filters_and_find(self):
        b = self.start()
        self.snapshot("r1", "Lemon Orzo", NOW - timedelta(hours=3))
        self.snapshot("r1", "Lemon Orzo", NOW - timedelta(hours=2), "tags", sent={"tags": [{"name": "Summer"}]})
        self.snapshot("r2", "Pot <b>Roast</b>", NOW - timedelta(hours=1), "cleanup")
        self.snapshot("r2", "Pot <b>Roast</b>", NOW, "undo", undoes="20261215T170000.000000Z-cleanup.json")
        ActivityLog(self.data).add(TAG_DELETED, now=NOW - timedelta(minutes=5), name="Coal", reason="junk")
        page = b.get("/history").text
        for words in ("Ingredients parsed", "Tagged", "Steps made clearer", "Undone: steps made clearer",
                      "Deleted the unused tag Coal", "Pot &lt;b&gt;Roast&lt;/b&gt;", f"{self.fake.url}/g/home/r/lemon-orzo"):
            self.assertIn(words, page)
        self.assertNotIn("<b>Roast", page)
        self.assertLess(page.index("Deleted the unused"), page.index("Tagged"))  # by time, both sources together
        for kind, there, gone in (("ingredients", "Ingredients parsed", "Tagged"), ("tags", "Tagged", "Ingredients parsed"),
                                  ("steps", "Steps made clearer", "Undone:"), ("undone", "Undone:", "Tagged"),
                                  ("other", "tag Coal", "Lemon Orzo"), ("nonsense", "Tagged", "Nothing found")):
            page = b.get(f"/history?kind={kind}").text
            self.assertIn(there, page, kind)
            self.assertNotIn(gone, page, kind)
        for find, there, gone in (("LEMON", "Lemon Orzo", "Roast"), ("summer", "Tagged", "Ingredients parsed"),
                                  ("coal", "tag Coal", "Lemon Orzo"), ("xyz", "Nothing found", "Lemon Orzo")):
            page = b.get(f"/history?find={find}").text
            self.assertIn(there, page, find)
            self.assertNotIn(gone, page, find)

    def test_show_more(self):
        b = self.start()
        for n in range(25):
            self.snapshot(f"r{n}", f"Pie {n}", NOW - timedelta(minutes=n))
        page = b.get("/history").text
        self.assertIn("Pie 19<", page)
        self.assertNotIn("Pie 20<", page)
        more = html.unescape(re.search(r'href="([^"]+)">Show more', page).group(1))
        page = b.get(more).text
        self.assertIn("Pie 24<", page)
        self.assertNotIn("Show more", page)

    def test_what_changed(self):
        b = self.start()
        line = {"quantity": 2, "unit": {"name": "cup"}, "food": {"name": "flour"}, "note": "sifted", "display": ""}
        self.snapshot("r1", "Lemon Orzo", old={"recipeIngredient": [{"display": "2 cups flour, sifted"}]},
                      sent={"recipeIngredient": [line]})
        self.snapshot("r2", "Pot Roast", NOW, "cleanup", old={"recipeInstructions": [{"text": "cook <i>"}]},
                      sent={"recipeInstructions": [{"text": "Cook it."}]})
        self.snapshot("r3", "Failed Pie", NOW, "cleanup", FAILED, old={"recipeInstructions": [{"text": "secret sauce"}]},
                      sent={"recipeInstructions": [{"text": "x"}]})
        page = b.get("/history").text
        for words in ("2 cups flour, sifted", "2 | cup | flour  (note: sifted)", "Ingredients after (amount | unit | food)",
                      "Ingredients before<", "cook &lt;i&gt;", "Cook it."):
            self.assertIn(words, page)
        self.assertNotIn("secret sauce", page)  # nothing changed there

    def test_damaged_files_are_skipped(self):
        b = self.start()
        self.snapshot("r1", "Lemon Orzo")
        folder = self.store.root / "r1"
        (folder / "20261215T170000.000000Z-parse.json").write_text("[]")
        (folder / "20261215T170001.000000Z-parse.json").write_text("{broken")
        page = b.get("/history").text
        self.assertIn("Lemon Orzo", page)
        self.assertEqual(self.buttons(page), [])  # undo could not read this recipe's files either
        self.assertEqual(b.get("/").status_code, 200)

    def test_which_changes_get_a_button(self):
        self.start()
        self.snapshot("r1", "A", NOW, "parse")
        second = self.snapshot("r1", "A", NOW + timedelta(minutes=1), "tags")
        self.snapshot("r1", "A", NOW + timedelta(minutes=2), "cleanup", UNDONE)
        self.snapshot("r1", "A", NOW + timedelta(minutes=3), "undo")
        unknown = self.snapshot("r1", "A", NOW + timedelta(minutes=4), "cleanup", PENDING, markerValue="x")
        self.snapshot("r1", "A", NOW + timedelta(minutes=5), "cleanup", FAILED)
        self.assertEqual(undoable(self.data, "r1"), {f"r1/{second.name}", f"r1/{unknown.name}"})
        self.assertEqual(undoable(self.data, "../x"), set())
        self.assertEqual(len(browse(self.data, limit=2)), 2)

    # --- undo ---

    def test_undo_asks_first_then_walks_back(self):
        b = self.start()
        r = self.recipe()
        self.new_steps(r, "Mix well.", minutes=1)
        self.new_steps(r, "Mix very well.", minutes=2)
        ids = self.buttons(b.get("/history").text)
        self.assertEqual(len(ids), 1)  # only the newest change
        page = b.post("/history", {"do": "ask", "id": ids[0]}).text
        for words in ("Undo this change to Oat Muffins?", "old steps back", "Yes, undo it"):
            self.assertIn(words, page)
        self.assertNotIn("Dry run", page)
        self.assertEqual(self.texts(r), ["Mix very well."])  # asking changes nothing
        page = self.after(b, self.undo(b, ids[0]))
        self.assertIn("Undone for Oat Muffins: steps made clearer.", page)
        self.assertIn("Undone since", page)
        self.assertIn("Undone: steps made clearer", page)
        self.assertEqual(self.texts(r), ["Mix well."])
        self.assertNotIn("Undone for Oat", b.get("/history").text)  # said once
        back, older = self.buttons(page)  # take this undo back, or go one further
        self.assertTrue(back.endswith("-undo.json"))
        self.assertNotIn(older, ids)
        self.after(b, self.undo(b, older))
        self.assertEqual(self.texts(r), OLD)
        [last] = self.buttons(b.get("/history").text)  # nothing left to undo but the last undo itself
        self.assertTrue(last.endswith("-undo.json"))

    def test_only_the_change_you_clicked(self):
        b = self.start()
        r = self.recipe()
        self.new_steps(r, "Mix well.", minutes=1)
        first = self.buttons(b.get("/history").text)[0]
        self.new_steps(r, "Mix very well.", minutes=2)  # while the page was open
        self.assertIn("Undo the newest change first", self.after(b, self.undo(b, first)))
        self.assertEqual(self.texts(r), ["Mix very well."])
        newest = self.buttons(b.get("/history").text)[0]
        self.after(b, self.undo(b, newest))
        self.assertIn("undone already", self.after(b, self.undo(b, newest)))  # pressed twice
        self.assertEqual(self.texts(r), ["Mix well."])

    def test_an_edit_after_a_lost_answer_is_asked_about(self):
        """Mealie saved it, Companion never heard so ("result unknown"), and then a person edited the same steps."""
        b = self.start()
        r = self.recipe()
        self.new_steps(r, "Mix well.")
        store = SnapshotStore(self.data)
        path, snap = store.history(r["id"])[-1]
        marker = "2026-12-24 done"
        store.update(path, status=PENDING, updatedAtAfter=None, markerValue=marker)
        now = self.client.get_recipe(r["slug"])
        self.client.patch_recipe(r["slug"], {"extras": {**now["extras"], MARKERS[snap["feature"]]: marker},
                                             "recipeInstructions": [{**now["recipeInstructions"][0], "text": "Mix well, with cream."}]})
        change = self.buttons(b.get("/history").text)[0]
        again = self.undo(b, change)
        self.assertEqual((again.status_code, self.texts(r)), (409, ["Mix well, with cream."]))
        self.assertIn("Undo anyway", again.text)
        self.assertIn("Undone for", self.after(b, self.undo(b, change, force="yes")))
        self.assertNotEqual(self.texts(r), ["Mix well, with cream."])

    def test_edited_since_asks_once_more(self):
        b = self.start()
        r = self.recipe()
        self.new_steps(r, "Mix well.")
        self.client.patch_recipe(r["slug"], {"description": "mine"})
        change = self.buttons(b.get("/history").text)[0]
        again = self.undo(b, change)
        self.assertEqual(again.status_code, 409)
        self.assertIn("Someone edited this recipe", again.text)
        self.assertIn("Undo anyway", again.text)
        self.assertEqual(self.texts(r), ["Mix well."])
        self.assertIn("Undone for", self.after(b, self.undo(b, change, force="yes")))
        self.assertEqual((self.texts(r), self.live(r)["description"]), (OLD, "mine"))

    def test_the_question_names_the_tags(self):
        b = self.start()
        change = self.snapshot("r1", "Lemon Orzo", NOW, "tidy", old={"tags": [{"name": "Coal"}], "recipeCategory": []},
                               sent={"tags": [{"name": "Easy"}], "recipeCategory": [{"name": "Main"}]})
        page = b.post("/history", {"do": "ask", "id": f"r1/{change.name}"}).text
        self.assertIn("old categories and tags back", page)
        self.assertIn('Goes back on</span><span class="pill ok">Coal<', page)
        self.assertIn('Comes off</span><span class="pill bad">Main</span><span class="pill bad">Easy<', page)

    def test_unknown_result(self):
        b = self.start()
        r = self.recipe()
        change = self.snapshot(r["id"], "Oat Muffins", NOW, "cleanup", PENDING, markerValue="never arrived",
                               old={"recipeInstructions": []})
        page = self.after(b, self.undo(b, f"{r['id']}/{change.name}"))
        self.assertIn("Mealie never got that change", page)
        self.assertEqual(self.texts(r), OLD)

    def test_undo_is_real_in_a_dry_run_and_says_so(self):
        b = self.start(DRY_RUN="true")
        r = self.recipe()
        self.new_steps(r, "Mix well.")
        change = self.buttons(b.get("/history").text)[0]
        self.assertIn("this is real", b.post("/history", {"do": "ask", "id": change}).text)
        self.after(b, self.undo(b, change))
        self.assertEqual(self.texts(r), OLD)

    def test_undo_works_while_writing_is_stopped(self):
        b = self.start()
        r = self.recipe()
        self.new_steps(r, "Mix well.")
        stop_writes(self.data, "odd answer", NOW)
        page = self.after(b, self.undo(b, self.buttons(b.get("/history").text)[0]))
        self.assertIn("companion resume", page)
        self.assertEqual(self.texts(r), OLD)
        self.assertTrue(writes_stopped(self.data))  # only the owner starts it again

    def test_trouble_is_explained(self):
        b = self.start()
        r = self.recipe()
        self.new_steps(r, "Mix well.")
        change = self.buttons(b.get("/history").text)[0]
        for bad in ("", "x", f"{r['id']}/../x.json", f"{r['id']}/nothing.json", "../../web.json"):
            for do in ("ask", "undo"):
                self.assertIn("can't find that change", self.after(b, b.post("/history", {"do": do, "id": bad})), bad)
        with write_lock(self.data):
            history_page.LOCK_WAIT, old = 0.1, history_page.LOCK_WAIT
            self.addCleanup(setattr, history_page, "LOCK_WAIT", old)
            self.assertIn("busy with another recipe", self.after(b, self.undo(b, change)))
        del self.fake.recipes[r["slug"]]
        self.assertIn("not in Mealie any more", self.after(b, self.undo(b, change)))
        self.fake.stop()
        self.assertIn("can't reach Mealie", self.after(b, self.undo(b, change)))
        self.assertIn("Oat Muffins", b.get("/history").text)  # looking works while Mealie is down

    def test_place_is_kept(self):
        b = self.start()
        r = self.recipe()
        self.new_steps(r, "Mix well.")
        change = self.buttons(b.get("/history").text)[0]
        answer = self.undo(b, change, kind="steps", find="oat", show="40")
        self.assertEqual(answer.headers["Location"], "/history?kind=steps&find=oat&show=40")

    # --- Home and the menu ---

    def test_home_has_undo_and_all_history(self):
        b = self.start()
        r = self.recipe()
        self.assertNotIn("All history", b.get("/").text)
        self.new_steps(r, "Mix well.")
        page = b.get("/").text
        self.assertIn('href="/history">All history</a>', page)
        self.assertEqual(self.buttons(page), self.buttons(b.get("/history").text))
        self.assertNotIn("What changed", page)

    def test_phone_menu_has_the_other_pages(self):
        b = self.start()
        menu = re.search(r'<div id="me" popover>.*?</form>', b.get("/settings/ai").text, re.S).group(0)
        for href in ("/history", "/tags", "/settings", "/people", self.fake.url):
            self.assertIn(f'href="{href}"', menu)
        for path, on in (("/settings/ai", True), ("/tags", True), ("/history", True), ("/people/groups", True), ("/waiting", False),
                         ("/", False)):
            self.assertEqual('class="me phone on"' in b.get(path).text, on, path)
