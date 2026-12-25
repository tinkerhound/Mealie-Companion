import io
import unittest

from companion.log import get_logger, setup_logging

TOKEN = "eyJhbGciOiJIUzI1NiJ9.fake-test-token.signature"


class RedactionTests(unittest.TestCase):
    def log_text(self, *args, exc=False):
        stream = io.StringIO()
        setup_logging("DEBUG", [TOKEN, "ntfys://tk_abc@ntfy.sh/topic"], stream=stream)
        log = get_logger("test")
        if exc:
            try:
                raise RuntimeError(f"request failed with token {TOKEN}")
            except RuntimeError:
                log.exception("boom")
        else:
            log.info(*args)
        return stream.getvalue()

    def test_secret_in_message_and_args(self):
        text = self.log_text("token is %s", TOKEN)
        self.assertNotIn(TOKEN, text)
        self.assertIn("***", text)

    def test_secret_in_traceback(self):
        text = self.log_text(exc=True)
        self.assertNotIn(TOKEN, text)
        self.assertIn("RuntimeError", text)

    def test_any_bearer_header(self):
        text = self.log_text("headers: Authorization: Bearer some.other-token_123")
        self.assertNotIn("some.other-token_123", text)

    def test_notify_url(self):
        self.assertNotIn("tk_abc", self.log_text("sending to ntfys://tk_abc@ntfy.sh/topic"))

    def test_normal_text_kept(self):
        self.assertIn("2 cups flour", self.log_text("parsed %s", "2 cups flour"))

    FORGED = "Soup\n2026-12-15 20:15:42 WARNING Failed sign-in from 8.8.8.8: wrong name or password"

    def test_a_name_never_starts_a_line_of_its_own(self):
        for brk in ("\n", "\r\n", "\r", "\x0b", "\x0c", "\x1c", "\x85", "\u2028", "\u2029"):
            with self.subTest(repr(brk)):
                text = self.log_text("On the web page: %s", self.FORGED.replace("\n", brk))
                self.assertEqual(len(text.splitlines()), 1, text)
                self.assertIn("Soup / 2026", text)

    def test_control_characters_are_shown_not_sent(self):
        self.assertIn(r"a\x1b[31mb\x00c\x9bd", self.log_text("%s", "a\x1b[31mb\x00c\x9bd"))
        self.assertIn("a\tb é \U0001F355", self.log_text("%s", "a\tb é \U0001F355"))

    def test_nor_in_a_traceback(self):
        stream = io.StringIO()
        setup_logging("DEBUG", [], stream=stream)
        try:
            try:
                raise ValueError(self.FORGED)
            except ValueError as exc:
                raise RuntimeError("second\n" + self.FORGED) from exc
        except RuntimeError:
            get_logger("test").exception("boom %s", self.FORGED)
        lines = stream.getvalue().splitlines()
        self.assertIn("boom Soup / 2026", lines[0])
        self.assertTrue(all(line.startswith("  ") or not line for line in lines[1:]), lines)
        self.assertFalse([line for line in lines if line.strip().startswith("2026-12-15")], lines)
        self.assertIn("  Traceback (most recent call last):", lines)  # still one line for each step
        self.assertTrue(any(line.strip().startswith('File "') for line in lines))
        self.assertTrue(any(line.startswith("  RuntimeError: second / Soup / 2026") for line in lines), lines)

    def test_a_secret_with_a_line_break(self):
        stream = io.StringIO()
        setup_logging("DEBUG", ["ntfy://one/\nntfy://two/"], stream=stream)
        log = get_logger("test")
        log.info("to %s", "ntfy://one/\nntfy://two/")
        try:
            raise RuntimeError("to ntfy://one/\nntfy://two/")
        except RuntimeError:
            log.exception("boom")
        self.assertNotIn("ntfy://", stream.getvalue().replace('"to ntfy://one/\\nntfy://two/"', ""))  # the line of code itself


if __name__ == "__main__":
    unittest.main()
