"""UNDO_DAYS: old undo data goes, the history stays."""

import dataclasses
import json
import tempfile
import unittest
from datetime import timedelta, timezone
from pathlib import Path

from companion import history
from companion.config import Config
from companion.loop import Companion
from companion.mealie import MealieClient
from companion.state import resume_writes
from companion.store import SnapshotStore, trimmed
from companion.web import history_page, settings_page
from companion.writer import UndoRefused, apply_change, undo
from tests.fake_mealie import TOKEN, FakeMealie
from tests.test_loop import Clock
from tests.test_web_people import PeopleWeb


class UndoDays(unittest.TestCase):
    def setUp(self):
        self.fake = FakeMealie().start()
        self.addCleanup(self.fake.stop)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.data, self.clock = Path(tmp.name), Clock()
        self.config = Config(dry_run=False, mealie_url=self.fake.url, token=TOKEN, data_dir=self.data, settle_seconds=0)
        self.client = MealieClient(self.fake.url, TOKEN, timeout=2, retries=0, sleep=lambda s: None)
        self.store = SnapshotStore(self.data)
        self.easy = self.fake.add_tag("Easy")
        self.slug = self.fake.add_recipe("Cake", ["2 cups flour"], steps=["Mix.", "Bake."])["slug"]

    def change(self, **changes):
        self.clock.advance(1)
        return apply_change(self.client, self.store, self.client.get_recipe(self.slug), changes, feature="tags", now=self.clock)

    def companion(self, **changes):
        return Companion(dataclasses.replace(self.config, **changes), self.client, now=self.clock, tz=timezone.utc)

    def days(self, n):
        self.clock.advance(timedelta(days=n).total_seconds())

    def test_only_what_is_old_goes_and_the_history_stays(self):
        comp = self.companion()
        comp.cycle()
        self.change(tags=[self.easy], recipeInstructions=[])
        self.days(20)
        self.change(tags=[])
        self.days(11)
        size = self.store.size()
        comp.cycle()
        (_, old), (_, new) = self.store.history(self.client.get_recipe(self.slug)["id"])
        self.assertEqual((trimmed(old), trimmed(new)), (True, False))
        self.assertNotIn("recipeInstructions", json.dumps(old))
        self.assertLess(self.store.size(), size)
        rows = history.recipe_changes(self.data)
        self.assertEqual([(c.added, c.removed, c.undo_next) for c in rows], [((), ("Easy",), True), (("Easy",), (), False)])
        undo(self.client, self.store, self.slug, now=self.clock)  # the newest: still possible
        self.assertEqual([t["name"] for t in self.client.get_recipe(self.slug)["tags"]], ["Easy"])
        with self.assertRaisesRegex(UndoRefused, "too long ago"):
            undo(self.client, self.store, self.slug, now=self.clock)

    def test_too_old_has_no_button_and_says_why(self):
        comp = self.companion()
        self.change(tags=[self.easy])
        self.days(31)
        comp.cycle()
        rid = self.client.get_recipe(self.slug)["id"]
        self.assertEqual(history.undoable(self.data, rid), set())
        self.assertFalse(history.recipe_changes(self.data)[0].undo_next)
        with self.assertRaisesRegex(history_page.CantDo, "too long ago"):
            history_page.question(self.data, history.recipe_changes(self.data)[0].id)

    def test_forever_and_while_writing_is_stopped(self):
        self.companion().cycle()
        self.change(tags=[self.easy])
        self.days(3000)
        for stopped, days in ((False, 0), (True, 30), (False, 30)):  # the last one to see that it would go
            comp = self.companion(undo_days=days)
            if stopped:
                comp.state.stop_writes("a test", self.clock())
            elif days:
                resume_writes(self.data)
                comp = self.companion(undo_days=days)
            comp.cycle()
            self.assertEqual(not stopped and days == 30, trimmed(self.store.history(self.client.get_recipe(self.slug)["id"])[0][1]), (stopped, days))

    def test_a_damaged_file_is_left_alone(self):
        comp = self.companion()
        self.change(tags=[self.easy])
        folder = next(self.store.root.iterdir())
        bad = folder / "20200101T000000.000000Z-tags.json"
        bad.write_text("{")
        self.days(40)
        comp.cycle()
        self.assertEqual(bad.read_text(), "{")
        self.assertEqual(sum('"trimmed"' in p.read_text() for p in folder.iterdir()), 1)

    def test_a_lot_at_once_takes_more_cycles(self):
        from unittest import mock
        comp = self.companion()
        for i in range(5):
            self.change(tags=[self.easy] if i % 2 else [])
        self.days(40)
        with mock.patch("companion.loop.FORGET_PER_CYCLE", 2):
            left = []
            for _ in range(4):
                comp.cycle()
                left.append(len(self.store.older_than(self.clock())))
        self.assertEqual(left, [3, 1, 0, 0])


class OnThePage(PeopleWeb):
    def test_the_room_it_takes_and_the_warning(self):
        b = self.start()
        self.assertIn("It takes 0.0 MB now.", b.get("/settings/running").text)
        for days, size, warn in ((30, 5e6, False), (180, 5e6, False), (181, 5e6, True), (0, 5e6, True), (30, 2e9, True)):
            self.assertEqual(settings_page.about_undo(days, int(size))[1], warn, (days, size))


if __name__ == "__main__":
    unittest.main()
