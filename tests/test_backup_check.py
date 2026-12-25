"""Does a new backup of Mealie open? What counts as damaged, what does not, and what follows from it."""

import contextlib
import dataclasses
import errno
import io
import logging
import threading
import time
import unittest
from collections import namedtuple
from unittest import mock

from companion import backup, backup_check as bc, mealie_backup as mb, server
from companion.commands import mealie_backup_cmd
from companion.config import load_saved, save_changes
from companion.health import BACKUP
from companion.history import MEALIE_BACKUP, ActivityLog
from companion.httpclient import HttpError
from companion.store import write_json
from tests.fake_mealie import backup_zip
from tests.test_mealie_backup import PATH, BackupCase
from tests.test_web_people import PeopleWeb

DOWNLOAD = "/api/utils/download"
Disk = namedtuple("Disk", "total used free")


def bad_crc():
    return backup_zip().replace(b"PHOTO", b"PHOTX", 1)


BROKEN = {"not a zip": b"hello, no zip", "half a zip": backup_zip()[:400], "checksum": bad_crc(),
          "no database": backup_zip(leave_out=("database.json",)), "no data folder": backup_zip(leave_out=("data",)),
          "not json": backup_zip(database=b"{half"), "not text": backup_zip(database=b"\xff\xfe\x00\x81"),
          "a list": backup_zip(database=b"[]"), "no version": backup_zip(leave_out=("alembic_version",)),
          "empty version": backup_zip(database=b'{"alembic_version": [], "recipes": []}'),
          "no recipes table": backup_zip(leave_out=("recipes",))}


class CheckCase(BackupCase):
    def look(self, name="x.zip"):
        if name not in self.names():
            self.fake.add_backup(name)
        return bc.check(self.data, self.client(), name)

    def now(self, **more):
        return mb.backup_now(self.data, self.client(), **{"keep": 7, "now": self.clock, **more})

    def results(self):
        return [(m.get("check") or {}).get("result") for m in self.state()["made"]]

    def nothing_left(self):
        self.assertEqual(bc.leftovers(self.data), [])


class Looking(CheckCase):
    def test_a_good_one(self):
        for count, words in ((312, "Opens fine, 312 recipes in it."), (1, "Opens fine, 1 recipe in it."),
                             (0, "Opens fine, but there are no recipes in it.")):
            self.fake.backup_file = backup_zip(count)
            self.assertEqual(self.look(), bc.Check(bc.FINE, words))
        self.nothing_left()

    def test_damaged_only_on_proof(self):
        for what, raw in BROKEN.items():
            with self.subTest(what):
                self.fake.backup_file = raw
                self.assertEqual(self.look().result, bc.DAMAGED)
                self.nothing_left()

    def test_not_whole_is_not_damaged(self):
        size = len(self.fake.backup_file)
        chunked = f"{size:x}\r\n".encode() + self.fake.backup_file
        for says, raw in (({"Content-Length": str(size + 10)}, None), ({"Content-Length": None}, None),
                          ({"Content-Length": None, "Transfer-Encoding": "chunked"}, chunked), ({}, b"")):
            with self.subTest(says):
                self.fake.backup_says = says
                self.fake.backup_file = backup_zip() if raw is None else raw
                self.assertEqual(self.look().result, bc.UNKNOWN)
                self.nothing_left()

    def test_whole_in_chunks(self):
        raw = backup_zip(5)
        self.fake.backup_says = {"Content-Length": None, "Transfer-Encoding": "chunked"}
        self.fake.backup_file = f"{len(raw):x}\r\n".encode() + raw + b"\r\n0\r\n\r\n"
        self.assertEqual(self.look().text, "Opens fine, 5 recipes in it.")

    def test_a_page_instead_of_the_file(self):
        self.fake.backup_file = b"<html>Please sign in</html>"
        for says in ({"Content-Type": "text/html; charset=utf-8"}, {"Content-Encoding": "gzip"}):
            self.fake.backup_says = says
            self.assertEqual(self.look().text, "Could not be checked: Mealie's answer was not a file.")

    def test_errors_of_mealie(self):
        for path in (PATH + "/", DOWNLOAD):
            for fault in (401, 403, 404, 500, "drop", ("delay", 2.5), ("body", b"{}")):
                with self.subTest((path, fault)):
                    self.fake.fail_next("GET", path, fault)
                    self.assertEqual(self.look().result, bc.UNKNOWN)
                    self.nothing_left()

    def test_no_redirect_is_followed(self):
        self.fake.fail_next("GET", DOWNLOAD, ("redirect", self.fake.url + "/api/app/about"))
        self.assertEqual(self.look().result, bc.UNKNOWN)
        self.assertEqual(self.fake.count("GET", "/api/app/about"), 0)

    def test_no_space(self):
        with mock.patch.object(bc.shutil, "disk_usage", return_value=Disk(1, 1, bc.SPACE_LEFT + 10)):
            self.assertEqual(self.look().text, f"Could not be checked: {bc.NO_SPACE}.")
        with mock.patch.object(bc, "SPACE_EVERY", 1), \
                mock.patch.object(bc.shutil, "disk_usage", side_effect=[Disk(1, 1, 10 ** 12), Disk(1, 1, 10)]):  # filled up while writing
            self.assertEqual(self.look().text, f"Could not be checked: {bc.NO_SPACE}.")

        class Full(io.BytesIO):
            def write(self, chunk):
                raise OSError(errno.ENOSPC, "full")
        with self.assertRaisesRegex(bc._Unknown, "free space"):
            bc._write(Full(), b"x")
        with mock.patch.object(bc.tempfile, "mkstemp", side_effect=OSError(errno.ENOSPC, "full")):
            self.assertEqual(self.look().text, f"Could not be checked: {bc.NO_SPACE}.")
        self.nothing_left()

    def test_limits(self):
        for name, value, words in (("MAX_BYTES", 100, "too big"), ("TIME_LIMIT", -1, "too long")):
            with mock.patch.object(bc, name, value):
                got = self.look()
            self.assertEqual(got.result, bc.UNKNOWN)
            self.assertIn(words, got.text)
        self.fake.backup_file = backup_zip(database=b"{half")
        with mock.patch.object(bc, "MAX_DATABASE", 3):
            got = self.look()
        self.assertEqual(got.result, bc.FINE)
        self.assertIn("did not look into that", got.text)

    def test_memory_and_the_unexpected(self):
        for error in (MemoryError(), RecursionError("secret"), ValueError("secret")):
            with mock.patch.object(bc.json, "loads", side_effect=error), self.assertLogs("companion", "DEBUG") as logs:
                logging.getLogger("companion").debug("one line at least")
                got = self.look()
            self.assertEqual(got.result, bc.UNKNOWN)
            self.assertNotIn("secret", got.text + str(logs.output))
        self.nothing_left()

    def test_the_copy_is_private_and_goes(self):
        seen = []
        self.fake.during_download = lambda: seen.extend((p.parent, p.stat().st_mode & 0o777) for p in bc.leftovers(self.data))
        self.look()
        self.assertEqual(seen, [(self.data, 0o600)])
        with mock.patch.object(bc, "_look", side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt):
            self.look()
        self.nothing_left()

    def test_leftovers_of_a_kill(self):
        left = self.data / f"{bc.PREFIX}old"
        left.write_bytes(b"hash")
        self.assertNotIn("hash", backup.as_file(backup.make(self.data, self.config)))
        with mb._run_lock(self.data):
            t = threading.Thread(target=self.companion)  # another thread: the lock counts for it
            t.start(), t.join()
            self.assertTrue(left.exists())  # in use, for all it knows
        self.companion(mealie_backup="off")
        self.assertFalse(left.exists())
        left.write_bytes(b"hash")
        self.look()
        self.nothing_left()

    def test_the_token_is_nowhere(self):
        with self.assertLogs("companion", "DEBUG") as logs:
            for fault in (None, 500, ("redirect", "/x?token=file-token-abc"), "drop"):
                if fault:
                    self.fake.fail_next("GET", DOWNLOAD, fault)
                self.now()
            self.fake.fail_next("GET", PATH + "/", ("body", b"file-token-half"))
            self.now()
            real, self.fake.route = self.fake.route, lambda m, path, *a: ((200, {"fileToken": "file-token-wrong"})
                                                                         if path.startswith(PATH + "/") else real(m, path, *a))
            self.now()  # Mealie's own error names the token
            with self.assertRaises(HttpError) as caught:
                self.client().fetch_backup("x.zip", lambda answer: None)
        self.assertNotIn("file-token", str(caught.exception) + caught.exception.detail + str(logs.output))
        for path in self.data.rglob("*"):
            if path.is_file():
                self.assertNotIn("file-token", path.read_text())


class Following(CheckCase):
    def test_said_in_the_answer_the_list_and_the_history(self):
        out = self.now()
        self.assertEqual(out.result, mb.DONE)
        self.assertIn("Opens fine, 3 recipes in it.", out.message)
        self.assertEqual(self.state()["made"][0]["check"]["text"], "Opens fine, 3 recipes in it.")
        self.assertIn("Opens fine, 3 recipes", str(ActivityLog(self.data).recent(kind=MEALIE_BACKUP)))

    def test_known_before_the_check(self):
        seen = []
        self.fake.during_download = lambda: seen.append((self.state(), mb.running(self.data)))
        self.now()
        state, running = seen[0]
        self.assertTrue(running)
        self.assertEqual((state["checking"], state["waiting"], "check" in state["made"][0]), (self.names()[0], None, False))
        self.assertEqual(self.state()["checking"], "")

    def test_a_kill_in_the_middle(self):
        comp = self.companion()
        comp.cycle()
        with mock.patch.object(bc, "check", side_effect=SystemExit), contextlib.suppress(SystemExit):
            self.later(comp, hours=16)
        again = self.companion()
        self.later(again, minutes=2)
        self.later(again, hours=2)
        self.assertEqual((self.posts(), self.results()), (1, [None]))
        self.assertFalse(mb.fresh_backup(self.data, self.clock()))  # nobody knows what the check would have said
        self.assertFalse(mb.fresh_backup_there(self.data, self.client(), self.clock()))
        self.assertNotIn(BACKUP, again.problems)
        mb.check_one(self.data, self.client(), self.names()[0], now=self.clock)
        self.assertTrue(mb.fresh_backup_there(self.data, self.client(), self.clock()))

    def test_a_damaged_one_is_a_failed_try(self):
        comp = self.first()
        good = self.state()
        self.fake.backup_file = b"broken"
        self.later(comp, days=1)
        state = self.state()
        self.assertEqual(self.results(), ["fine", "damaged"])
        self.assertEqual([state[k] for k in ("lastSuccess", "lastSeen", "lastName", "failures")],
                         [good["lastSuccess"], good["lastSeen"], good["lastName"], 1])
        self.assertIn("Damaged: it is not a whole zip file", comp.problems[BACKUP].message)
        self.later(comp, minutes=30)
        self.assertEqual(self.posts(), 2)
        self.later(comp, minutes=31)
        self.assertIn("more than once", comp.problems[BACKUP].message)
        for _ in range(5):
            self.later(comp, hours=1)
        self.assertEqual(self.posts(), 1 + mb.TRIES)
        self.fake.backup_file = backup_zip()
        self.later(comp, days=1)
        self.assertNotIn(BACKUP, comp.problems)
        self.assertEqual(self.results()[-1], "fine")

    def test_relied_on(self):
        def fresh():
            return (mb.fresh_backup(self.data, self.clock()), mb.fresh_backup_there(self.data, self.client(), self.clock()))
        self.fake.backup_file = b"broken"
        self.assertEqual(self.now().result, mb.FAILED)
        self.assertEqual(fresh(), (False, False))
        self.fake.backup_file = backup_zip()
        self.now()
        self.fake.backup_file = b"broken"
        self.clock.advance(3600)
        self.now()
        self.assertEqual(fresh(), (True, True))  # the older good one
        self.clock.advance(23.5 * 3600)
        self.assertEqual(fresh(), (False, False))

    def test_not_checked_counts_as_before(self):
        self.fake.fail_next("GET", DOWNLOAD, 500, times=2)
        comp = self.first(mealie_backup_keep=1)
        self.later(comp, days=1)
        self.assertEqual((self.results(), self.posts(), self.fake.count("DELETE", PATH)), (["unknown"], 2, 1))
        self.assertTrue(mb.fresh_backup_there(self.data, self.client(), self.clock()))
        self.assertNotIn(BACKUP, comp.problems)

    def test_not_relied_on_while_it_is_checked(self):
        def fresh():
            return (mb.fresh_backup(self.data, self.clock()), mb.fresh_backup_there(self.data, self.client(), self.clock()))
        seen = []
        self.fake.during_download = lambda: seen.append(fresh())
        self.now()
        self.clock.advance(3600)
        self.now()
        self.assertEqual(seen, [(False, False), (True, True)])  # the second time there is the first one
        self.assertEqual(fresh(), (True, True))

    def test_the_last_one_that_opens_stays(self):
        comp = self.first(mealie_backup_keep=1)
        good = self.names()[0]
        self.fake.fail_next("GET", DOWNLOAD, 500, times=2)
        self.later(comp, days=1)
        self.later(comp, days=1)
        self.assertEqual(self.results(), ["fine", "unknown"])
        self.assertIn(good, self.names())
        self.later(comp, days=1)  # this one opens
        self.assertEqual(self.results(), ["fine"])
        self.assertNotIn(good, self.names())

    def test_another_failure_since_is_not_forgotten(self):
        comp = self.first()
        self.fake.backup_file = b"broken"
        self.now()
        bad = self.names()[0]
        self.fake.fail_next("POST", PATH, 500)
        self.now()
        error = self.state()["lastError"]
        self.assertIn("500", error)
        self.fake.backup_file = backup_zip()
        mb.check_one(self.data, self.client(), bad, now=self.clock)
        self.assertEqual((self.state()["lastError"], self.state()["damaged"]), (error, ""))
        self.assertGreater(self.state()["failures"], 0)

    def test_a_damaged_one_never_costs_a_good_one(self):
        comp = self.first(mealie_backup_keep=2)
        self.later(comp, days=1)
        good = self.names()
        self.fake.backup_file = b"broken"
        self.later(comp, days=1)
        for _ in range(3):
            self.later(comp, hours=1)
        self.now(keep=1)
        self.assertEqual(self.fake.count("DELETE", PATH), 0)
        self.fake.backup_file = backup_zip()
        self.later(comp, days=1)
        self.assertEqual(good[0], [m["name"] for m in self.state()["made"] if m["by"] == mb.SCHEDULE and not mb.is_damaged(m)][0])
        self.assertIn(good[0], self.names())  # two good ones stay, whatever came between
        self.assertNotIn(good[1], self.names())
        self.later(comp, days=1)
        self.assertEqual([mb.is_damaged(m) for m in self.state()["made"] if m["by"] == mb.SCHEDULE], [False, False])
        self.assertTrue(any(m["by"] == mb.HAND for m in self.state()["made"]))  # damaged, but made by hand

    def test_the_list_is_read_again_before_deleting(self):
        comp = self.first(mealie_backup_keep=1)
        old = self.names()[0]
        self.fake.during_download = lambda: next(b for b in self.fake.backups if b["name"] == old).update(size="1 MB")
        self.later(comp, days=1)
        self.assertEqual(self.fake.count("DELETE", PATH), 0)

    def test_another_mealie_meanwhile(self):
        comp = self.first(mealie_backup_keep=1)
        self.fake.during_download = lambda: server.check(self.data, {"id": "other", "groupId": "other"}, self.clock())
        self.later(comp, days=1)
        self.assertEqual(self.fake.count("DELETE", PATH), 0)
        asked = self.fake.count("GET", DOWNLOAD)
        write_json(self.data / server.SERVER_FILE, {**server.read(self.data), "id": "0123456789abcdef"})
        self.assertEqual(mb.check_one(self.data, self.client(), self.names()[0], now=self.clock).result, mb.FAILED)
        self.assertEqual(self.fake.count("GET", DOWNLOAD), asked)

    def test_switched_off(self):
        comp = self.first(mealie_backup_check=False)
        self.now(check=False)
        with contextlib.redirect_stderr(io.StringIO()):
            mealie_backup_cmd(dataclasses.replace(self.config, mealie_backup_check=False), "now", io.StringIO(), self.client())
        self.assertEqual((self.results(), self.fake.count("GET", DOWNLOAD)), ([None] * 3, 0))
        self.assertNotIn(BACKUP, comp.problems)

    def test_the_command_and_the_dry_run(self):
        out = io.StringIO()
        config = dataclasses.replace(self.config, dry_run=True)
        self.assertEqual(mealie_backup_cmd(config, "now", out, self.client()), 0)
        self.assertIn("Opens fine", out.getvalue())
        self.fake.backup_file = b"broken"
        self.assertEqual(mealie_backup_cmd(config, "now", out, self.client()), 3)
        self.assertIn("Damaged", out.getvalue())

    def test_only_one_it_can_name(self):
        comp = self.companion()
        comp.cycle()
        self.fake.fail_next("POST", PATH, "drop")
        self.later(comp, hours=16)
        self.fake.add_backup("late.zip")
        self.later(comp, minutes=2)
        self.assertEqual(self.fake.count("GET", DOWNLOAD), 0)

    def test_the_file_from_before_and_a_strange_one(self):
        entry = {"name": "old.zip", "at": "2026-12-01T00:00:00Z", "size": "1 MB"}
        write_json(self.data / mb.STATE_FILE, {"made": [entry]})
        self.assertNotIn("check", self.state()["made"][0])
        good = {"result": "fine", "text": "x", "at": "2026-12-01T00:00:00Z"}
        for wrong in ("fine", {}, {**good, "result": "great"}, {**good, "text": 1}, {**good, "at": "soon"}, {**good, "result": []}):
            write_json(self.data / mb.STATE_FILE, {"made": [{**entry, "check": wrong}]})
            self.assertRaises(mb.Damaged, self.state)
        for key in ("damaged", "checking"):
            write_json(self.data / mb.STATE_FILE, {"made": [], key: True})
            self.assertRaises(mb.Damaged, self.state)

    def test_the_warning_with_the_schedule_off(self):
        comp = self.companion(mealie_backup="off")
        self.fake.backup_file = b"broken"
        self.now()
        comp.cycle()
        self.assertIn("can't be relied on", comp.problems[BACKUP].message)
        during = []
        self.fake.backup_file = backup_zip()
        self.fake.during_download = lambda: (comp.cycle(), during.append(BACKUP in comp.problems))
        self.now()
        self.assertEqual(during, [True])  # it does not go and come back
        comp.cycle()
        self.assertNotIn(BACKUP, comp.problems)

    def test_looked_at_again(self):
        def again(name):
            return mb.check_one(self.data, self.client(), name, now=self.clock)
        comp = self.first()
        self.later(comp, days=1)
        new, old = self.names()
        self.assertEqual(again(new).result, mb.DONE)
        self.fake.backup_file = b"broken"
        self.assertEqual(again(new).result, mb.FAILED)
        self.assertEqual((self.state()["lastName"], self.state()["damaged"], self.results()), (old, new, ["fine", "damaged"]))
        self.fake.fail_next("GET", DOWNLOAD, 500)
        again(new)
        self.assertEqual(self.results(), ["fine", "damaged"])  # what was proven stays
        self.fake.backup_file = backup_zip()
        again(new)
        self.assertEqual((self.state()["lastName"], self.state()["damaged"], self.state()["failures"]), (new, "", 0))
        self.assertEqual(self.fake.count("DELETE", PATH), 0)
        asked = self.fake.count("GET", DOWNLOAD)
        self.fake.add_backup("not-ours.zip")
        self.assertIn("not in Mealie", again("not-ours.zip").message)
        self.fake.user["admin"] = False
        self.assertEqual(again(new).message, mb.NOT_ADMIN)
        self.assertEqual(self.fake.count("GET", DOWNLOAD), asked)


class OnThePage(PeopleWeb):
    def wait(self):
        for _ in range(500):
            if not self.page.backup_jobs.busy():
                return
            time.sleep(0.01)
        self.fail("still busy")

    def test_the_page(self):
        self.connected()
        self.fake.user["admin"] = True
        self.robin = self.signed_in("robin")
        b = self.signed_in()
        during = []
        self.fake.during_download = lambda: during.append(b.get("/backup").text)
        self.fake.backup_file = b"broken"
        b.post("/backup", {"do": "mealie-now"})
        self.wait()
        self.assertIn("Checking the backup", during[0])
        self.assertIn("Being checked now.", during[0])
        self.assertIn("Damaged</span> It is not a whole zip file.", b.get("/backup").text)
        self.assertIn('<span class="pill bad">Damaged</span>', b.get("/backup").text)
        name = self.fake.backups[0]["name"]
        self.fake.backup_file = backup_zip(12)
        early, real = [], self.fake._backups  # when it reads the list, before it fetches the file

        def look(method, path, user):
            if method == "GET" and not early and self.page.backup_jobs.busy():
                early.append("")
                early[0] = b.get("/backup").text
            return real(method, path, user)
        self.fake._backups = look
        b.post("/backup", {"do": "mealie-check", "name": name})
        self.wait()
        page = b.get("/backup").text
        self.assertIn("Checking the backup: Companion fetches the file", early[0])
        self.assertIn("Being checked now.", early[0])
        self.assertNotIn("being made now", early[0])
        self.assertIn("Opens fine, 12 recipes in it.", page)
        self.assertNotIn("pill bad", page)
        asked = self.fake.count("GET", DOWNLOAD)
        self.assertEqual(b.raw_post("/backup", {"do": "mealie-check", "name": name}).status_code, 400)  # no token
        self.assertEqual(self.robin.post("/backup", {"do": "mealie-check", "name": name}, page="/").status_code, 403)
        self.assertEqual(self.fake.count("GET", DOWNLOAD), asked)
        save_changes(self.data, {"MEALIE_BACKUP_CHECK": "false"})
        self.assertFalse(load_saved(self.data).mealie_backup_check)
        b.post("/backup", {"do": "mealie-now"})
        self.wait()
        self.assertIn("Not checked.", b.get("/backup").text)
        self.assertEqual(self.fake.count("GET", DOWNLOAD), asked)


if __name__ == "__main__":
    unittest.main()
