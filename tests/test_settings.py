"""settings.yml and secrets.yml: the registry, the one-time copy, saving, and the locks."""

import contextlib
import dataclasses
import io
import os
import random
import stat
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from companion import settings, store
from companion.__main__ import _settle_settings, main
from companion.config import (ConfigError, SettingsChanged, copy_docker_values, describe_changes,
                              leftover_docker_values, load_config, load_saved, save_changes)
from companion.log import get_logger
from companion.options import GROUPS, OPTIONS, as_text, check
from companion.store import Busy, file_lock

TOKEN = "eyJhbGciOiJIUzI1NiJ9.fake-test-token.signature"
TOPIC = "ntfys://ntfy.test/secret-topic-123"
KEY = "sk-fake-ai-key"


class SettingsTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.data = Path(tmp.name)
        self.env = {"DATA_DIR": str(self.data), "MEALIE_URL": "http://mealie.test:9925", "MEALIE_TOKEN": TOKEN,
                    "NOTIFY_URL": TOPIC, "AI_BASE_URL": "http://ai.test:11434/v1", "AI_MODEL": "m:8b",
                    "AI_API_KEY": KEY, "DRY_RUN": "true", "NOTIFY_FOODS": "off", "NOTIFY_SUMMARY_TIME": "18:30",
                    "REVIEW_TAG": "", "AI_TAG": 'My "AI" tag: #1'}
        self.file = self.data / "settings.yml"
        self.secrets = self.data / "secrets.yml"

    def copy(self, **env):
        config = load_config({**self.env, **env})
        self.assertTrue(copy_docker_values(config))
        return config

    def edit(self, old, new, file=None):
        file = file or self.file
        text = file.read_text()
        self.assertIn(old, text)
        file.write_text(text.replace(old, new))

    def problems(self, fn=None):
        with self.assertRaises(ConfigError) as ctx:
            (fn or (lambda: load_saved(self.data)))()
        self.assertNotIn(TOKEN, str(ctx.exception))
        return "\n".join(ctx.exception.problems)


class RegistryTests(SettingsTest):
    def test_every_option_is_complete(self):
        for o in OPTIONS:
            with self.subTest(o.key):
                self.assertIn(o.group, GROUPS)
                self.assertTrue(o.label and o.help)
                self.assertEqual(check(o, as_text(o.default)) if o.default != "" else "", o.default)
                self.assertEqual(check(o, None), o.default)
                self.assertEqual(bool(o.choices), o.kind in ("choice", "parts"))

    def test_every_config_field_has_an_option(self):
        config = load_config(self.env)
        extra = {"token_source", "ai_key_source", "data_dir", "notify_switches"}
        fields = {f.name for f in dataclasses.fields(config)} - extra
        self.assertEqual(fields, {o.field for o in OPTIONS if not o.event})


class CopyTests(SettingsTest):
    def test_copy_gives_the_same_settings(self):
        config = self.copy()
        saved = load_saved(self.data)
        self.assertEqual(saved.values(), config.values())
        self.assertEqual((saved.token, saved.notify_summary_time, saved.review_tag, saved.ai_tag, saved.dry_run),
                         (TOKEN, "18:30", "", 'My "AI" tag: #1', True))
        self.assertEqual(saved.notify_switches["foods"], "off")

    def test_defaults_survive_the_copy(self):
        env = {k: self.env[k] for k in ("DATA_DIR", "MEALIE_URL", "MEALIE_TOKEN")}
        config = load_config(env)
        copy_docker_values(config)
        self.assertEqual(load_saved(self.data).values(), config.values())

    def test_secrets_only_in_the_private_file(self):
        self.copy()
        text = self.file.read_text()
        for secret in (TOKEN, "secret-topic", KEY):
            self.assertNotIn(secret, text)
            self.assertIn(secret, self.secrets.read_text())
        self.assertEqual(stat.S_IMODE(self.secrets.stat().st_mode), 0o600)
        self.secrets.chmod(0o644)
        settings.tighten(self.data)
        self.assertEqual(stat.S_IMODE(self.secrets.stat().st_mode), 0o600)

    def test_token_file_is_copied(self):
        token_file = self.data / "mounted-token"
        token_file.write_text(TOKEN + "\n")
        env = {k: v for k, v in self.env.items() if k != "MEALIE_TOKEN"}
        copy_docker_values(load_config({**env, "MEALIE_TOKEN_FILE": str(token_file)}))
        token_file.unlink()
        self.assertEqual(load_config(env).token, TOKEN)

    def test_docker_values_are_ignored_afterwards(self):
        self.copy()
        config = load_config({"DATA_DIR": str(self.data), "DRY_RUN": "false", "PARSER": "nonsense"})
        self.assertTrue(config.dry_run)
        self.assertFalse(copy_docker_values(dataclasses.replace(config, dry_run=False)))  # never replaced
        self.assertTrue(load_saved(self.data).dry_run)

    def test_leftovers_are_named_and_differences_flagged(self):
        self.copy()
        left, differ = leftover_docker_values({**self.env, "DRY_RUN": "false", "PARSER": "bad", "TZ": "UTC",
                                               "POLL_SECONDS": "120", "MIN_CONFIDENCE": ""}, load_saved(self.data))
        self.assertIn("MEALIE_TOKEN", left)
        self.assertIn("POLL_SECONDS", left)
        self.assertNotIn("TZ", left)
        self.assertNotIn("MIN_CONFIDENCE", left)
        self.assertEqual(sorted(differ), ["DRY_RUN", "PARSER"])

    def test_start_copies_once_and_logs_without_secrets(self):
        with self.assertLogs(get_logger(), "INFO") as logs:
            config = _settle_settings(load_config(self.env), self.env, get_logger())
            env = {**self.env, "DRY_RUN": "false"}
            again = _settle_settings(load_config(env), env, get_logger())
        self.assertEqual(config.token_source, "secrets.yml")
        self.assertEqual(config, again)
        text = "\n".join(logs.output)
        self.assertEqual(text.count("are copied to"), 1)
        self.assertIn("different from the settings in use: DRY_RUN.", text)
        for secret in (TOKEN, "secret-topic", KEY):
            self.assertNotIn(secret, text)

    def test_removed_settings_file_keeps_the_newer_secret(self):
        self.copy()
        self.edit(TOKEN, "newer-token", self.secrets)
        self.file.unlink()
        self.assertEqual(load_config(self.env).token, "newer-token")

    def test_commands_read_the_files_and_never_make_them(self):
        def cli(**env):
            out = io.StringIO()
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
                code = main(["config"], {**self.env, **env})
            return code, out.getvalue()

        code, out = cli()
        self.assertEqual(code, 0, out)
        self.assertIn("Docker (copied", out)
        self.assertEqual(os.listdir(self.data), [])
        self.copy()
        self.edit("POLL_SECONDS: 120", "POLL_SECONDS: 300")
        code, out = cli(POLL_SECONDS="60")
        self.assertIn("settings.yml", out)
        self.assertRegex(out, r"POLL_SECONDS +300")
        self.assertNotIn(TOKEN, out)
        self.edit("POLL_SECONDS: 300", "POLL_SECONDS: soon")
        code, out = cli()
        self.assertEqual(code, 1)
        self.assertIn("POLL_SECONDS must be a whole number", out)


class FileTests(SettingsTest):
    def setUp(self):
        super().setUp()
        self.copy()

    def test_words_and_times_by_hand_without_quotes(self):
        self.edit('"18:30"', "19:45")
        self.edit("NOTIFY_TAGS: auto", "notify_tags: On")
        self.edit("DRY_RUN: true", "DRY_RUN: no")
        c = load_saved(self.data)
        self.assertEqual((c.notify_summary_time, c.notify_switches["tags"], c.dry_run), ("19:45", "on", False))

    def test_missing_line_means_the_default(self):
        self.edit("POLL_SECONDS: 120\n", "")
        self.assertEqual(load_saved(self.data).poll_seconds, 120)

    def test_mistakes_are_all_named(self):
        self.edit("PARSER: nlp", "PARSER: [nlp]")
        self.edit("BACKFILL: false", "BACKFILL: false\nBACKFILL: true\nBACKFIL: true\nMEALIE_TOKEN: oops-secret")
        found = self.problems()
        for part in ("PARSER in settings.yml must be one value", "BACKFILL is in settings.yml twice",
                     "unknown setting 'BACKFIL'", "MEALIE_TOKEN belongs in secrets.yml"):
            self.assertIn(part, found)
        self.assertNotIn("oops-secret", found)

    def test_ai_extra_by_hand(self):
        self.edit('AI_EXTRA: ""', 'AI_EXTRA: {"top_k": 5}')
        self.assertIn("AI_EXTRA in settings.yml must be one value, not a list. Put quotes around it", self.problems())
        self.edit('AI_EXTRA: {"top_k": 5}', """AI_EXTRA: '{"top_k": 5}'""")
        self.assertEqual(load_saved(self.data).ai_extra, '{"top_k": 5}')
        self.assertEqual(save_changes(self.data, {"POLL_SECONDS": 60}).ai_extra, load_saved(self.data).ai_extra)

    def test_broken_or_missing_files(self):
        good = self.secrets.read_text()
        self.secrets.write_text(f'MEALIE_TOKEN: "{TOKEN}\nNOTIFY_URL')
        self.assertIn("secrets.yml is not valid YAML", self.problems())
        self.secrets.write_text(TOKEN)
        self.assertIn("must be a list of settings", self.problems())
        self.secrets.write_text(good + f"{TOKEN}: x\n")
        self.assertIn("unknown setting on line", self.problems())
        self.secrets.unlink()
        self.assertIn("secrets.yml is missing", self.problems())
        self.secrets.write_text("# nothing\n")
        self.assertIn("MEALIE_TOKEN in secrets.yml is required", self.problems())
        self.secrets.write_text(good)
        self.file.unlink()
        self.assertIn("settings.yml is missing", self.problems())

    def test_version_notices_every_kind_of_change(self):
        seen = {settings.version(self.data)}
        self.edit("POLL_SECONDS: 120", "POLL_SECONDS: 121")
        seen.add(settings.version(self.data))
        self.edit(TOKEN, TOKEN[:-1] + "X", self.secrets)
        seen.add(settings.version(self.data))
        self.secrets.unlink()
        seen.add(settings.version(self.data))
        self.assertEqual(len(seen), 4)


class SaveTests(SettingsTest):
    def setUp(self):
        super().setUp()
        self.copy()

    def test_save_some_keep_the_rest(self):
        before = load_saved(self.data)
        new = save_changes(self.data, {"POLL_SECONDS": 300, "CREATE_FOODS": True, "REVIEW_TAG": "Look"})
        self.assertEqual(load_saved(self.data), new)
        self.assertEqual((new.poll_seconds, new.create_foods, new.review_tag), (300, "any", "Look"))
        self.assertEqual((new.token, new.ai_tag), (before.token, before.ai_tag))
        self.assertEqual(stat.S_IMODE(self.secrets.stat().st_mode), 0o600)

    def test_a_character_nobody_can_see_is_refused(self):
        before = (self.file.read_bytes(), self.secrets.read_bytes())
        for ch in ("\x00", "\x07", "\x1b", "\x7f", "\x9f", "\u2028", "\ufffe", "\uffff"):
            for key in ("AI_API_KEY", "NOTIFY_URL", "LEAVE_ALONE_TAG", "AI_MODEL"):
                with self.subTest(key=key, ch=repr(ch)):
                    found = self.problems(lambda: save_changes(self.data, {key: f"ntfy://h/sk-abc{ch}def"}))
                    self.assertIn(f"{key} has a character in it that you can't see", found)
                    self.assertNotIn("sk-abc", found)
        self.assertIn("AI_API_KEY has", self.problems(lambda: save_changes(self.data, {"AI_API_KEY": "sk-a\u200bb"})))
        self.assertIn("can't be read", self.problems(lambda: save_changes(self.data, {"AI_TAG": "a\ud800b"})))
        self.assertEqual((self.file.read_bytes(), self.secrets.read_bytes()), before)

    def test_what_came_with_docker_reads_back_the_same(self):
        for ch in ("\x01", "\x7f", "\x85", "\x9f", "\u2028", "\ufeff", "\ufffe", "\uffff", "\n", "\t", "\U0001F468\u200d\U0001F469"):
            with self.subTest(repr(ch)):
                self.file.unlink(), self.secrets.unlink()
                key = "sk-x" if ch.isspace() else f"sk{ch}x"  # a key with a space in it is refused by itself
                config = self.copy(AI_API_KEY=key, LEAVE_ALONE_TAG=f"a{ch}b")
                self.assertEqual((config.ai_api_key, config.leave_alone_tag), (key, f"a{ch}b"))
                self.assertEqual(load_saved(self.data).values(), config.values())
                save_changes(self.data, {"POLL_SECONDS": 300})  # an old value does not stop another setting

    def test_an_ai_key_that_can_not_be_sent(self):
        before = (self.file.read_bytes(), self.secrets.read_bytes())
        for key in ("mk-\u20acuro1234567", "mk-z\u01421234567890", "mk-\u2019quote"):
            for only_check in (False, True):
                found = self.problems(lambda: save_changes(self.data, {"AI_API_KEY": key}, only_check=only_check))
                self.assertIn("AI_API_KEY can't be used: it has a character in it that can't be sent", found)
                self.assertNotIn(key[-6:], found)
        self.assertEqual((self.file.read_bytes(), self.secrets.read_bytes()), before)
        self.assertEqual(save_changes(self.data, {"AI_API_KEY": "mk-\u00e91234"}).ai_api_key, "mk-\u00e91234")
        # One that is there already does not stop Companion, which does more than ask the AI. It says so.
        self.edit("mk-\u00e91234", "mk-\u20ac1234", self.secrets)
        self.assertIn("can't be used", load_saved(self.data).summary()["AI_API_KEY"])
        self.assertEqual(save_changes(self.data, {"POLL_SECONDS": 300}).poll_seconds, 300)

    def test_every_value_that_is_taken_reads_back_the_same(self):
        """Some are changed on their way in: what is saved then has to be good too, or Companion doesn't start again."""
        rnd = random.Random(128)
        bits = {"int": ["0", "00", "_", "+", "-", "7", "99", "\u0663", " "], "float": ["0", ".", "1", "e-", "5", "_", "9999", "\u0661"],
                "time": ["0", ":", "08", "23", "5", "\u0663", "59"], "bool": ["TRUE", "yes", "On", "0"], "choice": [],
                "url": ["http://", "HTTPS://", "h.test", ":80", "/", "/v1", "/api", "/chat/completions", "\u00c9", "[::1]", "@", "%20", ";", "\\"],
                "proxies": ["10.0.0.7", "/8", "/0", ",", " ", "::1", "fe80::1%x", "::ffff:1.2.3.4", "/64", "010.1.1.1"],
                "servers": ["NTFY.test", ":080", ":8080", ",", " ", "Matrix://", "http://", "/", "\u212a", "a-b"],
                "users": ["0A1b2c3d-0000-4000-8000-000000000001", "0a1b2c3d-0000-4000-8000-000000000002", ",", ", ", " ", "x"]}
        texts = {"TITLE_REMOVE_WORDS": ["Easy", " ", ",", "\u00df", "SS", "  x", "\t", "\u00a0", "Best "],
                 "MY_FOOD_NAMES": ["Fage", " ", ",", "\u00df", "SS", "&", "-", "'", "e\u0301", "\u00e9", "\t", "  x", "/", "7"],
                 "AI_EXTRA": ['"a"', ":", "{", "}", "[", "]", ",", "1", "1.50", "-0.0", "1e5", "1E22", '"\u00e9"', '"\\ud83d\\ude00"', '"\\u00e9"', "true",
                              '{"a":', '{"b":[1,2,', "3]}", '{"c":"' + "\u00e9" * 300 + '"}', "1" * 400, " ", '{"d":[' + "1," * 700 + "1]}", '{"k": 0.1}', "12345678901234567890"]}
        taken = 0
        for o in OPTIONS:
            some = texts.get(o.key) or bits.get(o.kind) or ["a", " ", '"', "\\", "\u00e9", "://", "ntfy", "\t", "#", "'", ":"]
            for _ in range(4000 if o.key in texts else 400):
                raw = rnd.choice([*o.choices, *(c.upper() for c in o.choices)]) if o.choices else "".join(rnd.choice(some) for _ in range(rnd.randint(1, 7)))
                try:
                    value = check(o, raw)
                except ValueError:
                    continue
                taken += 1
                self.assertEqual(check(o, as_text(value)), value, (o.key, raw))
        self.assertGreater(taken, 5000)

    def test_extra_ai_settings_that_grow_when_saved(self):
        """From the page, a backup file or Docker: refused, and the old ones still work."""
        before = (self.file.read_bytes(), self.secrets.read_bytes())
        for text in ('{"stop":["' + "\u00e9" * 400 + '"]}', '{"stop_ids":[' + "1," * 899 + "1]}"):
            self.assertIn("the way it is saved", self.problems(lambda: save_changes(self.data, {"AI_EXTRA": text})))
            self.assertIn("the way it is saved", self.problems(lambda: load_config({**self.env, "DATA_DIR": str(self.data / "new"), "AI_EXTRA": text})))
        self.assertEqual((self.file.read_bytes(), self.secrets.read_bytes()), before)
        save_changes(self.data, {"AI_EXTRA": '{"stop":["' + "\u00e9" * 300 + '"]}'})
        self.assertEqual(save_changes(self.data, {"AI_EXTRA": ""}).ai_extra, "")

    def test_a_file_that_would_not_read_back_replaces_nothing(self):
        before = (self.file.read_bytes(), self.secrets.read_bytes())
        bare = lambda o, value: f'"{as_text(value)}"' if isinstance(value, str) else as_text(value)
        for change in ({"AI_API_KEY": 'sk-"secret'}, {"AI_API_KEY": "sk-secret\\"}, {"AI_API_KEY": "sk\\nsecret"}, {"AI_TAG": 'x"y'}):
            for only_check in (False, True):
                with self.subTest(change, only_check=only_check), mock.patch("companion.settings.as_yaml", bare):
                    found = self.problems(lambda: save_changes(self.data, {"AI_TAG": "plain", **change}, only_check=only_check))
                    self.assertNotIn("secret", found.replace("secrets.yml", ""))
        self.assertEqual((self.file.read_bytes(), self.secrets.read_bytes()), before)

    def test_lists_in_lists_without_end(self):
        for file in (self.file, self.secrets):
            old = file.read_text()
            file.write_text("AI_TAG: " + "[" * 20000)
            self.assertIn(f"{file.name} is not valid YAML", self.problems())
            file.write_text(old)

    def test_nothing_is_saved_unless_all_is_valid(self):
        before = (self.file.read_bytes(), self.secrets.read_bytes())
        found = self.problems(lambda: save_changes(self.data, {"POLL_SECONDS": "300", "PARSER": "gpt", "NOPE": 1}))
        self.assertIn("PARSER must be one of", found)
        self.assertIn("unknown setting 'NOPE'", found)
        self.assertIn("exactly one topic", self.problems(lambda: save_changes(self.data, {"NOTIFY_URL": "ntfys://a/b/c"})))
        self.assertEqual((self.file.read_bytes(), self.secrets.read_bytes()), before)

    def test_a_change_made_meanwhile_is_not_overwritten(self):
        shown = settings.version(self.data)
        self.edit("POLL_SECONDS: 120", "POLL_SECONDS: 500")
        with self.assertRaises(SettingsChanged):
            save_changes(self.data, {"PARSER": "brute"}, expected=shown)
        self.assertEqual(load_saved(self.data).poll_seconds, 500)
        save_changes(self.data, {"PARSER": "brute"}, expected=settings.version(self.data))
        self.assertEqual(load_saved(self.data).poll_seconds, 500)

    def test_new_address_needs_the_secret_again(self):
        found = self.problems(lambda: save_changes(self.data, {"AI_BASE_URL": "http://evil.test/v1",
                                                               "MEALIE_URL": "http://evil.test"}))
        self.assertIn("AI_API_KEY must be entered again", found)
        self.assertIn("MEALIE_TOKEN must be entered again", found)
        save_changes(self.data, {"AI_BASE_URL": "http://ai.test:11434/v1/"})  # the same address
        new = save_changes(self.data, {"AI_BASE_URL": "http://new.test/v1", "AI_API_KEY": ""})
        self.assertEqual((new.ai_base_url, new.ai_api_key), ("http://new.test/v1", ""))

    def test_two_savers_lose_nothing(self):
        keys = ("POLL_SECONDS", "SETTLE_SECONDS", "AI_TIMEOUT_SECONDS", "AI_WAIT_HOURS")
        threads = [threading.Thread(target=save_changes, args=(self.data, {k: 77})) for k in keys]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        values = load_saved(self.data).values()
        self.assertEqual([values[k] for k in keys], [77] * 4)

    def test_busy(self):
        started, done = threading.Event(), threading.Event()

        def hold():
            with settings.lock(self.data):
                started.set()
                done.wait(5)

        t = threading.Thread(target=hold)
        t.start()
        started.wait(5)
        try:
            with mock.patch.object(store, "LOCK_WAIT", 0.1):
                with self.assertRaises(Busy):
                    save_changes(self.data, {"POLL_SECONDS": 300})
                err = io.StringIO()
                with contextlib.redirect_stderr(err):
                    self.assertEqual(main(["config"], self.env), 1)
                self.assertIn("being changed", err.getvalue())
        finally:
            done.set()
            t.join()

    def test_changes_described_without_secrets(self):
        old = load_saved(self.data)
        new = save_changes(self.data, {"MEALIE_TOKEN": "another-token", "DRY_RUN": False, "AI_TAG": ""})
        text = "; ".join(describe_changes(old, new))
        self.assertIn("DRY_RUN: true -> false", text)
        self.assertIn("MEALIE_TOKEN changed (hidden)", text)
        self.assertIn("-> (empty)", text)
        self.assertNotIn("another-token", text)


class LockTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "sub" / "x.json"

    def test_same_thread_may_nest_and_lock_is_released(self):
        with file_lock(self.path):
            with file_lock(self.path, timeout=0.1):
                pass
            blocked = []
            t = threading.Thread(target=lambda: blocked.append(self.try_lock()))
            t.start()
            t.join()
            self.assertEqual(blocked, [False])  # leaving the inner one kept the outer one
        self.assertTrue(self.try_lock())

    def try_lock(self):
        try:
            with file_lock(self.path, timeout=0.1):
                return True
        except Busy:
            return False

    def test_released_after_an_error(self):
        with self.assertRaises(RuntimeError):
            with file_lock(self.path):
                raise RuntimeError
        self.assertTrue(self.try_lock())

    def test_no_lock_file_made_for_reading(self):
        with file_lock(self.path, create=False):
            pass
        self.assertFalse(self.path.parent.exists())


if __name__ == "__main__":
    unittest.main()
