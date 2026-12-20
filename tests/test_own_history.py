"""Changes to Companion itself in the history: settings, the tag list and people, with who did it."""

import dataclasses
import os
import tempfile
import unittest
from pathlib import Path

from companion import actor, tagsettings as ts
from companion import settings as files
from companion.config import load_config, note_settings_by_hand, load_saved, save_changes, copy_docker_values
from companion.history import ActivityLog, describe_event, timeline
from companion.people import APPROVE, SEE, SETTINGS, TAGS, People, describe_changes
from tests.test_web_people import PeopleWeb


class SettingsHistory(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.addCleanup(actor.act_as, actor.Actor())
        self.data = Path(tmp.name)
        copy_docker_values(load_config({"MEALIE_URL": "http://m:1", "MEALIE_TOKEN": "tok", "DATA_DIR": str(self.data)}))

    def events(self):
        return ActivityLog(self.data).recent()

    def test_who_and_what_and_never_a_secret(self):
        actor.act_as(actor.Actor(actor.WEB, "Robin", "u1"))
        save_changes(self.data, {"POLL_SECONDS": "60", "BACKFILL": "true", "NOTIFY_URL": "ntfy://h/secret-topic"})
        admin, plain = self.events()
        self.assertEqual((plain["need"], plain["who"], plain["by"]), ("settings", "Robin", "web"))
        self.assertIn("Include older recipes: off → on", plain["lines"])
        self.assertTrue(any(line.endswith("→ 60") for line in plain["lines"]))
        self.assertEqual(admin["need"], "admin")
        self.assertTrue(admin["lines"][0].endswith(": added"), admin)
        self.assertNotIn("secret-topic", ActivityLog(self.data).path.read_text())
        self.assertIn("Robin", str(timeline(self.data)))

    def test_nothing_changed_is_no_event(self):
        save_changes(self.data, {"POLL_SECONDS": load_saved(self.data).poll_seconds})
        save_changes(self.data, {"POLL_SECONDS": "60"}, only_check=True)
        self.assertEqual(self.events(), [])
        self.assertNotEqual(load_saved(self.data).poll_seconds, 60)

    def test_by_hand_is_noticed_once(self):
        before = load_saved(self.data)
        after = save_changes(self.data, {"POLL_SECONDS": "60"})
        note_settings_by_hand(before, after)  # the service sees what the web page saved
        self.assertEqual(len(self.events()), 1)
        path = files.settings_path(self.data)
        path.write_text(path.read_text().replace("POLL_SECONDS: 60", "POLL_SECONDS: 75"))
        note_settings_by_hand(after, load_saved(self.data))
        e = self.events()[0]
        self.assertTrue(e["byHand"])
        self.assertIn("by hand", describe_event(e))
        self.assertIn("60 → 75", describe_event(e))

    @unittest.skipIf(os.geteuid() == 0, "root can write everywhere")
    def test_a_history_that_cannot_be_written_stops_nothing(self):
        (self.data / "history").mkdir(mode=0o500)
        with self.assertLogs("companion", "WARNING"):
            save_changes(self.data, {"POLL_SECONDS": "60"})
        self.assertEqual(load_saved(self.data).poll_seconds, 60)


class InWords(unittest.TestCase):
    def test_tags(self):
        a = ts.parse({"remove": ["Old"], "merge": {"Deserts": "Dessert"}, "tags": {"Other": ["Easy", "Hard"]}})
        b = ts.parse({"remove": ["New"], "merge": {"Deserts": "Main"}, "tags": {"Other": ["Easy", "Fast"]}, "max_tags": 4})
        text = "\n".join(ts.describe_changes(a, b))
        for part in ("Remove: + New, − Old", "Merge: Deserts → Main", "+ Fast", "− Hard", "Tags per recipe: 6 → 4"):
            self.assertIn(part, text)
        self.assertEqual(ts.describe_changes(a, a), [])

    def test_people(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = People(Path(tmp))
            p.signed_in("u1", "Robin", "robin", False)
            old = p.load()
            from companion.people import person_mark
            p.save_person("u1", "family", {SETTINGS: True}, person_mark(old, "u1"))
            p.save_group("", "Kids", [SEE], "")
            p.start_in("look")
            text = "\n".join(describe_changes(old, p.load()))
            for part in ("Robin: No access → Family", "Robin may now do: ", "Change settings", "Group Kids added",
                         "New people start in Look only (was No access)"):
                self.assertIn(part, text)


class OnThePage(PeopleWeb):
    def test_everyone_sees_only_what_they_may(self):
        b = self.start()
        actor.act_as(actor.Actor(actor.WEB, "Alex", "u9"))
        save_changes(self.data, {"POLL_SECONDS": "60", "PUBLIC_ADDRESS": ""})
        save_changes(self.data, {"NOTIFY_URL": "ntfy://h/topic-123"})
        actor.act_as(actor.Actor())
        tags, seen = self.page.tags()
        self.page.save_tags(lambda now: dataclasses.replace(now, max_tags=4), seen)
        self.assertEqual(b.post("/people", {"start": "look"}).status_code, 303)
        wanted = {"Settings changed": SETTINGS, "Tag list changed": TAGS, "People changed": None}
        for can in ((SEE,), (SEE, SETTINGS), (SEE, TAGS), (SEE, APPROVE)):
            self.allow(*can)
            for path in ("/history", "/history?kind=companion", "/"):
                text = self.robin.get(path).text
                for words, need in wanted.items():
                    self.assertEqual(words in text, need in can, (can, path, words))
                self.assertNotIn("topic-123", text)
                self.assertNotIn("NOTIFY", text)
        page = b.get("/history?kind=companion").text
        for words in (*wanted, "by Alex"):
            self.assertIn(words, page)
        self.assertNotIn("Settings changed", b.get("/history?kind=other").text)
        self.assertNotIn("Settings changed", self.robin.get("/history?find=seconds").text)


if __name__ == "__main__":
    unittest.main()
