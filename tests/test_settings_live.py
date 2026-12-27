"""The service uses changed settings at its next cycle, and two writers of tags.yml or the
waiting list don't lose each other's changes."""

import dataclasses
import threading
from types import SimpleNamespace
from unittest import mock

from companion import loop as loop_mod, tagging
from companion.config import copy_docker_values, load_saved, save_changes
from companion.health import SETTINGS, TOKEN, evaluate
from companion.history import TAG_CREATED, ActivityLog
from companion.log import get_logger
from companion.loop import Companion
from companion.mealie import MealieClient
from companion.store import utc_now
from companion.tag_names import reject_name
from companion.tagsettings import load, save
from companion.waiting import TagQueue
from tests.fake_mealie import TOKEN as GOOD_TOKEN
from tests.test_loop import LoopTest as _LoopTest


class LiveTest(_LoopTest):
    """Only the helpers of LoopTest, not its tests."""


for _name in [n for n in dir(_LoopTest) if n.startswith("test_")]:
    setattr(LiveTest, _name, None)
del _LoopTest


class ReloadTests(LiveTest):
    def setUp(self):
        super().setUp()
        patcher = mock.patch.object(loop_mod, "SETTINGS_QUIET", 0)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(get_logger().setLevel, get_logger().level)

    def start(self, **changes):
        config = dataclasses.replace(self.config, settle_seconds=0, **changes)
        copy_docker_values(config)
        self.clients = []

        def make(c):
            self.clients.append(c)
            return MealieClient(c.mealie_url, c.token, timeout=2, retries=0, sleep=lambda s: None)

        comp = Companion(load_saved(self.data), make(config), notifier=self.notes, now=self.clock, make_client=make)
        comp.cycle()
        return comp

    def edit(self, old, new):
        path = self.data / "settings.yml"
        text = path.read_text()
        self.assertIn(old, text)
        path.write_text(text.replace(old, new))

    def test_unchanged_files_are_not_read_again(self):
        comp = self.start()
        with mock.patch.object(loop_mod, "load_saved") as read:
            comp.cycle()
        read.assert_not_called()

    def test_without_files_nothing_changes(self):
        comp = self.companion()
        comp.cycle()
        self.assertNotIn(SETTINGS, comp.problems)

    def test_valid_change_is_used_at_the_next_cycle(self):
        comp = self.start()
        self.edit("POLL_SECONDS: 120", "POLL_SECONDS: 45")
        self.edit("PARSER: nlp", "PARSER: brute")
        self.edit("LOG_LEVEL: INFO", "LOG_LEVEL: ERROR")
        tests = self.self_tests()
        with self.assertLogs(get_logger("loop"), "INFO") as logs:
            comp.cycle()
        self.assertIn("POLL_SECONDS: 120 -> 45", "\n".join(logs.output))
        self.assertEqual((comp.config.poll_seconds, comp.settings.parser), (45, "brute"))
        self.assertEqual(self.self_tests(), tests + 1)  # the new parser is tested before it is used
        self.assertEqual(self.status()["pollSeconds"], 45)

    def test_invalid_change_is_refused_and_reported_once(self):
        comp = self.start(dry_run=True)
        slug = self.recipe("Cake")
        self.edit("DRY_RUN: true", "DRY_RUN: false\nPOLL_SECOND: 5")
        comp.cycle()
        comp.cycle()
        self.assertTrue(comp.config.dry_run)
        self.assertFalse(self.marked(slug))
        self.assertIn("POLL_SECOND", comp.problems[SETTINGS].message)
        self.assertTrue(evaluate(self.status(), self.clock())[0])  # still healthy
        self.assertEqual(self.notes.titles().count("Mealie Companion: warning"), 1)
        self.edit("\nPOLL_SECOND: 5", "")
        comp.cycle()
        self.assertNotIn(SETTINGS, comp.problems)
        self.assertFalse(comp.config.dry_run)
        self.assertIn("Mealie Companion: resolved", self.notes.titles())

    def test_removed_file_keeps_the_old_settings(self):
        comp = self.start(dry_run=True)
        (self.data / "settings.yml").unlink()
        comp.cycle()
        self.assertTrue(comp.config.dry_run)
        self.assertIn("settings.yml is missing", comp.problems[SETTINGS].message)

    def test_recipes_seen_in_the_dry_run_are_done_for_real(self):
        comp = self.start(dry_run=True)
        slug = self.recipe("Cake")
        comp.cycle()
        comp.cycle()
        self.assertFalse(self.marked(slug))
        save_changes(self.data, {"DRY_RUN": False})
        comp.cycle()
        self.assertTrue(self.marked(slug))

    def test_new_token_repairs_a_rejected_one(self):
        comp = self.start(token="wrong-token")
        self.assertIn(TOKEN, comp.problems)
        save_changes(self.data, {"MEALIE_TOKEN": GOOD_TOKEN})
        comp.cycle()
        self.assertNotIn(TOKEN, comp.problems)
        self.assertEqual(self.clients[-1].token, GOOD_TOKEN)

    def test_notify_change(self):
        comp = self.start()
        save_changes(self.data, {"NOTIFY_LEVEL": "activity"})
        comp.cycle()
        self.assertIs(comp.alerts.notifier, self.notes)
        self.assertTrue(comp.alerts.allowed("processed"))
        save_changes(self.data, {"NOTIFY_URL": "ntfys://ntfy.test/new-topic"})
        comp.cycle()
        self.assertEqual(comp.alerts.notifier.topic, "new-topic")
        secrets = self.data / "secrets.yml"
        secrets.write_text(secrets.read_text().replace("ntfy.test/new-topic", "a/b/c"))
        comp.cycle()
        self.assertIn("exactly one topic", comp.problems[SETTINGS].message)
        self.assertEqual(comp.alerts.notifier.topic, "new-topic")

    def test_done_tag_and_several_addresses_change_while_it_runs(self):
        comp = self.start(dry_run=False)
        self.fake.add_food("flour"), self.fake.add_unit("cup", "cups", standard=(1, "cup"))
        first = self.fake.add_recipe("First", ["2 cups flour"])
        self.clock.advance(120), comp.cycle(), comp.cycle()
        save_changes(self.data, {"DONE_TAG": "Parsed", "NOTIFY_URL": "problems=ntfys://ntfy.test/loud-topic news=https://hook.test/quiet-topic"})
        comp.cycle()
        self.assertEqual([name for name, _ in comp.alerts.notifier.each], ["address 1 (ntfys, problems)", "address 2 (https, news)"])
        second = self.fake.add_recipe("Second", ["2 cups flour"])
        with mock.patch.object(comp.alerts.notifier, "send"):
            self.clock.advance(120), comp.cycle(), comp.cycle()
        self.assertEqual([[t["name"] for t in self.fake.recipes[r["slug"]]["tags"]] for r in (first, second)], [[], ["Parsed"]])
        secrets = self.data / "secrets.yml"  # broken by hand: the old ones stay in use, and no address is in the words
        secrets.write_text(secrets.read_text().replace("news=https", "news= https"))
        comp.cycle()
        self.assertIn("with no space between them", comp.problems[SETTINGS].message)
        self.assertNotIn("topic", comp.problems[SETTINGS].message)
        self.assertEqual(len(comp.alerts.notifier.each), 2)

    def test_ai_on_and_off(self):
        comp = self.start()
        self.assertIsNone(comp.ai)
        save_changes(self.data, {"AI_BASE_URL": "http://ai.test/v1", "AI_MODEL": "m", "CLEANUP": True})
        comp.cycle()
        self.assertEqual(comp.ai.model, "m")
        comp.ai_down_since = comp._ai_next_try = self.clock()
        ai = comp.ai
        save_changes(self.data, {"POLL_SECONDS": 60})
        comp.cycle()
        self.assertIs(comp.ai, ai)  # not touched by another setting
        save_changes(self.data, {"AI_EXTRA": '{"top_k": 5}'})
        comp.cycle()
        self.assertEqual(comp.ai.extra, {"top_k": 5})
        save_changes(self.data, {"AI_MODEL": "other"})
        comp.cycle()
        self.assertEqual((comp.ai.model, comp.ai_down_since), ("other", None))
        save_changes(self.data, {"CLEANUP": False})
        comp.cycle()
        self.assertIsNone(comp.ai)

    def test_a_file_still_being_written_waits(self):
        comp = self.start(dry_run=True)
        self.edit("DRY_RUN: true\n", "")  # half a file: DRY_RUN would be off

        def rest_arrives(_seconds):
            with open(self.data / "settings.yml", "a") as f:
                f.write("DRY_RUN: true\nBACKFILL: false\n")

        with mock.patch.object(loop_mod, "SETTINGS_QUIET", 2), \
                mock.patch.object(comp.stop, "wait", side_effect=rest_arrives):
            comp._check_settings()
        self.assertTrue(comp.config.dry_run)


class TwoWriterTests(LiveTest):
    def test_auto_names_keep_an_edit_made_while_the_ai_was_busy(self):
        before = load(self.data)
        save(self.data, dataclasses.replace(before, never=("Yucky",), max_tags=9))  # the owner, meanwhile
        picks = SimpleNamespace(auto=[{"name": "Campfire", "kind": "tag"}, {"name": "Brine", "kind": "category"}])
        tagging.remember_auto_names(self.data, before, picks, {"name": "Cake"}, now=utc_now())
        after = load(self.data)
        self.assertEqual((after.never, after.max_tags), (("Yucky",), 9))
        self.assertIn("Campfire", after.keep)
        self.assertIn("Brine", after.categories)

    def test_auto_names_leave_a_broken_file_alone(self):
        before = load(self.data)
        (self.data / "tags.yml").write_text("tags: [oops")
        picks = SimpleNamespace(auto=[{"name": "Campfire", "kind": "tag"}])
        with self.assertLogs(get_logger(), "WARNING"):
            tagging.remember_auto_names(self.data, before, picks, {"name": "Cake"}, now=utc_now())
        self.assertEqual((self.data / "tags.yml").read_text(), "tags: [oops")
        self.assertEqual(len(ActivityLog(self.data).recent(kind=TAG_CREATED)), 1)

    def test_many_writers_lose_nothing(self):
        names = [f"Name{chr(65 + i)}" for i in range(12)]
        for n in names:
            TagQueue(self.data).want_name(n, kind="tag", recipe_id="r0", recipe_name="Cake")

        def work(i):
            TagQueue(self.data).want_name(f"Extra{chr(65 + i)}", kind="tag", recipe_id="r1", recipe_name="Pie")
            reject_name(self.data, names[i])

        threads = [threading.Thread(target=work, args=(i,)) for i in range(12)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(sorted(load(self.data).never), names)
        self.assertEqual(sorted(n["name"] for n in TagQueue(self.data).new_names().values()),
                         [f"Extra{chr(65 + i)}" for i in range(12)])


del LiveTest
