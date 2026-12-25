import io
import json
import random
import time
import unittest
from html import escape
from urllib.parse import quote

from companion.log import get_logger, hide, setup_logging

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

    def test_written_in_another_way(self):
        rnd = random.Random(7)
        keys = ["sk-proj-Zq7WmT4vXb9L", "mk+ab/cd=EFGH123456", 'a"b\\c\\\\d', "mk-\u00e9\u00e9n-\U0001F355", "100%25&<x>'y", "\\u0041bcd", "u0041\\u0041"]
        keys += ["".join(rnd.choice("abuX019-_./+=%&<>\"'\\é€\U0001F355") for _ in range(rnd.randint(4, 30))) for _ in range(300)]
        for key in keys:
            inner = json.dumps(key)[1:-1]
            ways = [key, inner, json.dumps(key, ensure_ascii=False)[1:-1], json.dumps(inner)[1:-1], inner.replace("/", "\\/"),
                    quote(key, safe=""), quote(key, safe="").lower() if key.islower() else key, quote(quote(key, safe=""), safe=""), escape(key),
                    "".join(f"&#{ord(c)};" for c in key), "".join(f"&#x{ord(c):X};" for c in key)]
            if "\\" not in key and "\U0001F355" not in key:
                ways.append("".join(f"\\u{ord(c):04X}" if i % 3 else c for i, c in enumerate(key)))
            for text in ways:
                left = hide(f"a {text} z", [key]).replace("\\", "")
                self.assertEqual(left, "a *** z", (key, text))
        latin = "mk-\u00e9\u00e9n-123"
        self.assertEqual(hide(latin.encode("latin-1").decode("utf-8", "replace"), [latin]), "***")
        self.assertEqual(hide("sk-proj-Zq7 and abc", ["sk-proj-Zq8", "abc"]), "sk-proj-Zq7 and abc")  # another key; one too short to look for
        self.assertNotIn("u0065yJ", self.log_text("%s", "\\u0065" + TOKEN[1:]))
        self.assertNotIn(TOKEN[1:], self.log_text("%s", "\\u0065" + TOKEN[1:]))

    def test_looking_for_it_never_takes_long(self):
        start = time.monotonic()
        for key, text in (("\\a" * 20 + "x", "\\\\a" * 12000), ("sk-abcdefgh", "\\" * 65000), ("%25" * 4 + "x", "%25" * 20000),
                          ("é" * 40, "\ufffd" * 39 + "x" + "é" * 30000), ("a" * 50, ("a" * 49 + "b") * 1000)):
            hide(text, [key])
        self.assertLess(time.monotonic() - start, 10)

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
