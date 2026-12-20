"""Who may do what: users.json, groups and exceptions. And who made a change, in the history."""

import contextvars
import json
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

from companion import actor
from companion.history import NAME_APPROVED, ActivityLog, by_words
from companion.people import (ALL, APPROVE, DELETE_TAGS, MAX_GROUPS, NO_ACCESS, SEE, SETTINGS, TAGS, UNDO, People,
                              PeopleChanged, PeopleDamaged, PeopleError, group_mark, person_mark)
from companion.web.jobs import Jobs

NOW = datetime(2026, 12, 19, 18, 0, tzinfo=timezone.utc)


class PeopleTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.data = Path(tmp.name)
        self.people = People(self.data)

    def arrive(self, uid="u1", name="Sam", admin=False):
        return self.people.signed_in(uid, name, name.lower(), admin, NOW)

    def put(self, uid, group, **own):
        self.people.save_person(uid, group, own, person_mark(self.people.load(), uid))

    def mark(self, group):
        return group_mark(self.people.load(), group)

    def test_new_people_get_nothing_and_admins_everything(self):
        self.assertEqual(self.people.access("u1", False), frozenset())
        self.assertFalse(self.people.path.exists())  # looking makes no file
        self.assertTrue(self.arrive())
        self.assertFalse(self.arrive())  # the second time they are known
        self.assertEqual(self.people.access("u1", False), frozenset())
        self.assertEqual(self.people.access("u1", True), ALL)
        self.assertEqual(self.people.waiting_for_access(), 1)
        self.arrive("boss", "Alex", admin=True)
        self.assertEqual(self.people.waiting_for_access(), 1)  # an admin does not wait
        self.assertEqual(self.people.access("boss", False), frozenset())  # what is stored never makes an admin

    def test_group_exceptions_and_back(self):
        self.arrive()
        self.put("u1", "family")
        self.assertEqual(self.people.access("u1", False), {SEE, APPROVE, UNDO})
        self.put("u1", "family", **{TAGS: True, UNDO: False})
        self.assertEqual(self.people.access("u1", False), {SEE, APPROVE, TAGS})
        self.put("u1", "look", **{TAGS: True})
        self.assertEqual(self.people.access("u1", False), {SEE, TAGS})
        self.put("u1", NO_ACCESS, **{DELETE_TAGS: True})  # any permission brings "see" along
        self.assertEqual(self.people.access("u1", False), {SEE, DELETE_TAGS})
        self.put("u1", NO_ACCESS)
        self.assertEqual(self.people.access("u1", False), frozenset())
        self.assertEqual(self.people.waiting_for_access(), 0)  # the admin decided: no longer new

    def test_groups(self):
        self.people.save_group("", "  Kids ", [SEE, "fly"], "")
        kids = next(k for k, g in self.people.load()["groups"].items() if g["name"] == "Kids")
        self.assertEqual(self.people.start_in(kids), "Kids")
        self.arrive()
        self.assertEqual(self.people.access("u1", False), {SEE})
        self.assertEqual(self.people.waiting_for_access(), 0)  # they got access by themselves
        self.people.save_group(kids, "Kids", [SETTINGS], self.mark(kids))
        self.assertEqual(self.people.access("u1", False), {SEE, SETTINGS})
        self.put("u1", kids, undo=True)
        self.assertEqual(self.people.delete_group(kids, self.mark(kids)), ("Kids", 1))
        self.assertEqual(self.people.access("u1", False), frozenset())  # the exception is gone too
        self.assertEqual(self.people.load()["newPeople"], NO_ACCESS)

    def test_what_a_group_may_not_be(self):
        for group, name, words in (("", " ", "Give the group a name"), ("", "x" * 31, "at most 30"),
                                   ("", "FAMILY", "already a group"), (NO_ACCESS, "Open", "always stays"),
                                   ("gone", "Open", "does not exist")):
            with self.subTest(name), self.assertRaisesRegex(PeopleError, words):
                self.people.save_group(group, name, [SEE], "")
        with self.assertRaisesRegex(PeopleError, "always stays"):
            self.people.delete_group(NO_ACCESS, self.mark(NO_ACCESS))
        for n in range(MAX_GROUPS - 3):
            self.people.save_group("", f"G{n}", [], "")
        with self.assertRaisesRegex(PeopleError, "at most 20"):
            self.people.save_group("", "One more", [], "")

    def test_someone_else_was_first(self):
        self.arrive()
        before, group = person_mark(self.people.load(), "u1"), self.mark("family")
        self.put("u1", "look")
        for change in (lambda: self.people.save_person("u1", "family", {}, before), lambda: self.people.forget("u1", before)):
            self.assertRaises(PeopleChanged, change)
        self.put("u1", "family")  # someone more is in it now
        self.assertRaises(PeopleChanged, lambda: self.people.delete_group("family", group))
        self.assertRaises(PeopleChanged, lambda: self.put("u1", "gone"))
        self.arrive()  # signing in again is not a change to what they may do
        now = person_mark(self.people.load(), "u1")
        self.arrive()
        self.people.forget("u1", now)
        self.assertEqual(self.people.load()["people"], {})

    def test_hand_made_mistakes_never_give_more(self):
        path = self.people.path
        path.write_text(json.dumps({"groups": {NO_ACCESS: {"name": "x", "can": ["settings"]}, "g": {"name": "G", "can": ["fly"]}},
                                    "newPeople": "gone", "people": {"a": {"group": NO_ACCESS}, "b": {"group": "g"},
                                                                    "c": {"group": "gone"}, "d": {"own": {"undo": "yes"}}}}))
        for uid in "abcd":
            self.assertEqual(self.people.access(uid, False), frozenset(), uid)
        self.assertEqual(self.people.load()["newPeople"], NO_ACCESS)
        for text in ("{broken", "[]", '{"people": []}', '{"groups": {"g": {}}}', '{"people": {"a": 1}}'):
            path.write_text(text)
            self.assertRaises(PeopleDamaged, self.people.load)
            self.assertEqual(self.people.access("a", False), frozenset())
            self.assertEqual(self.people.access("a", True), ALL)
            self.assertRaises(PeopleDamaged, self.arrive)
            self.assertEqual(path.read_text(), text)  # never overwritten


class WhoTests(unittest.TestCase):
    def test_events_and_words(self):
        with tempfile.TemporaryDirectory() as tmp:
            log = ActivityLog(Path(tmp))
            self.assertNotIn("who", log.add(NAME_APPROVED, name="Brunch"))

            def as_sam():
                actor.act_as(actor.Actor(actor.WEB, "Sam", "u1"))
                return log.add(NAME_APPROVED, by="web", name="Picnic")

            entry = contextvars.copy_context().run(as_sam)
            self.assertEqual((entry["who"], entry["whoId"]), ("Sam", "u1"))
        self.assertEqual(actor.current(), actor.Actor())
        self.assertEqual([by_words(*x) for x in (("web", "Sam"), ("service",), ("command",), ("web",), ("",))],
                         ["by Sam", "by Companion", "with a command", "on the web page", ""])

    def test_a_job_keeps_who_started_it(self):
        jobs, seen = Jobs(), []

        def as_sam():
            actor.act_as(actor.Actor(actor.WEB, "Sam", "u1"))
            jobs.start("x", lambda job: seen.append(actor.current().name))

        contextvars.copy_context().run(as_sam)
        while jobs.busy():
            pass
        self.assertEqual(seen, ["Sam"])


if __name__ == "__main__":
    unittest.main()
