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


if __name__ == "__main__":
    unittest.main()
