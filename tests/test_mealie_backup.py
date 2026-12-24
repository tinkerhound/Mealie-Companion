"""Backups of Mealie on a schedule: when, what counts as made, and what may be deleted."""

import contextlib
import dataclasses
import io
import tempfile
import threading
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock
from zoneinfo import ZoneInfo

from companion import mealie_backup as mb
from companion.commands import mealie_backup_cmd
from companion.config import Config
from companion.health import BACKUP, BACKUP_RIGHTS
from companion.history import MEALIE_BACKUP, ActivityLog
from companion.loop import Companion
from companion.mealie import MealieClient
from companion.store import write_json
from tests.fake_mealie import TOKEN, FakeMealie
from tests.test_loop import Clock

PATH = "/api/admin/backups"
CHICAGO = ZoneInfo("America/Chicago")


def utc(*parts):
    return datetime(*parts, tzinfo=timezone.utc)


class Schedule(unittest.TestCase):
    """No Mealie here: only the clock."""

    def runs(self, mode, start, end, *, state=None, tz=CHICAGO, hhmm="03:30", step=timedelta(minutes=10)):
        """When a service that always succeeds would ask for backups between ``start`` and ``end``."""
        state, t, out = dict(state or {"onSince": mb._iso(start)}), start, []
        while t <= end:
            if mb.is_due(state, mode, hhmm, t, tz):
                out.append(t.astimezone(tz))
                state["lastSuccess"] = mb._iso(t)
            t += step
        return out

    def test_the_first_one_waits_for_the_set_time(self):
        got = self.runs("daily", utc(2026, 6, 1, 18), utc(2026, 6, 3, 18))
        self.assertEqual([(t.day, t.hour, t.minute) for t in got], [(2, 3, 30), (3, 3, 30)])

    def test_daily_across_both_dst_changes(self):
        for hhmm in ("01:30", "02:30", "03:30"):
            for start, days in ((utc(2026, 3, 6, 12), [7, 8, 9, 10]), (utc(2026, 10, 30, 12), [31, 1, 2, 3])):
                got = self.runs("daily", start, start + timedelta(days=4), hhmm=hhmm)
                self.assertEqual([t.day for t in got], days, hhmm)

    def test_weekly_keeps_its_time_across_dst(self):
        got = self.runs("weekly", utc(2026, 2, 28, 12), utc(2026, 3, 23, 12))
        self.assertEqual([(t.day, t.hour, t.minute) for t in got], [(1, 3, 30), (8, 3, 30), (15, 3, 30), (22, 3, 30)])

    def test_after_downtime_once(self):
        state = {"onSince": "2026-05-01T00:00:00Z", "lastSuccess": "2026-05-02T08:30:00Z"}
        for mode in ("daily", "weekly"):
            got = self.runs(mode, utc(2026, 5, 20, 20), utc(2026, 5, 21, 6), state=state)
            self.assertEqual(len(got), 1, mode)

    def test_after_a_failure(self):
        now = utc(2026, 6, 2, 12)
        state = {"onSince": "2026-06-01T00:00:00Z", "failures": 1, "lastTry": mb._iso(now - timedelta(minutes=59)),
                 "slot": "2026-06-02T08:30:00Z", "tries": 1}
        self.assertFalse(mb.is_due(state, "daily", "03:30", now, CHICAGO))
        self.assertTrue(mb.is_due(state, "daily", "03:30", now + timedelta(minutes=1), CHICAGO))
        self.assertEqual(mb.next_due(state, "daily", "03:30", now, CHICAGO), now + timedelta(minutes=1))
        state["tries"] = 3
        self.assertFalse(mb.is_due(state, "daily", "03:30", now + timedelta(hours=5), CHICAGO))
        self.assertTrue(mb.is_due(state, "daily", "03:30", now + timedelta(days=1), CHICAGO))

    def test_next_one(self):
        now = utc(2026, 6, 2, 12)
        self.assertIsNone(mb.next_due({}, "off", "03:30", now, CHICAGO))
        nxt = mb.next_due({}, "daily", "03:30", now, CHICAGO).astimezone(CHICAGO)
        self.assertEqual((nxt.day, nxt.hour, nxt.minute), (3, 3, 30))
        week = mb.next_due({"onSince": "2026-06-01T00:00:00Z", "lastSuccess": "2026-06-02T09:00:00Z"}, "weekly", "03:30",
                           now, CHICAGO).astimezone(CHICAGO)
        self.assertEqual((week.day, week.hour), (9, 3))


    def test_berlin_and_utc_one_a_day_across_dst(self):
        for tz in (ZoneInfo("Europe/Berlin"), timezone.utc):
            for hhmm in ("00:00", "02:30", "23:59"):
                for start in (utc(2026, 3, 27, 12), utc(2026, 10, 23, 12)):
                    got = self.runs("daily", start, start + timedelta(days=4), tz=tz, hhmm=hhmm)
                    self.assertEqual(len({t.date() for t in got}), len(got), (tz, hhmm, start))
                    self.assertEqual(len(got), 4, (tz, hhmm, start))

    def test_times_far_in_the_future_do_not_stop_it(self):
        state = {"onSince": "2026-06-01T00:00:00Z", "lastSuccess": "2027-06-01T09:00:00Z"}  # the clock was wrong
        for mode in ("daily", "weekly"):
            self.assertTrue(mb.is_due(state, mode, "03:30", utc(2026, 6, 2, 12), CHICAGO), mode)
        state["lastSuccess"] = "2026-06-03T09:00:00Z"  # back a day: that time was served already
        self.assertFalse(mb.is_due(state, "daily", "03:30", utc(2026, 6, 2, 12), CHICAGO))


class BackupCase(unittest.TestCase):
    def setUp(self):
        self.fake = FakeMealie().start()
        self.addCleanup(self.fake.stop)
        self.fake.user["admin"] = True
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.data, self.clock = Path(tmp.name), Clock()  # 13 Dec 2026, 12:00 UTC
        self.config = Config(dry_run=False, mealie_url=self.fake.url, token=TOKEN, data_dir=self.data,
                             mealie_backup="daily")
        waits = mock.patch("companion.httpclient.pause")
        waits.start(), self.addCleanup(waits.stop)

    def client(self):
        return MealieClient(self.fake.url, TOKEN, timeout=2, retries=0, sleep=lambda s: None)

    def companion(self, **changes):
        return Companion(dataclasses.replace(self.config, **changes), self.client(), now=self.clock, tz=timezone.utc,
                         backup_run=lambda work: work())

    def later(self, comp, **time):
        self.clock.advance(timedelta(**time).total_seconds())
        comp.cycle()

    def first(self, **changes):
        """A service that has just made its first backup."""
        comp = self.companion(**changes)
        comp.cycle()
        self.later(comp, hours=16)  # 04:00 the next day
        return comp

    def posts(self):
        return self.fake.count("POST", PATH)

    def names(self):
        return [b["name"] for b in self.fake.backups]

    def state(self):
        return mb.load(self.data)


class Service(BackupCase):
    def test_off_asks_nothing(self):
        comp = self.companion(mealie_backup="off")
        comp.cycle()
        self.later(comp, days=3)
        self.assertEqual([r for r in self.fake.requests if r["path"].startswith(PATH)], [])
        self.assertFalse((self.data / mb.STATE_FILE).exists())

    def test_one_a_day(self):
        comp = self.companion()
        comp.cycle()
        self.assertEqual(self.posts(), 0)  # at the next set time, not at once
        self.later(comp, hours=15)
        self.assertEqual(self.posts(), 0)
        self.later(comp, hours=1)
        self.later(comp, hours=2)
        self.assertEqual(self.posts(), 1)
        self.assertEqual([m["name"] for m in self.state()["made"]], self.names())
        self.assertEqual(self.state()["lastSize"], "12.3 MB")
        self.assertTrue(mb.fresh_backup(self.data, self.clock()))
        self.assertFalse(mb.fresh_backup(self.data, self.clock() + timedelta(hours=25)))
        self.assertEqual(len(ActivityLog(self.data).recent(kind=MEALIE_BACKUP)), 2)  # made, and checked
        self.later(comp, days=1)
        self.assertEqual(self.posts(), 2)

    def test_the_dry_run_and_stopped_writing_do_not_stop_it(self):
        comp = self.companion(dry_run=True)
        comp.state.stop_writes("test", self.clock())
        comp.cycle()
        self.later(comp, hours=16)
        self.assertEqual(self.posts(), 1)

    def test_several_new_files(self):
        comp = self.companion()
        comp.cycle()
        real = self.fake._backups

        def two(method, path, user):
            if method == "POST":
                self.fake.add_backup("by-hand.zip")
            return real(method, path, user)
        self.fake._backups = two
        self.later(comp, hours=16)
        self.assertEqual((self.state()["made"], self.state()["failures"]), ([], 0))
        self.assertTrue(mb.fresh_backup(self.data, self.clock()))
        self.later(comp, hours=1)
        self.assertEqual(self.posts(), 1)

    def test_no_answer_then_found(self):
        comp = self.companion()
        comp.cycle()
        self.fake.fail_next("POST", PATH, "drop")
        self.later(comp, hours=16)
        self.assertTrue(self.state()["waiting"])
        self.later(comp, minutes=2)
        self.assertEqual(self.posts(), 1)  # looked, did not ask again
        self.fake.add_backup("late.zip")
        self.later(comp, minutes=2)
        self.assertEqual(([m["name"] for m in self.state()["made"]], self.state()["waiting"]), ([], None))  # Mealie never said it was done: not ours to delete
        self.assertEqual(self.posts(), 1)
        self.assertFalse(mb.fresh_backup(self.data, self.clock()))  # and not one to rely on

    def test_no_answer_and_never_found(self):
        comp = self.companion()
        comp.cycle()
        self.fake.fail_next("POST", PATH, "drop", times=2)
        self.later(comp, hours=16)
        self.later(comp, minutes=59)
        self.assertEqual((self.posts(), self.state().get("failures", 0)), (1, 0))
        self.later(comp, minutes=2)
        self.assertEqual(self.state()["failures"], 1)
        self.assertNotIn(BACKUP, comp.problems)
        self.later(comp, minutes=2)
        self.assertEqual(self.posts(), 2)
        self.later(comp, hours=1)
        self.assertIn("did not show up", comp.problems[BACKUP].message)
        self.assertFalse(mb.fresh_backup(self.data, self.clock()))
        self.later(comp, minutes=2)
        self.assertEqual(self.posts(), 3)
        self.assertNotIn(BACKUP, comp.problems)  # cleared by the success

    def test_a_restart_in_the_middle_looks_first(self):
        comp = self.companion()
        comp.cycle()
        self.clock.advance(16 * 3600)
        write_json(self.data / mb.STATE_FILE, {**self.state(), "waiting": {"since": mb._iso(self.clock()), "before": []}})
        self.fake.add_backup("from-before.zip")
        self.companion().cycle()
        self.assertEqual((self.posts(), [m["name"] for m in self.state()["made"]]), (0, []))

    def test_three_tries_a_day(self):
        comp = self.companion()
        comp.cycle()
        self.fake.fail_next("POST", PATH, 500, times=10)
        self.later(comp, hours=16)
        self.assertNotIn(BACKUP, comp.problems)
        self.later(comp, minutes=30)
        self.assertEqual(self.posts(), 1)
        self.later(comp, minutes=31)
        self.assertIn("HTTP 500", comp.problems[BACKUP].message)
        for _ in range(5):
            self.later(comp, hours=1)
        self.assertEqual(self.posts(), 3)

    def test_not_an_admin(self):
        self.fake.user["admin"] = False
        comp = self.companion()
        comp.cycle()
        self.later(comp, hours=16)
        self.assertEqual(comp.problems[BACKUP_RIGHTS].message, mb.NOT_ADMIN)
        self.assertEqual([r for r in self.fake.requests if r["path"].startswith(PATH)], [])
        self.fake.user["admin"] = True
        self.later(comp, minutes=2)
        self.assertNotIn(BACKUP_RIGHTS, comp.problems)

    def test_refused_by_mealie(self):
        comp = self.companion()
        comp.cycle()
        self.fake.fail_next("GET", PATH, 403)
        self.later(comp, hours=16)
        self.assertIn(BACKUP_RIGHTS, comp.problems)
        self.later(comp, hours=1)
        self.assertNotIn(BACKUP_RIGHTS, comp.problems)

    def test_keeps_only_its_own_newest(self):
        self.fake.add_backup("mine-by-hand.zip")
        comp = self.first(mealie_backup_keep=2)
        oldest = self.state()["made"][0]["name"]
        self.later(comp, days=1)
        self.later(comp, days=1)
        self.assertEqual(self.fake.count("DELETE", PATH), 1)
        self.assertNotIn(oldest, self.names())
        self.assertIn("mine-by-hand.zip", self.names())
        self.assertEqual(len(self.state()["made"]), 2)

    def test_changed_or_gone_files_are_left(self):
        comp = self.first(mealie_backup_keep=1)
        changed = self.state()["made"][0]["name"]
        self.fake.backups[0]["size"] = "99 MB"
        self.later(comp, days=1)
        self.assertEqual(self.fake.count("DELETE", PATH), 0)
        self.assertIn(changed, self.names())
        self.assertNotIn(changed, [m["name"] for m in self.state()["made"]])
        gone = self.state()["made"][0]["name"]
        self.fake.backups = [b for b in self.fake.backups if b["name"] != gone]
        self.later(comp, days=1)
        self.assertEqual((self.fake.count("DELETE", PATH), len(self.state()["made"])), (0, 1))

    def test_gone_at_the_moment_of_deleting(self):
        comp = self.first(mealie_backup_keep=1)
        self.fake.fail_next("DELETE", PATH, 400)
        self.later(comp, days=1)
        self.assertEqual(len(self.state()["made"]), 1)

    def test_labels(self):
        self.assertEqual(mb.clean_label("  Before\r\n a\tbig\x00 change\u202e "), "Before a big change")
        self.assertEqual(mb.clean_label("x" * 90), "x" * 60)
        self.assertEqual(mb.clean_label(" \x07\n "), "")
        self.assertEqual(mb.clean_label(" \u200d \u200f "), "")
        for label in ("", "Pasta night"):
            mb.backup_now(self.data, self.client(), keep=7, now=self.clock, label=label)
        self.assertEqual([(m["by"], m["label"]) for m in self.state()["made"]],
                         [("hand", "Made by hand"), ("hand", "Pasta night")])
        self.assertIn("label: Pasta night", str(ActivityLog(self.data).recent(limit=2, kind=MEALIE_BACKUP)))

    def test_old_entries_without_labels(self):
        old = self.fake.add_backup("old.zip")
        write_json(self.data / mb.STATE_FILE, {"made": [{"name": "old.zip", "at": "2026-12-01T00:00:00Z",
                                                         "size": old["size"]}]})
        self.assertEqual((self.state()["made"][0]["by"], self.state()["made"][0]["label"]), ("schedule", "Scheduled"))
        self.first(mealie_backup_keep=1)
        self.assertNotIn("old.zip", self.names())
        self.assertEqual([m["label"] for m in self.state()["made"]], ["Scheduled"])

    def test_one_made_by_hand_is_never_deleted(self):
        mb.backup_now(self.data, self.client(), keep=1, now=self.clock, label="Keep me")
        by_hand = self.names()[0]
        comp = self.first(mealie_backup_keep=1)
        self.later(comp, days=1)
        self.assertEqual(self.fake.count("DELETE", PATH), 1)
        mb.backup_now(self.data, self.client(), keep=1, now=self.clock)  # by hand: still only old scheduled ones go
        self.assertIn(by_hand, self.names())
        self.assertEqual(sorted(m["by"] for m in self.state()["made"]), ["hand", "hand", "schedule"])

    def test_keep_zero_keeps_all(self):
        comp = self.first(mealie_backup_keep=0)
        self.later(comp, days=1)
        self.assertEqual((len(self.names()), self.fake.count("DELETE", PATH)), (2, 0))

    def test_a_damaged_file_stops_everything(self):
        for text in ("{half", '{"made": [{"name": 1}]}', "[]"):
            (self.data / mb.STATE_FILE).write_text(text)
            comp = self.companion()
            comp.cycle()
            self.later(comp, days=1)
            self.assertIn("damaged", comp.problems[BACKUP].message)
            self.assertFalse(mb.fresh_backup(self.data, self.clock()))
            self.assertEqual((self.data / mb.STATE_FILE).read_text(), text)
        self.assertEqual([r for r in self.fake.requests if r["path"].startswith(PATH)], [])

    def test_never_two_at_once(self):
        held, let_go = threading.Event(), threading.Event()

        def other():
            with mb._run_lock(self.data):
                held.set()
                let_go.wait(10)
        thread = threading.Thread(target=other)
        thread.start()
        try:
            held.wait(10)
            self.assertTrue(mb.running(self.data))
            out = mb.backup_now(self.data, self.client(), keep=7, now=self.clock)
        finally:
            let_go.set()
            thread.join()
        self.assertEqual((out.message, self.posts()), (mb.BUSY, 0))

    def test_in_its_own_thread(self):
        comp = Companion(self.config, self.client(), now=self.clock, tz=timezone.utc)
        comp.cycle()
        self.later(comp, hours=16)
        comp.backups.thread.join(10)
        self.assertEqual(self.posts(), 1)

    def test_the_clock_set_back_never_costs_the_newest(self):
        comp = self.first(mealie_backup_keep=2)
        self.later(comp, days=1)
        self.clock.advance(-10 * 86400)
        mb.backup_now(self.data, self.client(), keep=2, now=self.clock)  # by hand, "older" than the others
        self.later(comp, days=1)
        self.later(comp, days=1)
        self.assertEqual(self.posts(), 4)
        newest = self.state()["made"][-1]["name"]
        self.assertIn(newest, self.names())
        self.assertEqual([m["name"] for m in self.state()["made"] if m["by"] == "schedule"][-1], self.names()[0])

    def test_a_name_used_again_is_listed_once(self):
        comp = self.first(mealie_backup_keep=1)
        again = self.names()[0]
        self.fake.backups.clear()
        self.fake._backup_number -= 1  # Mealie's clock went back: the same name and size again
        self.later(comp, days=1)
        self.assertEqual((self.names(), [m["name"] for m in self.state()["made"]]), ([again], [again]))
        self.assertEqual(self.fake.count("DELETE", PATH), 0)

    def test_the_clock_was_far_ahead(self):
        comp = self.companion()
        self.clock.advance(365 * 86400)
        comp.cycle()
        self.later(comp, hours=16)
        self.clock.advance(-365 * 86400)
        self.assertFalse(mb.fresh_backup(self.data, self.clock()))  # not fresh for a year
        self.later(comp, minutes=2)
        self.later(comp, days=1)
        self.assertEqual(self.posts(), 2)

    def test_switched_off_while_waiting_is_no_backup_today(self):
        comp = self.companion(mealie_backup="weekly")
        comp.cycle()
        self.fake.fail_next("POST", PATH, "drop")
        self.later(comp, hours=16)
        asked = self.state()["waiting"]["since"]
        comp.config = dataclasses.replace(comp.config, mealie_backup="off")
        self.later(comp, days=20)
        self.fake.add_backup("someone-elses.zip")
        comp.config = dataclasses.replace(comp.config, mealie_backup="weekly")
        self.later(comp, minutes=2)
        self.assertEqual((self.state()["lastSuccess"], self.state()["waiting"]), (asked, None))
        self.later(comp, days=1)
        self.assertEqual(self.posts(), 2)

    def test_a_proxy_that_gives_up_is_not_a_failure(self):
        for status in (502, 504, 520, 524):
            (self.data / mb.STATE_FILE).unlink(missing_ok=True)
            self.fake.fail_next("POST", PATH, status)
            out = mb.backup_now(self.data, self.client(), keep=7, now=self.clock)
            self.assertEqual(out.result, mb.PENDING, status)

    def test_a_hand_edited_file(self):
        for text in ('{"made": [], "lastSuccess": 5}', '{"made": [], "lastName": []}'):
            (self.data / mb.STATE_FILE).write_text(text)
            self.assertRaises(mb.Damaged, self.state)
        write_json(self.data / mb.STATE_FILE, {"made": [], "onSince": "yesterday"})
        comp = self.companion()
        comp.cycle()
        self.later(comp, hours=16)
        self.assertEqual(self.posts(), 1)

    def test_tries_count_for_the_set_time_not_the_day(self):
        comp = self.companion()
        comp.cycle()
        self.fake.fail_next("POST", PATH, 500, times=100)
        self.later(comp, hours=16)  # 04:00
        for _ in range(23):  # until 03:00 the next day, past midnight
            self.later(comp, hours=1)
        self.assertEqual(self.posts(), 3)
        self.later(comp, hours=1)  # the next set time has its own tries
        self.assertEqual(self.posts(), 4)

    def test_another_mealie_server(self):
        comp = self.first(mealie_backup_keep=1)
        self.assertNotIn(self.fake.url, (self.data / mb.STATE_FILE).read_text())
        kept = self.state()
        other = FakeMealie().start()
        self.addCleanup(other.stop)
        other.user["admin"] = True
        ours = self.names()[0]
        other.add_backup(ours)  # the same name and size over there, and not Companion's
        config = dataclasses.replace(self.config, mealie_url=other.url, mealie_backup_keep=1)
        client = MealieClient(other.url, TOKEN, timeout=2, retries=0)
        out = io.StringIO()
        mealie_backup_cmd(config, "list", out, client)
        self.assertNotIn("made by Companion", out.getvalue())
        self.assertEqual(mb.backup_now(self.data, client, keep=1, now=self.clock).result, mb.FAILED)
        self.assertFalse(mb.fresh_backup_there(self.data, client, self.clock()))
        moved = Companion(config, client, now=self.clock, tz=timezone.utc, backup_run=lambda work: work())
        for _ in range(3):
            self.later(moved, days=1)
        self.assertEqual((other.count("POST", PATH), other.count("DELETE", PATH)), (0, 0))
        self.assertEqual(self.state(), kept)  # nothing is forgotten before someone answers
        self.assertIn(ours, [b["name"] for b in other.backups])

    def test_the_same_mealie_at_a_new_address_keeps_the_list(self):
        comp = self.first()
        made = self.state()["made"]
        url = self.fake.url.replace("127.0.0.1", "localhost")
        config = dataclasses.replace(self.config, mealie_url=url)
        moved = Companion(config, MealieClient(url, TOKEN, timeout=2, retries=0), now=self.clock, tz=timezone.utc,
                          backup_run=lambda work: work())
        self.later(moved, minutes=2)
        self.assertEqual(self.state()["made"], made)
        self.later(moved, days=1)
        self.assertEqual(len(self.state()["made"]), len(made) + 1)

    def test_a_file_from_before_is_this_servers(self):
        old = self.fake.add_backup("old.zip")
        write_json(self.data / mb.STATE_FILE, {"server": "0123456789abcdef", "made": [
            {"name": "old.zip", "at": "2026-12-01T00:00:00Z", "size": old["size"]}]})
        self.companion().cycle()
        self.assertEqual([m["name"] for m in self.state()["made"]], ["old.zip"])

    def test_fresh_and_still_there(self):
        def there():
            return mb.fresh_backup_there(self.data, self.client(), self.clock())
        self.assertFalse(there())
        mb.backup_now(self.data, self.client(), keep=7, now=self.clock)
        self.assertTrue(there())
        self.clock.advance(25 * 3600)
        self.assertFalse(there())
        self.clock.advance(-25 * 3600)
        self.fake.fail_next("GET", PATH, 500)
        self.assertFalse(there())
        self.fake.backups[0]["size"] = "1 MB"
        self.assertFalse(there())
        self.fake.backups.clear()
        self.assertFalse(there())
        self.assertFalse(mb.fresh_backup_there(self.data, None, self.clock()))

    def test_a_delete_that_fails(self):
        comp = self.first(mealie_backup_keep=0)
        self.later(comp, days=1)
        self.later(comp, days=1)
        stuck, second = [m["name"] for m in self.state()["made"]][:2]
        real = self.fake._backups

        def refuse(method, path, user):
            if method == "DELETE" and path.endswith(stuck):
                return 500, {}
            return real(method, path, user)
        self.fake._backups = refuse
        comp.config = dataclasses.replace(comp.config, mealie_backup_keep=1)
        self.later(comp, days=1)
        self.assertNotIn(second, self.names())  # the others still go
        self.assertIn(stuck, [m["name"] for m in self.state()["made"]])
        self.later(comp, days=1)
        self.assertNotIn(BACKUP, comp.problems)
        self.later(comp, days=1)
        self.assertIn("could not delete", comp.problems[BACKUP].message)
        self.fake._backups = real
        self.later(comp, days=1)
        self.assertNotIn(BACKUP, comp.problems)

    def test_the_command(self):
        self.fake.add_backup("mine-by-hand.zip")
        out = io.StringIO()
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(mealie_backup_cmd(self.config, "now", out, self.client()), 0)
            self.assertEqual(mealie_backup_cmd(self.config, "list", out, self.client()), 0)
        self.assertIn("made by Companion: Made by hand", out.getvalue())
        self.assertEqual(mealie_backup_cmd(self.config, "now", out, self.client(), label="Before\nmoving"), 0)
        mealie_backup_cmd(self.config, "list", out, self.client())
        self.assertIn("made by Companion: Before moving", out.getvalue())
        self.assertIn("mine-by-hand.zip  12.3 MB\n", out.getvalue())
        self.fake.user["admin"] = False
        self.assertEqual(mealie_backup_cmd(self.config, "now", out, self.client()), 3)

    def test_a_name_stays_one_part_of_the_address(self):
        with self.assertRaises(Exception):
            self.client().delete_backup("../x y.zip")
        self.assertEqual(self.fake.requests[-1]["path"], PATH + "/..%2Fx%20y.zip")


if __name__ == "__main__":
    unittest.main()
