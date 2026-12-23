"""Which Mealie Companion works for, whatever its address."""

import io
import json
import unittest
from datetime import timedelta, timezone
from pathlib import Path
from unittest import mock

from companion import mealie_backup, server
from companion.commands import REFUSED, mealie_backup_cmd, server_cmd
from companion.config import load_saved, save_changes
from companion import __main__ as main_mod
from companion.history import ActivityLog
from companion.loop import Companion
from companion.mealie import MealieClient
from companion.state import State, write_lock
from companion.store import SnapshotStore, read_json, write_json
from companion.waiting import TagQueue
from tests.fake_mealie import TOKEN, FakeMealie
from tests.test_web import NOW, PASSWORD, WebTest

LOGIN = {"name": "companion", "password": "bot-password"}
SAME_WORDS = "This is the same Mealie at a new address. Nothing else changes."
OLD = ("state.json", "snapshots", "suggestions", "waiting", "dry-run.json", "mealie-backups.json", "renames.json",
       "activity.jsonl")


def client(url, token=TOKEN):
    return MealieClient(url, token, timeout=2, retries=0, sleep=lambda s: None)


class ServerTest(WebTest):
    def setUp(self):
        super().setUp()
        self.fake.user["admin"] = True

    def other_mealie(self):
        """Another installation, with the same people and Companion's token."""
        other = FakeMealie().start()
        self.addCleanup(other.stop)
        other.user["admin"] = True
        other.add_person("alex", PASSWORD, admin=True)
        other.add_person("companion", "bot-password", user=other.user)
        other.add_recipe("An old one over there", ["2 cups flour"])
        return other

    def same_at_new_address(self):
        url = self.fake.url.replace("127.0.0.1", "localhost")
        self.assertNotEqual(url, self.fake.url)
        return url

    def service(self, config=None):
        config = config or load_saved(self.data)
        return Companion(config, client(config.mealie_url, config.token), now=lambda: NOW, tz=timezone.utc,
                         backup_run=lambda work: work())

    def used(self, **env):
        """Connected, the service has run, and there is something of each kind about this Mealie."""
        self.connected(MEALIE_BACKUP="daily", **env)
        comp = self.service()
        comp.cycle()
        recipe = self.fake.add_recipe("Skipped one", ["2 cups flour"])
        self.skipped = recipe["id"]
        state = State.load(self.data)
        state.add_skip(recipe["id"], name="Old", updated_at=recipe["updatedAt"], reason="test", now=NOW)
        state.save()
        TagQueue(self.data).want_name("Soup", kind="tag", recipe_id="old-recipe", recipe_name="Old")
        for folder in ("snapshots", "suggestions"):
            (self.data / folder / "old-recipe").mkdir(parents=True)
        write_json(self.data / "dry-run.json", {"recipes": {}})
        write_json(self.data / "renames.json", {"old-recipe": {"slug": "b", "old": ["a"]}})
        write_json(self.data / mealie_backup.STATE_FILE, {"made": [
            {"name": "ours.zip", "at": "2026-12-01T00:00:00Z", "size": "1 MB"}]})
        (self.data / "activity.jsonl").write_text("")
        (self.data / "tags.yml").write_text("# kept\n")
        return comp

    def known(self):
        return read_json(self.data / server.SERVER_FILE)

    def moved_folders(self):
        return sorted((self.data / server.FOLDER).glob("*")) if (self.data / server.FOLDER).exists() else []

    def by_hand(self, url):
        save_changes(self.data, {"MEALIE_URL": url, "MEALIE_TOKEN": TOKEN})

    def writes(self, fake):
        return [r for r in fake.requests if r["method"] != "GET" and not r["path"].startswith("/api/parser")]

    def assert_kept(self):
        for name in OLD:
            self.assertTrue((self.data / name).exists(), name)
        self.assertIn(self.skipped, State.load(self.data).skip_list)
        self.assertEqual([m["name"] for m in mealie_backup.load(self.data)["made"]], ["ours.zip"])
        self.assertEqual(self.moved_folders(), [])

    def assert_fresh(self):
        folder, = self.moved_folders()
        for name in OLD:
            self.assertTrue((folder / name).exists(), name)
        for name in OLD:
            if name not in ("state.json", "activity.jsonl"):  # both start again
                self.assertFalse((self.data / name).exists(), name)
        self.assertEqual(State.load(self.data).skip_list, {})
        self.assertFalse(State.load(self.data).has_cutoff)
        self.assertEqual((self.data / "tags.yml").read_text(), "# kept\n")
        self.assertIn("Started fresh", ActivityLog(self.data).recent()[0]["lines"][0])


class FileTests(ServerTest):
    def test_first_answer_writes_it_without_the_address(self):
        self.connected()
        self.service().cycle()
        self.assertEqual(self.known()["id"], server.identity(self.fake.user))
        text = (self.data / server.SERVER_FILE).read_text()
        self.assertNotIn("127.0.0.1", text)
        self.assertNotIn(self.fake.group_id, text)
        self.assertEqual(server.question(self.data), "")

    def test_a_missing_file_takes_the_present_server(self):
        self.used()
        (self.data / server.SERVER_FILE).unlink()
        self.by_hand(self.other_mealie().url)
        self.service().cycle()
        self.assertEqual(server.question(self.data), "")

    def test_the_same_server_at_another_address_goes_on_silently(self):
        self.used(DRY_RUN="true")  # otherwise the check throws the dry run list away
        self.by_hand(self.same_at_new_address())
        comp = self.service()
        comp.cycle()
        self.assertNotIn(server.SERVER_FILE, comp.problems)
        self.assertNotIn("mealie_server", comp.problems)
        self.assert_kept()

    def test_changed_by_hand_stops_writing_and_cleaning(self):
        self.used()
        other = self.other_mealie()
        other.add_backup("ours.zip", "1 MB")
        cutoff = State.load(self.data).cutoff
        self.by_hand(other.url)
        comp = self.service()
        for _ in range(2):
            comp.cycle()
        self.assertEqual(comp.problems["mealie_server"].level, "hard")
        self.assertIn("companion server", comp.problems["mealie_server"].message)
        self.assertEqual(self.writes(other), [])
        self.assertEqual(State.load(self.data).cutoff, cutoff)
        self.assertEqual(TagQueue(self.data).new_names()["soup"]["wantedBy"], {"old-recipe": "Old"})
        self.assert_kept()
        restarted = self.service()  # and after a restart
        restarted.cycle()
        self.assertIn("mealie_server", restarted.problems)
        self.assertEqual(self.writes(other), [])
        self.by_hand(self.fake.url)  # the old address again
        restarted.cycle()
        self.assertNotIn("mealie_server", restarted.problems)
        self.assertEqual(server.question(self.data), "")

    def test_the_waiting_list_is_never_emptied_by_another_server(self):
        self.used()
        other = self.other_mealie()
        self.by_hand(other.url)
        later = [NOW]
        comp = Companion(load_saved(self.data), client(other.url), now=lambda: later[0], tz=timezone.utc, backup_run=lambda w: w())
        for _ in range(4):
            comp.cycle()
            later[0] += timedelta(hours=2)
        self.assertEqual(TagQueue(self.data).new_names()["soup"]["wantedBy"], {"old-recipe": "Old"})
        self.assertEqual(other.count("GET", "/api/recipes/old-recipe"), 0)

    def test_a_damaged_file_stops_writing_until_answered(self):
        self.used(DRY_RUN="true")  # otherwise the check throws the dry run list away
        (self.data / server.SERVER_FILE).write_text("{not json")
        comp = self.service()
        comp.cycle()
        self.assertIn("damaged", comp.problems["mealie_server"].message)
        self.assertEqual((self.data / server.SERVER_FILE).read_text(), "{not json")
        out = io.StringIO()
        self.assertEqual(server_cmd(load_saved(self.data), "same", out), 0, out.getvalue())
        comp.cycle()
        self.assertNotIn("mealie_server", comp.problems)
        self.assert_kept()


class CommandTests(ServerTest):
    def ask(self, answer=None):
        out = io.StringIO()
        code = server_cmd(load_saved(self.data), answer, out)
        return code, out.getvalue()

    def test_show_and_same(self):
        self.used()
        self.assertIn("Nothing to answer", self.ask()[1])
        self.assertIn("Nothing to answer", self.ask("new")[1])  # not without a question
        self.assert_kept()
        other = self.other_mealie()
        self.by_hand(other.url)
        code, out = self.ask()
        self.assertIn("not the known one", out)
        self.assertIn("companion server new", out)
        self.assertEqual(self.ask("same")[0], 0)
        self.assertEqual(self.known()["id"], server.identity(other.user))
        self.assert_kept()

    def test_new_starts_fresh_and_writes_nothing_old(self):
        comp = self.used()
        other = self.other_mealie()
        self.by_hand(other.url)
        comp.cycle()  # it notices
        self.assertEqual(self.ask("new")[0], 0)
        self.assert_fresh()
        comp.cycle()  # the service that was running all along
        comp.cycle()
        self.assertNotIn("mealie_server", comp.problems)
        self.assertTrue(State.load(self.data).has_cutoff)
        self.assertEqual(State.load(self.data).skip_list, {})
        self.assertEqual(self.writes(other), [])  # nothing old, and the old recipe there is left alone

    def test_busy(self):
        self.used()
        self.by_hand(self.other_mealie().url)
        import threading
        held, done = threading.Event(), threading.Event()

        def hold():
            with write_lock(self.data):
                held.set()
                done.wait(10)
        thread = threading.Thread(target=hold)
        thread.start()
        held.wait(5)
        try:
            with mock.patch.object(server, "SWITCH_WAIT", 0.2):
                code, out = self.ask("new")
        finally:
            done.set()
            thread.join()
        self.assertEqual(code, REFUSED)
        self.assertIn("busy", out)
        self.assert_kept()

    def test_other_commands_are_refused_before_the_service_has_looked(self):
        self.used()
        other = self.other_mealie()
        self.by_hand(other.url)
        env = {"DATA_DIR": str(self.data)}
        with mock.patch.object(main_mod, "drop_privileges"), mock.patch("sys.stdout", new=io.StringIO()) as out:
            for command in (["undo", "x"], ["process", "x"], ["mealie-backup", "now"], ["set-cutoff", "--all"]):
                self.assertEqual(main_mod.main(command, env), REFUSED, command)
        self.assertIn("another Mealie", out.getvalue())
        self.assertEqual(self.writes(other), [])
        self.assert_kept()


class WebConnectTests(ServerTest):
    def test_first_set_up_asks_nothing(self):
        site = self.site()
        b = self.browser()
        b.post("/setup", {"code": site.setup_code})
        b.post("/setup/mealie", {"url": self.fake.url})
        r = b.post("/setup/account", LOGIN)
        self.assertEqual(r.headers["Location"], "/sign-in?done=1")
        self.service().cycle()
        self.assertEqual(server.question(self.data), "")

    def test_same_server_new_address(self):
        self.used()
        b = self.signed_in()
        url = self.same_at_new_address()
        r = b.post("/connect", {**LOGIN, "url": url})
        self.assertEqual(r.headers["Location"], "/sign-in?moved=same", r.text)
        self.assertIn(SAME_WORDS, b.get(r.headers["Location"]).text)
        self.assertEqual(load_saved(self.data).mealie_url, url)
        self.assert_kept()

    def asked(self):
        self.used()
        other = self.other_mealie()
        b = self.signed_in()
        before = load_saved(self.data)
        r = b.post("/connect", {**LOGIN, "url": other.url})
        self.assertEqual(r.status_code, 200)
        self.assertIn("Is this the same Mealie?", r.text)
        self.assertNotIn(" checked", r.text.split("Is this the same Mealie?")[1].split("</form>")[0])
        after = load_saved(self.data)
        self.assertEqual((after.mealie_url, after.token), (before.mealie_url, before.token))
        self.assert_kept()
        return other, b

    def test_other_server_same(self):
        other, b = self.asked()
        self.assertEqual(b.post("/connect", {"do": "answer"}).status_code, 400)  # nothing chosen
        r = b.post("/connect", {"do": "answer", "choice": "same"})
        self.assertEqual(r.headers["Location"], "/sign-in?moved=kept", r.text)
        self.assertEqual(load_saved(self.data).mealie_url, other.url)
        self.assertEqual(self.known()["id"], server.identity(other.user))
        self.assert_kept()

    def test_other_server_new(self):
        other, b = self.asked()
        self.page.people.signed_in("gone-admin", "Sam", "sam", True, NOW - timedelta(days=1))
        r = b.post("/connect", {"do": "answer", "choice": "new"})
        self.assertEqual(r.headers["Location"], "/sign-in?moved=fresh", r.text)
        self.assertEqual(load_saved(self.data).mealie_url, other.url)
        self.assert_fresh()
        sam = self.page.people.load()["people"]["gone-admin"]
        self.assertEqual((sam["admin"], sam["group"]), (False, "none"))
        folder, = self.moved_folders()
        self.assertTrue(read_json(folder / "users.json")["people"]["gone-admin"]["admin"])
        comp = self.service()
        comp.cycle()
        comp.cycle()
        self.assertEqual([r["path"] for r in self.writes(other) if not r["path"].startswith(("/api/auth", "/api/users",
                                                                                           "/api/admin/backups"))], [])
        fresh = self.browser()
        self.assertEqual(fresh.sign_in("alex").status_code, 303)  # the admin over there gets in
        self.assertEqual(fresh.get("/people").status_code, 200)

    def test_cancel(self):
        other, b = self.asked()
        tokens = len(other.api_tokens)
        b.post("/connect", {"do": "cancel"})
        self.assertEqual(load_saved(self.data).mealie_url, self.fake.url)
        self.assertEqual(len(other.api_tokens), tokens - 1)
        self.assertEqual(b.post("/connect", {"do": "answer", "choice": "new"}).status_code, 409)
        self.assert_kept()

    def test_busy_changes_nothing(self):
        other, b = self.asked()
        with mock.patch.object(self.page.jobs, "busy", return_value=True):
            self.assertEqual(b.post("/connect", {"do": "answer", "choice": "new"}).status_code, 503)
        self.assertEqual(load_saved(self.data).mealie_url, self.fake.url)
        self.assert_kept()

    def test_identity_unreadable(self):
        self.used()
        other = self.other_mealie()
        other.user["groupId"] = ""
        b = self.signed_in()
        r = b.post("/connect", {**LOGIN, "url": other.url})
        self.assertEqual(r.status_code, 502)
        self.assertIn("could not read which Mealie", r.text)
        self.assertEqual(load_saved(self.data).mealie_url, self.fake.url)
        self.assert_kept()

    def test_question_on_home_after_a_change_by_hand(self):
        self.used()
        other = self.other_mealie()
        self.by_hand(other.url)
        self.service().cycle()
        b = self.signed_in()
        page = b.get("/").text
        self.assertIn("Is this the same Mealie?", page)
        self.assertIn("Is this the same Mealie?", b.get("/connect").text)
        to = server.identity(other.user)
        self.assertEqual(b.post("/server", {"choice": "new", "to": "stale"}, page="/").status_code, 409)
        self.assertEqual(b.raw_post("/server", {"choice": "new", "to": to}).status_code, 400)  # no form token
        self.assert_kept()
        r = b.post("/server", {"choice": "new", "to": to}, page="/")
        self.assertEqual(r.headers["Location"], "/?connected=1&moved=fresh", r.text)
        self.assert_fresh()
        self.assertNotIn("Is this the same Mealie?", b.get("/").text)

    def test_only_admins(self):
        self.used()
        other = self.other_mealie()
        other.add_person("robin", PASSWORD)
        self.page.people.signed_in("x", "X", "x", False, NOW)
        self.by_hand(other.url)
        self.service().cycle()
        data = self.page.people.load()
        data["newPeople"] = "family"
        write_json(self.data / "users.json", data)
        b = self.signed_in("robin")
        self.assertNotIn("Is this the same Mealie?", b.get("/").text)
        to = server.identity(other.user)
        self.assertEqual(b.post("/server", {"choice": "new", "to": to}, page="/").status_code, 403)
        self.assert_kept()


if __name__ == "__main__":
    unittest.main()
