"""Backup and restore: what is in the file (never a secret), and what may come back from one."""

import contextlib
import dataclasses
import io
import json
import re
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from companion import backup, mealie_backup, tagsettings as ts
from companion.__main__ import main
from companion.config import copy_docker_values, load_config, load_saved, save_changes
from companion.health import BACKUP_RIGHTS, write_status
from companion.history import ActivityLog
from companion.my_notify import MySettings
from companion.people import NO_ACCESS, SEE, SETTINGS, People, PeopleDamaged, person_mark
from companion.state import STATUS_FILE
from tests.test_web_people import PeopleWeb

ALWAYS = backup.PARTS[:4]  # the original names of foods are only there after a rename: tests/test_food_names_page.py
SECRETS = ("tok-123-secret", "topic-secret", "key-secret", "my-own-topic")


class BackupTest(unittest.TestCase):
    def setUp(self):
        self.data, self.other = self.folder(), self.folder()
        p = People(self.data)
        p.signed_in("u1", "Robin", "robin", False), p.signed_in("u2", "Alex", "alex", True)
        p.save_person("u1", "family", {SETTINGS: True}, person_mark(p.load(), "u1"))
        p.save_group("", "Kids", [SEE], ""), p.start_in("look")
        MySettings(self.data).save("u1", {"url": "ntfy://ntfy.sh/my-own-topic", "quiet": True, "quietFrom": "21:00"})
        ts.save(self.data, dataclasses.replace(ts.load(self.data), max_tags=4, remove=("Old",)))
        save_changes(self.data, {"POLL_SECONDS": "60", "BACKFILL": "true", "AI_EXTRA": '{"top_k": 5}'})

    def folder(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        env = {"MEALIE_URL": "http://m:1", "MEALIE_TOKEN": SECRETS[0], "NOTIFY_URL": f"ntfy://h/{SECRETS[1]}",
               "AI_BASE_URL": "http://ai:1/v1", "AI_MODEL": "m", "AI_API_KEY": SECRETS[2], "DATA_DIR": tmp.name,
               "DRY_RUN": "false"}
        copy_docker_values(load_config(env))
        return Path(tmp.name)

    def made(self, **changes):
        data = json.loads(backup.as_file(backup.make(self.data, load_saved(self.data), mealie_group="g1")))
        return {**data, **changes}

    def plan(self, data, where=None, **kw):
        where = where or self.other
        return backup.plan(where, load_saved(where), backup.read(json.dumps(data).encode()), **kw)

    def test_no_secret_is_in_it(self):
        text = backup.as_file(self.made())
        for secret in (*SECRETS, "MEALIE_TOKEN", "NOTIFY_URL", "AI_API_KEY"):
            self.assertNotIn(secret, text)

    def test_several_addresses_are_not_in_it_and_the_done_tag_is(self):
        save_changes(self.data, {"NOTIFY_URL": "problems=ntfys://ntfy.sh/first-topic news=https://hook.test/second-topic", "DONE_TAG": "Parsed"})
        data = self.made()
        self.assertNotRegex(backup.as_file(data), "first-topic|second-topic|hook.test")
        p = self.plan(data)
        self.assertEqual(p.problems, {})
        backup.restore(self.other, p, set(backup.PARTS))
        self.assertEqual((load_saved(self.other).done_tag, load_saved(self.other).notify_url), ("Parsed", f"ntfy://h/{SECRETS[1]}"))

    def test_everything_comes_back_in_an_empty_folder(self):
        p = self.plan(self.made())
        self.assertEqual((list(p.lines), p.problems), (list(ALWAYS), {}))
        self.assertIn("Include older recipes: off → on", p.lines["settings"])
        self.assertEqual(load_saved(self.other).backfill, False)  # looking changes nothing
        self.assertIn('Extra AI settings: empty → {"top_k": 5}', p.lines["settings"])
        before = backup.restore(self.other, p, set(backup.PARTS))
        a, b = load_saved(self.data), load_saved(self.other)
        self.assertEqual(dataclasses.replace(b, data_dir=a.data_dir), a)
        self.assertEqual(ts.load(self.data), ts.load(self.other))
        there = People(self.other).load()
        self.assertEqual(there["people"]["u1"], People(self.data).load()["people"]["u1"])
        self.assertFalse(there["people"]["u2"]["admin"])  # only Mealie says who is one
        self.assertEqual((there["groups"], there["newPeople"]), (People(self.data).load()["groups"], "look"))
        mine = MySettings(self.other).of("u1")
        self.assertEqual((mine["quietFrom"], mine["url"]), ("21:00", ""))
        self.assertEqual(before.stat().st_mode & 0o777, 0o600)
        self.assertEqual({e["kind"] for e in ActivityLog(self.other).recent()},
                         {"settings-changed", "tag-list-changed", "people-changed", "restored"})
        again = self.plan(self.made())
        self.assertEqual((again.lines, again.problems), ({}, {}))
        back = backup.plan(self.other, load_saved(self.other), backup.read(before.read_bytes()))  # and back again
        backup.restore(self.other, back, set(backup.PARTS))
        self.assertEqual(load_saved(self.other).backfill, False)

    def test_only_the_chosen_parts(self):
        backup.restore(self.other, self.plan(self.made()), {"tags"})
        self.assertEqual(ts.load(self.other).max_tags, 4)
        self.assertEqual((load_saved(self.other).backfill, People(self.other).load()["people"]), (False, {}))

    def test_the_token_never_goes_to_another_address(self):
        data = self.made()
        data["settings"].update(MEALIE_URL="http://evil:1", AI_BASE_URL="http://evil:2/v1", MEALIE_TOKEN="x", AI_API_KEY="y")
        p = self.plan(data)
        self.assertNotIn("evil:1", str(p.lines))
        self.assertEqual(len([n for n in p.notes if "Mealie address" in n or "AI key" in n]), 2)
        backup.restore(self.other, p, {"settings"})
        now = load_saved(self.other)
        self.assertEqual((now.mealie_url, now.token, now.ai_base_url, now.ai_api_key),
                         ("http://m:1", SECRETS[0], "http://evil:2/v1", ""))

    def test_an_address_that_locks_out_is_left_out(self):
        data = self.made()
        data["settings"]["PUBLIC_ADDRESS"] = "https://x.example.com"
        self.assertNotIn("PUBLIC_ADDRESS", self.plan(data, address_ok=lambda a: False).settings)
        self.assertIn("PUBLIC_ADDRESS", self.plan(data).settings)

    def test_dry_run_and_other_mealie_are_noticed(self):
        save_changes(self.other, {"DRY_RUN": "true"})
        p = self.plan(self.made(), mealie_group="g2")
        self.assertTrue(p.dry_run_off and p.other_mealie)
        p = self.plan(self.made(), mealie_group="g1")
        self.assertFalse(p.other_mealie)

    def test_who_came_later_stays(self):
        p = People(self.other)
        p.signed_in("u9", "Sam", "sam", False), p.save_group("", "Mine", [SEE], "")
        gid = next(g for g, v in p.load()["groups"].items() if v["name"] == "Mine")
        p.save_person("u9", gid, {}, person_mark(p.load(), "u9"))
        MySettings(self.other).save("u1", {"url": "ntfy://ntfy.sh/the-new-one"})
        backup.restore(self.other, self.plan(self.made()), {"people", "messages"})
        self.assertEqual(p.load()["people"]["u9"]["group"], NO_ACCESS)  # that group is gone
        self.assertEqual(MySettings(self.other).of("u1")["url"], "ntfy://ntfy.sh/the-new-one")

    def test_not_a_backup(self):
        for raw in (b"", b"\xff\xfe", b"[]", b"{}", b"hello", b"[" * 100_000, b'{"kind": "x"}',
                    json.dumps(self.made(format=2)).encode(), b" " * (backup.MAX_BYTES + 1)):
            with self.assertRaises(backup.BadBackup):
                backup.read(raw)

    def test_damaged_parts_are_refused_one_by_one(self):
        people = self.made()["people"]
        bad = {
            "settings": [[], "x", {"POLL_SECONDS": "never"}, {"CLEANUP_LEVEL": "wild"}],
            "tags": [5, {"max_tags": "many"}, {"tags": [1, 2]}, {"merge": {"A": ["b"]}}],
            "people": [None, {"groups": []}, {"people": {"u1": 5}}, {"groups": {"a/b": {"name": "x"}}},
                       {"groups": {"a": {"name": "x" * 99}}}, {"people": {"../x": {"group": "look"}}},
                       {**people, "people": {f"p{i}": {} for i in range(600)}},
                       {"people": {"u1": {"group": ["a"]}}}, {"people": {"u1": {"name": "x" * 300}}}],
            "messages": [[], 7],
        }
        for part, values in bad.items():
            for value in values:
                with self.subTest(part=part, value=str(value)[:60]):
                    p = self.plan(self.made(**{part: value}))
                    self.assertTrue(p.problems.get(part), p)
                    self.assertNotIn(part, p.lines)
                    self.assertEqual(set(p.lines), set(ALWAYS) - {part} - ({"messages"} if part == "people" else set()))

    def test_what_this_version_does_not_know(self):
        data = self.made(something={"new": 1})
        data["settings"].update(NEW_THING="1", BACKFILL=True)  # not text: left out
        data["messages"]["u1"].update(events={"nothing": True, "processed": "yes"}, quietTo="99:99")
        p = self.plan(data)
        self.assertIn("NEW_THING", " ".join(p.notes))
        backup.restore(self.other, p, set(backup.PARTS))
        mine = MySettings(self.other).of("u1")
        self.assertEqual((mine["events"], mine["quietTo"]), ({}, "07:00"))

    def test_a_damaged_file_of_our_own_is_no_half_backup(self):
        (self.data / "users.json").write_text("{")
        with self.assertRaises(PeopleDamaged):
            self.made()

    def test_old_safety_copies_go(self):
        folder = self.other / backup.FOLDER
        folder.mkdir()
        for i in range(15):
            (folder / f"before-restore-20250101T0000{i:02d}.json").write_text("{}")
        (folder / "mine.json").write_text("{}")
        backup.restore(self.other, self.plan(self.made()), {"tags"})
        self.assertEqual(len(list(folder.glob("before-restore-*"))), backup.KEEP)
        self.assertTrue((folder / "mine.json").exists())

    def test_commands(self):
        def run(where, *args):
            out = io.StringIO()
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
                code = main(list(args), {"DATA_DIR": str(where)})
            return code, out.getvalue()
        code, text = run(self.data, "backup")
        self.assertEqual(code, 0, text)
        file = re.search(r"Saved: (\S+)", text).group(1)
        code, text = run(self.other, "restore", file)
        self.assertEqual((code, load_saved(self.other).backfill), (0, False), text)
        self.assertIn("--apply", text)
        code, text = run(self.other, "restore", file, "--only", "settings", "--apply")
        self.assertEqual((code, load_saved(self.other).backfill, ts.load(self.other).max_tags), (0, True, 6), text)
        self.assertEqual(run(self.other, "restore", str(self.other / "nothing.json"))[0], 3)


class BackupPage(PeopleWeb):
    def send(self, b, raw):
        return b.post("/backup", {"do": "look", "file": (io.BytesIO(raw), "b.json")})

    def test_download_look_choose_restore(self):
        b = self.start(NOTIFY_URL="ntfy://h/topic-123")
        r = b.get("/backup/file")
        self.assertIn("attachment", r.headers["Content-Disposition"])
        for secret in ("topic-123", self.config.token):
            self.assertNotIn(secret, r.text)
        save_changes(self.data, {"BACKFILL": "true", "POLL_SECONDS": "77"})
        self.page.change_people("x", lambda p: p.start_in("look"))
        text = self.after(b, self.send(b, r.data))
        self.assertIn("Include older recipes: on → off", text)
        self.assertIn("New people start in No access", text)
        self.assertTrue(load_saved(self.data).backfill)  # only looked
        form = self.form(text, "Restore this backup?")
        self.assertEqual(sorted(form["part"]), ["people", "settings"])
        text = self.after(b, b.post("/backup", {"seen": form["seen"][0], "do": "restore", "part": "settings"}))
        self.assertIn("Restored: Settings.", text)
        self.assertFalse(load_saved(self.data).backfill)
        self.assertEqual(self.page.people.load()["newPeople"], "look")
        page = b.get("/history?kind=companion").text
        self.assertIn("Backup restored", page)

    def test_changed_in_the_meantime(self):
        b = self.start()
        raw = b.get("/backup/file").data
        save_changes(self.data, {"BACKFILL": "true"})
        form = self.form(self.after(b, self.send(b, raw)), "Restore this backup?")
        save_changes(self.data, {"POLL_SECONDS": "77"})
        text = self.after(b, b.post("/backup", {"seen": form["seen"][0], "do": "restore", "part": "settings"}))
        self.assertIn("look again", text)
        self.assertTrue(load_saved(self.data).backfill)
        self.assertIn("77 →", text)
        self.assertIn("Make a backup", self.after(b, b.post("/backup", {"do": "cancel"})))

    def test_a_wrong_file(self):
        b = self.start()
        for raw in (b"", b"GIF89a", b"<script>alert(1)</script>", b" " * 210_000):
            self.assertIn('class="error"', self.after(b, self.send(b, raw)))
        evil = json.loads(b.get("/backup/file").data)
        evil["madeAt"] = evil["version"] = "<b>x</b>"
        evil["people"]["groups"]["look"]["name"] = "<b>x</b>"
        r = self.send(b, json.dumps(evil).encode())
        self.assertEqual(r.status_code, 303)
        self.assertNotIn("<b>x</b>", b.get("/backup").text)

    def test_a_file_that_can_not_be_used_is_not_kept(self):
        b = self.start()
        good = json.loads(b.get("/backup/file").data)
        half = "\ud800"
        for evil in ({**good, "version": half}, {**good, "madeAt": half}, {**good, half: 1}, {**good, "settings": {"AI_TAG": half}},
                     {**good, "tags": {**good["tags"], "categories": [half]}}, {**good, "tags": {"tags": {half: ["x"]}}}):
            text = self.after(b, self.send(b, json.dumps(evil).encode()))
            self.assertIn("text in it that can't be read", text)
            self.assertEqual(b.get("/backup").status_code, 200)
            self.assertNotIn("Restore this backup?", b.get("/backup").text)
        deep = json.dumps(good)[:-1] + ', "x": ' + "[" * 500 + "]" * 500 + "}"
        self.assertIn('class="error"', self.after(b, self.send(b, deep.encode())))
        with mock.patch("companion.backup.plan", side_effect=TypeError("a file nobody thought of")):
            self.app.testing = False
            self.assertEqual(self.send(b, json.dumps(good).encode()).status_code, 500)
        self.assertEqual(b.get("/backup").status_code, 200)

    def test_a_tag_list_with_nothing_in_it(self):
        b = self.start()
        data = json.loads(b.get("/backup/file").data)
        data["tags"].update({"tags": {}, "separate": [], "one_of": [], "meanings": {}})
        form = self.form(self.after(b, self.send(b, json.dumps(data).encode())), "Restore this backup?")
        self.assertIn("Restored: Tag list.", self.after(b, b.post("/backup", {"seen": form["seen"][0], "do": "restore", "part": "tags"})))
        self.assertEqual(ts.load(self.data).tags, {})
        for path in ("/tags", "/tags/options", "/tags/list", "/tags/custom", "/tags/existing", "/backup", "/backup/file", "/waiting", "/"):
            self.assertEqual(b.get(path).status_code, 200, path)

    def test_what_could_not_be_saved_is_said_before(self):
        b = self.start()
        before = (self.data / "settings.yml").read_bytes()
        data = json.loads(b.get("/backup/file").data)
        data["tags"]["merge"] = {"x" * 2000: "Drink"}
        data["settings"]["LEAVE_ALONE_TAG"] = "a\x7fb"
        text = self.after(b, self.send(b, json.dumps(data).encode()))
        self.assertIn("can't be saved the way it is", text)
        self.assertIn("a character in it that you can't see", text)
        self.assertEqual((self.data / "settings.yml").read_bytes(), before)

    def test_backups_of_mealie(self):
        b = self.start()
        page = b.get("/backup").text
        self.assertIn("Backups of Mealie", page)
        self.assertIn("none by Companion yet", page)

        def press(**more):
            r = b.post("/backup", {"do": "mealie-now", **more})
            for _ in range(500):
                if not self.page.backup_jobs.busy():
                    break
                time.sleep(0.01)
            return self.after(b, r)

        text = press()  # Companion's own user is not an admin here
        self.assertEqual(text.count("not an admin"), 1)
        for _ in range(2):  # still there after a reload
            self.assertIn("The last try did not work: Companion", b.get("/backup").text)
        write_status(self.data / STATUS_FILE, {"problems": [{"code": BACKUP_RIGHTS, "message": mealie_backup.NOT_ADMIN, "level": "warning"}]})
        save_changes(self.data, {"MEALIE_BACKUP": "daily"})
        self.assertIn("choose Connect again", b.get("/backup").text)  # said before anyone presses the button
        self.assertEqual(self.fake.backups, [])
        self.fake.user["admin"] = True
        text = press()
        self.assertIn("Made the backup", text)
        self.assertNotIn("did not work", b.get("/backup").text)
        self.assertIn("(12.3 MB)", text)
        self.assertEqual(len(self.fake.backups), 1)
        self.assertIn("Mealie backup", b.get("/history?kind=companion").text)
        self.assertIn("Made by hand", text)
        press(label="<b>Before</b>\nmoving")
        raw = b.get("/backup").text
        self.assertIn("&lt;b&gt;Before&lt;/b&gt; moving", raw)
        self.assertNotIn("<b>Before", raw)
        self.assertLess(raw.index("Before&lt;"), raw.index("Made by hand</span>"))  # newest first
        for item in self.fake.backups:
            self.assertIn(item["name"], raw)
        save_changes(self.data, {"MEALIE_BACKUP": "daily"})
        self.assertIn("Next one:", b.get("/backup").text)
        self.assertEqual(b.raw_post("/backup", {"do": "mealie-now"}).status_code, 400)  # no token
        self.assertEqual(self.robin.post("/backup", {"do": "mealie-now"}, page="/").status_code, 403)
        self.assertEqual(len(self.fake.backups), 2)


    def test_backups_of_mealie_twice_and_with_a_damaged_file(self):
        b = self.start()
        self.fake.user["admin"] = True
        go, real = threading.Event(), self.fake._backups

        def slow(method, path, user):
            if method == "POST":
                go.wait(10)
            return real(method, path, user)
        self.fake._backups = slow
        try:
            b.post("/backup", {"do": "mealie-now"})
            self.assertIn("being made now", b.get("/backup").text)
            self.assertIn("being made right now", self.after(b, b.post("/backup", {"do": "mealie-now"})))
        finally:
            go.set()
        for _ in range(500):
            if not self.page.backup_jobs.busy():
                break
            time.sleep(0.01)
        self.assertEqual(len(self.fake.backups), 1)
        self.assertIn("Made the backup", b.get("/backup").text)
        (self.data / mealie_backup.STATE_FILE).write_text("{half")
        self.assertIn("is damaged", b.get("/backup").text)

if __name__ == "__main__":
    unittest.main()
