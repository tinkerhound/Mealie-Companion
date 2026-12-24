"""Who wrote a recipe: only what the author published, kept with the recipe (author.py, KEEP_AUTHOR, the page From the recipe's page)."""

import html
import json
import random
import re
import threading
import time
import unittest
from unittest import mock

from companion import author, mealie, release
from companion.as_is import AsIsStore
from companion.author import KEY, AuthorStore, kept, published, source_of
from companion.config import load_saved, save_changes
from companion.health import HARD
from companion.history import recipe_changes
from companion.httpclient import HttpError
from companion.people import APPROVE, NO_ACCESS, PERMISSIONS, SEE, person_mark
from companion.state import stop_writes
from companion.loop import Companion
from companion.store import SnapshotStore, utc_now, write_json
from companion.web import author_page
from companion.writer import MARKERS, undo
from tests.test_loop import Recorder
from tests.test_measure_feature import ServiceTest
from tests.test_web import NOW, WebTest

URL = "https://example.com/pie"
JANE = {"@type": "Person", "name": "Jane Doe", "url": "https://example.com/jane", "sameAs": ["https://www.instagram.com/jane", "https://example.com/jane/"],
        "email": "mailto:jane@example.com", "telephone": "555 1234"}
PAGE_DATA = {"@type": "Recipe", "name": "Apple Pie", "author": JANE,
             "publisher": {"@type": "Organization", "name": "Pie Site", "url": "https://example.com", "sameAs": ["https://x.com/piesite"]}}
KEPT = {"authors": [{"name": "Jane Doe", "links": ["https://example.com/jane", "https://www.instagram.com/jane"], "email": "jane@example.com"}],
        "site": {"name": "Pie Site", "links": ["https://example.com"]}, "source": URL}


def who(value, **more):
    found = published({"author": value, **more}, URL, utc_now())
    return found and found["authors"]


class PublishedTests(unittest.TestCase):
    def test_the_shapes(self):
        self.assertEqual({k: v for k, v in published(PAGE_DATA, URL, utc_now()).items() if k != "at"}, KEPT)
        self.assertEqual(who("Jane  Doe\n"), [{"name": "Jane Doe"}])
        self.assertEqual(who({"@type": "Organization", "name": "The Kitchen", "sameAs": "https://x.com/k"}), [{"name": "The Kitchen", "links": ["https://x.com/k"]}])
        self.assertEqual(who([JANE, "Bob", {"@id": "#x"}, "Bob"])[1:], [{"name": "Bob"}])
        self.assertEqual(who("Tom &amp; Jo"), [{"name": "Tom & Jo"}])
        self.assertEqual(who({"name": ["Jane"], "sameAs": "mailto:j@example.com"}), [{"name": "Jane", "email": "j@example.com"}])

    def test_no_name_is_no_author(self):
        for value in (None, "", " ", "-", 7, True, [], {}, [[["Jane"]]], {"@id": "https://example.com/#jane"}, {"url": "https://example.com/jane"},
                      {"name": None}, {"name": {"@value": "Jane"}}, "https://example.com/jane", "www.example.com", "<b>Jane</b>", "&lt;script&gt;x", "x" * 121):
            self.assertIsNone(who(value, publisher={"name": "Pie Site"}), value)

    def test_a_number_that_is_far_too_long_is_no_name(self):
        bad = "&#" + "1" * 4900 + ";"
        self.assertIsNone(who(bad))
        self.assertEqual(who([{"name": bad}, {"name": [bad, "Jane"]}], publisher=bad), [{"name": "Jane"}])

    def test_only_links_and_addresses_that_are_safe(self):
        bad = ["javascript:alert(1)", "data:text/html,x", "//example.com/a", "/jane", "@jane", "https://a b.com", "https://jane:pw@example.com", "https://localhost/x",
               "https://example.com/\"onclick=x", "https://example.com/<b>", "https://example.com:99999/", "https://[::1", "https://example.com/\u202egnp",
               "https://example.com/" + "a" * 300, None, 3, {"@id": "https://example.com"}, "ftp://example.com"]
        self.assertEqual(who({"name": "Jane", "url": bad, "sameAs": bad}), [{"name": "Jane"}])
        for email in ("jane", "a@b", "j@example.com?subject=x", "j@example.com, k@example.com", "mailto:j@example.com%0Ax", "<j@example.com>", ["x"], 3):
            self.assertEqual(who({"name": "Jane", "email": email}), [{"name": "Jane"}], email)
        self.assertEqual(len(who({"name": "Jane", "sameAs": [f"https://example.com/{n}" for n in range(500)]})[0]["links"]), author.LINKS)
        self.assertEqual(len(who([f"Jane {n}" for n in range(500)])), author.AUTHORS)

    def test_what_can_not_be_seen_is_taken_out(self):
        self.assertEqual(who("Ja\u202ene\x00 \ud800Doe\u200b"), [{"name": "Jane Doe"}])

    def test_what_is_read_back(self):
        found = published(PAGE_DATA, URL, utc_now())
        text = json.dumps(found)
        self.assertEqual(kept({"extras": {KEY: text}}), found)
        for bad in ("", "x", "[]", "{}", "[" * 100_000, text.replace("Jane Doe", "<i>"), text.replace('"at": "2', '"at": "x'), json.dumps({**found, "at": "2026-13-01T00:00:00Z"}), text + " " * 40_000,
                    json.dumps({**found, "source": "javascript:alert(1)"}), json.dumps({**found, "authors": "Jane"}), None):
            self.assertIsNone(kept({"extras": {KEY: bad}}), str(bad)[:60])
        self.assertEqual(kept({"extras": {KEY: text.replace("https://example.com/jane", "javascript:x")}})["authors"][0]["links"], ["https://www.instagram.com/jane"])
        self.assertIsNone(kept({"extras": None}))

    def test_random_garbage(self):
        r = random.Random(154)
        parts = [None, True, 0, -1.5, "", "Jane", "Jane &amp; Co", "\ud800", "\x00", "https://example.com/a", "javascript:x", "a@example.com", "<img src=x>", "x" * 9000, "٣", "\u200d"]
        keys = ["name", "url", "sameAs", "email", "@id", "@type", "author", "publisher", "x"]

        def make(depth):
            kind = r.random()
            if depth == 0 or kind < 0.4:
                return r.choice(parts)
            return [make(depth - 1) for _ in range(r.randrange(4))] if kind < 0.6 else {r.choice(keys): make(depth - 1) for _ in range(r.randrange(6))}
        some = 0
        for _ in range(20_000):
            found = published({"author": make(3), "publisher": make(3)}, URL, utc_now())
            if found:
                some += 1
                self.assertEqual(kept({"extras": {KEY: json.dumps(found, ensure_ascii=False)}}), found)
                json.dumps(found, ensure_ascii=False).encode()
        self.assertGreater(some, 500)


class ServiceTests(ServiceTest):
    def comp(self, **changes):
        return self.companion(**{"keep_author": True, "measure_steps": False, "measure_lines": "off", "measure_note": False, **changes})

    def add(self, comp, url=URL, name="Pie", data=PAGE_DATA, cycle=True):
        if cycle:
            comp.cycle()
        if data is not None:
            self.fake.pages[url] = data
        slug = self.fake.add_recipe(name, ["2 cups flour"], steps=["Bake."], extras={"mine": "stays"})["slug"]
        self.fake.recipes[slug]["orgURL"] = url
        return self.fake.recipes[slug]

    def asked(self):
        return self.fake.count("POST", "/api/recipes/test-scrape-url")

    def test_a_new_recipe_gets_it_once(self):
        comp = self.comp()
        live = self.add(comp)
        self.cycles(comp)
        self.assertEqual({k: v for k, v in kept(live).items() if k != "at"}, KEPT)
        self.assertEqual((live["extras"]["mine"], live["orgURL"], live["notes"], self.asked()), ("stays", URL, [], 1))
        self.assertEqual(comp.state.to_author, {})
        store = SnapshotStore(self.data)
        n = len(store.history(live["id"]))
        self.cycles(comp), self.cycles(self.comp())
        self.assertEqual((len(store.history(live["id"])), self.asked()), (n, 1))
        undo(comp.client, store, live["id"])
        self.assertNotIn(KEY, live["extras"])
        self.assertEqual(live["extras"]["mine"], "stays")
        live["updatedAt"] = self.fake.now()
        self.cycles(comp), self.cycles(self.comp())
        self.assertNotIn(KEY, live["extras"])  # not again after an undo
        self.assertEqual(self.asked(), 1)

    def test_off_and_in_a_dry_run_no_site_is_visited(self):
        off = self.comp(keep_author=False)
        live = self.add(off)
        self.cycles(off)
        dry = self.comp(dry_run=True)
        live["updatedAt"] = self.fake.now()
        self.cycles(dry)
        self.assertEqual(self.asked(), 0)
        self.assertEqual(list(dry.state.to_author), [live["id"]])
        self.cycles(self.comp())
        self.assertEqual((self.asked(), author.names(kept(live))), (1, "Jane Doe"))

    def test_older_ones_are_never_looked_up(self):
        old = self.add(None, name="Old", cycle=False)
        comp = self.comp(backfill=True)
        self.cycles(comp)
        self.assertTrue(comp.state.seen_at(old["id"]))
        comp.state.set_cutoff("2020-01-01T00:00:00", reason="set-cutoff", now=utc_now())
        old["updatedAt"] = self.fake.now()
        self.cycles(comp)
        self.assertEqual((self.asked(), comp.state.to_author), (0, {}))

    def test_a_failure_is_not_tried_again(self):
        comp = self.comp()
        for n, action in enumerate((408, 500, "drop", ("body", b"[1]"), ("body", b"null"), ("body", b"{half"), None)):
            with self.subTest(action):
                live, before = self.add(comp, f"https://example.com/{n}", f"Pie {n}", None), self.asked()
                if action:
                    self.fake.fail_next("POST", "/api/recipes/test-scrape-url", action)
                self.cycles(comp)
                self.cycles(self.comp())
                self.assertEqual((self.asked(), kept(live)), (before + 1, None))
                self.assertEqual(AuthorStore(self.data).get(live["id"])["result"], "failed")
        self.assertNotIn("unreachable", comp.problems)

    def test_a_restart_in_the_middle_does_not_ask_again(self):
        comp = self.comp()
        live = self.add(comp)
        with mock.patch.object(mealie.MealieClient, "scrape_page", side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt):
            self.cycles(comp)
        self.assertEqual(AuthorStore(self.data).get(live["id"])["why"], author.CUT_OFF)
        self.cycles(self.comp())
        self.assertEqual(self.asked(), 0)

    def test_what_a_person_kept_and_undid_does_not_come_back(self):
        comp = self.comp()
        live, store = self.add(comp), SnapshotStore(self.data)
        comp.state.author_later(live["id"], "Pie")
        recipe = comp.client.get_recipe(live["id"])
        author.apply(comp.client, store, recipe, author.ask(comp.client, AuthorStore(self.data), recipe)["found"])
        undo(comp.client, store, live["id"])
        self.cycles(comp)
        self.assertEqual((kept(live), comp.state.to_author, self.asked()), (None, {}, 1))

    def test_writing_stopped_while_the_page_is_read(self):
        comp = self.comp()
        live, real = self.add(comp), mealie.MealieClient.scrape_page

        def stopped(client, url):
            stop_writes(self.data, "a test", utc_now())
            return real(client, url)
        with mock.patch.object(mealie.MealieClient, "scrape_page", stopped):
            self.cycles(comp)
        self.assertEqual((kept(live), self.asked(), list(comp.state.to_author)), (None, 1, [live["id"]]))

    def test_strange_answers_do_not_break_it(self):
        comp = self.comp()
        deep = b'{"author": ' + b"[" * 100_000 + b"]" * 100_000 + b"}"
        for n, page in enumerate((deep, json.dumps({"name": "&#" + "1" * 4900 + ";", "author": "Jane"}).encode())):
            live = self.add(comp, f"https://example.com/{n}", f"Pie {n}", None)
            self.fake.fail_next("POST", "/api/recipes/test-scrape-url", ("body", page))
            with self.assertNoLogs("companion", "ERROR"):
                self.cycles(comp)
            self.assertEqual((author.names(kept(live)), AuthorStore(self.data).get(live["id"])["result"]), (("", "failed"), ("Jane", "found"))[n])

    def test_one_a_cycle_and_a_busy_one_waits_without_asking_again(self):
        comp = self.comp()
        lives = [self.add(comp, f"https://example.com/{n}", f"Pie {n}", cycle=not n) for n in range(3)]
        self.cycles(comp, 2)
        self.assertLess(self.asked(), 3)
        self.cycles(comp, 4)
        self.assertEqual([author.names(kept(x)) for x in lives], ["Jane Doe"] * 3)
        live, real = self.add(comp, "https://example.com/9", "Pie 9"), author.apply

        def edited(*args, **more):
            live["updatedAt"] = self.fake.now()
            return real(*args, **more)
        with mock.patch.object(author, "apply", edited):
            self.cycles(comp, 2)
        self.assertEqual((kept(live), self.asked()), (None, 4))
        self.cycles(comp, 2)
        self.assertEqual((author.names(kept(live)), self.asked()), ("Jane Doe", 4))

    def test_left_alone_left_as_is_and_what_is_there(self):
        comp = self.comp(leave_alone_tag="Hands off")
        tagged = self.add(comp, name="Tagged")
        tagged["tags"] = [self.fake.add_tag("Hands off")]
        there = self.add(comp, name="There", cycle=False)
        there["extras"][KEY] = "by hand"
        nowhere = self.add(comp, "Grandma's book", "No link", cycle=False)
        copy = self.add(comp, name="Copy", cycle=False)
        copy["extras"][MARKERS["easy"]] = "x"
        self.cycles(comp, 5)
        held = self.add(comp, name="Held")
        AsIsStore(self.data).leave(comp.client.get_recipe(held["id"]), utc_now())
        with mock.patch.object(type(comp.as_is), "holds", lambda self, r: r["id"] == held["id"]):
            self.cycles(comp, 5)
        self.assertEqual((self.asked(), there["extras"][KEY]), (0, "by hand"))
        self.assertFalse([x for x in (tagged, nowhere, copy, held) if KEY in x["extras"]])

    def test_a_lost_answer_can_be_undone(self):
        comp = self.comp()
        live = self.add(comp, data=None)
        self.cycles(comp)
        self.assertNotIn(KEY, live["extras"])
        found = published(PAGE_DATA, URL, utc_now())
        self.fake.fail_next("PATCH", "/api/recipes/", "lost")
        with self.assertRaises(HttpError):
            author.apply(comp.client, SnapshotStore(self.data), comp.client.get_recipe(live["id"]), found)
        self.assertIn(KEY, live["extras"])
        undo(comp.client, SnapshotStore(self.data), live["id"])
        self.assertNotIn(KEY, live["extras"])
        self.assertEqual(live["extras"]["mine"], "stays")

    def test_a_change_after_it_keeps_it_and_undo_goes_back_step_by_step(self):
        comp = self.comp()
        live = self.add(comp)
        self.cycles(comp)
        first = live["extras"][KEY]
        self.assertIn(MARKERS["parse"], live["extras"])
        store, recipe = SnapshotStore(self.data), comp.client.get_recipe(live["id"])
        author.apply(comp.client, store, recipe, published({"author": "Bob"}, URL, utc_now()))
        self.assertEqual(author.names(kept(live)), "Bob")
        undo(comp.client, store, live["id"])
        self.assertEqual(live["extras"][KEY], first)
        undo(comp.client, store, live["id"])
        self.assertNotIn(KEY, live["extras"])


class PageTests(WebTest):
    def test_after_an_update_it_says_that_an_earlier_version_looked(self):
        said = "looked up with an earlier version"
        b = self.start()
        self.assertNotIn(said, self.text(b))  # never looked
        self.assertNotIn(said, self.look(b))
        store, visits = AuthorStore(self.data), self.fake.count("POST", "/api/recipes/test-scrape-url")
        with mock.patch.object(release, "BUILD", release.Build("a/b", "dev", "b" * 40)):
            self.assertIn(said, self.text(b))
            self.assertEqual(self.fake.count("POST", "/api/recipes/test-scrape-url"), visits)  # no visit by itself
            self.assertNotIn(said, self.look(b))
        entry = {k: v for k, v in store.get(self.live["id"]).items() if k != "build"}
        store.put(self.live["id"], entry)  # from before this was kept
        self.assertIn(said, self.text(b))

    def start(self, **env):
        self.connected(**env)
        self.live = self.fake.recipes[self.fake.add_recipe("Apple Pie", ["2 cups flour"], steps=["Bake."], extras={"mine": "stays"})["slug"]]
        self.live["orgURL"] = URL
        self.fake.pages[URL] = json.loads(json.dumps(PAGE_DATA))
        self.at = f"/author?id={self.live['id']}"
        return self.signed_in()

    def text(self, b, path=None):
        r = b.get(path or self.at)
        self.assertEqual(r.status_code, 200)
        return r.text

    def look(self, b):
        self.assertEqual(b.post("/author", {"do": "look", "id": self.live["id"]}).status_code, 303)
        for _ in range(500):
            if not self.page.jobs.busy():
                return self.text(b)
            time.sleep(0.02)
        self.fail("the job did not end")

    def seen(self, page):
        return re.search(r'name="seen" value="(\w+)"', page)[1]

    def keep(self, b, page):
        self.assertEqual(b.post("/author", {"do": "keep", "id": self.live["id"], "seen": self.seen(page)}).status_code, 303)
        return html.unescape(self.text(b))

    def patches(self):
        return self.fake.count("PATCH")

    def ask(self, b, what, seen, *on):
        """The question "Do this one for real?", and what its Yes sends."""
        r = b.post("/author", {"do": "ask", "what": "more" if what == "add" else "author", "id": self.live["id"], "seen": seen, "on": list(on)}, page=self.at)
        self.assertEqual(r.status_code, 200)
        card = html.unescape(r.text)
        return card, {"do": what, "on": re.findall(r'name="on" value="([^"]*)"', card), **{k: re.search(rf'name="{k}" value="([^"]*)"', card)[1] for k in ("id", "seen", "sure")}}

    def send(self, b, data):
        self.assertEqual(b.post("/author", data, page=self.at).status_code, 303)
        return html.unescape(self.text(b))

    def test_find_look_keep_and_undo(self):
        b = self.start()
        self.assertIn('href="/author"', self.text(b, "/"))
        page = self.text(b, "/author?find=apple")
        self.assertIn(f'href="{self.at}">Apple Pie</a>', page)
        self.assertIn("No recipe with that name", self.text(b, "/author?find=soup"))
        page = self.text(b)
        self.assertIn("Not kept yet", page)
        self.assertIn(f'<a href="{URL}" target="_blank" rel="noopener noreferrer">', page)
        self.assertEqual(self.fake.count("POST", "/api/recipes"), 0)
        page = self.look(b)
        for words in ("Jane Doe", 'href="https://www.instagram.com/jane"', 'href="mailto:jane@example.com"', "Site: ", "Pie Site", "Keep with the recipe"):
            self.assertIn(words, page)
        self.assertNotIn("555 1234", page)
        self.assertEqual(self.patches(), 0)
        before = {k: v for k, v in self.live.items() if k not in ("extras", "updatedAt", "dateUpdated", "recipeInstructions")}
        page = self.keep(b, page)
        self.assertIn("Kept with Apple Pie: by Jane Doe.", page)
        self.assertIn("The page says the same as what is kept.", self.text(b))
        self.assertEqual({k: v for k, v in kept(self.live).items() if k != "at"}, KEPT)
        self.assertEqual({k: v for k, v in self.live.items() if k in before}, before)
        history = html.unescape(self.text(b, "/history"))
        for words in ("Author and source kept", "By Jane Doe", f"Read from: {URL}"):
            self.assertIn(words, history)
        [change] = recipe_changes(self.data)
        self.assertIn("The author and source that Companion kept come off", b.post("/history", {"do": "ask", "id": change.id}).text)
        b.post("/history", {"do": "undo", "id": change.id})
        self.assertEqual(self.live["extras"], {"mine": "stays"})
        self.assertIn("Keep with the recipe", self.text(b))

    def test_a_look_that_ends_while_the_page_is_made(self):
        b, real, go = self.start(), mealie.MealieClient.scrape_page, threading.Event()

        def slow(client, url):
            go.wait(10)
            return real(client, url)

        def build(*args, **more):
            view = built(*args, **more)
            go.set()
            for _ in range(500):
                if not self.page.jobs.busy():
                    return view
                time.sleep(0.02)
            self.fail("the job did not end")
        built = author_page.build
        with mock.patch.object(mealie.MealieClient, "scrape_page", slow), mock.patch.object(author_page, "build", build):
            b.post("/author", {"do": "look", "id": self.live["id"]})
            page = self.text(b)
        self.assertIn("The web page is being read", page)
        self.assertIn('http-equiv="refresh"', page)  # the next one has the answer
        self.assertNotIn("busy with something else", page)
        self.assertIn("Jane Doe", self.text(b))

    def test_what_changed_since_is_refused(self):
        b = self.start()
        for name, change in (("source", {"orgURL": "https://example.com/other"}), ("there", {"extras": {KEY: "by hand"}}), ("gone source", {"orgURL": None})):
            with self.subTest(name):
                old = {k: self.live[k] for k in change}
                page = self.look(b)
                self.live.update(change, updatedAt=self.fake.now())
                self.assertIn("different now from what you saw", self.keep(b, page))
                self.live.update(old)
        page = self.look(b)
        self.fake.pages[URL]["author"] = "Bob"
        self.look(b)  # in another window
        self.assertIn("different now from what you saw", self.keep(b, page))
        self.assertEqual(self.patches(), 0)

    def test_what_is_there_stays_until_someone_replaces_it(self):
        b = self.start()
        self.live["extras"][KEY] = "by hand"
        page = html.unescape(self.look(b))
        self.assertIn("Companion can't read", page)
        self.assertIn("It replaces what is there now.", page)
        self.assertEqual(self.live["extras"][KEY], "by hand")
        self.keep(b, page)
        self.assertEqual(author.names(kept(self.live)), "Jane Doe")
        b.post("/history", {"do": "undo", "id": recipe_changes(self.data)[0].id})
        self.assertEqual(self.live["extras"][KEY], "by hand")

    def test_pages_without_an_author_and_failures(self):
        b = self.start()
        self.fake.pages[URL] = {"publisher": {"name": "Pie Site"}, "author": {"@type": "Person"}}
        self.assertIn("does not say who wrote the recipe", self.look(b))
        self.fake.pages.clear()
        self.assertIn(author.NO_RECIPE, self.look(b))
        for fault, words in ((408, author.TOO_LONG), (500, author.NOT_READ), (("body", b"[1]"), author.NOT_READ)):
            self.fake.fail_next("POST", "/api/recipes/test-scrape-url", fault)
            page = self.look(b)
            self.assertIn(words, page)
            self.assertNotIn('value="keep"', page)
        self.fake.fail_next("POST", "/api/recipes/test-scrape-url", 404)
        self.assertIn("did not expect (404)", self.look(b))
        self.assertEqual(self.patches(), 0)

    def test_a_dry_run_shows_it_and_writes_nothing(self):
        b = self.start(DRY_RUN="true")
        page = self.look(b)
        self.assertIn("Do this one for real", page)
        self.assertNotIn('value="keep"', page)
        self.assertIn("the dry run is on", self.keep(b, page))
        self.assertEqual({(r["method"], r["path"]) for r in self.fake.requests if r["method"] != "GET" and r["path"].startswith("/api/recipes")},
                         {("POST", "/api/recipes/test-scrape-url")})
        save_changes(self.data, {"DRY_RUN": "false"})
        stop_writes(self.data, "test", NOW)
        self.assertIn("has stopped changing recipes", self.keep(b, page))
        self.assertEqual(self.patches(), 0)

    def test_one_for_real_in_a_dry_run(self):
        b = self.start(DRY_RUN="true", KEEP_AUTHOR="true", SETTLE_SECONDS="0")
        config = load_saved(self.data)
        loop = Companion(config, self.page._client(self.fake.url, config.token), notifier=Recorder(), now=lambda: NOW)
        loop.cycle()
        self.live["extras"][KEY] = "by hand"
        page, settings = self.look(b), (self.data / "settings.yml").read_text()
        card, yes = self.ask(b, "keep", self.seen(page))
        for words in ("Do Apple Pie for real?", "Jane Doe", 'href="https://www.instagram.com/jane"', "Pie Site", f">{URL}</a>", "It replaces what is there now", "The dry run stays on for all others", "undo it on the History page"):
            self.assertIn(words, card)
        self.assertEqual((self.patches(), recipe_changes(self.data)), (0, []))
        page = self.send(b, yes)
        for words in ("Kept with Apple Pie: by Jane Doe.", "The dry run is still on for all other recipes."):
            self.assertIn(words, page)
        self.assertEqual({k: v for k, v in kept(self.live).items() if k != "at"}, KEPT)
        self.assertEqual(self.patches(), 1)
        self.assertTrue(load_saved(self.data).dry_run)
        self.assertEqual((self.data / "settings.yml").read_text(), settings)
        other = self.fake.recipes[self.fake.add_recipe("Plum Pie", ["2 cups flour"], steps=["Bake."])["slug"]]
        other["orgURL"] = URL
        before = json.dumps(other)
        loop.cycle()  # the service still changes nothing
        self.assertIn("Plum Pie", self.text(b, "/dry-run"))
        self.assertEqual((self.patches(), json.dumps(other)), (1, before))
        b.post("/history", {"do": "undo", "id": recipe_changes(self.data)[0].id})  # also in a dry run
        self.assertEqual(self.live["extras"], {"mine": "stays", KEY: "by hand"})
        self.assertIn("different now from what you saw", self.send(b, yes))  # the old question, from before the undo
        self.assertEqual(self.patches(), 2)

    def test_for_real_only_as_the_question_said(self):
        b = self.start(DRY_RUN="true", LEAVE_ALONE_TAG="Hands off")
        page = self.look(b)
        _, yes = self.ask(b, "keep", self.seen(page))
        plain = {k: v for k, v in yes.items() if k != "sure"}
        for data in (plain, {**plain, "seen": self.seen(page)}):
            self.assertIn("the dry run is on", self.send(b, data))  # no question
        for change in ({"sure": "x"}, {"sure": self.page.forms.make("x")}, {"seen": self.seen(page)}, {"do": "add"}, {"on": ["calories"]}):
            self.assertIn("different now from what you saw", self.send(b, {**yes, **change}), change)
        self.assertIn("different now from what you saw", self.send(self.signed_in(), yes))  # another browser
        for change, words in (({"updatedAt": self.fake.now(), "name": "Pie"}, "different now"), ({"orgURL": URL + "2"}, "different now"), ({"extras": {KEY: "by hand"}}, "different now"),
                              ({"tags": [self.fake.add_tag("Hands off")]}, "leave it alone"), ({"extras": {MARKERS["easy"]: "x"}}, "Easy to follow copy")):
            old = {k: self.live[k] for k in change}
            self.live.update(change)
            self.assertIn(words, self.send(b, yes))
            self.live.update(old)
        self.fake.pages[URL]["author"] = "Bob"
        self.look(b)  # in another window
        self.assertIn("different now from what you saw", self.send(b, yes))
        self.assertEqual(b.post("/author", {"do": "ask", "what": "author", "id": self.live["id"], "seen": self.seen(page)}, page=self.at).status_code, 303)
        self.assertIn("different now from what you saw", html.unescape(self.text(b)))
        self.assertEqual((self.patches(), recipe_changes(self.data)), (0, []))
        _, yes = self.ask(b, "keep", self.seen(self.text(b)))
        self.assertIn("by Bob", self.send(b, yes))  # nothing else was in the way

    def test_for_real_not_while_something_is_wrong(self):
        b = self.start(DRY_RUN="true")
        page = self.look(b)
        _, yes = self.ask(b, "keep", self.seen(page))
        questions = [{"do": "ask", "what": what, "id": yes["id"], "seen": seen, "on": ["calories"]} for what, seen in (("author", self.seen(page)), ("more", re.findall(r'name="seen" value="(\w+)"', page)[-1]))]
        write_json(self.data / "status.json", {"problems": [{"code": "self_test", "level": HARD, "message": "Self-test failed"}]})
        for data in (*questions, yes):  # no card either
            self.assertIn("Self-test failed", self.send(b, data))
        write_json(self.data / "status.json", {"problems": []})
        with mock.patch("companion.server.confirm", return_value="Another Mealie?"):
            self.assertIn("Another Mealie?", self.send(b, yes))
        stop_writes(self.data, "a test", NOW)
        for data in (*questions, yes):
            self.assertIn("stopped changing recipes: a test", self.send(b, data))
        self.assertEqual((self.patches(), recipe_changes(self.data)), (0, []))

    def test_the_dry_run_off_since_the_page_was_opened(self):
        b = self.start(DRY_RUN="true")
        page = self.look(b)
        _, yes = self.ask(b, "keep", self.seen(page))
        save_changes(self.data, {"DRY_RUN": "false"})
        for data in ({**yes, "do": "ask", "what": "author", "seen": self.seen(page)}, yes):
            self.assertIn("the dry run is off now", self.send(b, data))
        self.assertEqual((self.patches(), recipe_changes(self.data)), (0, []))
        page = self.keep(b, page)
        self.assertIn("Kept with Apple Pie", page)
        self.assertNotIn("dry run is still on", page)

    def test_where_it_is_not_offered(self):
        b = self.start(LEAVE_ALONE_TAG="Hands off")
        page = self.look(b)
        n = self.fake.count("POST", "/api/recipes")
        for change, words in (({"tags": [self.fake.add_tag("Hands off")]}, "leave it alone"), ({"extras": {MARKERS["easy"]: "x"}}, "Easy to follow copy"),
                              ({"orgURL": "Grandma"}, "no web address")):
            old = {k: self.live[k] for k in change}
            self.live.update(change)
            shown = self.look(b)
            self.assertIn(words, shown)
            self.assertNotIn('value="look"', shown)
            self.assertNotIn('value="keep"', shown)
            self.keep(b, page)
            self.live.update(old)
        self.assertEqual((self.fake.count("POST", "/api/recipes"), self.patches()), (n, 0))
        self.assertIn("not in Mealie any more", self.text(b, "/author?id=nothing"))

    def test_everything_from_the_web_is_only_text(self):
        b = self.start()
        self.fake.pages[URL].update(name="<script>1</script>", author={"name": "Jane \" onx='1' & Co", "url": "https://example.com/'x&y"})
        self.live["orgURL"] = "javascript:alert(1)"
        self.assertNotIn("javascript:", self.text(b))
        self.live["orgURL"] = URL
        page = self.look(b)
        self.assertNotIn("<script>1", page)
        self.assertIn("Jane &#34; onx=&#39;1&#39; &amp; Co", page)
        self.assertIn('href="https://example.com/&#39;x&amp;y"', page)
        self.keep(b, page)
        self.assertNotIn("onx='1'", self.text(b) + self.text(b, "/history"))

    def test_on_whats_missing(self):
        b = self.start()
        self.live["image"] = None
        self.keep(b, self.look(b))
        b.post("/whats-missing", {"do": "look"})
        while self.page.jobs.busy():
            time.sleep(0.02)
        self.assertIn(f'<a href="{self.at}" aria-label="Author of Apple Pie">By Jane Doe</a>', self.text(b, "/whats-missing"))

    def test_the_right_permission_and_a_damaged_file(self):
        b = self.start()
        for bad in ("{half", "[]", '{"x": {}}', '{"x": {"source": "", "at": "", "result": "found"}}'):
            (self.data / author.FILE).write_text(bad)
            self.assertIn("Not kept yet", self.text(b))
        self.assertEqual(b.raw_post("/author", {"do": "look", "id": self.live["id"]}).status_code, 400)
        robin = next(p["user"]["id"] for p in self.fake.people if p["user"]["username"] == "robin")
        b = self.signed_in("robin")
        self.page.people.save_person(robin, NO_ACCESS, {k: k in (SEE, APPROVE) for k in PERMISSIONS}, person_mark(self.page.people.load(), robin))
        self.assertEqual(b.get("/author").status_code, 403)
        for data in ({"do": "look"}, {"do": "ask"}, {"do": "keep", "sure": "x"}, {"do": "add", "sure": "x"}):
            self.assertEqual(b.post("/author", {**data, "id": self.live["id"]}, page="/").status_code, 403)
        self.assertEqual(self.fake.count("POST", "/api/recipes"), 0)


if __name__ == "__main__":
    unittest.main()
