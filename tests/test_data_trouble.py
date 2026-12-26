"""Companion's own files: a full disk, a data folder that can't be written, a list that can't be read. Never the fault of a recipe."""

import contextlib
import errno
import io
import json
import os
import threading
import time
import unittest
from unittest import mock

from companion import easy, health
from companion.__main__ import healthcheck, main
from companion.commands import process, status as status_cmd
from companion.health import CYCLE_ERROR, DATA, HARD, WARNING, WRITES_STOPPED, evaluate, status_now
from companion.state import STOP_FILE, State, resume_writes, writes_stopped
from companion.store import SnapshotStore, read_checked, write_json
from companion.writer import MARKERS
from tests.test_loop import LoopTest as _LoopTest
from tests.test_loop_ai import GOOD, AiStageTest as _AiStageTest

NOT_ROOT = unittest.skipIf(os.geteuid() == 0, "root may write everywhere")


class Disk:
    """From ``full`` on nothing can be written, until ``free``."""

    def __init__(self, test, number=errno.ENOSPC):
        self.number, self.on, self.after = number, False, 0
        real = os.fsync

        def fsync(fd):
            if self.on:
                if self.after <= 0:
                    raise OSError(self.number, os.strerror(self.number))
                self.after -= 1
            return real(fd)
        patcher = mock.patch.object(os, "fsync", fsync)
        patcher.start()
        test.addCleanup(patcher.stop)

    def full(self, after=0):
        self.on, self.after = True, after

    def free(self):
        self.on = False


def code(comp, name):
    return comp.problems[name].level if name in comp.problems else None


class FolderTest(_LoopTest):
    # only the helpers of LoopTest, not its tests
    def again(self, comp, times=1):
        for _ in range(times):
            self.clock.advance(120)
            report = comp.cycle()
        return report

    def old_status(self):
        """As if the last status was written some time ago."""
        then = time.time() - 1000
        os.utime(self.data / "status.json", (then, then))

    def test_a_full_disk_costs_no_recipe_its_tries(self):
        for number in (errno.ENOSPC, errno.EDQUOT, errno.EROFS, errno.EIO, errno.EACCES):
            with self.subTest(errno.errorcode[number]):
                self.setUp()
                disk, comp = Disk(self, number), self.companion()
                comp.cycle()
                slugs = [self.recipe(f"Cake {n}") for n in range(3)]
                comp.cycle()
                disk.full()
                report = self.again(comp, 5)
                self.assertFalse(report["good"])
                self.assertEqual((code(comp, DATA), code(comp, CYCLE_ERROR)), (HARD, None))
                self.assertEqual((comp.state.skip_list, comp._failures), ({}, {}))
                self.assertEqual(self.fake.count("PATCH"), 0)  # nothing without its snapshot
                self.assertEqual(self.notes.titles(), ["Mealie Companion: problem"])
                self.assertIn(os.strerror(number), self.notes.sent[0][1])
                disk.free()
                self.again(comp, 2)
                self.assertTrue(all(self.marked(s) for s in slugs))
                self.assertEqual((code(comp, DATA), comp.state.skip_list), (None, {}))
                self.assertEqual(self.notes.titles()[1:], ["Mealie Companion: resolved"])
                self.assertTrue(self.status()["healthy"])

    def test_full_in_the_middle_of_a_recipe(self):
        """Wherever it happens in the check: the recipe is done in the end, once, and can be undone."""
        for after in range(12):
            with self.subTest(after):
                self.setUp()
                disk, comp = Disk(self), self.companion()
                comp.cycle()
                slug = self.recipe("Cake")
                comp.cycle()
                disk.full(after)
                self.again(comp, 4)
                self.assertEqual(comp.state.skip_list, {})
                rid = self.fake.recipes[slug]["id"]
                self.assertLessEqual(self.fake.count("PATCH"), len(SnapshotStore(self.data).history(rid)))
                disk.free()
                self.again(comp, 3)
                self.assertTrue(self.marked(slug))
                self.assertEqual(self.fake.count("PATCH"), 1)
                self.assertEqual((comp.state.skip_list, comp.problems), ({}, {}))

    @NOT_ROOT
    def test_a_folder_without_rights_is_said_everywhere(self):
        comp = self.companion()
        comp.cycle()
        slug = self.recipe("Cake")
        comp.cycle()
        folders = [self.data, *(p for p in self.data.rglob("*") if p.is_dir())]
        for p in folders:
            p.chmod(0o500)
        self.addCleanup(lambda: [p.chmod(0o700) for p in folders])
        self.again(comp, 4)
        self.assertEqual((code(comp, DATA), comp.state.skip_list, self.fake.count("PATCH")), (HARD, {}, 0))
        self.assertEqual(status_now(self.data / "status.json")["problems"][0]["code"], DATA)  # Home, at once
        self.assertEqual(evaluate(status_now(self.data / "status.json"), self.clock())[0], False)
        health.unsaved.clear()  # the commands are another process
        self.old_status()
        said = status_now(self.data / "status.json")
        self.assertEqual(evaluate(said, self.clock())[0], False)
        self.assertIn("can't write in its data folder: Permission denied", said["problems"][0]["message"])
        with mock.patch("builtins.print") as out:
            self.assertEqual(healthcheck({"DATA_DIR": str(self.data)}), 1)
            status_cmd(self.config, None)
        self.assertIn("can't write in its data folder", str(out.call_args_list[0]))
        self.assertIn("UNHEALTHY", str(out.call_args_list))
        for p in folders:
            p.chmod(0o700)
        self.again(comp, 2)
        self.assertTrue(self.marked(slug))
        self.assertEqual(comp.problems, {})

    @NOT_ROOT
    def test_one_folder_that_cant_be_written_stops_only_its_recipe(self):
        comp = self.companion()
        comp.cycle()
        bad, good = self.recipe("Bad Cake"), self.recipe("Good Cake")
        folder = self.data / "snapshots" / self.fake.recipes[bad]["id"]
        folder.mkdir(parents=True)
        folder.chmod(0o500)
        self.addCleanup(folder.chmod, 0o700)
        comp.cycle()
        report = self.again(comp, 5)
        self.assertTrue(report["good"])
        self.assertEqual((self.marked(bad), self.marked(good), comp.state.skip_list), (False, True, {}))
        self.assertEqual(code(comp, DATA), WARNING)
        self.assertIn("Permission denied", comp.problems[DATA].message)
        self.assertEqual(self.notes.titles(), ["Mealie Companion: warning"])  # once, not at every check
        folder.chmod(0o700)
        self.again(comp, 2)
        self.assertTrue(self.marked(bad))
        self.assertEqual(comp.problems, {})

    def test_a_wrong_answer_on_a_full_disk_still_stops_writing(self):
        disk, comp = Disk(self), self.companion()
        comp.cycle()
        self.recipe("Cake")
        comp.cycle()
        real = comp.client.patch_recipe

        def patch(*args, **kw):
            disk.full()
            return {**real(*args, **kw), "description": "?"}
        comp.client.patch_recipe = patch
        self.again(comp)
        self.assertEqual((code(comp, WRITES_STOPPED), (self.data / STOP_FILE).exists()), (HARD, False))
        disk.free()
        comp.client.patch_recipe = real
        other = self.recipe("Other Cake")
        self.again(comp, 3)
        self.assertEqual((code(comp, WRITES_STOPPED), code(comp, DATA)), (HARD, None))
        self.assertIn("not what was sent", writes_stopped(self.data)["reason"])  # kept now
        self.assertEqual(self.fake.count("PATCH"), 1)
        resume_writes(self.data)
        self.again(comp)
        self.assertEqual((comp.problems, self.marked(other)), ({}, True))

    def test_first_start_on_a_full_disk(self):
        disk = Disk(self)
        disk.full()
        comp = self.companion()
        self.again(comp, 2)
        self.assertEqual(code(comp, DATA), HARD)
        disk.free()
        self.again(comp)
        self.assertTrue(State.load(self.data).has_cutoff)
        self.assertEqual(comp.problems, {})

    # --- the service goes on ----------------------------------------------------------------

    def test_run_survives_whatever_a_check_does(self):
        comp = self.companion(poll_seconds=0)
        comp.cycle()
        good, seen = comp.last_good, []
        real = comp.cycle

        def cycle():
            seen.append(1)
            if len(seen) == 1:
                raise KeyError("reason")
            if len(seen) == 2:
                raise PermissionError(errno.EACCES, "Permission denied", str(self.data / "suggestions" / "x.json"))
            self.assertEqual((code(comp, CYCLE_ERROR), code(comp, DATA), comp.last_good), ("soft", WARNING, good))
            self.assertFalse(self.status()["lastCycle"]["good"])
            comp.stop.set()
            return real()
        comp.cycle = cycle
        thread = threading.Thread(target=comp.run, daemon=True)
        with self.assertLogs("companion.loop", "ERROR"):
            thread.start()
            thread.join(10)
        self.assertFalse(thread.is_alive())
        self.assertEqual(len(seen), 3)
        self.assertNotIn(CYCLE_ERROR, comp.problems)

    def test_checks_that_keep_failing_are_noticed(self):
        comp = self.companion(poll_seconds=0)
        comp.cycle()
        seen = []

        def cycle():
            seen.append(self.clock.advance(1000))
            if len(seen) == 3:
                comp.stop.set()
            raise KeyError("x")
        comp.cycle = cycle
        with self.assertLogs("companion.loop", "ERROR"):
            comp.run()
        self.assertEqual(self.notes.titles(), ["Mealie Companion: problem"])
        self.assertFalse(self.status()["healthy"])

    @NOT_ROOT
    def test_a_damaged_file_that_cant_be_put_aside(self):
        folder = self.data / "suggestions"
        folder.mkdir()
        (folder / "x.json").write_text("{ broken")
        folder.chmod(0o500)
        self.addCleanup(folder.chmod, 0o700)
        self.assertIsNone(read_checked(folder / "x.json"))
        self.assertRaises(PermissionError, read_checked, folder / "x.json", strict=True)
        self.assertTrue(self.companion().cycle()["good"])

    # --- writes-stopped.json ----------------------------------------------------------------

    def test_a_stop_without_a_reason_is_a_stop(self):
        for text in ("{}", '{"at": null}', '{"reason": null}', "[]", "null", "0", ""):
            with self.subTest(text):
                (self.data / STOP_FILE).write_text(text)
                self.assertTrue(writes_stopped(self.data)["reason"])
                comp = self.companion()
                comp.cycle()
                self.assertEqual(code(comp, WRITES_STOPPED), HARD)

    # --- the lists of easy copies -----------------------------------------------------------

    def test_an_unreadable_list_stops_only_the_easy_copies(self):
        for name in ("easy-pairs.json", "easy-making.json"):
            with self.subTest(name):
                self.setUp()
                (self.data / name).mkdir(parents=True)  # a folder in its place: can't be read, whoever asks
                comp = self.companion(easy=True)
                comp.cycle()
                slug, maybe = self.recipe("Cake"), self.recipe("Cake (Easy to follow)")
                report = self.settle(comp)
                self.assertTrue(report["good"])
                self.assertTrue(self.marked(slug))
                self.assertFalse(self.marked(maybe))  # it may be a copy that was just made: it waits
                self.assertEqual(comp.state.skip_list, {})
                self.assertIsNone(comp.state.seen_at(self.fake.recipes[maybe]["id"]))
                self.assertEqual((code(comp, DATA), code(comp, CYCLE_ERROR)), (WARNING, None))
                self.assertIn(f"can't read {name}", comp.problems[DATA].message)
                self.assertEqual(self.notes.titles(), ["Mealie Companion: warning"])
                self.assertTrue(self.status()["healthy"])
                (self.data / name).rmdir()
                self.again(comp, 2)
                self.assertTrue(self.marked(maybe))
                self.assertEqual(comp.problems, {})

    def test_a_known_copy_stays_one_when_the_list_goes(self):
        """Without its marker and its name: only the list said so."""
        comp = self.companion()
        comp.cycle()
        slug, original = self.recipe("Quick Cake"), self.recipe("Slow Cake")
        rid = self.fake.recipes[slug]["id"]
        write_json(self.data / "easy-pairs.json", {self.fake.recipes[original]["id"]: {"copyId": rid}})
        comp.cycle()
        (self.data / "easy-pairs.json").unlink()
        (self.data / "easy-pairs.json").mkdir()
        self.again(comp, 3)
        self.assertEqual((self.marked(slug), self.marked(original)), (False, False))
        self.assertIsNone(comp.state.seen_at(rid))
        self.assertRaises(easy.PairsUnreadable, comp.easy.set_pair, "y", {"copyId": "z"})  # and never written over


    def test_commands_say_it_in_words(self):
        env = {"MEALIE_URL": self.fake.url, "MEALIE_TOKEN": "x", "DRY_RUN": "false", "DATA_DIR": str(self.data)}
        (self.data / "easy-pairs.json").mkdir()
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(main(["easy", "list"], env), 1)
        self.assertIn("Stopped: Companion can't read easy-pairs.json in its data folder", out.getvalue())

    def test_a_recipe_that_an_older_version_skipped(self):
        """README: ``process`` does it, and Home does not list it any more."""
        comp = self.companion()
        comp.cycle()
        slug = self.recipe("Cake")
        r = self.fake.recipes[slug]
        comp.state.add_skip(r["id"], name="Cake", updated_at=r["updatedAt"], reason="failed 3 times; last error: OSError", now=self.clock())
        self.again(comp, 3)
        self.assertFalse(self.marked(slug))
        process(self.config, slug, io.StringIO())
        self.assertTrue(self.marked(slug))
        self.again(comp, 2)
        self.assertEqual(comp.state.skip_list, {})


class AiTest(_AiStageTest):
    def test_no_easy_version_is_made_while_the_list_cant_be_read(self):
        comp = self.companion(cleanup=False, easy=True, easy_for="new")
        recipe = self.new_recipe(comp)
        (self.data / "easy-pairs.json").mkdir()
        for _ in range(3):
            self.later(comp, 2)
        self.assertEqual((self.chats(), list(comp.state.to_ease)), (0, [recipe["id"]]))
        self.assertIn(MARKERS["parse"], self.fake.recipes[recipe["slug"]]["extras"])
        (self.data / "easy-pairs.json").rmdir()
        self.ai.replies += ["{}"] * 9
        self.later(comp, 2)
        self.assertGreater(self.chats(), 0)

    def test_the_ai_is_not_asked_for_nothing(self):
        disk, comp = Disk(self), self.companion()
        recipe = self.new_recipe(comp)
        self.ai.replies += [json.dumps(GOOD)] * 5
        real = comp.suggestions.save

        def save(*args, **kw):
            disk.full()
            return real(*args, **kw)
        with mock.patch.object(comp.suggestions, "save", save):
            comp.cycle()
        for _ in range(4):
            self.later(comp, 2)
        self.assertEqual((self.chats(), code(comp, DATA)), (1, HARD))
        self.assertIn(recipe["id"], comp.state.ai_waiting)
        disk.free()
        self.later(comp, 2)
        self.assertEqual((self.chats(), len(self.suggestion_files()), comp.state.ai_waiting), (2, 1, {}))

    @NOT_ROOT
    def test_one_folder_only(self):
        """The AI answered and only its answer can't be saved: asked again after a while, not at every check."""
        comp = self.companion()
        self.new_recipe(comp)
        self.ai.replies += [json.dumps(GOOD)] * 5
        folder = self.data / "suggestions"
        folder.mkdir()
        folder.chmod(0o500)
        self.addCleanup(folder.chmod, 0o700)
        for _ in range(4):
            self.later(comp, 2)
        self.assertEqual((self.chats(), code(comp, DATA)), (1, WARNING))
        folder.chmod(0o700)
        self.later(comp, 11)
        self.assertEqual((self.chats(), len(self.suggestion_files()), code(comp, DATA)), (2, 1, None))


# The tests of the two classes above are run where they belong.
for _cls, _base in ((FolderTest, _LoopTest), (AiTest, _AiStageTest)):
    for _name in dir(_base):
        if _name.startswith("test_") and _name not in _cls.__dict__:
            setattr(_cls, _name, None)
del _LoopTest, _AiStageTest


if __name__ == "__main__":
    unittest.main()
