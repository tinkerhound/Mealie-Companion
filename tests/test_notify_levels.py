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


class TestNotifyCommandTest(unittest.TestCase):
    def run_cli(self, env):
        import contextlib, io
        from companion.__main__ import main
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            code = main(["test-notify"], {**BASE, "DATA_DIR": tempfile.mkdtemp(), **env})
        return code, out.getvalue()

    def test_no_url(self):
        code, out = self.run_cli({})
        self.assertEqual(code, 1)
        self.assertIn("NOTIFY_URL is not set", out)

    def test_sends_to_ntfy_and_hides_the_topic(self):
        import json, threading
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
        got = []

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_POST(self):
                got.append(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
                self.send_response(200)
                self.send_header("Content-Length", "2")
                self.end_headers()
                self.wfile.write(b"{}")

        srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.shutdown)
        code, out = self.run_cli({"NOTIFY_URL": f"ntfy://127.0.0.1:{srv.server_address[1]}/secret-topic-123",
                                  "NOTIFY_REVIEW": "on"})
        self.assertEqual(code, 0, out)
        self.assertEqual(got[0]["topic"], "secret-topic-123")
        self.assertEqual(got[0]["title"], "Mealie Companion: test message")
        self.assertIn("review", out)
        self.assertNotIn("secret-topic-123", out)
        code, out = self.run_cli({"NOTIFY_URL": f"ntfy://127.0.0.1:{srv.server_address[1]}/secret-topic-123 ntfy://127.0.0.1:1/other-secret"})
        self.assertEqual((code, len(got)), (1, 2), out)
        self.assertIn("Sent to address 1 (ntfy).", out)
        self.assertIn("Sending FAILED for address 2 (ntfy): network", out)
        self.assertNotIn("secret", out)

    def test_failure_is_reported(self):
        code, out = self.run_cli({"NOTIFY_URL": "ntfy://127.0.0.1:9/topic-xyz"})
        self.assertEqual(code, 1)
        self.assertIn("Sending FAILED", out)
        self.assertNotIn("topic-xyz", out)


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
        self.config = Config(dry_run=False, mealie_url=self.fake.url, token=TOKEN, data_dir=self.data, settle_seconds=0,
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
        self.assertIn("Tagged Range Cake 'Needs review': 1 of 2 ingredient lines stays as written: “2-3 cups sugar” (Mealie was not sure enough)", message)
        self.assertEqual(level, "review")  # the highest in the message

    def test_activity_per_recipe(self):
        self.two_recipes(self.companion(notify_level="activity", notify_grouping="per-recipe"))
        self.assertEqual(self.notes.titles(), ["Mealie Companion: Plain Cake", "Mealie Companion: Range Cake"])
        self.assertEqual([lvl for _, _, lvl in self.notes.sent], ["activity", "review"])

    def test_a_message_about_one_recipe_has_a_link_to_it(self):
        links = []

        class WithLink(Recorder):
            def send(self, title, message, level, link=""):
                links.append(link)

        self.notes = WithLink()
        out, home = "https://recipes.test", "http://10.0.0.9:9925"
        for use, public, near, want in (("public", out, home, out), ("auto", out, home, out), ("home", out, home, home), ("public", "", home, home),
                                        ("home", out, "", out), ("public", "", "", "")):  # never the address only Companion knows
            links.clear()
            comp = self.companion(notify_level="activity", notify_grouping="per-recipe", mealie_link=public, mealie_link_home=near, mealie_link_use=use)
            comp.cycle()
            r = self.fake.add_recipe(f"Cake {use} {bool(public)} {bool(near)}", ["2 cups flour"])
            comp.cycle()
            self.assertEqual(links, [f"{want}/g/home/r/{r['slug']}" if want else ""])
        links.clear()
        comp = self.companion(notify_level="activity", mealie_link=out)
        self.two_recipes(comp)
        self.assertEqual(links, [""])  # about two
        comp._tell("processed", {"name": "Pie", "slug": "pie"}, "x"), comp._tell("processed", {"name": "Pie", "slug": "pie-1"}, "x")
        self.assertEqual((comp._recipe_link(["Pie"]), comp._recipe_link(["Plain Cake"]), comp._recipe_link([])), ("", "", ""))
        comp._tell("processed", {"name": "PIE!!", "slug": "pie-2"}, "x")
        comp._moved("PIE!!", "pie-2", "pie-3"), comp._moved("Pie", "pie", "pie-4")  # a new title in the same check
        self.assertEqual((comp._recipe_link(["PIE!!"]), comp._recipe_link(["Pie"])), (f"{out}/g/home/r/pie-3", ""))

    def test_the_link_when_a_recipe_is_skipped(self):
        got = []

        class WithLink(Recorder):
            def send(self, title, message, level, link=""):
                got.append((title, link))

        self.notes = WithLink()
        comp = self.companion(notify_level="activity", notify_grouping="per-recipe", mealie_link="https://recipes.test", attempts_per_recipe=1)
        comp._tell("processed", {"name": "Soup", "slug": "soup"}, "x"), comp._note("processed", "Soup", "Parsed Soup")
        comp._skip("r2", "Soup", "2026-12-13", "Mealie refused the edit", {"slug": "soup-two"})  # another one with the same name
        comp._skip("r3", "Stew", "2026-12-13", "Mealie refused the edit", {"slug": "stew"})
        comp.user = {"groupSlug": "home"}
        comp._send_notes()
        comp._failed({"id": "r4", "slug": "pie", "updatedAt": "2026-12-13"}, "Pie", "odd answer")
        self.assertEqual(got, [("Mealie Companion: Soup", ""), ("Mealie Companion: Stew", "https://recipes.test/g/home/r/stew"),
                               ("Mealie Companion: recipe skipped", "https://recipes.test/g/home/r/pie")])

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
        self.assertIn("Dry run: nothing was changed.", message)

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

    def test_a_summary_just_before_midnight(self):
        comp = self.companion(notify_summary=True, notify_summary_time="23:59")
        for _ in range(4 * 24 * 6):
            comp._maybe_summary(comp.now())
            self.clock.advance(607)
        self.assertEqual(len(self.notes.sent), 4)

    def test_container_tz(self):
        import os
        from unittest import mock
        from companion.loop import container_tz
        with mock.patch.dict(os.environ, {"TZ": "America/Chicago"}):
            self.assertEqual(str(container_tz()), "America/Chicago")
        for name in ("Not/AZone", "x" * 400):
            with mock.patch.dict(os.environ, {"TZ": name}):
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
