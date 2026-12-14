"""#6: which notifications are sent (NOTIFY_LEVEL, per-event switches, grouping, daily summary)."""

import dataclasses
import tempfile
import unittest
from datetime import timedelta, timezone
from pathlib import Path

from companion.config import NOTIFY_EVENTS, Config, ConfigError, load_config
from companion.loop import Companion
from companion.mealie import MealieClient
from companion.notify import notify_policy
from tests.fake_mealie import TOKEN, FakeMealie
from tests.test_loop import Clock, Recorder

BASE = {"MEALIE_URL": "http://mealie:9000", "MEALIE_TOKEN": "abc"}


def switches(**on):
    return {**{e: "auto" for e in NOTIFY_EVENTS}, **on}


class PolicyTest(unittest.TestCase):
    def allowed(self, **env):
        return notify_policy(load_config({**BASE, **env}))

    def test_default_is_warnings(self):
        a = self.allowed()
        self.assertTrue(all(a(e) for e in ("errors", "version", "skipped", "ai")))
        self.assertFalse(any(a(e) for e in ("review", "suggestion", "processed", "foods")))

    def test_levels_include_the_ones_before(self):
        a = self.allowed(NOTIFY_LEVEL="problems")
        self.assertTrue(a("errors"))
        self.assertFalse(a("ai"))
        a = self.allowed(NOTIFY_LEVEL="review")
        self.assertTrue(a("review") and a("suggestion") and a("ai"))
        self.assertFalse(a("processed"))
        a = self.allowed(NOTIFY_LEVEL="Activity")
        self.assertTrue(all(a(e) for e in NOTIFY_EVENTS))

    def test_switches_override_the_level_but_errors_always_go(self):
        a = self.allowed(NOTIFY_LEVEL="problems", NOTIFY_REVIEW="on", NOTIFY_FOODS="off")
        self.assertTrue(a("review"))
        a = self.allowed(NOTIFY_LEVEL="activity", NOTIFY_FOODS="off", NOTIFY_VERSION="off")
        self.assertFalse(a("foods") or a("version"))
        self.assertTrue(a("errors"))

    def test_bad_settings(self):
        with self.assertRaises(ConfigError) as ctx:
            load_config({**BASE, "NOTIFY_LEVEL": "loud", "NOTIFY_AI": "maybe", "NOTIFY_GROUPING": "daily",
                         "NOTIFY_SUMMARY_TIME": "25:00"})
        text = str(ctx.exception)
        for name in ("NOTIFY_LEVEL", "NOTIFY_AI", "NOTIFY_GROUPING", "NOTIFY_SUMMARY_TIME"):
            self.assertIn(name, text)
        c = load_config({**BASE, "NOTIFY_SUMMARY": "true", "NOTIFY_SUMMARY_TIME": "7:30"})
        self.assertEqual((c.notify_summary, c.notify_summary_time), (True, "07:30"))
        self.assertEqual(c.summary()["NOTIFY_SUMMARY"], "on at 07:30")


class LoopNotifyTest(unittest.TestCase):
    def setUp(self):
        self.fake = FakeMealie().start()
        self.addCleanup(self.fake.stop)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.data = Path(tmp.name)
        self.clock = Clock()  # 2026-12-13 12:00 UTC
        self.notes = Recorder()
        self.fake.add_unit("cup", "cups", standard=(1, "cup"))
        self.fake.add_food("flour")
        self.fake.add_food("sugar")
        self.config = Config(mealie_url=self.fake.url, token=TOKEN, data_dir=self.data, settle_seconds=0,
                             stale_seconds=1800, poll_seconds=120)

    def companion(self, **changes):
        config = dataclasses.replace(self.config, **changes)
        client = MealieClient(self.fake.url, TOKEN, timeout=2, retries=0, sleep=lambda s: None)
        return Companion(config, client, notifier=self.notes, now=self.clock, tz=timezone.utc)

    def two_recipes(self, comp):
        comp.cycle()  # cutoff
        self.fake.add_recipe("Plain Cake", ["2 cups flour"])
        self.fake.add_recipe("Range Cake", ["2 cups flour", "2-3 cups sugar"])
        comp.cycle()

    def test_warnings_level_sends_nothing_for_normal_recipes(self):
        self.two_recipes(self.companion())
        self.assertEqual(self.notes.sent, [])

    def test_activity_per_check_is_one_message(self):
        self.two_recipes(self.companion(notify_level="activity"))
        self.assertEqual(len(self.notes.sent), 1)
        title, message, level = self.notes.sent[0]
        self.assertEqual(title, "Mealie Companion: 2 recipes")
        self.assertIn("Parsed Plain Cake: 1 of 1 lines linked", message)
        self.assertIn("Tagged Range Cake 'Needs review'", message)
        self.assertEqual(level, "review")  # the highest in the message

    def test_activity_per_recipe(self):
        self.two_recipes(self.companion(notify_level="activity", notify_grouping="per-recipe"))
        self.assertEqual(self.notes.titles(), ["Mealie Companion: Plain Cake", "Mealie Companion: Range Cake"])
        self.assertEqual([lvl for _, _, lvl in self.notes.sent], ["activity", "review"])

    def test_review_switch_on_below_its_level(self):
        self.two_recipes(self.companion(notify_switches=switches(review="on")))
        self.assertEqual(len(self.notes.sent), 1)
        _, message, _ = self.notes.sent[0]
        self.assertIn("Range Cake", message)
        self.assertNotIn("Parsed", message)

    def test_dry_run_says_so(self):
        self.two_recipes(self.companion(notify_level="activity", dry_run=True))
        title, message, _ = self.notes.sent[0]
        self.assertIn("(dry run, nothing changed)", title)
        self.assertIn("Would parse Plain Cake", message)
        self.assertIn("Would tag Range Cake", message)

    def test_version_warning_can_be_switched_off(self):
        self.fake.version = "v9.9.9"
        comp = self.companion(notify_switches=switches(version="off"))
        comp.cycle()
        self.assertEqual(self.notes.sent, [])
        self.fake.version = "v3.33.0"
        comp.cycle()
        self.assertEqual(self.notes.sent, [])  # no "resolved" for an alert never sent

    def test_daily_summary_once_a_day_at_its_time(self):
        comp = self.companion(notify_summary=True, notify_summary_time="08:00")
        self.two_recipes(comp)  # 12:00: past 08:00 on the first day, so nothing until tomorrow
        self.assertEqual(self.notes.sent, [])
        self.clock.advance(19 * 3600)  # 07:00 next day
        comp.cycle()
        self.assertEqual(self.notes.sent, [])
        self.clock.advance(3600)  # 08:00
        comp.cycle()
        self.assertEqual(self.notes.titles(), ["Mealie Companion: daily summary"])
        message = self.notes.sent[0][1]
        self.assertIn("2 parsed, 1 tagged for review", message)
        self.assertIn("Health: no problems.", message)
        comp.cycle()
        self.clock.advance(3600)
        comp.cycle()
        self.assertEqual(len(self.notes.sent), 1)  # not twice the same day
        self.clock.advance(timedelta(days=1).total_seconds())
        comp.cycle()
        self.assertIn("0 parsed", self.notes.sent[1][1])  # counts start again

    def test_container_tz(self):
        import os
        from unittest import mock
        from companion.loop import container_tz
        with mock.patch.dict(os.environ, {"TZ": "America/Chicago"}):
            self.assertEqual(str(container_tz()), "America/Chicago")
        with mock.patch.dict(os.environ, {"TZ": "Not/AZone"}):
            self.assertEqual(container_tz(), timezone.utc)
        with mock.patch.dict(os.environ, {}, clear=True):
            self.assertEqual(container_tz(), timezone.utc)

    def test_summary_off_by_default(self):
        comp = self.companion()
        self.two_recipes(comp)
        self.clock.advance(2 * 86400)
        comp.cycle()
        self.assertEqual(self.notes.sent, [])


if __name__ == "__main__":
    unittest.main()
