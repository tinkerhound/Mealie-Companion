"""Access keys: how they are stored, what a key may do, and the page where an admin makes them."""

import dataclasses
import json
import re
import tempfile
import threading
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from companion import backup
from companion.access_keys import (ASK_PER_DAY, CHECK, MAX_KEYS, PREFIX, SUGGEST, TEST, AccessKeys, KeyChanged, KeyProblem,
                                   KeysDamaged, Pace)
from companion.config import load_saved
from companion.history import ActivityLog
from companion.log import RedactingFormatter
from tests.test_web_guard import Clock
from tests.test_web_people import PeopleWeb


class StoreTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.data, self.time = Path(tmp.name), datetime(2026, 12, 20, 12, tzinfo=timezone.utc)
        self.keys = AccessKeys(self.data, now=lambda: self.time)

    def test_only_a_hash_is_stored(self):
        key, text = self.keys.make("  Home   Assistant ", [TEST, "approve", CHECK], False, by="Alex")
        self.assertTrue(text.startswith(PREFIX) and len(text) > 40)
        self.assertEqual((key.name, key.can, key.outside, key.made_by), ("Home Assistant", (CHECK, TEST), False, "Alex"))
        stored = self.keys.path.read_text()
        self.assertNotIn(text, stored)
        self.assertNotIn(text[len(PREFIX):], stored)
        self.assertEqual(self.keys.path.stat().st_mode & 0o777, 0o600)
        self.assertEqual(self.keys.find(text), key)
        for wrong in ("", PREFIX, text[:-1], text + "x", key.hash, key.id, text.upper()):
            self.assertIsNone(self.keys.find(wrong), wrong)
        self.assertNotIn(key.hash, repr(key))

    def test_names(self):
        self.keys.make("Dashboard", [], False)
        for name in ("", "  ", "dashBOARD", "x" * 41, f"{PREFIX}abc", "\n"):
            with self.assertRaises(KeyProblem):
                self.keys.make(name, [], False)
        for n in range(MAX_KEYS - 1):
            self.keys.make(f"k{n}", [], False)
        with self.assertRaises(KeyProblem):
            self.keys.make("one more", [], False)

    def test_change_and_remove(self):
        key, text = self.keys.make("A", [], False)
        _, new = self.keys.save(key.id, "B", [SUGGEST], True, key.mark)
        self.assertEqual((new.name, new.can, new.outside, new.hash), ("B", (SUGGEST,), True, key.hash))
        with self.assertRaises(KeyChanged):
            self.keys.save(key.id, "C", [TEST], True, key.mark)
        self.assertTrue(self.keys.may(key.id, SUGGEST))
        self.assertFalse(self.keys.may(key.id, TEST))
        self.keys.remove(key.id)
        self.assertIsNone(self.keys.find(text))
        self.assertFalse(self.keys.may(key.id, SUGGEST))
        with self.assertRaises(KeyChanged):
            self.keys.remove(key.id)

    def test_a_damaged_file_lets_nobody_in(self):
        key, text = self.keys.make("A", [TEST], False)
        good = json.loads(self.keys.path.read_text())
        for bad in ("", "{", "[]", "null", '{"keys": []}', '{"keys": {"x": {}}}', '{"keys": {"x": null}}',
                    json.dumps({"keys": {key.id: {**good["keys"][key.id], "hash": ""}}}),
                    json.dumps({"keys": {key.id: {**good["keys"][key.id], "can": "test"}}}),
                    json.dumps({"keys": {key.id: {**good["keys"][key.id], "asked": "many"}}})):
            self.keys.path.write_text(bad)
            with self.subTest(bad), self.assertRaises(KeysDamaged):
                self.keys.find(text)
            self.assertFalse(self.keys.may(key.id, TEST))
            with self.assertRaises(KeysDamaged):  # and it is not overwritten
                self.keys.make("B", [], False)
            self.assertEqual(self.keys.path.read_text(), bad)

    def test_last_use_is_written_at_most_once_an_hour(self):
        key, text = self.keys.make("A", [], False)
        self.assertTrue(self.keys.used(key))
        first = self.keys.path.read_text()
        self.time += timedelta(minutes=59)
        self.assertFalse(self.keys.used(self.keys.find(text)))
        self.assertEqual(self.keys.path.read_text(), first)
        self.time += timedelta(minutes=2)
        self.assertFalse(self.keys.used(self.keys.find(text)))  # written, but not the first time
        self.assertNotEqual(self.keys.path.read_text(), first)
        self.time -= timedelta(days=3)  # the clock was put back
        self.keys.used(self.keys.find(text))
        self.assertEqual(self.keys.find(text).last_at, self.time.isoformat())
        self.assertEqual(self.keys.find(text).mark, key.mark)  # being used is not a change

    def test_recipes_per_day(self):
        key, _ = self.keys.make("A", [TEST], False)
        self.assertEqual(self.keys.ask(key.id, ASK_PER_DAY - 1), 1)
        self.assertEqual(self.keys.ask(key.id, 2), -1)
        self.assertEqual(AccessKeys(self.data, now=lambda: self.time).ask(key.id, 1), 0)  # also after a restart
        self.assertEqual(self.keys.ask(key.id, 1), -1)
        self.time += timedelta(days=1)
        self.assertEqual(self.keys.ask(key.id, 10), ASK_PER_DAY - 10)

    def test_many_at_once(self):
        key, _ = self.keys.make("A", [TEST], False)
        got = []
        threads = [threading.Thread(target=lambda: got.append(self.keys.ask(key.id, 10))) for _ in range(15)]
        [t.start() for t in threads], [t.join() for t in threads]
        self.assertEqual((len(got), got.count(-1)), (15, 5))
        self.assertEqual(self.keys.load()[key.id].asked, ASK_PER_DAY)

    def test_pace(self):
        clock = Clock()
        pace = Pace(3, clock)
        self.assertEqual([pace.wait("a") for _ in range(3)], [0, 0, 0])
        self.assertGreater(pace.wait("a"), 0)
        self.assertEqual(pace.wait("b"), 0)
        clock.now += 60
        self.assertEqual(pace.wait("a"), 0)

    def test_the_log_hides_keys(self):
        import logging
        _, text = self.keys.make("A", [], False)
        for said in (f"GET /x?key={text}", f"Authorization: Bearer {text}", f"{{'key': '{text}'}}"):
            line = RedactingFormatter("%(message)s", "").format(logging.LogRecord("x", 20, "", 1, said, None, None))
            self.assertNotIn(text[len(PREFIX):], line)


class PageTests(PeopleWeb):
    def make(self, b, name="Home Assistant", **more):
        r = b.post("/access-keys", {"do": "make", "name": name, **more}, page="/access-keys")
        self.assertEqual(r.status_code, 303, r.text)
        return re.search(PREFIX + r"[\w-]{43}", b.get("/access-keys").text)[0]

    def test_shown_once_and_off_by_default(self):
        self.start()
        b = self.signed_in()
        page = b.get("/access-keys").text
        self.assertIn("There are no keys", page)
        self.assertNotIn(" checked>", page)
        self.assertFalse((self.data / "access_keys.json").exists())
        text = self.make(b)
        again = b.get("/access-keys").text
        self.assertNotIn(text, again)
        self.assertNotIn(PREFIX, again)
        self.assertIn("only looks", again)
        key = self.page.keys.find(text)
        self.assertEqual((key.can, key.outside, key.made_by), ((), False, "Alex"))
        self.assertNotIn(text, self.logs.getvalue())
        for file in self.data.rglob("*"):
            if file.is_file():
                self.assertNotIn(text, file.read_text())

    def test_change_rename_remove_and_history(self):
        self.start()
        b = self.signed_in()
        text = self.make(b)
        key = self.page.keys.find(text)
        form = {"do": "save", "id": key.id, "seen": key.mark, "name": "HA", "can": [CHECK, "approve"], "outside": "yes"}
        self.assertEqual(b.post("/access-keys", form, page="/access-keys").status_code, 303)
        now = self.page.keys.find(text)
        self.assertEqual((now.name, now.can, now.outside), ("HA", (CHECK,), True))
        b.get("/access-keys")
        b.post("/access-keys", {**form, "can": [TEST]}, page="/access-keys")  # from an old page
        self.assertIn("changed somewhere else", b.get("/access-keys").text)
        self.assertEqual(self.page.keys.find(text).can, (CHECK,))
        b.post("/access-keys", {"do": "remove", "id": key.id}, page="/access-keys")
        self.assertIn("does not work any more", b.get("/access-keys").text)
        self.assertIsNone(self.page.keys.find(text))
        lines = [e["lines"][0] for e in ActivityLog(self.data).recent(kind="access-keys")]
        self.assertEqual(lines, ["Removed the key HA", "Changed the key HA (was Home Assistant): look, check for recipes now; "
                                 "also from outside your home", "Made the key Home Assistant: look; only at home"])
        self.assertTrue(all(e["need"] == "admin" and e["who"] == "Alex" for e in ActivityLog(self.data).recent(kind="access-keys")))

    def test_a_mistake_keeps_what_was_typed(self):
        self.start()
        b = self.signed_in()
        r = b.post("/access-keys", {"do": "make", "name": "", "can": [TEST]}, page="/access-keys")
        self.assertEqual(r.status_code, 400)
        self.assertIn("Give the key a name", r.text)
        self.assertRegex(r.text, r'id="new-test"[^>]* checked>')

    def test_only_for_admins_with_the_forms_token(self):
        self.start()
        self.allow("settings")
        for r in (self.robin.get("/access-keys"), self.robin.post("/access-keys", {"do": "make", "name": "x"}, page="/settings")):
            self.assertEqual(r.status_code, 403)
        self.assertNotIn("Access keys", self.robin.get("/settings").text)
        self.assertEqual(self.signed_in().raw_post("/access-keys", {"do": "make", "name": "x"}).status_code, 400)
        self.assertEqual(self.page.keys.load(), {})

    def test_damaged_file_is_said(self):
        self.start()
        (self.data / "access_keys.json").write_text("{")
        r = self.signed_in().get("/access-keys")
        self.assertEqual(r.status_code, 500)
        self.assertIn("access_keys.json", r.text)

    def test_never_in_a_backup(self):
        self.start()
        text = self.make(self.signed_in())
        made = backup.as_file(backup.make(self.data, load_saved(self.data)))
        self.assertNotIn(self.page.keys.find(text).hash, made)
        self.assertNotIn("Home Assistant", made)
