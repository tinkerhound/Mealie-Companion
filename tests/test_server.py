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
from companion.health import SERVER, read_status
from companion.history import ActivityLog
from companion.loop import Companion
from companion.mealie import MealieClient
from companion.state import STATUS_FILE, State, write_lock
from companion.store import SnapshotStore, read_json, write_json
from companion.waiting import TagQueue
from companion.web import easy_page
from tests.fake_mealie import TOKEN, FakeMealie
from tests.test_web import NOW, PASSWORD, WebTest

LOGIN = {"name": "companion", "password": "bot-password"}
SAME_WORDS = "This is the same Mealie at a new address. Nothing else changes."
OLD = ("state.json", "recipe-times", "merges", "snapshots", "suggestions", "waiting", "dry-run.json", "older-recipes.json", "whats-missing.json", "mealie-backups.json", "renames.json",
       "activity.jsonl", "easy-suggestions", "food-names.json", "food-originals.json", "easy-pairs.json", "easy-making.json", "easy-sync", "left-as-is.json", "authors.json", "photos.json", "source-links.json", "new-foods.json", "same-foods.json", "not-the-same.json", "blanks.json", "same-recipes.json", "not-the-same-recipes.json", "bad-imports.json", "fine-as-it-is.json")


def client(url, token=TOKEN):
    return MealieClient(url, token, timeout=2, retries=0, sleep=lambda s: None)


class ServerTest(WebTest):
    def setUp(self):
        super().setUp()
        self.fake.user["admin"] = True
        quiet = mock.patch("companion.loop.SETTINGS_QUIET", 0)  # no real waiting for an editor to finish
        quiet.start(), self.addCleanup(quiet.stop)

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
        for name in ("food-names.json", "food-originals.json", "easy-pairs.json", "easy-making.json", "older-recipes.json", "whats-missing.json", "authors.json", "photos.json", "source-links.json", "new-foods.json", "same-foods.json", "not-the-same.json", "blanks.json", "same-recipes.json", "not-the-same-recipes.json", "bad-imports.json", "fine-as-it-is.json"):
            write_json(self.data / name, {})
        write_json(self.data / "left-as-is.json", {"recipes": {}, "again": {}})
        for folder in ("snapshots", "suggestions", "easy-suggestions", "easy-sync", "recipe-times", "merges"):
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


class Crash(BaseException):
    """The power went: nothing in the code may catch it."""


class HalfWayTests(ServerTest):
    """A fresh start that is cut off at any point is finished later, or has moved nothing."""

    def switch(self, other):
        with server.still(self.data):
            server.start_fresh(self.data, server.identity(other.user), NOW)

    def cut_off_at(self, step, error):
        """Run the switch and fail at its ``step``-th write or move. False: there was no such step."""
        count = [0]

        def guard(real):
            def call(*args, **kwargs):
                count[0] += 1
                if count[0] == step:
                    raise error()
                return real(*args, **kwargs)
            return call
        with mock.patch.object(Path, "rename", guard(Path.rename)), \
                mock.patch.object(server, "write_json", guard(server.write_json)):
            try:
                self.switch(self.other)
            except (Crash, OSError):
                return True
        return count[0] >= step

    def test_cut_off_anywhere(self):
        import shutil
        for error in (Crash, OSError):
            step = 0
            while True:
                step += 1
                with self.subTest(error=error.__name__, step=step):
                    for child in list(self.data.iterdir()) if self.data.exists() else []:
                        shutil.rmtree(child) if child.is_dir() else child.unlink()
                    self.fake.recipes.clear()
                    self.used()
                    comp = self.service()  # one that has read what used() left
                    self.other = self.other_mealie()
                    self.by_hand(self.other.url)
                    comp.cycle()
                    hit = self.cut_off_at(step, error)
                    comp.cycle()  # the service that was running, with the old Mealie still in memory
                    self.service().cycle()  # and after a restart
                    state = State.load(self.data)
                    if server.question(self.data):
                        self.assert_kept()
                    else:
                        self.assertNotIn(self.skipped, state.skip_list)
                        folder, = self.moved_folders()
                        for name in OLD:
                            self.assertTrue((folder / name).exists(), name)
                        self.assertIn(self.skipped, read_json(folder / "state.json")["skip"])
                        self.assertFalse((self.data / "waiting").exists())
                        self.assertFalse((self.data / "snapshots" / "old-recipe").exists())
                        self.assertEqual(self.known()["id"], server.identity(self.other.user))
                    self.assertEqual(self.writes(self.other), [])
                if not hit:
                    break
            self.assertGreater(step, 5)

    def test_same_cannot_be_said_of_a_half_done_switch(self):
        self.used()
        self.other = self.other_mealie()
        self.by_hand(self.other.url)
        self.service().cycle()
        self.assertTrue(self.cut_off_at(4, Crash))
        self.assertTrue(server.question(self.data))
        out = io.StringIO()
        server_cmd(load_saved(self.data), "same", out)
        self.assertEqual(server.question(self.data), "", out.getvalue())
        self.assertNotIn(self.skipped, State.load(self.data).skip_list)
        self.assertFalse((self.data / "waiting").exists())


class AnswerTests(ServerTest):
    def open_question(self):
        self.used()
        other = self.other_mealie()
        self.by_hand(other.url)
        self.service().cycle()
        return other

    def test_new_twice_moves_once(self):
        other = self.open_question()
        for _ in range(2):
            with server.still(self.data):
                server.start_fresh(self.data, server.identity(other.user), NOW)
        self.assert_fresh()

    def test_new_after_same_moves_nothing(self):
        other = self.open_question()
        server.accept(self.data, server.identity(other.user), NOW)
        with server.still(self.data):
            server.start_fresh(self.data, server.identity(other.user), NOW)
        self.assert_kept()

    def test_back_to_the_known_one_while_the_question_is_open(self):
        self.open_question()
        b = self.signed_in()
        self.by_hand(self.fake.url)  # before the service has looked again
        b = self.signed_in()
        self.assertNotIn("Is this the same Mealie?", b.get("/connect").text)
        r = b.post("/server", {"choice": "new", "to": server.identity(self.fake.user)}, page="/")
        self.assertEqual(r.status_code, 409, r.text)
        self.assert_kept()

    def test_no_identity_but_other_calls_work(self):
        self.used()
        other = self.other_mealie()
        del other.user["groupId"]
        self.by_hand(other.url)
        env = {"DATA_DIR": str(self.data)}
        with mock.patch.object(main_mod, "drop_privileges"), mock.patch("sys.stdout", new=io.StringIO()):
            self.assertNotEqual(main_mod.main(["process", "an-old-one-over-there"], env), 0)
        self.assertEqual(self.writes(other), [])

    def test_commands_that_ask_the_ai_are_refused(self):
        self.used()
        self.by_hand(self.other_mealie().url)
        env = {"DATA_DIR": str(self.data)}
        with mock.patch.object(main_mod, "drop_privileges"), mock.patch("sys.stdout", new=io.StringIO()):
            for command in (["dry-run", "an-old-one-over-there"], ["eval", "parse"]):
                self.assertEqual(main_mod.main(command, env), REFUSED, command)

    def test_a_job_of_an_access_key_holds_the_switch_off(self):
        other = self.open_question()
        b = self.signed_in()
        with mock.patch.object(self.page.key_jobs, "busy", return_value=True):
            r = b.post("/server", {"choice": "new", "to": server.identity(other.user)}, page="/")
        self.assertEqual(r.status_code, 503, r.text)
        self.assert_kept()

    def test_fresh_leaves_older_recipes_alone(self):
        from companion import tagsettings
        from dataclasses import replace
        self.used(BACKFILL="true", TAG_CLEANUP="auto")
        (self.data / "tags.yml").unlink()
        tagsettings.save(self.data, replace(tagsettings.load(self.data), existing_recipes="auto"))
        other = self.other_mealie()
        self.by_hand(other.url)
        with server.still(self.data):
            server.start_fresh(self.data, server.identity(other.user), NOW)
        config = load_saved(self.data)
        self.assertEqual((config.backfill, config.tag_cleanup), (False, "approve"))
        self.assertEqual(tagsettings.load(self.data).existing_recipes, "command")
        comp = self.service()
        comp.cycle()
        comp.cycle()
        self.assertEqual(self.writes(other), [])


class EasyTests(ServerTest):
    def test_easy_to_follow_waits_for_the_answer(self):
        self.used(EASY="true", AI_BASE_URL="http://127.0.0.1:9/v1", AI_MODEL="none")
        other = self.other_mealie()
        recipe = other.add_recipe("Stew", ["2 cups water"], steps=["Boil. Stir."])
        self.by_hand(other.url)
        config, there = load_saved(self.data), client(other.url)
        for what in (easy_page.one(config, None, there, recipe["id"]), easy_page.batch(config, None, there, None)):
            self.assertEqual((what["bad"], what["text"]), (True, server.ASKS))
        for args, asks in ((["suggest", "x"], True), (["apply", "x"], True), (["sync"], True), (["sync", "apply", "x"], True),
                           (["sync", "leave", "x"], False), (["list"], False), (["show", "x"], False), (["reject", "x"], False)):
            self.assertEqual(main_mod._changes_something("easy", main_mod.build_parser().parse_args(["easy", *args])), asks, args)
        self.assertEqual(self.writes(other), [])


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
        home = b.get("/").text  # before the next check
        self.assertNotIn("Is this the same Mealie?", home)
        self.assertNotIn(server.ANSWER[:25], home)

    def test_the_answer_ends_the_problem_at_once(self):
        self.used()
        other = self.other_mealie()
        self.by_hand(other.url)
        self.service().cycle()
        codes = lambda: [p["code"] for p in read_status(self.data / STATUS_FILE)["problems"]]
        self.assertIn(SERVER, codes())
        server.accept(self.data, server.identity(other.user), NOW)
        self.assertNotIn(SERVER, codes())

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
