"""The one-off commands, run through ``main()`` against the fake Mealie."""

import contextlib
import errno
import io
import json
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

from companion import commands
from companion.__main__ import drop_privileges, main
from companion.state import CUTOFF_REQUEST_FILE, STOP_FILE, State, acquire_lock, cutoff_time, stop_writes, write_lock
from companion.store import utc_now
from companion.writer import MARKERS
from tests.fake_mealie import TOKEN, FakeMealie

MARK = MARKERS["parse"]


class CliTest(unittest.TestCase):
    def setUp(self):
        self.fake = FakeMealie().start()
        self.addCleanup(self.fake.stop)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.data = Path(tmp.name)
        self.fake.add_unit("cup", "cups")
        self.fake.add_food("flour")
        self.env = {"MEALIE_URL": self.fake.url, "MEALIE_TOKEN": TOKEN, "DRY_RUN": "false", "DATA_DIR": str(self.data),
                    "LOG_LEVEL": "WARNING"}
        self.slug = self.fake.add_recipe("Cake", ["2 cups flour", "2-3 eggs", "salt to taste"])["slug"]
        # Short lock waits so "busy" tests are quick.
        patcher = mock.patch.object(commands, "LOCK_WAIT", 0.3)
        patcher.start()
        self.addCleanup(patcher.stop)

    def cli(self, *argv, **env):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            code = main(list(argv), {**self.env, **env})
        return code, out.getvalue()

    def lines(self):
        return self.fake.recipes[self.slug]["recipeIngredient"]

    # --- dry-run, process, undo -------------------------------------------------------

    def test_dry_run_shows_and_changes_nothing(self):
        code, out = self.cli("dry-run", self.slug)
        self.assertEqual(code, 0, out)
        self.assertIn("Dry run", out)
        self.assertIn("2 | cup | flour", out)
        self.assertIn("TEXT", out)  # the range stays as text
        self.assertEqual(self.fake.count("PATCH"), 0)
        self.assertFalse((self.data / "snapshots").exists())

    def test_process_then_undo(self):
        before = json.dumps(self.lines(), sort_keys=True)
        code, out = self.cli("process", self.slug)
        self.assertEqual(code, 0, out)
        self.assertIn(MARK, self.fake.recipes[self.slug]["extras"])
        self.assertIn("Undo with", out)
        code, out = self.cli("undo", self.slug)
        self.assertEqual(code, 0, out)
        self.assertEqual(json.dumps(self.lines(), sort_keys=True), before)
        code, out = self.cli("undo", self.slug)
        self.assertEqual(code, 3)
        self.assertIn("Refused", out)

    def test_process_respects_dry_run_setting(self):
        code, out = self.cli("process", self.slug, DRY_RUN="true")
        self.assertEqual(code, 0)
        self.assertIn("DRY_RUN is on", out)
        self.assertEqual(self.fake.count("PATCH"), 0)

    def test_undo_on_a_full_disk_says_so_and_the_next_one_finds_it(self):
        self.cli("process", self.slug)
        full = OSError(errno.ENOSPC, "No space left on device")
        with mock.patch("companion.store.SnapshotStore.update", side_effect=full):
            code, out = self.cli("undo", self.slug)
        self.assertEqual(code, 1, out)
        self.assertIn("No space left on device", out)
        self.assertNotIn("Traceback", out)
        code, out = self.cli("undo", self.slug)
        self.assertEqual(code, 3, out)
        self.assertIn("already as it was before that change", out)
        self.assertNotIn("--force", out)

    def test_undo_back(self):
        self.cli("process", self.slug)
        after = json.dumps(self.lines(), sort_keys=True)
        self.assertEqual(self.cli("undo", self.slug, "--back")[0], 3)  # nothing was undone yet
        self.cli("undo", self.slug)
        code, out = self.cli("undo", self.slug, "--back")
        self.assertEqual(code, 0, out)
        self.assertEqual(json.dumps(self.lines(), sort_keys=True), after)
        self.assertEqual(self.cli("undo", self.slug, "--back")[0], 3)
        self.assertEqual(self.cli("undo", self.slug)[0], 0)  # and the change can be undone again

    def test_process_one_for_real_in_a_dry_run(self):
        code, out = self.cli("process", self.slug, "--for-real", DRY_RUN="true")
        self.assertEqual(code, 0, out)
        self.assertNotIn("DRY_RUN is on", out)
        self.assertIn("Undo with", out)
        self.assertIn(MARK, self.fake.recipes[self.slug]["extras"])

    def test_for_real_is_refused_while_writing_stopped(self):
        stop_writes(self.data, "test", utc_now())
        code, out = self.cli("process", self.slug, "--for-real", DRY_RUN="true")
        self.assertEqual((code, self.fake.count("PATCH")), (3, 0), out)

    def test_process_refused_while_writing_stopped(self):
        stop_writes(self.data, "test", utc_now())
        code, out = self.cli("process", self.slug)
        self.assertEqual(code, 3)
        self.assertIn("resume", out)
        self.assertEqual(self.fake.count("PATCH"), 0)

    def test_process_waits_for_the_service(self):
        with write_lock(self.data):
            code, out = self.cli("process", self.slug)
        self.assertEqual(code, 3)
        self.assertIn("another process", out)
        self.assertEqual(self.fake.count("PATCH"), 0)

    def test_process_gets_lock_once_free(self):
        held = threading.Event()
        release = threading.Event()

        def holder():
            with write_lock(self.data):
                held.set()
                release.wait(5)

        t = threading.Thread(target=holder)
        t.start()
        held.wait(5)
        threading.Timer(0.1, release.set).start()
        code, out = self.cli("process", self.slug)
        t.join(5)
        self.assertEqual(code, 0, out)

    def test_wrong_answer_stops_writing(self):
        self.fake.patch_mutator = lambda r: r["recipeIngredient"].pop()
        code, out = self.cli("process", self.slug)
        self.assertEqual(code, 1)
        self.assertIn("Writing is now stopped", out)
        self.assertTrue((self.data / STOP_FILE).exists())
        code, out = self.cli("resume")
        self.assertEqual(code, 0)
        self.assertFalse((self.data / STOP_FILE).exists())
        self.assertIn("Writing was not stopped", self.cli("resume")[1])

    def test_missing_recipe(self):
        code, out = self.cli("dry-run", "no-such-recipe")
        self.assertEqual(code, 1)
        self.assertIn("404", out)

    def test_wrong_token(self):
        code, out = self.cli("dry-run", self.slug, MEALIE_TOKEN="wrong")
        self.assertEqual(code, 1)
        self.assertNotIn("wrong", out.replace("wrong token", ""))

    # --- status -----------------------------------------------------------------------

    def test_status(self):
        code, out = self.cli("status")
        self.assertEqual(code, 0, out)
        self.assertIn("v3.33.0", out)
        self.assertIn("Token:      accepted (user 'companion', not admin)", out)
        self.assertIn("Self-test:  passed", out)
        self.assertIn("Running:    no", out)
        self.assertNotIn("c@example.test", out)  # never the user's email
        self.assertFalse((self.data / "state.json").exists(), "status changes nothing")
        self.assertIn("AI tags:    off (AI_TAGS); tags.yml not made yet", out)
        self.assertFalse((self.data / "tags.yml").exists(), "status does not make tags.yml")

    def test_status_tags_file(self):
        try:
            import yaml  # noqa: F401
        except ImportError:
            self.skipTest("PyYAML not installed")
        path = self.data / "tags.yml"
        path.write_text("max_tags: 0\n")
        code, out = self.cli("status")
        self.assertIn("tags.yml PROBLEM: max_tags must be from 1 to 20", out)
        path.write_text("sorting: proposed\n")
        code, out = self.cli("status")
        self.assertIn("tags.yml OK", out)
        self.assertIn("waiting for your review", out)

    def test_status_self_test_failure(self):
        wrong = self.fake._parse("2 cups flour")
        wrong["ingredient"]["quantity"] = 0
        self.fake.parse_results["2 cups flour"] = wrong
        code, out = self.cli("status")
        self.assertEqual(code, 1)
        self.assertIn("FAILED", out)

    # --- set-cutoff -------------------------------------------------------------------

    def test_set_cutoff_directly_when_service_stopped(self):
        code, out = self.cli("set-cutoff")
        self.assertEqual(code, 0, out)
        state = State.load(self.data)
        self.assertEqual(state.cutoff, self.fake.recipes[self.slug]["createdAt"].replace("Z", "+00:00"))
        self.cli("set-cutoff", "--all")
        self.assertIsNone(State.load(self.data).cutoff)
        self.assertTrue(State.load(self.data).has_cutoff)

    def test_set_cutoff_repairs_lost_state(self):
        (self.data / "status.json").write_text("{}")  # used before, state.json gone
        self.assertFalse(State.load(self.data).usable)
        code, _ = self.cli("set-cutoff", "--at", "2026-12-01T00:00:00")
        self.assertEqual(code, 0)
        state = State.load(self.data)
        self.assertTrue(state.usable)
        self.assertEqual(state.cutoff, "2026-12-01T00:00:00")

    def test_set_cutoff_is_a_request_while_service_runs(self):
        state = State.load(self.data)
        state.set_cutoff("2026-01-01T00:00:00", reason="test")
        state.save()
        lock = acquire_lock(self.data)
        self.addCleanup(lock.close)
        code, out = self.cli("set-cutoff", "--at", "2026-12-01T00:00:00")
        self.assertEqual(code, 0)
        self.assertIn("Requested", out)
        self.assertEqual(State.load(self.data).cutoff, "2026-01-01T00:00:00", "the service owns state.json")
        self.assertEqual(json.loads((self.data / CUTOFF_REQUEST_FILE).read_text()), {"cutoff": "2026-12-01T00:00:00"})

    def test_a_time_with_more_decimals_than_python_reads(self):
        self.assertEqual(cutoff_time("2026-12-01T10:00:00.123456789Z"), "2026-12-01T10:00:00.123456Z")
        self.assertEqual(cutoff_time("2026-12-01T10:00:00.12"), "2026-12-01T10:00:00.12")

    def test_set_cutoff_takes_only_a_real_time_that_has_passed(self):
        state = State.load(self.data)
        state.set_cutoff("2026-01-01T00:00:00", reason="test")
        state.save()
        for at in ("1.12.2026", "12/30/2026", "yesterday", "", "2026-13-45", "2026-02-30", "20261201", "2026-12-01T25:00", "2999-01-01",
                   "2999-01-01T00:00:00+02:00", "\u0662\u0660\u0662\u0666-12-01"):
            with self.subTest(at):
                code, out = self.cli("set-cutoff", "--at", at)
                self.assertEqual(code, 1, out)
                self.assertIn("Nothing was changed", out)
                self.assertIn("for example 2026-12-01", out)
                self.assertEqual(State.load(self.data).cutoff, "2026-01-01T00:00:00")
        for at, want in (("2026-12-01", "2026-12-01"), (" 2026-12-01 18:30 ", "2026-12-01T18:30"), ("2026-12-01T18:30:00z", "2026-12-01T18:30:00Z"),
                         ("2026-12-01T18:30:00+02:00", "2026-12-01T16:30:00")):
            self.assertEqual(self.cli("set-cutoff", "--at", at)[0], 0, at)
            self.assertEqual(State.load(self.data).cutoff, want)

    def test_a_cutoff_that_is_no_time_stops_the_state_and_only_that_is_set_again(self):
        state = State.load(self.data)
        state.set_cutoff("2026-01-01T00:00:00", reason="test")
        state.save()
        path = self.data / "state.json"
        for bad in ("1.12.2026", "2999-01-01", 5, ""):
            data = json.loads(path.read_text())
            path.write_text(json.dumps({**data, "cutoff": bad, "seen": {"r1": "x"}}))
            state = State.load(self.data)
            self.assertFalse(state.usable, bad)
            self.assertIn("set-cutoff", state.problem)
            self.assertEqual(self.cli("set-cutoff", "--at", "2026-12-01")[0], 0)
            state = State.load(self.data)
            self.assertEqual((state.usable, state.cutoff, state.data["seen"]), (True, "2026-12-01", {"r1": "x"}))

    # --- eval -------------------------------------------------------------------------

    def test_eval_writes_report_and_changes_nothing(self):
        other = self.fake.add_recipe("Bread", ["1 cup flour", "Topping:"])["slug"]
        listing = self.data / "eval.txt"
        listing.write_text(f"# test recipes\n{self.slug}\nhttp://mealie.local/g/home/r/{other}\nmissing-one\n")
        code, out = self.cli("eval", "parse", str(listing))
        self.assertEqual(code, 0, out)
        self.assertIn("Recipes: 2 read, 1 could not be read", out)
        report = next((self.data / "eval").glob("parse-*.md")).read_text()
        self.assertIn("## Cake (`cake`)", report)
        self.assertIn("## Bread (`bread`)", report)
        self.assertIn("missing-one", report)
        self.assertIn("rejected:", report)
        self.assertEqual(self.fake.count("PATCH"), 0)
        self.assertEqual(self.fake.count("POST", "/api/foods"), 0)
        self.assertEqual(self.fake.count("POST", "/api/organizers/tags"), 0)

    def test_eval_without_its_file(self):
        for file in (str(self.data / "nope.txt"), str(self.data), "x" * 5000):
            with self.subTest(file[:20]):
                code, out = self.cli("eval", "parse", file)
                self.assertEqual(code, 2)
                self.assertIn("Can't find the list file", out)

    def test_eval_other_parser_and_out(self):
        listing = self.data / "eval.txt"
        listing.write_text(self.slug)
        out_file = self.data / "r.md"
        code, _ = self.cli("eval", "parse", str(listing), "--parser", "brute", "--out", str(out_file))
        self.assertEqual(code, 0)
        self.assertIn("brute parser", out_file.read_text())
        parser_calls = [r["body"]["parser"] for r in self.fake.requests if r["path"] == "/api/parser/ingredients"]
        self.assertEqual(parser_calls, ["brute"])

    # --- other ------------------------------------------------------------------------

    def test_config_hides_token(self):
        code, out = self.cli("config")
        self.assertEqual(code, 0)
        self.assertNotIn(TOKEN, out)

    def test_bad_settings_exit_1(self):
        code, out = self.cli("status", MEALIE_URL="")
        self.assertEqual(code, 1)
        self.assertIn("MEALIE_URL", out)

    def test_healthcheck_needs_no_token(self):
        code, out = self.cli("healthcheck", MEALIE_TOKEN="")
        self.assertEqual(code, 1)
        self.assertIn("no status yet", out)

    def test_drop_privileges_is_a_no_op_when_not_root(self):
        with mock.patch("os.geteuid", return_value=1000), mock.patch("os.setuid") as setuid:
            drop_privileges({"PUID": "99"})
        setuid.assert_not_called()

    def test_drop_privileges_as_root(self):
        calls = []
        with mock.patch("os.geteuid", return_value=0), \
                mock.patch("os.setgroups", lambda g: calls.append(("groups", g))), \
                mock.patch("os.setgid", lambda g: calls.append(("gid", g))), \
                mock.patch("os.setuid", lambda u: calls.append(("uid", u))), \
                mock.patch("os.lchown", lambda p, u, g: calls.append(("chown", Path(p).name, u, g))):
            (self.data / "state.json").write_text("{}")
            drop_privileges({"PUID": "99", "PGID": "100"}, self.data)
        self.assertIn(("chown", "state.json", 99, 100), calls)
        self.assertEqual(calls[-3:], [("groups", []), ("gid", 100), ("uid", 99)])  # gid before uid

    def test_bad_puid(self):
        with mock.patch("os.geteuid", return_value=0), self.assertRaises(SystemExit):
            drop_privileges({"PUID": "nobody"})


class ServiceCutoffRequestTest(unittest.TestCase):
    """The running service applies a set-cutoff request."""

    def test_request_applied(self):
        from tests.test_loop import LoopTest

        t = LoopTest("test_cutoff_survives_restart")
        t.setUp()
        self.addCleanup(t.doCleanups)
        comp = t.companion()
        comp.cycle()
        (t.data / CUTOFF_REQUEST_FILE).write_text(json.dumps({"cutoff": "2020-01-01T00:00:00"}))
        t.clock.advance(120)
        comp.cycle()
        self.assertFalse((t.data / CUTOFF_REQUEST_FILE).exists())
        self.assertEqual(State.load(t.data).cutoff, "2020-01-01T00:00:00")


if __name__ == "__main__":
    unittest.main()
