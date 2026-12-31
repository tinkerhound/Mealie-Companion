"""The page Import files: what is kept, what is sent, that nothing is sent twice by itself, and who may do it."""

import html
import http.client
import io
import os
import re
import tempfile
import threading
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

from companion import ai_pause, backup, httpclient, merge, server
from companion.config import save_changes
from companion.httpclient import HttpError, JsonClient, multipart
from companion.mealie import MealieClient
from companion.people import APPROVE, IMPORT, NO_ACCESS, PERMISSIONS, SEE, SETTINGS, UNDO, person_mark
from companion.state import stop_writes, writes_stopped
from companion.step_names import without_doubled
from companion.store import SnapshotStore, write_json
from companion.web import import_page
from companion.web.app import SESSION_COOKIE
from companion.web.server import MAX_BODY, WebServer
from companion.writer import undo
from tests.fake_mealie import TOKEN, FakeMealie
from tests.test_web import NOW, WebTest

PAGE, ROUTE = "/import", "/api/recipes/create/ai"
JPG, PNG, WEBP = b"\xff\xd8\xff\xe0 name=", b"\x89PNG\r\n\x1a\n name=", b"RIFF\x00\x00\x00\x00WEBP name="
HEIC, PDF = b"\x00\x00\x00\x18ftypheic name=", b"%PDF-1.7 name="


class ImportTest(WebTest):
    def start(self, **env):
        self.connected(**env)
        return self.signed_in()

    def finish(self):
        for _ in range(2000):
            if not self.page.jobs.busy():
                return
            time.sleep(0.01)
        self.fail("the job did not end")

    def text(self, b, path=PAGE):
        r = b.get(path)
        self.assertEqual(r.status_code, 200, r.text)
        return html.unescape(r.text)

    def add(self, b, *files, **more):
        r = b.post(PAGE, {"do": "add", "how": "each", "file": [(io.BytesIO(data), name) for name, data in files], **more})
        self.assertEqual(r.status_code, 303, r.text)
        return self.text(b)

    def seen(self, b):
        found = re.search(r'name="seen" value="(\w+)"', self.text(b))
        return found[1] if found else ""

    def yes(self, b, wait=True):
        r = b.post(PAGE, {"do": "start", "seen": self.seen(b)})
        self.assertEqual(r.status_code, 303)
        if wait:
            self.finish()
            return self.text(b)

    def items(self):
        return import_page.load(self.data)

    def states(self):
        return [x["state"] for x in self.items()]

    def kept(self):
        return [p for p in (self.data / "imports").glob("*") if re.fullmatch("[0-9a-f]{32}", p.name)]

    def sent(self):
        return [r["body"] for r in self.fake.requests if r["path"] == ROUTE]


class DoubledTitlesTests(ImportTest):
    """Mealie's AI can put a step's text in its title too: such a title goes, in the recipe that was just made and nowhere else."""
    LONG = "Preheat the oven to 350°F. Grease a loaf pan."
    STEPS = [(LONG, LONG), ("preheat the  oven to 350°f", LONG), ("Bake", "Bake."), ("Mix it well", "Mix it well."), ("Make the dough today", "Mix the flour and the water."),
             ("Preheat the oven to 350°F and wait", LONG), ("", "Serve.")]

    def make(self, b, *files, **changes):
        add = self.fake.add_recipe

        def made(*args, **more):
            recipe = self.fake.recipes[add(*args, **more)["slug"]]
            recipe["recipeInstructions"] = [{**recipe["recipeInstructions"][0], "title": title, "text": text} for title, text in self.STEPS]
            recipe.update(changes)
            return recipe
        with mock.patch.object(self.fake, "add_recipe", made):
            self.add(b, *(files or [("a.jpg", JPG + b"Soup")]))
            return self.yes(b)

    def titles(self, slug="soup"):
        return [s["title"] for s in self.fake.recipes[slug]["recipeInstructions"]]

    def patches(self):
        return self.fake.count("PATCH")

    AS_MADE = [title for title, _ in STEPS]
    REPAIRED = ["", "", *AS_MADE[2:]]

    def test_only_a_title_that_says_the_same(self):
        b = self.start()
        other = self.fake.add_recipe("Old", steps=[self.LONG])["slug"]
        self.fake.recipes[other]["recipeInstructions"][0]["title"] = self.LONG
        self.assertIn("1 new recipe in Mealie.", self.make(b))
        self.assertEqual((self.titles(), self.titles(other), self.patches()), (self.REPAIRED, [self.LONG], 1))
        self.assertEqual([s["text"] for s in self.fake.recipes["soup"]["recipeInstructions"]], [text for _, text in self.STEPS])
        page = self.text(b, "/history?kind=steps")
        self.assertIn("Doubled step titles taken out", page)
        self.assertIn("by Alex", page)
        undo(MealieClient(self.fake.url, TOKEN), SnapshotStore(self.data), "soup")
        self.assertEqual(self.titles(), self.AS_MADE)

    def test_a_name_in_the_other_field_and_nothing_to_do(self):
        step = {"title": "", "summary": self.LONG, "text": self.LONG, "durationSeconds": 60}
        self.assertEqual(without_doubled([step]), [{**step, "summary": ""}])
        for title, text in ((None, None), ("Four words are here", ""), ("Bake for 5 minutes", "Bake for 5 minutes or until golden. Cool."), ("", "")):
            self.assertEqual(without_doubled([{"title": title, "text": text}]), [{"title": title, "text": text}])
        b = self.start()
        self.add(b, ("a.jpg", JPG + b"Soup"))
        self.assertIn("1 new recipe", self.yes(b))
        self.assertEqual(self.patches(), 0)

    def test_what_keeps_companion_away(self):
        for env, changes in (({"DRY_RUN_PARTS": "steps"}, {}), ({"LEAVE_ALONE_TAG": "Hands off"}, {"tags": [{"id": "1", "name": "Hands off", "slug": "hands-off"}]}), ({"ONLY_TAG": "Mine"}, {})):
            with self.subTest(env):
                self.setUp()
                self.assertIn("1 new recipe in Mealie.", self.make(self.start(**env), **changes))
                self.assertEqual((self.titles(), self.patches(), self.states()), (self.AS_MADE, 0, ["made"]))

    def test_a_failure_never_makes_the_import_fail(self):
        for fault in (500, 400, "lost"):
            with self.subTest(fault):
                self.setUp()
                b = self.start()
                for _ in range(9):
                    self.fake.fail_next("PATCH", "/api/recipes/soup", fault)
                page = self.make(b, ("a.jpg", JPG + b"Soup"), ("b.jpg", JPG + b"Pie"))
                self.assertIn("2 new recipes in Mealie.", page)
                self.assertEqual((self.states(), self.titles("pie"), self.kept()), (["made", "made"], self.REPAIRED, []))
        with mock.patch.object(import_page, "without_doubled", side_effect=RuntimeError("oops")):
            self.assertIn("1 new recipe in Mealie.", self.make(b, ("a.jpg", JPG + b"Tea")))

    def test_an_answer_that_is_not_right_stops_all_writing(self):
        b = self.start()
        self.fake.patch_mutator = lambda recipe: recipe.update(description="other")
        page = self.make(b, ("a.jpg", JPG + b"Soup"), ("b.jpg", JPG + b"Pie"))
        self.assertIn("1 new recipe in Mealie.", page)
        self.assertIn("Companion has stopped changing recipes", page)
        self.assertEqual((self.states(), len(self.sent())), (["made", "waiting"], 1))
        self.assertTrue(writes_stopped(self.data))


class PageTests(ImportTest):
    def test_each_file_is_a_recipe(self):
        b = self.start()
        self.assertIn('href="/import"', self.text(b, "/"))
        page = self.add(b, ("soup.jpg", JPG + b"Soup"), ("pie.png", PNG + b"Pie"), ("cake.webp", WEBP + b"Cake"), ("tea.heic", HEIC + b"Tea"), ("bread.pdf", PDF + b"Bread"))
        for words in ("Make 5 recipes?", "Yes, make 5 recipes", "soup.jpg", "bread.pdf", "Companion's own account in Mealie", "To undo a recipe, delete it in Mealie"):
            self.assertIn(words, page)
        self.assertEqual((self.sent(), len(self.kept())), ([], 5))
        for path in self.kept():
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        self.assertEqual((self.data / "imports").stat().st_mode & 0o777, 0o700)
        page = self.yes(b)
        self.assertIn("5 new recipes in Mealie.", page)
        self.assertEqual(page.count(">Made<"), 5)
        self.assertRegex(page, r'href="[^"]*/g/home/r/soup"[^>]*>Soup</a>')
        self.assertEqual([(f[0], f[1], f[2], f[3]) for s in self.sent() for f in s["files"]], [
            ("images", "page-1.jpg", "image/jpeg", JPG + b"Soup"), ("images", "page-1.png", "image/png", PNG + b"Pie"), ("images", "page-1.webp", "image/webp", WEBP + b"Cake"),
            ("images", "page-1.heic", "image/heic", HEIC + b"Tea"), ("documents", "page-1.pdf", "application/pdf", PDF + b"Bread")])
        self.assertEqual({s["fields"]["createNewOrganizers"] for s in self.sent()}, {"false"})
        self.assertEqual(self.kept(), [])
        history = self.text(b, "/history")
        for words in ("Made “Soup” from a file", "Made “Bread” from a file", "by Alex", "delete the recipe in Mealie"):
            self.assertIn(words, history)
        self.assertNotIn("soup.jpg", history)  # everyone who may look sees History
        b.post(PAGE, {"do": "remove"})
        self.assertEqual((self.items(), len(self.fake.recipes)), ([], 5))

    def test_all_together(self):
        b = self.start()
        page = self.add(b, ("1.jpg", JPG + b"Stew"), ("2.pdf", PDF), ("3.jpg", JPG), how="together", tags="yes")
        self.assertIn("One recipe from 3 files", page)
        self.assertIn("may make new tags", page)
        self.assertIn("1 new recipe in Mealie.", self.yes(b))
        (sent,) = self.sent()
        self.assertEqual([f[:2] for f in sent["files"]], [("images", "page-1.jpg"), ("images", "page-3.jpg"), ("documents", "page-2.pdf")])
        self.assertEqual(sent["fields"], {"createNewOrganizers": "true"})
        page = self.add(b, ("1.jpg", JPG), ("2.txt", b"hello, this is text"), how="together")
        self.assertIn("Nothing was kept, because the files belong to one recipe", page)
        self.assertEqual((self.kept(), len(self.items())), ([], 1))

    def test_wrong_files(self):
        b = self.start()
        page = self.add(b, ("good.jpg", JPG), ("not.pdf", b"<html>not a pdf</html>"), ("empty.jpg", b""), ("run.jpg", b"MZ\x90\x00 a program that is long"))
        for words in ("1 file added to the list", "Not added: not.pdf: this is not a JPG", "Not added: empty.jpg: the file is empty", "Not added: run.jpg"):
            self.assertIn(words, page)
        self.assertEqual(len(self.kept()), 1)
        self.add(b, ("photo.pdf", PNG))
        self.assertEqual([f["kind"] for x in self.items() for f in x["files"]], ["jpg", "png"])  # the first bytes count, not the name
        self.assertIn("Choose at least one file first.", self.add(b))

    def test_limits(self):
        b = self.start()
        with mock.patch.multiple(import_page, MAX_FILE=1000, MAX_ALL=2500, MAX_FILES=4):
            page = self.add(b, ("big.jpg", JPG + b"x" * 1000), ("ok.jpg", JPG.ljust(1000, b"x")))
            self.assertIn("Not added: big.jpg: bigger than", page)
            self.assertEqual([p.stat().st_size for p in self.kept()], [1000])
            self.assertIn("With the files that are on the list already, that is too much", self.add(b, ("a.jpg", JPG.ljust(900)), ("b.jpg", JPG.ljust(900, b"b"))))
            self.assertEqual(len(self.kept()), 1)
            b.post(PAGE, {"do": "remove"})
            self.assertIn("That is too much at once", self.add(b, *((f"{n}.jpg", JPG) for n in range(5))))
            self.assertEqual((self.kept(), self.items()), ([], []))

    def test_body_limit_in_the_page(self):
        b = self.start()
        self.add(b, ("a.jpg", JPG + b"x" * 400_000))  # more than every other page takes
        self.assertEqual(len(self.kept()), 1)
        token = re.search(r'name="form_token" value="(\w+)"', b.get(PAGE).text)[1]

        def big():
            return {"form_token": token, "file": (io.BytesIO(JPG + b"x" * 400_000), "a.jpg")}
        self.assertEqual(b.raw_post("/blanks", big()).status_code, 413)
        self.assertEqual(self.browser().raw_post("/backup", big()).status_code, 413)  # room for a backup, but only for an admin
        self.assertEqual(b.raw_post("/photo", big()).status_code, 413)
        self.assertEqual(self.browser().raw_post(PAGE, big()).status_code, 413)  # not signed in
        with mock.patch.object(import_page, "MAX_BODY", 1000):
            r = b.raw_post(PAGE, big())
        self.assertEqual(r.status_code, 413)
        self.assertIn("At most 30 files, 20 MB each and 100 MB together", r.text)
        many = b.raw_post(PAGE, {"form_token": token, "file": [(io.BytesIO(JPG), "a.jpg") for _ in range(250)]})
        self.assertEqual(many.status_code, 413)
        self.assertEqual(b.raw_post(PAGE, {"do": "start", "form_token": "x"}).status_code, 400)

    def test_odd_names(self):
        b = self.start()
        names = ('../../etc/passwd<b>.jpg', 'a"b;c.jpg', "суп 🍲.jpg", "x" * 200 + ".jpg", "\u202egpj.exe.jpg")
        page = b.post(PAGE, {"do": "add", "file": [(io.BytesIO(JPG + b"R%d" % n), name) for n, name in enumerate(names)]}) and b.get(PAGE).text
        self.assertNotIn("<b>.jpg", page)
        self.assertIn("passwd&lt;b&gt;.jpg", page)
        self.assertIn("суп 🍲.jpg", page)
        self.assertNotIn("x" * 61, page)
        self.assertEqual(import_page.shown_name("C:\\fakepath\\me\n.jpg"), "me .jpg")
        self.assertNotIn("\u202e", page)
        self.assertEqual({p.parent for p in self.kept()}, {self.data / "imports"})
        self.assertIn("5 new recipes", self.yes(b))
        self.assertEqual({f[1] for s in self.sent() for f in s["files"]}, {"page-1.jpg"})
        self.assertNotIn("passwd", self.logs.getvalue())

    def test_mealie_says_no(self):
        b = self.start()
        self.add(b, ("a.jpg", JPG + b"One"), ("b.jpg", JPG + b"Two"), ("c.jpg", JPG + b"Three"))
        self.fake.fail_next("POST", ROUTE, ("answer", (400, {"detail": {"message": "No <AI> provider", "error": True, "exception": None}})))
        self.fake.fail_next("POST", ROUTE, 400)
        page = self.yes(b)
        self.assertIn("It said: No <AI> provider", page)
        self.assertNotIn("<AI>", b.get(PAGE).text)
        self.assertIn("Mealie made no recipe of it (400). Is an AI provider set up in Mealie", page)
        self.assertEqual((self.states(), len(self.kept())), (["failed", "failed", "made"], 2))
        b.post(PAGE, {"do": "again"})  # both, without choosing them again
        self.assertEqual((self.states(), len(self.sent())), (["waiting", "waiting", "made"], 3))
        self.assertIn("2 new recipes", self.yes(b))
        self.assertEqual((self.states(), self.kept()), (["made"] * 3, []))

    def test_an_old_mealie(self):
        for old, fault in ((True, None), (False, 404)):
            with self.subTest(old):
                b = self.start()
                b.post(PAGE, {"do": "remove"})
                self.add(b, ("a.jpg", JPG + b"a"), ("b.jpg", JPG + b"b"))
                self.fake.old = old
                if fault:
                    self.fake.fail_next("POST", ROUTE, fault)
                count = len(self.sent())
                page = self.yes(b)
                self.assertIn("Your Mealie is too old for this", page)
                self.assertIn("1 recipe not sent", page)
                self.assertEqual((self.states(), len(self.sent()) - count), (["failed", "waiting"], 1))

    def test_no_clear_answer_is_never_sent_again_by_itself(self):
        for fault, words in (("lost", "The connection to Mealie was lost"), ("drip", "did not answer in time"), (502, "Something went wrong in Mealie itself (error 502)"), (("body", b"oops"), "does not understand"),
                             (("body", b'{"a": 1}'), "does not understand")):
            with self.subTest(fault), mock.patch("companion.mealie.IMPORT_TIMEOUT", 0.5):
                b = self.start()
                b.post(PAGE, {"do": "remove"})
                self.add(b, ("a.jpg", JPG + b"One"), ("b.jpg", JPG + b"Two"))
                self.fake.fail_next("POST", ROUTE, fault)
                before = len(self.sent())
                page = self.yes(b)
                self.assertIn(words, page)
                self.assertIn("Look in Mealie first.", page)
                self.assertEqual((self.states(), len(self.sent()) - before, len(self.kept())), (["unsure", "waiting"], 1, 2))
                self.assertIn("Not sure whether a recipe was made from a file", self.text(b, "/history"))
                item = self.items()[0]
                b.post(PAGE, {"do": "again"})
                b.post(PAGE, {"do": "again", "id": item["id"]})
                b.post(PAGE, {"do": "again", "id": item["id"], "seen": import_page.mark([item]), "sure": "x"})
                self.assertEqual(self.states(), ["unsure", "waiting"])
                ask = b.post(PAGE, {"do": "ask", "id": item["id"]}).text
                self.assertIn("Did you look in Mealie?", ask)
                form = dict(re.findall(r'name="(id|seen|sure)" value="(\w+)"', ask))
                b.post(PAGE, {"do": "again", **form})
                self.assertEqual((self.states(), len(self.sent()) - before), (["waiting", "waiting"], 1))

    def test_restart_in_the_middle(self):
        b = self.start()
        self.add(b, ("a.jpg", JPG + b"One"), ("b.jpg", JPG + b"Two"))
        on_disk = []
        self.fake.during_import = lambda: on_disk.append(self.states())
        self.yes(b)
        self.assertEqual(on_disk, [["sending", "waiting"], ["made", "sending"]])  # before Mealie is asked
        b.post(PAGE, {"do": "remove"})
        self.add(b, ("a.jpg", JPG + b"One"))
        import_page._change(self.data, lambda items: items[0].update(state="sending"))
        count = len(self.sent())
        self.site()  # as after a restart
        b = self.signed_in()
        page = self.text(b)
        self.assertIn("Companion could not note how this one ended", page)
        self.assertNotIn("Yes, make", page)
        b.post(PAGE, {"do": "start", "seen": import_page.mark([])})
        self.finish()
        self.assertEqual(len(self.sent()), count)
        self.assertIn("Did you look in Mealie?", b.post(PAGE, {"do": "ask", "id": self.items()[0]["id"]}).text)

    def test_stop_and_two_starts(self):
        b, other = self.start(), None
        self.add(b, ("a.jpg", JPG + b"One"), ("b.jpg", JPG + b"Two"))
        busy, go = threading.Event(), threading.Event()
        self.fake.during_import = lambda: (busy.set(), go.wait(10))
        seen = self.seen(b)
        self.yes(b, wait=False)
        self.assertTrue(busy.wait(10))
        page = self.text(b)
        self.assertIn("0 of 2 recipes done", page)
        self.assertIn('value="stop"', page)
        other = self.signed_in()
        other.post(PAGE, {"do": "start", "seen": seen})
        b.post(PAGE, {"do": "remove"})  # what is being sent stays on the list
        self.assertEqual(self.states(), ["sending"])
        self.add(b, ("c.jpg", JPG + b"Later"))
        b.post(PAGE, {"do": "stop"})
        self.assertIn("Stopping after this recipe", self.text(b))
        go.set()
        self.finish()
        self.assertIn("Stopped, as you asked.", self.text(b))
        self.assertEqual((self.states(), len(self.sent())), (["made", "waiting"], 1))
        b.post(PAGE, {"do": "start", "seen": seen})  # an old page
        self.finish()
        self.assertIn("the list is different now from what you saw", self.text(b))
        self.assertEqual(len(self.sent()), 1)

    def test_nothing_is_sent_when_it_may_not(self):
        b = self.start(DRY_RUN="true")
        page = self.add(b, ("a.jpg", JPG))
        self.assertIn("The dry run is on, so nothing is changed in Mealie.", page)
        self.assertRegex(page, r'value="start" disabled')

        def refused(words):
            b.post(PAGE, {"do": "start", "seen": self.seen(b)})
            self.finish()
            self.assertIn(words, self.text(b))
            self.assertEqual((self.sent(), self.states()), ([], ["waiting"]))
        refused("Nothing was sent. The dry run is on")
        save_changes(self.data, {"DRY_RUN": "false"})
        with mock.patch.object(merge, "open_record", return_value=("x", {})):
            refused("Nothing was sent. A merge has to be looked at first")
        self.fake.user["groupId"], group = "another", self.fake.user["groupId"]
        write_json(self.data / server.SERVER_FILE, {"id": server.identity({"groupId": group}), "since": "x"})
        b.post(PAGE, {"do": "start", "seen": self.seen(b)})
        self.finish()
        self.assertIn("This looks like another Mealie", self.text(b))
        self.assertEqual(self.sent(), [])
        self.fake.user["groupId"] = group
        write_json(self.data / server.SERVER_FILE, {"id": server.identity({"groupId": group}), "since": "x"})
        stop_writes(self.data, "a test", NOW)
        refused("Nothing was sent. Companion has stopped changing recipes (a test)")

    def test_dry_run_on_in_the_middle(self):
        b = self.start()
        self.add(b, ("a.jpg", JPG + b"One"), ("b.jpg", JPG + b"Two"))
        self.fake.during_import = lambda: save_changes(self.data, {"DRY_RUN": "true"})
        self.assertIn("The dry run is on", self.yes(b))
        self.assertEqual((self.states(), len(self.sent())), (["made", "waiting"], 1))

    def test_another_mealie_since(self):
        b = self.start()
        self.add(b, ("a.jpg", JPG))
        seen = self.seen(b)
        with mock.patch.object(server, "fresh_mark", return_value="new"):
            self.assertIn("for the Mealie that Companion was connected to before", self.text(b))
            b.post(PAGE, {"do": "start", "seen": seen})
            self.finish()
            self.assertEqual(self.sent(), [])
            b.post(PAGE, {"do": "remove"})
        self.assertEqual(self.kept(), [])

    def test_a_paused_ai_is_said_and_holds_nothing_back(self):
        """Mealie has an AI of its own; it may be the same one."""
        b = self.start()
        self.assertNotIn("If Mealie uses the same one", self.add(b, ("a.jpg", JPG + b"One")))
        self.assertNotIn("Companion only handles some recipes", self.text(b))
        ai_pause.start(self.data, "in_use", "", 10, NOW)
        self.assertIn("If Mealie uses the same one", self.text(b))
        self.yes(b)
        self.assertEqual(self.states(), ["made"])

    def test_mealie_away_sends_nothing(self):
        b = self.start()
        self.add(b, ("a.jpg", JPG))
        self.fake.fail_next("GET", "/api/users/self", 500, times=9)
        self.assertIn("nothing more was sent", self.yes(b))
        self.assertEqual((self.sent(), self.states()), ([], ["waiting"]))

    def test_who_may(self):
        b = self.start()
        robin = self.signed_in("robin")
        uid = next(uid for uid, p in self.page.people.load()["people"].items() if p["username"] == "robin")

        def allow(*can):
            self.page.people.save_person(uid, NO_ACCESS, {k: k in can for k in PERMISSIONS}, person_mark(self.page.people.load(), uid))
        self.add(b, ("secret.jpg", JPG))
        for can in ((SEE,), (SETTINGS,), (APPROVE, UNDO)):  # what Family may do is not enough
            allow(*can)
            self.assertNotIn('href="/import"', robin.get("/").text)
            self.assertEqual(robin.get(PAGE).status_code, 403)
            self.assertEqual(robin.post(PAGE, {"do": "remove"}, page="/").status_code, 403)
        allow(IMPORT)
        self.assertIn('href="/import"', robin.get("/").text)
        self.assertNotIn("secret.jpg", self.text(robin))
        robin.post(PAGE, {"do": "start", "seen": self.seen(b)})
        robin.post(PAGE, {"do": "remove", "id": self.items()[0]["id"]})
        self.finish()
        self.assertEqual((self.states(), self.sent()), (["waiting"], []))

    def test_permission_taken_away_in_the_middle(self):
        self.start()
        robin = self.signed_in("robin")
        uid = next(uid for uid, p in self.page.people.load()["people"].items() if p["username"] == "robin")

        def allow(*can):
            self.page.people.save_person(uid, NO_ACCESS, {k: k in can for k in PERMISSIONS}, person_mark(self.page.people.load(), uid))
        allow(IMPORT)
        self.add(robin, ("a.jpg", JPG + b"a"), ("b.jpg", JPG + b"b"))
        real = import_page._send

        def then_take_away(*a):
            allow(SEE)
            return real(*a)
        with mock.patch.object(import_page, "_send", then_take_away):
            self.yes(robin, wait=False)
            self.finish()
        self.assertEqual((len(self.sent()), self.states()), (1, ["made", "waiting"]))

    def test_the_same_file_twice(self):
        b = self.start()
        page = self.add(b, ("a.jpg", JPG + b"a"), ("again.jpg", JPG + b"a"))
        self.assertIn("again.jpg: this file is on the list already", page)
        self.assertIn("a.jpg: this file is on the list already", self.add(b, ("a.jpg", JPG + b"a")))
        self.assertEqual((len(self.items()), len(self.kept())), (1, 1))
        self.yes(b)
        self.assertIn("a recipe was made of this file before", self.add(b, ("a.jpg", JPG + b"a")))
        self.assertEqual(self.states(), ["made", "waiting"])

    def test_what_the_last_run_said_goes_when_the_list_changes(self):
        b = self.start()
        self.add(b, ("a.jpg", JPG + b"a"), ("b.jpg", JPG + b"b"))
        self.fake.fail_next("POST", ROUTE, 400)
        page = self.yes(b)
        self.assertIn("1 new recipe in Mealie. 1 not made.", page)
        self.assertIn("1 new recipe in Mealie. 1 not made.", self.text(b))
        self.assertNotIn("1 not made.", self.add(b, ("c.jpg", JPG + b"c")))
        self.assertEqual(self.states(), ["failed", "made", "waiting"])

    def test_an_old_question_does_not_count_for_a_new_try(self):
        b = self.start()
        self.add(b, ("a.jpg", JPG))
        self.fake.fail_next("POST", ROUTE, 500, times=2)
        self.yes(b)
        item = self.items()[0]["id"]
        asked = b.post(PAGE, {"do": "ask", "id": item}).text
        old = dict(re.findall(r'name="(id|seen|sure)" value="(\w+)"', asked))
        b.post(PAGE, {"do": "again", **old})
        self.assertEqual(self.states(), ["waiting"])
        self.yes(b)
        self.assertEqual(self.states(), ["unsure"])
        b.post(PAGE, {"do": "again", **old})
        self.assertEqual(self.states(), ["unsure"])

    def test_names_of_recipes_and_odd_answers(self):
        self.assertEqual(import_page._short("Fish and/or chips 👨\u200d🍳"), "Fish and/or chips 👨\u200d🍳")
        b = self.start()
        with mock.patch("companion.mealie.MealieClient.get_recipe", lambda *a: {}):
            self.add(b, ("a.jpg", JPG))
            self.yes(b)
        self.assertEqual(self.states(), ["made"])
        self.assertIn("Clear this list", self.text(b))
        self.add(b, ("b.jpg", JPG + b"b"))
        with mock.patch("companion.mealie.MealieClient.create_from_files", side_effect=PermissionError("no")):
            self.assertIn("could not read the file to its end", self.yes(b))
        self.assertEqual(self.states(), ["made", "unsure"])

    def test_old_files_go(self):
        b = self.start()
        self.add(b, ("a.jpg", JPG))
        lost = self.data / "imports" / ("0" * 32)
        lost.write_bytes(b"x")
        os.utime(lost, (NOW.timestamp(), NOW.timestamp()))
        self.page.now = lambda: NOW + timedelta(minutes=30)
        self.page.clean_files()
        self.assertEqual(len(self.kept()), 2)
        self.page.now = lambda: NOW + timedelta(days=6, hours=23)
        self.page.clean_files()
        self.assertEqual((len(self.kept()), len(self.items())), (1, 1))
        self.page.now = lambda: NOW + timedelta(days=7)
        self.page.clean_files()
        self.assertEqual((self.kept(), self.items()), ([], []))

    def test_a_damaged_list_is_kept_and_said(self):
        b = self.start()
        self.assertNotIn("damaged", self.add(b, ("a.jpg", JPG)))
        path = self.data / "imports" / import_page.FILE
        for n, (text, name) in enumerate((('{"items": [', "list.json.damaged"), ('{"items": [{"id": 1}]}', "list.json.2.damaged")), 1):
            path.write_text(text)
            page = self.text(b)
            self.assertIn("The list of files was damaged, so it started empty again.", page)
            self.assertIn(f"imports/{name}", page)
            self.assertEqual((path.with_name(name).read_text(), self.items(), self.sent()), (text, [], []))
        file, now = self.kept()[0], datetime.now(timezone.utc)
        os.utime(file, (now.timestamp(), now.timestamp()))
        self.page.now = lambda: now + timedelta(days=6)
        self.page.clean_files()
        self.assertEqual(self.kept(), [file])  # as long as the list it was on
        page = self.add(b, ("b.jpg", JPG + b"b"))  # the page works on
        self.assertIn("Make 1 recipe?", page)
        self.assertIn("damaged", page)
        self.page.now = lambda: now + timedelta(days=7, minutes=1)
        self.page.clean_files()
        self.assertNotIn(file, self.kept())
        self.assertNotIn("damaged", self.text(b))
        self.assertTrue(path.with_name("list.json.damaged").exists())

    def test_the_list_is_damaged_while_files_are_sent(self):
        b = self.start()
        self.add(b, *((f"{n}.jpg", JPG + n.encode()) for n in ("a", "b", "c")))
        self.fake.during_import = lambda: (self.data / "imports" / import_page.FILE).write_text('{"items": [')
        page = self.yes(b)
        self.assertIn("1 new recipe in Mealie. 2 recipes not sent. The list of files was damaged in the meantime. Choose the files that were not sent again.", page)
        self.assertEqual((len(self.sent()), self.items()), (1, []))

    def test_one_that_was_removed_is_no_damage(self):
        b = self.start()
        self.add(b, ("a.jpg", JPG + b"a"), ("b.jpg", JPG + b"b"))
        last = self.items()[1]["id"]
        self.fake.during_import = lambda: import_page.remove(self.data, self.items()[1]["who"], last, busy=lambda: True)
        page = self.yes(b)
        self.assertIn("1 new recipe in Mealie.", page)
        self.assertNotIn("not sent", page)

    def test_not_in_a_backup(self):
        from companion import backup
        b = self.start()
        self.add(b, ("grandma.jpg", JPG))
        self.assertNotIn("grandma", str(backup.make(self.data, self.page.config())))


class ServerTests(ImportTest):
    """The cap of the web server itself, which works before the page does."""

    def test_only_this_page_for_who_may(self):
        b = self.start()
        token = re.search(r'name="form_token" value="(\w+)"', b.get(PAGE).text)[1]
        cookies = {c.key: c.value for c in b.client._cookies.values()}
        web = WebServer(self.page, 0, host="127.0.0.1")
        self.addCleanup(web.stop)
        with tempfile.TemporaryDirectory() as tmp:
            file = Path(tmp) / "f"
            file.write_bytes(JPG + b"Big" + b" " * (3 * MAX_BODY))
            kind, size, body = multipart({"form_token": token, "do": "add", "how": "each"}, [("file", "a.jpg", "image/jpeg", file)])
            raw = b"".join(body)
        self.assertEqual(len(raw), size)

        def post(path, signed_in=True, length=None):
            line = http.client.HTTPConnection("127.0.0.1", web.port, timeout=10)
            self.addCleanup(line.close)
            line.putrequest("POST", path)
            line.putheader("Content-Type", kind)
            line.putheader("Content-Length", str(length or size))
            line.putheader("Cookie", "; ".join(f"{k}={v}" for k, v in cookies.items() if signed_in or k != SESSION_COOKIE))
            line.endheaders()
            if length is None:
                try:
                    line.send(raw)
                except OSError:  # it said no already
                    pass
            answer = line.getresponse()
            return answer.status, answer.read().decode()
        self.assertEqual(post("/import", length=import_page.MAX_BODY + 1)[0], 413)
        self.assertIn("At most 30 files", post("/import", length=import_page.MAX_BODY + 1)[1])
        for path in ("/blanks", "/import/", "/backup/", "/sign-in", "/api/v1/jobs"):
            self.assertEqual(post(path, length=size)[0], 413, path)
        self.assertEqual(post("/import", signed_in=False, length=size)[0], 413)
        self.assertEqual(post("/backup", signed_in=False, length=size)[0], 413)
        self.assertEqual(post("/backup", length=backup.MAX_BODY + 1)[0], 413)
        self.assertEqual(self.kept(), [])
        self.assertEqual(post("/import")[0], 303)
        self.assertEqual(len(self.kept()), 1)


class FormTests(unittest.TestCase):
    def setUp(self):
        self.fake = FakeMealie().start()
        self.addCleanup(self.fake.stop)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.file = Path(tmp.name) / "f"

    def test_names_do_not_break_the_headers(self):
        self.file.write_bytes(b"\r\n--companion\r\n\x00\xff")
        for name, want in (('a"b.jpg', "a%22b.jpg"), ("a\r\nX-Evil: 1.jpg", "a%0D%0AX-Evil: 1.jpg"), ("суп.jpg", "суп.jpg")):
            kind, size, body = multipart({"x": "1"}, [("images", name, "image/jpeg", self.file)])
            raw = b"".join(body)
            self.assertEqual(len(raw), size)
            head = raw.split(b"\r\n\r\n")[1].split(b"\r\n", 1)[1]
            self.assertEqual(head.count(b"\r\n"), 2)
            self.assertIn(f'filename="{want}"\r\n'.encode(), head)

    def test_the_boundary_is_not_in_a_file(self):
        self.file.write_bytes(b"x" * (256 * 1024 - 20) + b"companion-" + b"aa" * 24)  # over the edge of two pieces
        with mock.patch.object(httpclient.secrets, "token_hex", side_effect=["aa" * 24, "bb" * 24]):
            self.assertIn("bb" * 24, multipart({}, [("images", "a", "image/jpeg", self.file)])[0])

    def test_never_tried_again(self):
        self.file.write_bytes(b"x")
        http = JsonClient(self.fake.url, {"Authorization": f"Bearer {self.fake.token}"}, sleep=lambda s: None)
        for fault in (500, 429, "drop"):
            self.fake.fail_next("POST", ROUTE, fault)
            before = self.fake.count("POST", ROUTE)
            with self.assertRaises(HttpError):
                http.send_files(ROUTE, {}, [("images", "a.jpg", "image/jpeg", self.file)], total=5)
            self.assertEqual(self.fake.count("POST", ROUTE) - before, 1)


if __name__ == "__main__":
    unittest.main()
