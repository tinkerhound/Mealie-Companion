"""The People pages, what each permission opens, and who did it."""

import html
import re

from companion import tagsettings as ts
from companion.history import ActivityLog
from companion.as_is import AsIsStore
from companion.people import APPROVE, DELETE_TAGS, NO_ACCESS, PERMISSIONS, SEE, SETTINGS, TAGS, UNDO, person_mark
from companion.config import save_changes
from companion.tag_cleanup import look_for_unused
from companion.tagging import Picks, TagSuggestionStore, save_suggestion
from companion.waiting import TagQueue, list_waiting
from companion.web.app import NEEDS, OPEN
from tests import test_web_history as history_tests
from tests.test_web import NOW, WebTest, load_saved

ADMIN_PAGES = ("/connect", "/backup", "/backup/file", "/people", "/people/groups", "/people/person/x", "/settings/web-page", "/settings/notifications")


class PeopleWeb(WebTest):
    new_steps, snapshot, live, recipe, buttons = (getattr(history_tests.HistoryTests, name) for name in (
        "new_steps", "snapshot", "live", "recipe", "buttons"))

    def start(self, **env):
        from companion.store import SnapshotStore
        self.connected(**env)
        self.config = load_saved(self.data)
        self.client = self.page._client(self.fake.url, self.config.token)
        self.store = SnapshotStore(self.data)
        self.robin = self.signed_in("robin")
        self.robin_id = next(uid for uid, p in self.page.people.load()["people"].items() if p["username"] == "robin")
        return self.signed_in()

    def allow(self, *can):
        data = self.page.people.load()
        self.page.people.save_person(self.robin_id, NO_ACCESS, {k: k in can for k in PERMISSIONS},
                                     person_mark(data, self.robin_id))

    def form(self, page, text):
        """The fields of the first form with this text, as a browser sends them."""
        for form in re.findall(r"<form.*?</form>", page, re.S):
            if text in form:
                data = {}
                for tag in re.findall(r"<input[^>]*>", form):
                    a = dict(re.findall(r'([\w-]+)="([^"]*)"', tag))
                    if a.get("type") not in ("checkbox", "radio") or re.search(r"\schecked>", tag):
                        data.setdefault(a["name"], []).append(html.unescape(a.get("value", "")))
                return data
        raise AssertionError(f"no form with {text}")

    def person_page(self, b):
        return b.get(f"/people/person/{self.robin_id}").text

    def after(self, b, r):
        self.assertEqual(r.status_code, 303, r.text)
        return html.unescape(b.get(r.headers["Location"]).text)


class PermissionTests(PeopleWeb):
    def test_every_route_is_decided(self):
        """A new page is for admins only until someone lists it in NEEDS."""
        self.start()
        admin_only = {r.endpoint for r in self.app.url_map.iter_rules()} - OPEN - set(NEEDS)
        for_keys = {e for e in admin_only if e.startswith("api_")}  # never by signing in: see test_api
        self.assertEqual(for_keys, {"api_about", "api_status", "api_settings", "api_waiting", "api_history", "api_openapi", "api_jobs", "api_job",
                                    "api_stop", "api_check", "api_suggest", "api_tests", "api_ai"})
        self.assertEqual(admin_only - for_keys, {"connect", "people", "person", "people_groups", "backup_page", "backup_file",
                                                 "access_keys", "server_answer"})

    def test_pages_per_permission(self):
        self.start()
        pages = {SEE: ["/", "/history"], APPROVE: ["/waiting"], DELETE_TAGS: ["/waiting"], UNDO: [],
                 TAGS: ["/tags", "/tags/options", "/tags/list", "/tags/custom", "/tags/existing"],
                 SETTINGS: ["/settings", "/settings/ai", "/settings/running", "/settings/mealie"]}
        every = {p for some in pages.values() for p in some}
        for permission, own in pages.items():
            self.allow(permission)
            for path in every:
                wanted = 200 if path in own or path in pages[SEE] else 403
                self.assertEqual(self.robin.get(path).status_code, wanted, (permission, path))
            menu = self.robin.get("/").text
            for path in ("/waiting", "/tags", "/settings", "/people"):
                self.assertEqual(f'href="{path}"' in menu, path in own, (permission, path))
            for path in ADMIN_PAGES:
                self.assertEqual(self.robin.get(path).status_code, 403, (permission, path))
            self.assertEqual(self.robin.get("/nothing-here").status_code, 404)

    def test_only_an_admin_lets_the_ai_work_without_asking(self):
        b = self.start(AI_BASE_URL="http://127.0.0.1:1/v1", AI_MODEL="m", CLEANUP="true", CLEANUP_AUTO="true")
        self.allow(SETTINGS)
        self.assertIn('name="CLEANUP_AUTO"', b.get("/settings/clean-up").text)
        self.assertNotIn('name="CLEANUP_AUTO"', self.robin.get("/settings/clean-up").text)
        form = {"CLEANUP": "true", "CLEANUP_LEVEL": "light"}

        def seen():
            return {"seen": self.form(b.get("/settings/clean-up").text, "CLEANUP_LEVEL")["seen"][0]}
        r = self.robin.post("/settings/clean-up", {**form, **seen()})  # not in the form: it stays on
        self.assertEqual(r.status_code, 303, r.text)
        saved = load_saved(self.data)
        self.assertEqual((saved.cleanup_level, saved.cleanup_auto), ("light", True))
        self.assertEqual(b.post("/settings/clean-up", {**form, **seen()}).status_code, 303)
        self.robin.post("/settings/clean-up", {**form, **seen(), "CLEANUP_AUTO": "true"})
        self.assertFalse(load_saved(self.data).cleanup_auto)

    def test_all_permissions_still_make_no_admin(self):
        b = self.start(NOTIFY_URL="ntfy://h/topic-123")
        self.allow(*PERMISSIONS)
        before = (self.data / "settings.yml").read_text(), self.page.people.path.read_text()
        token = {"form_token": self.form(self.robin.get("/").text, "Sign out")["form_token"][0]}
        for path, data in (("/connect", {"url": "http://10.0.0.9:1", "token": "x"}), ("/people", {"start": "family"}),
                           (f"/people/person/{self.robin_id}", {"do": "save", "group": "family"}),
                           ("/people/groups", {"do": "save", "name": "Mine", "can": "settings"}),
                           ("/settings/web-page", {"TRUSTED_PROXY": "10.0.0.50"}),
                           ("/settings/notifications", {"NOTIFY_URL": "http://10.0.0.1/x"})):
            self.assertEqual(self.robin.raw_post(path, {**token, **data}).status_code, 403, path)
        self.assertEqual(((self.data / "settings.yml").read_text(), self.page.people.path.read_text()), before)
        page = self.robin.get("/settings/mealie").text
        self.assertNotIn('href="/connect"', page)
        for slug in ("web-page", "notifications"):
            self.assertNotIn(f"/settings/{slug}", page + self.robin.get("/settings").text)
            self.assertIn(f"/settings/{slug}", b.get("/settings").text)

    def test_approve_all_stays_with_admins(self):
        """It is on the General page, which others may open too."""
        b = self.start()
        self.assertIn('name="APPROVE_ALL"', b.get("/settings/running").text)
        self.allow(SETTINGS)
        page = self.robin.get("/settings/running").text
        self.assertIn('name="DRY_RUN"', page)
        self.assertNotIn("APPROVE_ALL", page)
        r = self.robin.post("/settings/running", {"DRY_RUN": "true", "APPROVE_ALL": "everything", "UNDO_DAYS": "31",
                                                  "seen": self.form(page, "UNDO_DAYS")["seen"][0]})
        self.assertEqual(r.status_code, 303, r.text)
        saved = load_saved(self.data)
        self.assertEqual((saved.undo_days, saved.approve_all), (31, "unused-tags"))

    def test_settings_come_in_parts(self):
        b = self.start()
        page = b.get("/settings").text
        parts = ("<h2>Recipes</h2>", ">General<", ">Steps and titles<", "<h2>Connections</h2>", ">Notifications<",
                 "<h2>Access and safety</h2>", ">Sign-in<", ">Backup<")
        self.assertEqual([page.count(p) for p in (parts[0], parts[3], parts[5])], [1, 1, 1])
        order = [page.index(p, page.index("<h1>")) for p in parts]
        self.assertEqual(order, sorted(order))
        self.allow(SETTINGS)
        self.assertNotIn("Access and safety", self.robin.get("/settings").text)

    def test_a_change_counts_at_once(self):
        b = self.start()
        self.assertEqual(self.robin.get("/").status_code, 403)
        self.allow(SEE)
        self.assertEqual(self.robin.get("/").status_code, 200)
        self.allow()
        self.assertEqual(self.robin.get("/").status_code, 403)
        self.fake.people[1]["user"]["admin"] = True  # an admin in Mealie from now on
        self.clock.now += 301
        self.assertEqual(self.robin.get("/people").status_code, 200)
        self.assertIn("is an admin in Mealie", self.person_page(b))

    def test_undo(self):
        self.start()
        r = self.recipe()
        self.new_steps(r, "Mix well.")
        self.allow(SEE)
        page = self.robin.get("/history").text
        self.assertEqual(self.buttons(page) + self.buttons(self.robin.get("/").text), [])
        change = f"{r['id']}/{self.store.history(r['id'])[0][0].name}"
        token = self.form(self.robin.get("/").text, "Sign out")["form_token"][0]
        for do in ("ask", "undo"):
            self.assertEqual(self.robin.raw_post("/history", {"form_token": token, "do": do, "id": change}).status_code, 403)
        self.assertEqual(self.live(r)["recipeInstructions"][0]["text"], "Mix well.")
        self.allow(UNDO)
        self.assertEqual(self.buttons(self.robin.get("/history").text), [change])
        page = self.after(self.robin, self.robin.post("/history", {"do": "undo", "id": change}))
        self.assertIn("Undone for Oat Muffins", page)
        self.assertEqual(self.live(r)["recipeInstructions"][0]["text"], "Mix.")
        self.assertIn("· by Robin<", page)
        self.assertIn("· by Companion<", page)  # the change itself was made by the service

    def waiting(self):
        r = self.recipe("Pot Roast")
        save_suggestion(TagSuggestionStore(self.data), r, Picks(["Main"], ["Easy"]), "m")
        ts.save(self.data, ts.parse({"remove": ["Coal", "Junk"], "sorting": "reviewed"}))
        self.fake.add_tag("Coal"), self.fake.add_tag("Junk")
        TagQueue(self.data).set_deletes(look_for_unused(self.client, ts.load(self.data)))
        return r

    def test_waiting_shows_only_what_they_decide(self):
        b = self.start()
        r = self.waiting()
        self.assertIn('<span class="num">3<', b.get("/").text)
        token = self.form(b.get("/waiting").text, "Pot Roast")
        items = {i.kind: i for i in list_waiting(self.data)}
        for can, count, there, gone, not_ok in ((APPROVE, 1, "Pot Roast", "Coal", "delete-tag"), (DELETE_TAGS, 2, "Coal", "Pot Roast", "tags")):
            self.allow(can)
            page = self.robin.get("/waiting").text
            self.assertIn(there, page)
            self.assertNotIn(gone, page)
            self.assertIn(f'<span class="num">{count}<', page)
            self.assertIn(f"{count} thing", self.robin.get("/").text)
            mine = {**token, "form_token": self.form(page, "Sign out")["form_token"][0], "id": items[not_ok].id}
            for do in ("approve", "reject", "again", "as-is"):
                self.assertEqual(self.robin.raw_post("/waiting", {**mine, "do": do}).status_code, 403, (can, do))
            self.assertEqual(self.robin.raw_post("/waiting", {**mine, "do": "all", "all": not_ok}).status_code, 403)
            AsIsStore(self.data).leave(self.live(self.recipe(f"Quiet {can}")), NOW)
            page = self.robin.get("/waiting").text
            self.assertEqual("left as" in page, can == APPROVE)
            asked = self.robin.raw_post("/waiting", {"form_token": mine["form_token"], "do": "ask", "id": "x"})
            self.assertEqual(asked.status_code, 303 if can == APPROVE else 403)
        self.assertEqual(len(list_waiting(self.data)), 3)
        self.allow(SEE)
        page = self.robin.get("/").text
        self.assertNotIn("Waiting for you", page)
        self.assertNotIn("your OK", page)
        self.allow(APPROVE)
        page = self.robin.get("/waiting").text
        self.after(self.robin, self.robin.raw_post("/waiting", {**self.form(page, "Pot Roast"), "do": "approve"}))
        self.assertEqual([t["name"] for t in self.live(r)["tags"]], ["Easy", "AI enhanced"])
        self.assertIn("· by Robin<", b.get("/history").text)

    def test_all_at_once_is_by_who_pressed_it(self):
        b = self.start()
        self.waiting()
        self.allow(DELETE_TAGS)
        page = self.robin.post("/waiting", {"do": "all", "all": "delete-tag"}).text
        self.robin.raw_post("/waiting", {**self.form(page, "Yes, delete them"), "do": "all"})
        while self.page.jobs.busy():
            pass
        self.assertEqual({e["who"] for e in ActivityLog(self.data).recent()}, {"Robin"})
        self.assertIn("Deleted the unused tag Coal", b.get("/history?find=robin").text)
        self.assertNotIn("Deleted the unused tag Coal", b.get("/history?find=alex").text)

    def test_tidy_tags_needs_deleting(self):
        self.start()
        self.allow(TAGS)
        page = self.robin.get("/tags/options").text
        self.assertNotIn('id="TAG_CLEANUP"', page)
        form = self.form(page, "max_tags")
        self.assertEqual(self.robin.raw_post("/tags/options", {**form, "TAG_CLEANUP": "auto"}).status_code, 403)
        self.assertEqual(self.robin.raw_post("/tags/options", {**form, "max_tags": "4"}).status_code, 303)
        self.assertEqual((load_saved(self.data).tag_cleanup, ts.load(self.data).max_tags), ("approve", 4))
        self.assertNotIn('id="TIDY_WITHOUT_AI_TAGS"', page)
        form = self.form(self.robin.get("/tags/options").text, "max_tags")
        self.assertEqual(self.robin.raw_post("/tags/options", {**form, "TIDY_WITHOUT_AI_TAGS": "true"}).status_code, 403)
        save_changes(self.data, {"TIDY_WITHOUT_AI_TAGS": "true"})  # someone else switched it on: a save here leaves it on
        form = self.form(self.robin.get("/tags/options").text, "max_tags")
        self.assertEqual(self.robin.raw_post("/tags/options", {**form, "max_tags": "5"}).status_code, 303)
        self.assertEqual((load_saved(self.data).tidy_without_ai_tags, ts.load(self.data).max_tags), (True, 5))
        self.allow(TAGS, DELETE_TAGS)
        form = self.form(self.robin.get("/tags/options").text, "max_tags")
        self.assertEqual(self.robin.raw_post("/tags/options", {**form, "TAG_CLEANUP": "auto"}).status_code, 303)
        self.assertEqual(load_saved(self.data).tag_cleanup, "auto")

    def test_old_changes_say_nothing_about_who(self):
        b = self.start()
        self.snapshot("r1", "Lemon Orzo")
        row = re.search(r"Lemon Orzo.*?</div></div>", b.get("/history").text, re.S).group(0)
        self.assertNotIn("·", row)


class PeoplePageTests(PeopleWeb):
    def test_give_access_and_take_it_back(self):
        b = self.start()
        page = b.get("/people").text
        self.assertIn("New, waits for access", page)
        self.assertEqual(page.count('waiting for access</span>'), 3)  # side menu, More, and the list behind it
        form = self.form(self.person_page(b), "As the group")
        r = b.raw_post(f"/people/person/{self.robin_id}", {**form, "group": "family", "can-tags": "yes", "do": "save"})
        page = self.after(b, r)
        self.assertIn("Saved.", page)
        self.assertIn("Robin can now: see home and history, approve or reject, undo changes, change the tags.", page)
        self.assertNotIn("waits for access", b.get("/people").text)
        self.assertEqual(self.robin.get("/tags/list").status_code, 200)
        form = self.form(page, "As the group")
        self.after(b, b.raw_post(f"/people/person/{self.robin_id}", {**form, "do": "same"}))
        self.assertEqual(self.robin.get("/tags/list").status_code, 403)
        self.assertEqual(self.robin.get("/waiting").status_code, 200)
        stale = b.raw_post(f"/people/person/{self.robin_id}", {**form, "do": "save"})
        self.assertEqual(stale.status_code, 409)
        self.assertIn("changed somewhere else", stale.text)
        self.assertIn("by Alex", self.logs.getvalue())

    def test_take_off_the_list(self):
        b = self.start()
        form = self.form(self.person_page(b), "Take off the list")
        page = b.raw_post(f"/people/person/{self.robin_id}", {**form, "do": "forget"}).text
        self.assertIn("Take Robin off the list?", page)
        self.assertIn(self.robin_id, self.page.people.load()["people"])
        page = self.after(b, b.raw_post(f"/people/person/{self.robin_id}", {**self.form(page, "Yes, take off"), "do": "forget"}))
        self.assertIn("Robin is off the list.", page)
        self.assertEqual(self.robin.get("/").headers["Location"], "/sign-in")
        self.assertEqual(b.get(f"/people/person/{self.robin_id}").headers["Location"], "/people")

    def test_where_new_people_start(self):
        b = self.start()
        self.assertIn("New people start in Look only", self.after(b, b.post("/people", {"start": "look"})))
        self.assertIn("does not exist", self.after(b, b.post("/people", {"start": "nope"})))
        self.assertEqual(self.robin.get("/").status_code, 403)  # who was there already stays the same
        self.fake.add_person("kim", "correct horse")
        self.assertEqual(self.signed_in("kim").get("/").status_code, 200)

    def test_groups(self):
        b = self.start()
        page = self.after(b, b.post("/people/groups", {"do": "save", "name": "Kids <b>", "can": ["see", "undo"]}))
        self.assertIn("is added", page)
        raw = b.get("/people/groups").text
        self.assertIn("Kids &lt;b&gt;", raw)
        self.assertNotIn("Kids <b>", raw)
        again = b.post("/people/groups", {"do": "save", "name": "family", "can": ["settings"]})
        self.assertEqual(again.status_code, 400)
        self.assertIn("already a group called family", again.text)
        self.assertIn('value="family"', again.text)  # what was typed is still there
        self.allow()
        self.page.people.save_person(self.robin_id, "family", {}, person_mark(self.page.people.load(), self.robin_id))
        form = self.form(b.get("/people/groups").text, 'value="Family"')
        page = b.raw_post("/people/groups", {**form, "do": "delete"}).text
        self.assertIn("Robin will have no access", page)
        self.assertEqual(self.robin.get("/").status_code, 200)
        page = self.after(b, b.raw_post("/people/groups", {**self.form(page, "Yes, delete it"), "do": "delete"}))
        self.assertIn("Family is deleted. 1 person is in No access now.", page)
        self.assertEqual(self.robin.get("/").status_code, 403)
        seen = self.form(page, 'value="Look only"')
        r = b.raw_post("/people/groups", {**seen, "id": NO_ACCESS, "can": ["settings"], "do": "save"})
        self.assertEqual(r.status_code, 400)

    def test_damaged_file(self):
        b = self.start()
        self.page.people.path.write_text("{broken")
        self.assertEqual(self.robin.get("/").status_code, 403)
        self.assertEqual(b.get("/").status_code, 200)
        r = b.get("/people")
        self.assertEqual(r.status_code, 500)
        self.assertIn("users.json", r.text)
        self.assertEqual(b.post("/people", {"start": "family"}, page="/").status_code, 500)
        self.assertEqual(self.signed_in("alex").get("/").status_code, 200)  # admins can still come in
        self.assertEqual(self.page.people.path.read_text(), "{broken")

    def test_menu(self):
        b = self.start()
        page = b.get("/people/groups").text
        side = re.search(r'<nav aria-label="Menu">.*?</nav>', page, re.S).group(0)
        order = [side.index(f">{w}<") for w in ("Home", "Waiting", "History", "Set up", "Tags", "Settings", "People",
                                                "Everyone", "Groups", "Your recipes", "Open Mealie")]
        self.assertEqual(order, sorted(order))
        more = re.search(r'<div id="me" popover>.*?Sign out', page, re.S).group(0)
        order = [more.index(w) for w in ("History", "Set up", "Tags", "Settings", "People", "Your recipes", "Open Mealie", ">You<", "Alex")]
        self.assertEqual(order, sorted(order))
        self.assertIn('<span class="lb">More</span>', page)
        self.allow(SEE)  # nothing to decide: History takes the place of Waiting in the phone's bar
        page = self.robin.get("/history").text
        self.assertIn('<a class=" on" href="/history"', page)
        self.assertNotIn("Set up", page)
        self.assertNotIn('class="me phone on"', page)
