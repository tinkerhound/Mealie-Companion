"""A missing photo from the recipe's own page (photo.py, writer.add_photo, the page Missing photo)."""

import copy
import html
import io
import json
import random
import re
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from companion import photo, writer
from companion.commands import undo_cmd
from companion.config import load_config, load_saved, save_changes
from companion.health import HARD
from companion.history import recipe_changes, undoable
from companion.httpclient import HttpError
from companion.mealie import LeaveAlone, MealieClient
from companion.people import APPROVE, NO_ACCESS, PERMISSIONS, SEE, person_mark
from companion.photo import published, usable
from companion.state import stop_writes, writes_stopped
from companion.store import FAILED, PENDING, UNDONE, WRITTEN, SnapshotStore, utc_now, write_json
from companion.writer import (EditedMeanwhile, EditedSince, LeftAlone, PhotoUnclear, UndoRefused, VerifyError, add_photo, apply_change, take_back_undo, undo)
from tests.fake_mealie import TINY_PHOTO, TOKEN, FakeMealie
from tests.test_web import WebTest

URL = "https://example.com/pie"
PIC = "https://img.example.com/pie.jpg"
IMAGE = "/api/recipes/apple-pie/image"


def pic(value):
    return published({"image": value}, URL)


class PublishedTests(unittest.TestCase):
    def test_the_shapes(self):
        for value in (PIC, [PIC, "https://example.com/2.jpg"], {"@type": "ImageObject", "url": PIC}, {"contentUrl": PIC}, [{"url": [PIC]}], {"url": {"url": PIC}},
                      [None, 5, {"width": 3}, PIC], {"url": "javascript:x", "contentUrl": PIC}):
            self.assertEqual(pic(value), PIC, value)

    def test_the_largest_when_sizes_are_given(self):
        small = {"url": "https://example.com/s.jpg", "width": 100, "height": 100}
        for size in ({"width": 1200, "height": 800}, {"width": "1200px", "height": "800"}, {"width": {"value": 1200}}):
            self.assertEqual(pic([small, {"url": PIC, **size}]), PIC, size)
        self.assertEqual(pic(["https://example.com/a.jpg", small]), small["url"])
        self.assertEqual(pic([small, {"url": PIC, "width": True, "height": float("nan")}]), small["url"])

    def test_the_largest_copy_of_the_same_picture_by_its_name(self):
        at = "https://example.com/up/"
        for names, right in ((["a-225x225.jpeg", "a-260x195.jpeg", "a-320x180.jpeg", "a.jpeg"], "a.jpeg"), (["a-225x225.jpg", "a-1200x900.jpg", "a-480x270.jpg"], "a-1200x900.jpg"),
                             (["a-225x225.jpg", "b.jpg", "b-900x900.jpg"], "a-225x225.jpg"), (["a.jpg", "b-900x900.jpg"], "a.jpg"),
                             (["a-225x225.jpg?w=1", "a.jpg?w=1"], "a.jpg?w=1"), (["a-225x225.jpg"], "a-225x225.jpg")):
            self.assertEqual(published({"image": [at + n for n in names]}, "https://example.com/cake"), at + right, names)

    def test_addresses_as_sites_write_them(self):
        self.assertEqual(pic("//cdn.example.com/a.jpg"), "https://cdn.example.com/a.jpg")
        self.assertEqual(pic("/a.jpg"), "https://example.com/a.jpg")
        for given, whole in (("a.jpg", "blog/a.jpg"), ("./a.jpg", "blog/a.jpg"), ("../img/a", "img/a"), ("images/a.WEBP?w=2", "blog/images/a.WEBP?w=2")):
            self.assertEqual(published({"image": given}, "https://example.com/blog/cake"), "https://example.com/" + whole)
        for text in ("none", "a nice photo.jpg", "example.com/a.jpg", "data:image/a.jpg"):
            self.assertEqual(published({"image": text}, "https://example.com/blog/cake"), "", text)
        self.assertEqual(pic("https://example.com/a?w=1&amp;copy=2"), "https://example.com/a?w=1&copy=2")

    def test_only_what_mealie_may_be_sent_to(self):
        for bad in ("", "data:image/png;base64,AA", "javascript:alert(1)", "ftp://example.com/a", "https://u:p@example.com/a", 'https://example.com/"a', "https://example.com/a b",
                    "http://localhost/a", "http://127.0.0.1/a", "http://192.168.1.4/a", "http://10.1/a", "http://0x7f.0x1/a", "http://[::1]/a", "http://[::ffff:10.0.0.1]/a",
                    "http://nas.local/a", "http://nas.local./a", "http://127.0.0。1/a", "http://169.254.169。254/a", "http://nas.local。/a", "http://nas.ｌocal/a", "http://router.home/a", "http://224.0.0.1/a",
                    "http://[bad/a", "https://example.com/" + "a" * 3000, None, 4, {}, []):
            self.assertEqual(usable(bad), "", bad)
            self.assertEqual(pic([bad]), "", bad)
        self.assertEqual(usable("http://8.8.8.8/a"), "http://8.8.8.8/a")
        self.assertEqual(usable("https://bücher.example.com/a"), "https://bücher.example.com/a")

    def test_random_garbage(self):
        rnd = random.Random(146)

        def make(depth):
            kind = rnd.randrange(8 if depth < 7 else 5)
            if kind < 5:
                return rnd.choice([None, True, -1, float("inf"), 10 ** 400, "", "//", "http://[", "https://a.b\u202e", "&#1;", "//[x", PIC, "9" * 5000])
            return [make(depth + 1) for _ in range(3)] if kind == 5 else {k: make(depth + 1) for k in rnd.sample(["url", "contentUrl", "width", "height", "value"], 3)}
        for _ in range(3000):
            found = pic(make(0))
            self.assertTrue(found == "" or usable(found) == found)


class WriterTests(unittest.TestCase):
    def setUp(self):
        self.fake = FakeMealie().start()
        self.addCleanup(self.fake.stop)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.data = Path(tmp.name)
        self.store = SnapshotStore(self.data)
        self.client = MealieClient(self.fake.url, TOKEN, timeout=1, backoff=0, sleep=lambda s: None, leave_alone=LeaveAlone("hands off"))
        self.live = self.fake.recipes[self.fake.add_recipe("Apple Pie", ["2 cups flour"], steps=["Bake."], extras={"mine": "stays"})["slug"]]
        self.rid = self.live["id"]

    def read(self):
        return self.client.get_recipe(self.rid)

    def add(self, **more):
        return add_photo(self.client, self.store, self.read(), PIC, **more)

    def undo(self, **more):
        return undo(self.client, self.store, self.rid, **more)

    def servings(self, n):
        return apply_change(self.client, self.store, self.read(), {"recipeServings": n}, feature="servings")

    def person(self, **changes):
        self.live.update(changes, updatedAt=self.fake.now())

    def snaps(self):
        return [(s["feature"], s["status"]) for _, s in self.store.history(self.rid)]

    def posts(self):
        return self.fake.count("POST", IMAGE)

    def test_add_and_undo(self):
        same = {k: v for k, v in self.live.items() if k not in ("image", "updatedAt", "dateUpdated", "recipeInstructions")}
        self.add()
        [asked] = [r for r in self.fake.requests if r["method"] == "POST"]
        self.assertEqual((asked["path"], asked["body"]), (IMAGE, {"url": PIC, "includeTags": False, "includeCategories": False}))
        self.assertTrue(self.live["image"])
        [(path, snap)] = self.store.history(self.rid)
        self.assertEqual((snap["status"], snap["imageAfter"], snap["updatedAtAfter"], snap["old"]), (WRITTEN, self.live["image"], self.live["updatedAt"], {"image": None}))
        self.undo(only=path.name)
        self.assertIsNone(self.live["image"])
        self.assertEqual({k: self.live[k] for k in same}, same)
        self.assertEqual(self.snaps(), [("photo", UNDONE), ("undo", WRITTEN)])
        self.assertEqual(self.fake.count("PATCH"), 0)

    def test_refusals_ask_nothing(self):
        base = self.read()
        self.assertTrue(add_photo(self.client, self.store, base, PIC, dry_run=True).dry_run)
        self.person(description="new")
        with self.assertRaises(EditedMeanwhile):
            add_photo(self.client, self.store, base, PIC)
        self.assertEqual(self.snaps(), [("photo", FAILED)])
        self.person(image="mine")
        with self.assertRaises(EditedMeanwhile):
            self.add()
        self.person(image="no image", tags=[self.fake.add_tag("Hands Off")])
        with self.assertRaises(LeftAlone):
            self.add()
        self.person(tags=[], extras={writer.MARKERS["easy"]: "x"})
        with self.assertRaises(LeftAlone):
            self.add()
        self.assertEqual(self.posts(), 0)

    def test_a_photo_that_came_without_a_new_time_is_not_replaced(self):
        base = self.read()
        self.live["image"] = "mine"
        with self.assertRaises(EditedMeanwhile):
            add_photo(self.client, self.store, base, PIC)
        self.assertEqual((self.posts(), self.live["image"]), (0, "mine"))

    def test_a_clear_refusal_changed_nothing(self):
        self.fake.bad_images.add(PIC)
        with self.assertRaises(HttpError):
            self.add()
        self.assertEqual((self.snaps(), self.posts()), ([("photo", FAILED)], 1))

    def test_a_photo_after_a_lost_answer_is_not_called_ours(self):
        self.fake.fail_next("POST", IMAGE, "lost")
        with self.assertRaises(PhotoUnclear):
            self.add()
        self.assertEqual((self.snaps(), self.posts()), ([("photo", PENDING)], 1))
        self.assertTrue(self.live["image"])

    def test_someones_own_photo_during_a_lost_request_stays(self):
        def person_was_first(slug, url):
            self.person(image="mine")
            raise HttpError("timeout", "no answer")
        self.client.add_photo = person_was_first
        with self.assertRaises(PhotoUnclear):
            self.add()
        with self.assertRaises(UndoRefused):
            self.undo(force=True)
        self.assertEqual((self.live["image"], undoable(self.data, self.rid)), ("mine", set()))

    def test_no_answer_and_no_photo_stays_pending(self):
        for fault in ("drop", 500, 408):
            self.fake.fail_next("POST", IMAGE, fault)
            with self.assertRaises(PhotoUnclear):
                self.add()
            self.assertEqual(self.snaps()[-1], ("photo", PENDING))
        self.assertEqual([s for _, s in self.snaps()], [FAILED, FAILED, PENDING])  # a new try, and the ones before it never came
        self.person(image="mine")  # a photo that turns up later may be anyone's
        with self.assertRaises(UndoRefused):
            self.undo(force=True)
        self.assertEqual((self.live["image"], undoable(self.data, self.rid)), ("mine", set()))

    def test_no_answer_while_someone_edits(self):
        self.fake.patch_mutator = lambda r: r.update(description="edited")
        self.fake.fail_next("POST", IMAGE, "lost")
        with self.assertRaises(PhotoUnclear):
            self.add()
        self.assertEqual(self.snaps(), [("photo", PENDING)])

    def test_the_read_after_it_fails(self):
        base, real, n = self.read(), self.client.get_recipe, []

        def get(key):
            n.append(key)
            if len(n) == 2:
                raise HttpError("network", "away")
            return real(key)
        self.client.get_recipe = get
        with self.assertRaises(PhotoUnclear):
            add_photo(self.client, self.store, base, PIC)
        self.assertEqual(self.snaps(), [("photo", PENDING)])

    def test_anything_else_that_changed_is_a_problem(self):
        for change in ({"recipeServings": 9}, {"image": "no image"}):
            self.person(image=None)
            self.fake.patch_mutator = lambda r: r.update(change)
            with self.assertRaises(VerifyError):
                self.add()
            self.assertEqual(self.snaps()[-1], ("photo", WRITTEN))

    def test_someone_elses_photo_is_never_deleted_and_older_changes_can_still_be_undone(self):
        for theirs in ("mine", None):
            with self.subTest(theirs):
                self.person(image=None, recipeServings=4)
                older = self.servings(6).snapshot
                photo_path = self.add().snapshot
                self.assertEqual(undoable(self.data, self.rid), {f"{self.rid}/{photo_path.name}"})
                self.person(image=theirs)
                for force in (False, True):
                    with self.assertRaisesRegex(UndoRefused, "someone put in another" if theirs else "not there any more"):
                        self.undo(only=photo_path.name, force=force)
                self.assertEqual(undoable(self.data, self.rid), {f"{self.rid}/{older.name}"})
                self.assertEqual([c.undo_next for c in recipe_changes(self.data)][:2], [False, True])
                with self.assertRaises(EditedSince):
                    self.undo(only=older.name)
                self.undo(only=older.name, force=True)
                self.assertEqual((self.live["recipeServings"], self.live["image"]), (4, theirs))
        self.assertEqual(self.fake.count("DELETE"), 0)

    def test_changes_before_and_after_it_are_undone_one_by_one(self):
        self.servings(6), self.add(), self.servings(8)
        self.undo()
        self.assertEqual((self.live["recipeServings"], bool(self.live["image"])), (6, True))
        self.undo()
        self.assertEqual((self.live["recipeServings"], self.live["image"]), (6, None))
        self.undo()
        self.assertEqual(self.live["recipeServings"], 4)

    def test_an_edit_survives_and_the_older_undo_still_asks(self):
        for when in ("before", "after"):
            with self.subTest(when):
                self.person(image=None)
                self.servings(6)
                if when == "before":
                    self.person(recipeServings=7)
                self.add()
                if when == "after":
                    self.person(recipeServings=7)
                self.undo()  # asks nothing: only the photo goes
                self.assertEqual((self.live["recipeServings"], self.live["image"]), (7, None))
                with self.assertRaises(EditedSince):
                    self.undo()
                self.undo(force=True)

    def test_the_undo_can_not_be_taken_back(self):
        self.add(), self.undo()
        with self.assertRaises(UndoRefused):
            take_back_undo(self.client, self.store, self.rid)
        self.assertEqual(undoable(self.data, self.rid), set())
        self.servings(6), self.undo()
        take_back_undo(self.client, self.store, self.rid)
        self.assertEqual(self.live["recipeServings"], 6)

    def test_undo_without_an_answer(self):
        self.add()
        self.fake.fail_next("DELETE", IMAGE, "drop")
        with self.assertRaises(HttpError):
            self.undo()
        self.assertEqual(self.snaps(), [("photo", WRITTEN), ("undo", PENDING)])
        self.fake.fail_next("DELETE", IMAGE, "lost")
        self.undo()
        self.assertEqual((self.snaps()[0], self.live["image"]), (("photo", UNDONE), None))

    def test_the_command(self):
        self.add()
        out = io.StringIO()
        undo_cmd(load_config({"DATA_DIR": str(self.data), "MEALIE_URL": self.fake.url, "MEALIE_TOKEN": TOKEN}), "apple-pie", False, out)
        self.assertIn("the photo that Companion added to Apple Pie is removed", out.getvalue())


class PageTests(WebTest):
    def start(self, **env):
        self.connected(**env)
        self.live = self.fake.recipes[self.fake.add_recipe("Apple Pie", ["2 cups flour"], steps=["Bake."])["slug"]]
        self.live["orgURL"], self.live["image"] = URL, "no image"
        self.fake.pages[URL] = {"@type": "Recipe", "name": "Pie", "image": [PIC]}
        self.at = f"/photo?id={self.live['id']}"
        return self.signed_in()

    def text(self, b, path=None):
        r = b.get(path or self.at)
        self.assertEqual(r.status_code, 200)
        return html.unescape(r.text)

    def wait(self):
        for _ in range(500):
            if not self.page.jobs.busy():
                return
            time.sleep(0.02)
        self.fail("the job did not end")

    def look(self, b):
        self.assertEqual(b.post("/photo", {"do": "look", "id": self.live["id"]}, page=self.at).status_code, 303)
        self.wait()
        return self.text(b)

    def add(self, b, page):
        seen = re.search(r'name="seen" value="(\w+)"', page)[1]
        self.assertEqual(b.post("/photo", {"do": "add", "id": self.live["id"], "seen": seen}, page=self.at).status_code, 303)
        return self.text(b)

    def posts(self):
        return self.fake.count("POST", IMAGE)

    def ask(self, b, page):
        """The question "Do this one for real?", and what its Yes sends."""
        r = b.post("/photo", {"do": "ask", "id": self.live["id"], "seen": re.search(r'name="seen" value="(\w+)"', page)[1]}, page=self.at)
        self.assertEqual(r.status_code, 200)
        card = html.unescape(r.text)
        return card, {"do": "add", **{k: re.search(rf'name="{k}" value="([^"]*)"', card)[1] for k in ("id", "seen", "sure")}}

    def send(self, b, data):
        self.assertEqual(b.post("/photo", data, page=self.at).status_code, 303)
        return self.text(b)

    def test_from_whats_missing_to_undo(self):
        b = self.start()
        b.post("/whats-missing", {"do": "look"})
        self.wait()
        self.assertIn(f'href="{self.at}"', self.text(b, "/whats-missing"))
        page = self.look(b)
        self.assertIn(f'<a href="{PIC}" target="_blank" rel="noopener noreferrer">See it on img.example.com</a>', page)
        self.assertNotIn(f'src="{PIC}', page)
        self.assertEqual(self.posts(), 0)
        page = self.add(b, page)
        self.assertIn("Apple Pie has a photo now, from img.example.com.", page)
        self.assertNotIn("could not get the picture back", page)
        self.assertNotIn("Look up the photo", page)
        shown = re.search(r'<img class="photo" src="([^"]+)"', page)[1]
        r = b.get(shown)
        self.assertEqual((r.data, r.content_type), (TINY_PHOTO, "image/webp"))
        self.assertNotIn(f'href="{self.at}"', self.text(b, "/whats-missing"))
        history = self.text(b, "/history")
        self.assertIn("Photo added", history)
        self.assertIn("From: img.example.com", history)
        [change] = recipe_changes(self.data)
        ask = html.unescape(b.post("/history", {"do": "ask", "id": change.id}).text)
        self.assertIn("The photo that Companion added comes off", ask)
        self.assertNotIn("You can take this undo back", ask)
        b.post("/history", {"do": "undo", "id": change.id})
        self.assertIsNone(self.live["image"])
        page = self.text(b, "/history")
        self.assertIn("Undone: photo added", page)
        self.assertNotIn("Put back", page)
        self.assertIn("Add this photo", self.text(b))

    def test_what_changed_since_is_refused(self):
        b = self.start()
        page = self.look(b)
        self.live["updatedAt"] = self.fake.now()
        self.assertIn("different now from what you saw", self.add(b, page))
        page = self.text(b)
        self.live["image"] = "mine"
        self.assertIn("has a photo by now", self.add(b, page))
        self.live["image"] = None
        stop_writes(self.data, "a test", utc_now())
        self.assertIn("stopped changing recipes", self.add(b, page))
        self.assertEqual((self.posts(), recipe_changes(self.data)), (0, []))

    def test_a_dry_run(self):
        b = self.start(DRY_RUN="true")
        page = self.look(b)
        self.assertIn("Do this one for real", page)
        self.assertNotIn("Add this photo", page)
        b.post("/photo", {"do": "add", "id": self.live["id"], "seen": photo.mark(self.live, PIC)}, page=self.at)
        self.assertIn("the dry run is on", self.text(b))
        self.assertEqual((self.posts(), recipe_changes(self.data)), (0, []))

    def test_one_for_real_in_a_dry_run(self):
        b = self.start(DRY_RUN="true")
        other = self.fake.recipes[self.fake.add_recipe("Plum Pie", ["2 cups flour"], steps=["Bake."])["slug"]]
        other.update(orgURL=URL, image="no image")
        before, settings = copy.deepcopy(other), (self.data / "settings.yml").read_text()
        card, yes = self.ask(b, self.look(b))
        for words in ("Do Apple Pie for real?", "Mealie fetches exactly this photo", f'href="{PIC}"', "The dry run stays on for all others", "undo can't be taken back itself", "Yes, change this one"):
            self.assertIn(words, card)
        self.assertEqual((self.posts(), recipe_changes(self.data)), (0, []))
        page = self.send(b, yes)
        for words in ("Apple Pie has a photo now, from img.example.com.", "The dry run is still on for all other recipes."):
            self.assertIn(words, page)
        self.assertEqual((self.posts(), other), (1, before))
        self.assertEqual([r["body"] for r in self.fake.requests if r["method"] == "POST" and r["path"].endswith(IMAGE)], [{"url": PIC, "includeTags": False, "includeCategories": False}])
        self.assertTrue(load_saved(self.data).dry_run)
        self.assertEqual((self.data / "settings.yml").read_text(), settings)
        self.assertIn("has a photo by now", self.send(b, yes))  # pressed twice
        [change] = recipe_changes(self.data)
        b.post("/history", {"do": "undo", "id": change.id})  # also in a dry run
        self.assertIsNone(self.live["image"])
        self.assertIn("different now from what you saw", self.send(b, yes))  # the old question, from before the undo
        self.assertEqual(self.posts(), 1)

    def test_for_real_only_as_the_question_said(self):
        b = self.start(DRY_RUN="true", LEAVE_ALONE_TAG="hands off")
        page = self.look(b)
        _, yes = self.ask(b, page)
        plain = {k: v for k, v in yes.items() if k != "sure"}
        self.assertIn("the dry run is on", self.send(b, plain))  # no question
        self.assertIn("the dry run is on", self.send(b, {**plain, "sure": ""}))
        other = self.fake.recipes[self.fake.add_recipe("Plum Pie", ["2 cups flour"], steps=["Bake."])["slug"]]
        for change in ({"sure": "x"}, {"sure": self.page.forms.make("x")}, {"seen": "x"}, {"id": other["id"]}):
            b.post("/photo", {**yes, **change}, page=self.at)
            self.assertIn("different now from what you saw", self.text(b), change)
        self.assertIn("different now from what you saw", self.send(self.signed_in(), yes))  # another browser
        photo.PhotoStore(self.data).put(self.live["id"], {"source": URL, "at": "x", "result": "found", "url": PIC + "?2"})  # looked up again in another window
        self.assertIn("different now from what you saw", self.send(b, yes))
        page = self.look(b)
        _, yes = self.ask(b, page)
        for change, words in (({"updatedAt": self.fake.now()}, "different now"), ({"orgURL": URL + "2"}, "different now"), ({"image": "mine"}, "has a photo by now"),
                              ({"tags": [self.fake.add_tag("hands off")]}, "leave it alone")):
            old = {k: self.live[k] for k in change}
            self.live.update(change)
            self.assertIn(words, self.send(b, yes))
            r = b.post("/photo", {"do": "ask", "id": self.live["id"], "seen": yes["seen"]}, page=self.at)
            self.assertEqual(r.status_code, 303)  # and no question about it either
            self.assertIn(words, self.text(b))
            self.live.update(old)
        self.assertEqual((self.posts(), recipe_changes(self.data)), (0, []))
        self.assertIn("has a photo now", self.send(b, yes))  # nothing else was in the way

    def test_for_real_not_while_something_is_wrong(self):
        b = self.start(DRY_RUN="true")
        page = self.look(b)
        _, yes = self.ask(b, page)
        question = {**yes, "do": "ask", "seen": re.search(r'name="seen" value="(\w+)"', page)[1]}
        write_json(self.data / "status.json", {"problems": [{"code": "self_test", "level": HARD, "message": "Self-test failed"}]})
        for data in (question, yes):  # no card either
            self.assertIn("Self-test failed", self.send(b, data))
        write_json(self.data / "status.json", {"problems": []})
        with mock.patch("companion.server.confirm", return_value="Another Mealie?"):
            self.assertIn("Another Mealie?", self.send(b, yes))
        stop_writes(self.data, "a test", utc_now())
        for data in (question, yes):
            self.assertIn("stopped changing recipes: a test", self.send(b, data))
        self.assertEqual((self.posts(), recipe_changes(self.data)), (0, []))

    def test_the_dry_run_off_since_the_page_was_opened(self):
        b = self.start(DRY_RUN="true")
        page = self.look(b)
        _, yes = self.ask(b, page)
        save_changes(self.data, {"DRY_RUN": "false"})
        b.post("/photo", {"do": "ask", "id": yes["id"], "seen": yes["seen"]}, page=self.at)
        page = self.text(b)
        self.assertIn("the dry run is off now", page)
        self.assertIn("Add this photo", page)
        self.assertNotIn("Do this one for real", page)
        self.assertIn("the dry run is off now", self.send(b, yes))  # the card said that it stays on
        self.assertEqual((self.posts(), recipe_changes(self.data)), (0, []))
        page = self.add(b, page)
        self.assertIn("has a photo now", page)
        self.assertNotIn("dry run is still on", page)

    def test_what_goes_wrong(self):
        b = self.start()
        page = self.look(b)
        self.fake.bad_images.add(PIC)
        self.assertIn("Mealie could not use that picture", self.add(b, page))
        self.fake.bad_images.clear()
        self.fake.fail_next("POST", IMAGE, 500)
        self.assertIn("Mealie did not say whether it worked", self.add(b, page))
        self.assertIn("Mealie was asked for a photo before", self.text(b))
        self.assertIsNone(writes_stopped(self.data))
        self.fake.patch_mutator = lambda r: r.update(recipeServings=9)
        self.assertIn("stopped changing recipes", self.add(b, page))
        self.assertTrue(writes_stopped(self.data))

    def test_a_photo_that_mealie_does_not_have_after_all(self):
        b = self.start()
        page = self.look(b)
        real = self.page.pictures.recipe
        self.page.pictures.recipe = lambda *a: real(a[0], a[1][:-1] + "x", a[2])
        self.assertIn("could not get the picture back", self.add(b, page))

    def test_pages_without_a_photo_and_recipes_it_is_not_for(self):
        b = self.start(LEAVE_ALONE_TAG="hands off")
        for data, words in (({"name": "x"}, "names no photo"), ({"image": "http://192.168.1.1/a.jpg"}, "names no photo"), ("nothing", "found no recipe")):
            self.fake.pages[URL] = data
            self.assertIn(words, self.look(b))
        self.live["orgURL"] = ""
        self.assertIn("no web address as its source", self.text(b))
        self.live.update(orgURL=URL, tags=[self.fake.add_tag("hands off")])
        self.assertIn("leave it alone", self.text(b))
        asked = self.fake.count("POST", "/api/recipes/test-scrape-url")
        b.post("/photo", {"do": "look", "id": self.live["id"]}, page="/whats-missing")
        self.wait()
        self.live.update(tags=[], image="mine")
        b.post("/photo", {"do": "look", "id": self.live["id"]}, page="/whats-missing")
        self.wait()
        self.assertEqual(self.fake.count("POST", "/api/recipes/test-scrape-url"), asked)
        self.assertEqual(b.get("/photo").status_code, 303)
        self.assertIn("not in Mealie any more", self.text(b, "/photo?id=x"))

    def test_the_right_permission_and_a_damaged_file(self):
        b = self.start()
        self.look(b)
        (self.data / photo.FILE).write_text(json.dumps({self.live["id"]: {"source": URL, "at": "x", "result": "found", "url": "javascript:alert(1)"}}))
        self.assertNotIn("javascript", self.text(b))
        self.assertEqual(b.raw_post("/photo", {"do": "add", "id": self.live["id"]}).status_code, 400)
        rid = next(p["user"]["id"] for p in self.fake.people if p["user"]["username"] == "robin")
        robin = self.signed_in("robin")
        self.page.people.save_person(rid, NO_ACCESS, {k: k in (SEE, APPROVE) for k in PERMISSIONS}, person_mark(self.page.people.load(), rid))
        for path in (self.at, f"/recipe-photo/{self.live['id']}"):
            self.assertEqual(robin.get(path).status_code, 403)
        for data in ({"do": "add"}, {"do": "ask"}, {"do": "add", "sure": "x"}):
            self.assertEqual(robin.post("/photo", {**data, "id": self.live["id"]}, page="/").status_code, 403)
        self.assertEqual(self.posts(), 0)


if __name__ == "__main__":
    unittest.main()
