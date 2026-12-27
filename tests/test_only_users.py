"""ONLY_USERS: the service by itself only works on recipes that some people added. Built on ONLY_TAG, whose own tests are test_only_tag."""

import dataclasses
import html
import unittest
from unittest import mock

from companion.commands import settings_for
from companion.config import load_config
from companion.httpclient import HttpError
from companion.preview import PreviewStore
from companion.web.easy_page import older
from companion.easy import EasyStore
from companion.writer import MARKERS, OnlyTag, not_chosen, refuse_left_alone
from tests import test_leave_alone, test_only_tag, test_web

GONE = "0a1b2c3d-0000-4000-8000-000000000009"


class Service(unittest.TestCase):
    make, companion, live = test_leave_alone.LeaveAlone.make, test_leave_alone.LeaveAlone.companion, test_leave_alone.LeaveAlone.live
    put, state, marked = test_only_tag.Service.put, test_only_tag.Service.state, test_only_tag.Service.marked

    def setUp(self):
        test_leave_alone.LeaveAlone.setUp(self)
        self.robin = self.fake.add_person("robin", "pw")["id"]
        self.config = dataclasses.replace(self.config, only_users=self.robin)

    def recipe(self, name="Cake", owner=None, tags=()):
        r = test_leave_alone.LeaveAlone.recipe(self, name, tags)
        r["userId"] = owner
        return r

    def rounds(self, comp):
        comp.cycle(), comp.cycle()

    def test_only_theirs_and_the_others_wait(self):
        comp = self.companion()
        comp.cycle()
        mine, other = self.recipe(owner=self.robin), self.recipe("Pie", self.fake.user["id"])
        nobody, off = self.recipe("Stew"), self.recipe("Tart", self.robin, [self.tag])
        before = [self.live(r) for r in (other, nobody, off)]
        self.rounds(comp)
        self.assertTrue(self.marked(mine))
        self.assertEqual([self.live(r) for r in (other, nobody, off)], before)
        self.assertNotIn(other["id"], self.state()["seen"])
        comp._use(dataclasses.replace(comp.config, only_users=", ".join(sorted((self.robin, self.fake.user["id"])))), comp.alerts.notifier)
        self.rounds(comp)
        self.assertEqual((self.marked(other), self.marked(nobody)), (True, False))
        comp._use(dataclasses.replace(comp.config, only_users=""), comp.alerts.notifier)
        self.rounds(comp)
        self.assertTrue(self.marked(nobody))

    def test_with_a_tag_too_it_needs_both(self):
        tag = self.fake.add_tag("Try this")
        comp = self.companion(only_tag="Try this")
        comp.cycle()
        both, only_hers, only_tagged = self.recipe("A", self.robin, [tag]), self.recipe("B", self.robin), self.recipe("C", self.fake.user["id"], [tag])
        self.rounds(comp)
        self.assertEqual([self.marked(r) for r in (both, only_hers, only_tagged)], [True, False, False])

    def test_the_last_look_is_just_before_the_write(self):
        comp = self.companion()
        comp.cycle()
        r = self.recipe(owner=self.robin)
        comp._look_at_only_tag(self.clock())
        refuse_left_alone(comp.client, self.live(r))
        r["userId"] = self.fake.user["id"]
        with self.assertRaises(OnlyTag):
            refuse_left_alone(comp.client, self.live(r))
        refuse_left_alone(self.client, self.live(r))  # what a person presses

    def test_the_dry_run_list_and_the_easy_page(self):
        comp = self.companion(dry_run=True)
        comp.cycle()
        mine, other = self.recipe(owner=self.robin), self.recipe("Pie", self.fake.user["id"])
        self.rounds(comp)
        self.assertEqual({e["recipeId"] for e in PreviewStore(self.data).all()}, {mine["id"]})
        self.assertEqual([r["id"] for r in older(comp.config, self.client, EasyStore(self.data))], [mine["id"]])
        self.assertEqual(self.fake.count("PATCH"), 0)
        self.assertTrue(not_chosen(other, comp.config))

    def test_the_list_of_people(self):
        for self.fake.plain_lists in (False, True):
            self.assertEqual([p["name"] for p in self.client.list_people()], ["Companion", "Robin"])
        with mock.patch.object(self.client.http, "request", return_value=[{"id": n, "fullName": "Sam", "username": n} for n in ("a", "b")]):
            self.assertEqual([p["name"] for p in self.client.list_people()], ["Sam (a)", "Sam (b)"])
        self.fake.fail_next("GET", "/api/groups/members", 500)
        with self.assertRaises(HttpError):
            self.client.list_people()

    def test_what_the_setting_takes(self):
        base = {"MEALIE_URL": "http://m.test", "MEALIE_TOKEN": "t"}
        self.assertEqual(load_config({**base, "ONLY_USERS": f" {GONE.upper()},,{GONE}"}).only_users, GONE)
        self.assertEqual(load_config(base).only_users, "")
        with self.assertRaisesRegex(Exception, "ONLY_USERS must be ids"):
            load_config({**base, "ONLY_USERS": "Robin"})


class Pages(test_web.WebTest):
    def page_of(self, b):
        text = html.unescape(b.get("/settings/running").text)
        return text[text.index('id="ONLY_USERS"'):].split('<div class="f', 1)[0]

    def send(self, b, *ids):
        form = test_web.SettingsTests.form(self, b, "running")
        return b.raw_post("/settings/running", {**form, "ONLY_USERS": ["", *ids]})

    def saved(self):
        return test_web.load_saved(self.data).only_users

    def test_tick_people(self):
        self.connected()
        b = self.signed_in()
        robin = next(p["user"]["id"] for p in self.fake.people if p["user"]["username"] == "robin")
        self.assertIn("Robin", self.page_of(b))
        self.assertNotIn("checked", self.page_of(b))
        self.assertNotIn("added by the people you chose", b.get("/").text)
        self.assertEqual(self.send(b, robin, self.fake.user["id"]).status_code, 303)
        self.assertEqual(self.saved(), ", ".join(sorted((robin, self.fake.user["id"]))))
        self.assertEqual(self.page_of(b).count("checked"), 2)
        self.assertIn("added by the people you chose", b.get("/").text)
        self.assertIn("everyone → 2 people", html.unescape(b.get("/history").text))
        self.assertEqual(self.send(b).status_code, 303)
        self.assertEqual(self.saved(), "")

    def test_mealie_does_not_say_who_there_is(self):
        self.connected(ONLY_USERS=GONE)
        b = self.signed_in()
        self.assertIn("(no longer in Mealie)", self.page_of(b))
        self.assertIn("checked", self.page_of(b))
        self.fake.fail_next("GET", "/api/groups/members", 500, times=2)
        self.assertIn("stays as it is: 1 person", self.page_of(b))
        self.assertNotIn("<input", self.page_of(b))
        self.fake.fail_next("GET", "/api/groups/members", 500)
        r = b.raw_post("/settings/running", test_web.SettingsTests.form(self, b, "running", POLL_SECONDS="300"))
        self.assertEqual(r.status_code, 303)
        self.assertEqual(self.saved(), GONE)
        self.assertEqual(test_web.load_saved(self.data).poll_seconds, 300)
        self.assertEqual(self.send(b).status_code, 303)  # untick the one who is gone
        self.assertEqual(self.saved(), "")


if __name__ == "__main__":
    unittest.main()
