"""ONLY_TAG: the service by itself only works on recipes with this tag. It only makes it do less, and the others wait."""

import dataclasses
import unittest
from unittest import mock

from companion import loop as loop_mod
from companion.as_is import AsIsStore
from companion.config import Config
from companion.preview import PreviewStore
from companion.store import read_json
from companion.writer import MARKERS, OnlyTag, refuse_left_alone
from tests import test_leave_alone  # (not the class: its tests would run here too)

TAG = "Try this"


class Service(unittest.TestCase):
    make, companion, recipe, live = test_leave_alone.LeaveAlone.make, test_leave_alone.LeaveAlone.companion, test_leave_alone.LeaveAlone.recipe, test_leave_alone.LeaveAlone.live

    def setUp(self):
        test_leave_alone.LeaveAlone.setUp(self)
        self.hands_off, self.tag = self.tag, self.fake.add_tag(TAG)
        self.config = dataclasses.replace(self.config, only_tag="try THIS")

    def put(self, r, *tags):
        """As when a person changes the tags in Mealie."""
        self.clock.advance(1)
        r["tags"] = [dict(t) for t in tags]
        r["updatedAt"] = self.fake.now()

    def state(self):
        return read_json(self.data / "state.json")

    def marked(self, r):
        return MARKERS["parse"] in self.live(r)["extras"]

    def turn_off(self, comp):
        """The setting is emptied while the service runs."""
        comp._use(dataclasses.replace(comp.config, only_tag=""), comp.alerts.notifier)

    def test_only_the_tagged_one_and_the_other_waits(self):
        comp = self.companion()
        comp.cycle()
        mine, other, off = self.recipe(tags=[self.tag]), self.recipe("Pie"), self.recipe("Tart", tags=[self.tag, self.hands_off])
        before = self.live(other), self.live(off)
        comp.cycle(), comp.cycle()
        self.assertTrue(self.marked(mine))
        self.assertEqual((self.live(other), self.live(off)), before)
        self.assertNotIn(other["id"], self.state()["seen"])
        self.assertNotIn(other["id"], self.state()["skip"])
        self.assertEqual(comp.status()["background"]["waits"], [])
        self.put(other, self.tag)
        comp.cycle(), comp.cycle()
        self.assertTrue(self.marked(other))

    def test_empty_again_does_the_others(self):
        comp = self.companion()
        comp.cycle()
        other = self.recipe("Pie")
        comp.cycle(), comp.cycle()
        self.assertFalse(self.marked(other))
        self.turn_off(comp)
        comp.cycle(), comp.cycle()
        self.assertTrue(self.marked(other))

    def test_older_recipes_with_the_tag_are_still_not_done(self):
        old = self.recipe(tags=[self.tag])
        comp = self.companion()
        comp.cycle(), comp.cycle()
        self.assertFalse(self.marked(old))

    def test_the_queues_keep_their_place(self):
        """Measurements, titles and the AI: put in the queue before the setting was there."""
        comp = self.companion()
        comp.cycle()
        other = self.recipe("Pie")
        comp.state.ai_wait(other["id"], name="Pie", now=self.clock())
        comp.state.measure_later(other["id"], "Pie"), comp.state.title_later(other["id"], "Pie"), comp.state.author_later(other["id"], "Pie")
        comp._look_at_only_tag(self.clock())
        self.assertTrue(comp._put_off(other["id"]) and comp._title_must_wait(other["id"]) and not comp._measure_now(other["id"]))
        self.assertFalse(any(other["id"] in names for names in comp._what_waits().values()))
        self.clock.advance(3600 * 24)
        comp.ai_last_error = "down"
        comp._ai_while_down(self.clock())
        self.assertIn(other["id"], comp.state.ai_waiting)
        self.assertFalse(comp.state.ai_alert)
        self.turn_off(comp)
        comp._look_at_only_tag(self.clock())
        self.assertFalse(comp._put_off(other["id"]) or comp._title_must_wait(other["id"]) and other["id"] not in comp.state.ai_waiting)
        self.assertEqual(comp.state.ai_waiting[other["id"]]["since"], loop_mod.iso(self.clock()))  # not: a day without the AI

    def queued(self, comp, *recipes):
        for r in recipes:
            comp.state.ai_wait(r["id"], name=r["name"], now=self.clock())
        comp.ai_last_error = "down"
        comp._look_at_only_tag(self.clock())

    def test_the_tag_added_while_the_service_was_stopped(self):
        """The day that a recipe was passed over is not a day without the AI, also after a restart."""
        for catch_up in (False, True):
            with self.subTest(catch_up=catch_up):
                self.config = dataclasses.replace(self.config, ai_unavailable="wait-then-continue", ai_wait_hours=2, ai_catch_up=catch_up)
                comp = self.companion()
                r = self.recipe(f"Pie {catch_up}")
                self.queued(comp, r)
                comp.state.save()
                self.clock.advance(3600 * 24)
                self.put(r, self.tag)
                again = self.companion()
                again.ai_last_error = "down"
                again._look_at_only_tag(self.clock())
                again._ai_while_down(self.clock())
                self.assertEqual(again.state.ai_waiting.get(r["id"]), {"name": r["name"], "since": loop_mod.iso(self.clock())})
                self.clock.advance(3600 * 3)
                again._ai_while_down(self.clock())
                self.assertNotIn(r["id"], again.state.ai_waiting)
                again.state.save()

    def test_the_others_keep_their_own_waiting_time(self):
        comp = self.companion()
        first, late = self.recipe("Cake", tags=[self.tag]), self.recipe("Pie")
        self.queued(comp, first, late)
        start = loop_mod.iso(self.clock())
        self.clock.advance(3600)
        self.put(late, self.tag)
        comp._look_at_only_tag(self.clock())
        self.assertEqual(comp.state.ai_waiting[first["id"]]["since"], start)
        self.assertEqual(comp.state.ai_waiting[late["id"]]["since"], loop_mod.iso(self.clock()))

    def test_pressing_ask_again_starts_the_wait(self):
        comp = self.companion()
        r = self.recipe("Pie")
        self.queued(comp, r)
        self.clock.advance(3600 * 24 * 9)
        comp.state.asked_again(r["id"])
        comp._ai_while_down(self.clock())
        self.assertEqual(comp.state.ai_waiting[r["id"]]["since"], loop_mod.iso(self.clock()))

    def test_status_counts_only_what_waits_for_the_ai(self):
        comp = self.companion()
        ids = [self.recipe(n, tags=t) for n, t in (("Cake", [self.tag]), ("Pie", []), ("Stew", [self.tag]), ("Soup", []))]
        self.queued(comp, *ids)
        comp.state.ai_to_catch_up(ids[2]["id"]), comp.state.ai_to_catch_up(ids[3]["id"])
        comp.ai = mock.Mock()
        with mock.patch.object(type(comp), "_ai_stage_on", True):
            self.assertEqual([comp._ai_status()[k] for k in ("waiting", "catchUp")], [1, 1])
            self.turn_off(comp)
            comp.ai = mock.Mock()
            comp._look_at_only_tag(self.clock())
            self.assertEqual([comp._ai_status()[k] for k in ("waiting", "catchUp")], [2, 2])

    def test_the_last_look_is_just_before_the_write(self):
        comp = self.companion()
        comp.cycle()
        r = self.recipe(tags=[self.tag])
        comp._look_at_only_tag(self.clock())
        refuse_left_alone(comp.client, self.live(r))
        self.put(r)  # the tag went off after the list was read
        with self.assertRaises(OnlyTag):
            refuse_left_alone(comp.client, self.live(r))
        refuse_left_alone(self.client, self.live(r))  # what a person presses has a client of its own

    def test_a_waiting_easy_idea_is_still_made_again(self):
        """A person may have asked for it, and only Companion's own idea changes."""
        comp = self.companion()
        comp.config = dataclasses.replace(comp.config, easy=True, dry_run=False)
        comp._outside = {"r1"}
        saved = {"recipeId": "r1", "name": "Pie", "remake": True, "basis": "b"}
        with mock.patch.object(comp.easy, "waiting", return_value=[saved]), mock.patch.object(comp.client, "get_recipe", return_value={"id": "r1"}), \
                mock.patch.object(loop_mod.easy, "basis", return_value="b"), mock.patch.object(loop_mod.easy, "suggest") as made, \
                mock.patch.object(comp, "_easy_ai"), mock.patch.object(comp, "_easy_must_wait", return_value=False):
            comp._remake_easy(comp.now())
        made.assert_called_once()

    def test_ask_again_is_a_persons_wish(self):
        comp = self.companion()
        comp.cycle()
        other = self.recipe("Pie")
        with mock.patch.object(AsIsStore, "take_again", return_value={other["id"]: "Pie"}):
            comp.state.title_later(other["id"], "Pie")
            comp._ask_again()
        comp._look_at_only_tag(self.clock())
        self.assertFalse(comp._put_off(other["id"]))
        refuse_left_alone(comp.client, self.live(other))
        comp.state.titled(other["id"]), comp.state.measured(other["id"])
        comp._look_at_only_tag(self.clock())
        self.assertTrue(comp._put_off(other["id"]))

    def test_the_dry_run_list(self):
        comp = self.companion(dry_run=True, only_tag="")
        comp.cycle()
        mine, other = self.recipe(tags=[self.tag]), self.recipe("Pie")
        comp.cycle(), comp.cycle()
        listed = lambda: {e["recipeId"] for e in PreviewStore(self.data).all()}
        self.assertEqual(listed(), {mine["id"], other["id"]})
        comp._use(dataclasses.replace(comp.config, only_tag=TAG), comp.alerts.notifier)
        comp.cycle(), comp.cycle()
        self.assertEqual(listed(), {mine["id"]})
        self.turn_off(comp)
        comp.cycle(), comp.cycle()
        self.assertEqual(listed(), {mine["id"], other["id"]})
        self.assertEqual(self.fake.count("PATCH"), 0)

    def test_the_tag_is_companions_own_only_while_it_is_set(self):
        self.assertEqual(("try THIS",), self.config.own_tags[-1:])
        self.assertEqual(Config.only_tag, "")
        self.assertEqual(len(dataclasses.replace(self.config, only_tag="").own_tags), 3)

    def test_off_asks_mealie_nothing_more(self):
        comp = self.companion(only_tag="")
        comp.cycle()
        with mock.patch.object(comp.client, "iter_recipes", side_effect=AssertionError):
            comp._look_at_only_tag(self.clock())
        self.assertIsNone(comp.client.outside)


if __name__ == "__main__":
    unittest.main()
