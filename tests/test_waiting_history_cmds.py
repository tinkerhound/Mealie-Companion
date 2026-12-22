"""The ``waiting`` and ``history`` commands."""

import contextlib
import io
import os
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

from companion import history as h
from companion.__main__ import main
from companion.cleanup_feature import SuggestionStore
from companion.store import FAILED, PENDING, UNDONE, WRITTEN, SnapshotStore
from companion.tagging import TagSuggestionStore
from companion.waiting import TagQueue
from tests.fake_mealie import TOKEN, FakeMealie

T0 = datetime(2026, 12, 14, 23, 0, tzinfo=timezone.utc)
RID = "1f0c3a2e-aaaa-bbbb-cccc-0123456789ab"
RID2 = "2f0c3a2e-aaaa-bbbb-cccc-0123456789ab"


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.data = Path(tmp.name)
        # Nothing listens on this address: both commands must work while Mealie is down.
        self.env = {"MEALIE_URL": "http://127.0.0.1:9", "MEALIE_TOKEN": TOKEN, "DRY_RUN": "false", "DATA_DIR": str(self.data),
                    "LOG_LEVEL": "WARNING"}
        patcher = mock.patch.dict(os.environ, {"TZ": "America/Chicago"})
        patcher.start()
        self.addCleanup(patcher.stop)

    def cli(self, *argv, **env):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            code = main(list(argv), {**self.env, **env})
        return code, out.getvalue()

    def snap(self, rid, feature, status, at, **more):
        return SnapshotStore(self.data).save({"feature": feature, "recipeId": rid, "slug": f"r-{rid[:2]}",
                                              "name": f"R {rid[:2]}", "status": status, **more}, at)


class Cmds(Base):
    # --- waiting ---------------------------------------------------------------------

    def test_nothing_waiting(self):
        self.assertEqual(self.cli("waiting"), (0, "Nothing is waiting for you.\n"))

    def test_every_kind_with_its_commands(self):
        SuggestionStore(self.data).save({"recipeId": RID, "slug": "lasagna", "name": "Lasagna", "model": "m",
                                         "createdAt": T0.isoformat(), "oldSteps": [{}] * 3, "newSteps": [{}] * 4})
        TagSuggestionStore(self.data).save({"recipeId": RID2, "slug": "gin-fizz", "name": "Gin Fizz",
                                            "createdAt": (T0 + timedelta(hours=1)).isoformat(),
                                            "categories": ["Drink"], "tags": ["Easy"]})
        q = TagQueue(self.data)
        q.want_name("Grandma's Best", kind="tag", recipe_id=RID, recipe_name="Lasagna", now=T0 + timedelta(hours=2))
        q.want_delete({"id": "t1", "name": "Coal"}, reason="on your remove list", now=T0 + timedelta(hours=3))
        code, out = self.cli("waiting", DRY_RUN="false")
        self.assertEqual(code, 0, out)
        self.assertIn("4 waiting for your OK", out)
        for text in ("show lasagna", "yes:  apply lasagna", "no:   reject lasagna",
                     "tags show gin-fizz", "yes:  tags apply gin-fizz", "no:   tags reject gin-fizz",
                     "Drink, Easy", "yes:  tags approve Coal", "no:   tags reject Coal",
                     """tags approve 'Grandma'"'"'s Best'""",  # safe to paste in a shell
                     "since 2026-12-14 17:00"):  # local time
            self.assertIn(text, out)
        order = [out.index(t) for t in ("Clearer steps for Lasagna", "Tags for Gin Fizz", "New tag:", "Delete the tag")]
        self.assertEqual(order, sorted(order))
        self.assertNotIn("--deletes", out)  # only one to delete
        self.assertNotIn("DRY_RUN", out)
        q.want_delete({"id": "t2", "name": "Lump"}, reason="on your remove list")
        out = self.cli("waiting", DRY_RUN="true")[1]
        self.assertIn("tags approve --deletes", out)
        self.assertIn("DRY_RUN is on", out)

    # --- history ---------------------------------------------------------------------

    def test_no_history(self):
        self.assertEqual(self.cli("history"), (0, "Companion has not changed anything yet.\n"))
        self.assertIn("No changes by Companion found for 'soup'", self.cli("history", "soup")[1])

    def test_changes_and_events_together(self):
        self.snap(RID, "parse", WRITTEN, T0)
        tidy = self.snap(RID, "tidy", UNDONE, T0 + timedelta(minutes=1),
                         old={"tags": [{"name": "Coal"}, {"name": "Easy"}], "recipeCategory": []},
                         sent={"tags": [{"name": "Easy"}], "recipeCategory": [{"name": "Main"}], "extras": {}})
        h.ActivityLog(self.data).add(h.TAG_DELETED, by="command", name="Recipes", nameKind="tag", reason="junk",
                                     now=T0 + timedelta(minutes=2))
        self.snap(RID, "undo", WRITTEN, T0 + timedelta(minutes=3), undoes=tidy.name)
        code, out = self.cli("history")
        self.assertEqual(code, 0, out)
        self.assertEqual(out.splitlines(), [
            "Newest first, times in America/Chicago:",
            "  2026-12-14 17:03  R 1f: undo of: tags tidied",
            "  2026-12-14 17:02  Deleted the unused tag Recipes from Mealie (junk)",
            "  2026-12-14 17:01  R 1f: tags tidied (+Main, -Coal) [undone since]",
            "  2026-12-14 17:00  R 1f: ingredients parsed   undo r-1f"])

    def test_failed_and_unknown_results_are_said(self):
        self.snap(RID, "cleanup", FAILED, T0)
        self.snap(RID2, "tags", PENDING, T0)
        out = self.cli("history")[1]
        self.assertIn("steps made clearer [failed, nothing changed]", out)
        self.assertIn("tagged [result unknown]", out)
        self.assertNotIn("   undo ", out)

    def test_one_recipe_also_under_its_old_name(self):
        self.snap(RID, "parse", WRITTEN, T0)
        self.snap(RID, "tags", WRITTEN, T0 + timedelta(minutes=1), slug="new-name", name="New Name")
        self.snap(RID2, "parse", WRITTEN, T0)
        h.ActivityLog(self.data).add(h.NAME_REJECTED, name="Boozy", now=T0)
        out = self.cli("history", "new-name")[1]
        self.assertEqual(len(out.splitlines()), 3)
        self.assertIn("R 1f: ingredients parsed", out)
        self.assertNotIn("Boozy", out)

    def test_limit(self):
        for n in range(30):
            self.snap(RID, "parse", WRITTEN, T0 + timedelta(minutes=n))
        out = self.cli("history")[1]
        self.assertEqual(len(out.splitlines()), 22)
        self.assertIn("10 older not shown; see more with: history --limit 30", out)
        self.assertEqual(len(self.cli("history", "--limit", "30")[1].splitlines()), 31)
        for bad in ("0", "-1", "x"):
            with self.assertRaises(SystemExit):
                self.cli("history", "--limit", bad)

    def test_every_event_kind_has_words(self):
        for n, kind in enumerate(h.KINDS):
            h.ActivityLog(self.data).add(kind, name="X", nameKind="tag", now=T0 + timedelta(minutes=n))
        code, out = self.cli("history")
        self.assertEqual((code, len(out.splitlines())), (0, len(h.KINDS) + 1), out)

    def test_unreadable_time_does_not_break_it(self):
        path = self.snap(RID, "parse", WRITTEN, T0)
        path.rename(path.with_name("copy.json"))
        self.snap(RID2, "parse", WRITTEN, T0)
        code, out = self.cli("history")
        self.assertEqual(code, 0)
        self.assertIn("R 2f", out.splitlines()[1])
        self.assertIn("R 1f", out.splitlines()[2])


class RealChanges(Base):
    """The undo command that history prints is the one undo really does."""

    def test_process_undo_history(self):
        fake = FakeMealie().start()
        self.addCleanup(fake.stop)
        self.env["MEALIE_URL"] = fake.url
        fake.add_unit("cup", "cups")
        fake.add_food("flour")
        slug = fake.add_recipe("Cake", ["2 cups flour", "2-3 eggs"])["slug"]
        self.assertEqual(self.cli("process", slug)[0], 0)
        out = self.cli("history", slug)[1]
        self.assertIn("Cake: ingredients parsed", out)
        self.assertIn("+Needs review", out)
        self.assertIn(f"   undo {slug}", out)
        self.assertEqual(self.cli("undo", slug)[0], 0)
        lines = self.cli("history", slug)[1].splitlines()
        self.assertIn("undo of: ingredients parsed", lines[1])
        self.assertIn("-Needs review", lines[1])
        self.assertIn("[undone since]", lines[2])
        self.assertNotIn(f"   undo {slug}", "\n".join(lines))


if __name__ == "__main__":
    unittest.main()
