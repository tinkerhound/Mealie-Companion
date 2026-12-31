import io
import os
import stat
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

from companion.web import settings_page
from companion.__main__ import main
from companion.config import ConfigError, load_config

TOKEN = "eyJhbGciOiJIUzI1NiJ9.fake-test-token.signature"
BASE = {"MEALIE_URL": "http://mealie.test:9925", "MEALIE_TOKEN": TOKEN}


def problems(env):
    with self_raises() as ctx:
        load_config(env)
    return ctx.exception.problems


class self_raises:
    def __enter__(self):
        return self

    def __exit__(self, kind, exc, tb):
        if kind is None:
            raise AssertionError("expected ConfigError")
        if not issubclass(kind, ConfigError):
            return False
        self.exception = exc
        return True


class ConfigTests(unittest.TestCase):
    def test_defaults(self):
        c = load_config(BASE)
        self.assertEqual(c.mealie_url, "http://mealie.test:9925")
        self.assertEqual((c.poll_seconds, c.settle_seconds, c.stale_seconds), (120, 60, 1800))
        self.assertEqual(c.parser, "nlp")
        self.assertEqual(c.min_confidence, 0.85)
        self.assertEqual(c.create_foods, "list")  # a new installation; one from before stays off: test_known_foods
        self.assertEqual(c.review_tag, "Needs review")
        self.assertFalse(c.backfill)
        self.assertTrue(c.dry_run)  # only a clear DRY_RUN=false lets Companion write
        self.assertEqual(c.notify_url, "")
        self.assertEqual(c.data_dir, Path("/data"))

    def test_trailing_slash_removed(self):
        self.assertEqual(load_config({**BASE, "MEALIE_URL": "https://x.test/mealie/"}).mealie_url, "https://x.test/mealie")

    def test_all_problems_reported_together(self):
        p = problems({"POLL_SECONDS": "abc", "PARSER": "gpt", "DRY_RUN": "maybe"})
        text = "\n".join(p)
        for name in ("MEALIE_URL", "MEALIE_TOKEN", "POLL_SECONDS", "PARSER", "DRY_RUN"):
            self.assertIn(name, text)

    def test_bad_urls(self):
        for url in ("mealie.test:9925", "ftp://x", "http://", "http://x/api", "http://x?a=1"):
            with self.subTest(url=url):
                self.assertTrue(problems({**BASE, "MEALIE_URL": url}))

    def test_booleans(self):
        for raw, want in (("TRUE", True), ("yes", True), ("1", True), ("off", False), ("0", False)):
            self.assertEqual(load_config({**BASE, "DRY_RUN": raw}).dry_run, want)

    def test_no_answer_about_the_dry_run_means_dry_run(self):
        for more in ({}, {"DRY_RUN": ""}, {"DRY_RUN": "  "}):
            self.assertTrue(load_config({**BASE, **more}).dry_run)

    def test_ai_tag_default_rename_and_off(self):
        self.assertEqual(load_config(BASE).ai_tag, "AI enhanced")
        self.assertEqual(load_config({**BASE, "AI_TAG": " Tidied "}).ai_tag, "Tidied")
        self.assertEqual(load_config({**BASE, "AI_TAG": ""}).ai_tag, "")

    def test_ai_tags_settings(self):
        c = load_config(BASE)
        self.assertEqual((c.ai_tags, c.tag_cleanup), (False, "approve"))
        ai = {**BASE, "AI_BASE_URL": "http://ai.test:11434/v1", "AI_MODEL": "m"}
        c = load_config({**ai, "AI_TAGS": "true", "TAG_CLEANUP": "Auto"})
        self.assertEqual((c.ai_tags, c.tag_cleanup), (True, "auto"))
        self.assertEqual(c.summary()["TAG_CLEANUP"], "auto")
        found = "\n".join(problems({**BASE, "AI_TAGS": "true", "TAG_CLEANUP": "sometimes"}))
        self.assertIn("AI_TAGS=true needs the AI", found)
        self.assertIn("TAG_CLEANUP must be one of", found)

    def test_ai_down_settings(self):
        c = load_config(BASE)
        self.assertEqual((c.ai_unavailable, c.ai_wait_hours, c.ai_catch_up), ("wait-then-continue", 6, True))
        self.assertTrue(c.ai_during_dry_run)
        self.assertFalse(load_config({**BASE, "AI_DURING_DRY_RUN": "false"}).ai_during_dry_run)
        c = load_config({**BASE, "AI_UNAVAILABLE": "Wait", "AI_WAIT_HOURS": "2", "AI_CATCH_UP": "false"})
        self.assertEqual((c.ai_unavailable, c.ai_wait_hours, c.ai_catch_up), ("wait", 2, False))
        with self.assertRaises(ConfigError) as ctx:
            load_config({**BASE, "AI_UNAVAILABLE": "skip", "AI_WAIT_HOURS": "0"})
        text = str(ctx.exception)
        self.assertIn("AI_UNAVAILABLE must be one of", text)
        self.assertIn("AI_WAIT_HOURS must be at least 1", text)
        with self.assertRaises(ConfigError) as ctx:
            load_config({**BASE, "AI_WAIT_HOURS": "six"})
        self.assertIn("whole number of hours", str(ctx.exception))

    def test_done_tag(self):
        self.assertEqual(load_config(BASE).done_tag, "")
        config = load_config({**BASE, "DONE_TAG": " Parsed ", "LEAVE_ALONE_TAG": "Hands off"})
        self.assertEqual(config.done_tag, "Parsed")
        self.assertIn("Parsed", config.own_tags)  # never tidied away, never picked by the AI
        for key in ("LEAVE_ALONE_TAG", "ONLY_TAG", "REVIEW_TAG", "AI_TAG", "EASY_TAG"):  # Mealie's tags are compared as loosely
            with self.assertRaisesRegex(ConfigError, f"DONE_TAG must be a tag of its own: it is the same as {key}"):
                load_config({**BASE, "DONE_TAG": "hands off", key: "Hands-Off"})
        for key in ("LEAVE_ALONE_TAG", "ONLY_TAG", "REVIEW_TAG", "AI_TAG", "EASY_TAG", "DONE_TAG"):
            with self.assertRaisesRegex(ConfigError, f"ARCHIVE_TAG must be a tag of its own: it is the same as {key}"):
                load_config({**BASE, "ARCHIVE_TAG": "old recipes", key: "Old-Recipes"})

    def test_a_new_name_of_a_tag_is_not_too_long(self):
        from companion.options import BY_KEY, OPTIONS, TAG_CHARS, TAG_KEYS, unseen
        self.assertEqual(set(TAG_KEYS), {o.key for o in OPTIONS if o.key.endswith("_TAG")})
        for key in TAG_KEYS:
            self.assertEqual(unseen(BY_KEY[key], "a" * TAG_CHARS), "")
            self.assertEqual(unseen(BY_KEY[key], "a" * (TAG_CHARS + 1)), f"{key} is too long for the name of a tag: at most 100 characters")
        self.assertEqual(load_config({**BASE, "ARCHIVE_TAG": "a" * 400}).archive_tag, "a" * 400)  # one from before does not stop the service

    def test_review_tag_empty_disables(self):
        self.assertEqual(load_config({**BASE, "REVIEW_TAG": ""}).review_tag, "")
        self.assertEqual(load_config({**BASE, "REVIEW_TAG": " Check me "}).review_tag, "Check me")

    def test_limits_have_a_lowest_and_a_highest(self):
        for key, low, high in (("RECIPES_PER_CHECK", 1, 100), ("ATTEMPTS_PER_RECIPE", 1, 10), ("SELF_TEST_MINUTES", 5, 60)):
            for bad in (str(low - 1), str(high + 1), "many"):
                self.assertIn(key, str(problems({**BASE, key: bad})))
            for good in (low, high):
                self.assertEqual(load_config({**BASE, key: str(good)}).value(key), good)
            self.assertIn(key, settings_page.MORE)  # in the closed "Advanced options" box

    def test_numbers_checked(self):
        self.assertTrue(problems({**BASE, "POLL_SECONDS": "5"}))
        self.assertTrue(problems({**BASE, "MIN_CONFIDENCE": "1.5"}))
        self.assertTrue(problems({**BASE, "MIN_CONFIDENCE": "0"}))
        self.assertTrue(problems({**BASE, "STALE_SECONDS": "100", "POLL_SECONDS": "120"}))
        self.assertEqual(load_config({**BASE, "MIN_CONFIDENCE": "0.9"}).min_confidence, 0.9)

    def test_ranges_setting(self):
        self.assertEqual(load_config(BASE).ranges, "text")
        for mode in ("text", "low", "middle", "middle-exact", "high", "MIDDLE"):
            with self.subTest(mode=mode):
                self.assertEqual(load_config({**BASE, "RANGES": mode}).ranges, mode.lower())
        self.assertTrue(problems({**BASE, "RANGES": "average"}))
        self.assertEqual(load_config({**BASE, "RANGES": "middle"}).summary()["RANGES"], "middle")

    def test_parser_case_insensitive(self):
        self.assertEqual(load_config({**BASE, "PARSER": "OpenAI"}).parser, "openai")


class TokenTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.file = Path(self.tmp.name) / "token"

    def env(self):
        return {"MEALIE_URL": "http://m.test", "MEALIE_TOKEN_FILE": str(self.file)}

    def test_token_file_with_newline(self):
        self.file.write_text(TOKEN + "\n")
        c = load_config(self.env())
        self.assertEqual(c.token, TOKEN)
        self.assertIn("MEALIE_TOKEN_FILE", c.token_source)

    def test_missing_empty_and_both(self):
        self.assertIn("does not exist", problems(self.env())[0])
        self.file.write_text("  \n")
        self.assertIn("empty", problems(self.env())[0])
        self.file.write_text(TOKEN)
        self.assertIn("not both", problems({**self.env(), "MEALIE_TOKEN": TOKEN})[0])

    @unittest.skipIf(os.geteuid() == 0, "root can read anything")
    def test_unreadable_file(self):
        self.file.write_text(TOKEN)
        self.file.chmod(0)
        self.addCleanup(self.file.chmod, stat.S_IRUSR | stat.S_IWUSR)
        self.assertIn("cannot be read", problems(self.env())[0])

    def test_token_with_spaces_rejected(self):
        self.file.write_text("abc def")
        self.assertIn("one line", problems(self.env())[0])


class SecretTests(unittest.TestCase):
    def test_secrets_never_shown(self):
        notify = "ntfys://tk_secretaccesstoken@ntfy.sh/very-long-random-topic"
        env = {**BASE, "NOTIFY_URL": notify}
        c = load_config(env)
        shown = repr(c) + str(c.summary())
        self.assertNotIn(TOKEN, shown)
        self.assertNotIn("tk_secret", shown)
        self.assertNotIn("random-topic", shown)
        self.assertIn("ntfys://", shown)

    def test_several_addresses_are_secret_each(self):
        c = load_config({**BASE, "NOTIFY_URL": "ntfys://ntfy.sh/first-topic https://hook.test/second-topic"})
        self.assertEqual(c.summary()["NOTIFY_URL"], "ntfys://***, https://*** (hidden)")
        self.assertIn("https://hook.test/second-topic", c.secrets())
        self.assertNotIn("topic", repr(c))
        c = load_config({**BASE, "NOTIFY_URL": "problems=ntfys://ntfy.sh/first-topic"})
        self.assertEqual(c.summary()["NOTIFY_URL"], "ntfys://*** (hidden)")
        self.assertIn("ntfys://ntfy.sh/first-topic", c.secrets())

    def test_errors_do_not_contain_token(self):
        p = problems({**BASE, "MEALIE_TOKEN": TOKEN + " extra"})
        self.assertNotIn(TOKEN, "\n".join(p))

    def test_config_command(self):
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.dict(os.environ, {**BASE, "NOTIFY_URL": "ntfy://topic-secret-123"}, clear=True):
            with redirect_stdout(out), redirect_stderr(err):
                code = main(["config"])
        self.assertEqual(code, 0)
        self.assertNotIn(TOKEN, out.getvalue())
        self.assertNotIn("topic-secret-123", out.getvalue())
        self.assertIn("settings are valid", out.getvalue())

    def test_config_command_reports_errors(self):
        err = io.StringIO()
        with mock.patch.dict(os.environ, {}, clear=True), redirect_stderr(err):
            self.assertEqual(main(["config"]), 1)
        self.assertIn("MEALIE_URL is required", err.getvalue())


if __name__ == "__main__":
    unittest.main()
