"""A backup of Mealie is offered in the questions that come before many recipes are changed. Never a must, and it starts nothing."""

import html
import io
import time
import unittest

from companion import commands, mealie_backup
from companion.config import load_saved, save_changes
from companion.people import NO_ACCESS, PERMISSIONS, SEE, SETTINGS, person_mark
from tests import test_web
from tests.test_web import NOW, WebTest

QUESTIONS = (("running", "DRY_RUN", None, {"DRY_RUN": "true"}, "Turn the dry run off?"),
             ("parsing", "BACKFILL", "true", {"DRY_RUN": "false"}, "Include older recipes?"))


class OfferTests(WebTest):
    def start(self, admin=True, **env):
        self.connected(**env)
        self.fake.user["admin"] = admin  # Companion's own user
        return self.signed_in()

    def ask(self, b, slug, key, value, **more):
        """The form with this one switched, and something else typed in it too."""
        data = test_web.SettingsTests.form(self, b, slug, **{key: value, "POLL_SECONDS" if slug == "running" else "MIN_CONFIDENCE": "77" if slug == "running" else "0.5"})
        r = b.raw_post(f"/settings/{slug}", {**data, **more})
        return r, html.unescape(r.text)

    def wait(self):
        for _ in range(200):
            if not self.page.backup_jobs.busy():
                return
            time.sleep(0.02)
        self.fail("the backup did not end")

    def test_a_button_that_saves_nothing_and_goes_back_to_the_question(self):
        for slug, key, value, env, title in QUESTIONS:
            with self.subTest(key):
                self.setUp()
                b = self.start(**env)
                before = load_saved(self.data)
                _, page = self.ask(b, slug, key, value)
                for words in (title, "none in the last 24 hours", "Back up Mealie now", "you can also go on without"):
                    self.assertIn(words, page)
                self.assertEqual(self.fake.backups, [])
                r, page = self.ask(b, slug, key, value, backup="now", confirm="yes")  # both: the backup counts
                self.assertEqual(r.status_code, 200)
                self.assertIn(title, page)
                self.wait()
                _, page = self.ask(b, slug, key, value, backup="look")
                self.assertIn("Companion made one in the last 24 hours: Today, 18:00.", page)
                self.assertIn('value="77"' if slug == "running" else 'value="0.5"', page)  # what was typed is still there
                self.assertEqual(len(self.fake.backups), 1)
                self.assertEqual(load_saved(self.data), before)
                self.assertEqual(mealie_backup.load(self.data)["made"][0]["by"], mealie_backup.HAND)
                self.assertEqual(self.ask(b, slug, key, value, confirm="yes")[0].status_code, 303)
                self.assertNotEqual(load_saved(self.data), before)
                self.doCleanups()

    def test_not_an_admin_or_a_failure_is_said_and_no_reason_to_stop(self):
        for admin, fault, words in ((False, None, "is not an admin"), (True, 500, "Mealie answered with an error (HTTP 500)")):
            with self.subTest(words):
                self.setUp()
                b = self.start(admin, DRY_RUN="true")
                if fault:
                    self.fake.fail_next("POST", "/api/admin/backups", fault)
                self.ask(b, "running", "DRY_RUN", None, backup="now")
                self.wait()
                _, page = self.ask(b, "running", "DRY_RUN", None, backup="look")
                self.assertIn(words, page)
                self.assertIn("none in the last 24 hours", page)
                self.assertEqual(self.ask(b, "running", "DRY_RUN", None, confirm="yes")[0].status_code, 303)
                self.assertFalse(load_saved(self.data).dry_run)
                self.doCleanups()

    def test_one_that_is_being_made(self):
        b = self.start(DRY_RUN="true")
        self.fake.fail_next("POST", "/api/admin/backups", ("delay", 0.6))
        _, page = self.ask(b, "running", "DRY_RUN", None, backup="now")
        self.assertIn("A backup is being made now", page)
        self.assertIn("See if the backup is done", page)
        self.assertIn("Turn it off and save", page)
        self.ask(b, "running", "DRY_RUN", None, backup="now")  # not two
        self.wait()
        self.assertEqual(len(self.fake.backups), 1)

    def test_a_backup_that_is_gone_from_mealie_does_not_count(self):
        b = self.start(DRY_RUN="true")
        config = load_saved(self.data)
        mealie_backup.backup_now(self.data, self.page._client(config.mealie_url, config.token), keep=0, now=lambda: NOW)
        self.assertIn("in the last 24 hours: Today", self.ask(b, "running", "DRY_RUN", None)[1])
        self.fake.backups.clear()
        self.assertIn("none in the last 24 hours. The last one: Today", self.ask(b, "running", "DRY_RUN", None)[1])

    def test_only_an_admin_of_mealie_has_the_button(self):
        self.start(DRY_RUN="true")
        b, robin = self.signed_in("robin"), next(p["user"]["id"] for p in self.fake.people if p["user"]["username"] == "robin")
        self.page.people.save_person(robin, NO_ACCESS, {k: k in (SEE, SETTINGS) for k in PERMISSIONS}, person_mark(self.page.people.load(), robin))
        _, page = self.ask(b, "running", "DRY_RUN", None)
        self.assertIn("A household admin can make one", page)
        self.assertNotIn('name="backup"', page)
        self.assertEqual(self.ask(b, "running", "DRY_RUN", None, backup="now")[0].status_code, 403)
        self.assertEqual(self.fake.backups, [])

    def test_no_question_during_the_dry_run_or_when_older_ones_are_left_out(self):
        b = self.start(DRY_RUN="true")
        self.assertEqual(self.ask(b, "parsing", "BACKFILL", "true")[0].status_code, 303)
        save_changes(self.data, {"DRY_RUN": "false"})
        self.assertEqual(self.ask(b, "parsing", "BACKFILL", None)[0].status_code, 303)
        self.assertFalse(load_saved(self.data).backfill)

    def test_the_command_that_includes_all_recipes_gives_advice(self):
        self.connected()
        for dry, said in (("false", True), ("true", False)):
            save_changes(self.data, {"DRY_RUN": dry})
            out = io.StringIO()
            commands.set_cutoff(load_saved(self.data), None, True, out)
            self.assertEqual("mealie-backup now" in out.getvalue(), said)


if __name__ == "__main__":
    unittest.main()
