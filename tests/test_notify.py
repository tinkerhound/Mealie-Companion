"""Alert delivery: ntfy and plain webhooks against a local server; Apprise when missing."""

import base64
import io
import json
import logging
import socket
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from companion.log import RedactingFormatter
from companion.notify import (AppriseNotifier, NotifyError, NtfyNotifier, WebhookNotifier, addresses, make_notifier, make_notifiers)


class Capture:
    """A tiny server that records requests and answers with a set status and body."""

    def __init__(self):
        self.requests = []
        self.status = 200
        self.reply = b'{"id": "abc"}'
        capture = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_POST(self):
                body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
                capture.requests.append({"path": self.path, "headers": dict(self.headers),
                                         "body": json.loads(body) if body else None})
                self.send_response(capture.status)
                self.send_header("Content-Length", str(len(capture.reply)))
                self.end_headers()
                self.wfile.write(capture.reply)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True).start()

    @property
    def hostport(self):
        host, port = self.server.server_address[:2]
        return f"{host}:{port}"

    def stop(self):
        self.server.shutdown()
        self.server.server_close()


class NotifyTest(unittest.TestCase):
    def setUp(self):
        self.cap = Capture()
        self.addCleanup(self.cap.stop)

    def test_a_server_that_never_finishes_does_not_hold_the_sender(self):
        listener = socket.create_server(("127.0.0.1", 0))
        self.addCleanup(listener.close)

        def serve():
            conn, _ = listener.accept()
            with conn:
                try:
                    conn.recv(65536)
                    conn.sendall(b"HTTP/1.1 200 OK\r\n\r\n")
                    while True:
                        time.sleep(0.05)
                        conn.sendall(b" ")
                except OSError:
                    pass

        threading.Thread(target=serve, daemon=True).start()
        start = time.monotonic()
        with self.assertRaisesRegex(NotifyError, "timeout"):
            make_notifier(f"http://127.0.0.1:{listener.getsockname()[1]}/x", timeout=0.5).send("t", "m", "hard")
        self.assertLess(time.monotonic() - start, 5)

    def test_a_long_answer_is_delivered(self):
        self.cap.reply = b"x" * 1_500_000
        make_notifier(f"http://{self.cap.hostport}/x").send("t", "m", "hard")
        self.assertEqual(len(self.cap.requests), 1)

    def test_ntfy_topic_goes_in_the_body(self):
        n = make_notifier(f"ntfy://{self.cap.hostport}/my-secret-topic")
        self.assertIsInstance(n, NtfyNotifier)
        n.send("Mealie Companion: problem", "token rejected", "hard")
        req = self.cap.requests[0]
        self.assertEqual(req["path"], "/")
        self.assertEqual(req["body"]["topic"], "my-secret-topic")
        self.assertEqual(req["body"]["title"], "Mealie Companion: problem")
        self.assertEqual(req["body"]["priority"], 5)
        self.assertNotIn("Authorization", req["headers"])
        self.assertIn("my-secret-topic", n.secrets)

    def test_ntfy_access_token(self):
        make_notifier(f"ntfy://tk_abc123@{self.cap.hostport}/alerts").send("t", "m", "resolved")
        req = self.cap.requests[0]
        self.assertEqual(req["headers"]["Authorization"], "Bearer tk_abc123")
        self.assertEqual(req["body"]["tags"], ["white_check_mark"])

    def test_ntfy_token_in_query(self):
        make_notifier(f"ntfy://{self.cap.hostport}/alerts?token=tk_q").send("t", "m", "warning")
        self.assertEqual(self.cap.requests[0]["headers"]["Authorization"], "Bearer tk_q")

    def test_ntfy_user_and_password(self):
        make_notifier(f"ntfy://user:pa%40ss@{self.cap.hostport}/alerts").send("t", "m", "hard")
        auth = self.cap.requests[0]["headers"]["Authorization"]
        self.assertEqual(base64.b64decode(auth.split()[1]).decode(), "user:pa@ss")

    def test_ntfy_public_short_form(self):
        n = make_notifier("ntfys://long-random-topic")
        self.assertEqual(n._client.base_url, "https://ntfy.sh")
        self.assertEqual(n.topic, "long-random-topic")
        n = make_notifier("ntfys://ntfy.example.test/alerts")
        self.assertEqual(n._client.base_url, "https://ntfy.example.test")

    def test_ntfy_needs_one_topic(self):
        with self.assertRaises(ValueError):
            make_notifier("ntfys://ntfy.example.test/a/b")

    def test_webhook_json(self):
        n = make_notifier(f"http://{self.cap.hostport}/hook/s3cr3t?key=abcd")
        self.assertIsInstance(n, WebhookNotifier)
        n.send("Mealie Companion: problem", "token rejected", "hard")
        req = self.cap.requests[0]
        self.assertEqual(req["path"], "/hook/s3cr3t?key=abcd")
        self.assertEqual(req["body"]["level"], "hard")
        self.assertEqual(req["body"]["service"], "mealie-companion")

    def test_webhook_plain_text_reply_is_fine(self):
        self.cap.reply = b"ok"
        make_notifier(f"http://{self.cap.hostport}/hook").send("t", "m", "hard")

    def test_failure_does_not_reveal_the_address(self):
        self.cap.status = 500
        with self.assertRaises(NotifyError) as ctx:
            make_notifier(f"http://{self.cap.hostport}/hook/s3cr3t").send("t", "m", "hard")
        self.assertNotIn("s3cr3t", str(ctx.exception))
        self.assertIn("500", str(ctx.exception))

    def test_secrets_are_masked_in_logs(self):
        n = make_notifier(f"ntfy://tk_abc123@{self.cap.hostport}/my-secret-topic")
        fmt = RedactingFormatter("%(message)s", "")
        fmt.add_secrets(n.secrets)
        stream = io.StringIO()
        handler = logging.StreamHandler(stream)
        handler.setFormatter(fmt)
        logger = logging.getLogger("test.notify.mask")
        logger.addHandler(handler)
        logger.propagate = False
        logger.warning("topic my-secret-topic token tk_abc123")
        self.assertNotIn("my-secret-topic", stream.getvalue())
        self.assertNotIn("tk_abc123", stream.getvalue())

    def test_several_addresses(self):
        port = self.cap.server.server_port
        good, gone = f"http://127.0.0.1:{port}/hook-secret", "ntfy://127.0.0.1:1/topic-secret"
        both = make_notifiers(f"  {good}\n ntfy://127.0.0.1:{port}/alerts ")
        both.send("T", "M", "hard", link="http://m/r")
        self.assertEqual(sorted(r["path"] for r in self.cap.requests), ["/", "/hook-secret"])
        self.assertEqual(both.secrets, ["hook-secret", "alerts"])
        with self.assertLogs("companion", "WARNING") as logs:
            make_notifiers(f"{good} {gone}").send("T", "M", "hard")  # arrived somewhere: not sent again
        self.assertIn("address 2 (ntfy): network", logs.output[0])
        self.assertNotIn("secret", logs.output[0])
        self.assertEqual(len(self.cap.requests), 3)
        self.cap.status = 500
        with self.assertRaises(NotifyError) as ctx:
            make_notifiers(f"{good} {gone}").send("T", "M", "hard")
        self.assertIn("address 1 (http)", str(ctx.exception))
        self.assertNotIn("secret", str(ctx.exception))

    def test_problems_to_one_place_and_news_to_another(self):
        base = f"http://127.0.0.1:{self.cap.server.server_port}"
        split = make_notifiers(f"problems={base}/loud NEWS={base}/quiet {base}/all")
        for level, there in (("hard", "/loud"), ("soft", "/loud"), ("warning", "/loud"), ("resolved", "/loud"),
                             ("review", "/quiet"), ("activity", "/quiet"), ("summary", "/quiet")):
            self.cap.requests.clear()
            split.send("T", "M", level)
            self.assertEqual(sorted(r["path"] for r in self.cap.requests), sorted(["/all", there]), level)
        self.assertEqual([name for name, _ in split.each], ["address 1 (http, problems)", "address 2 (http, news)", "address 3 (http)"])
        self.assertEqual(split.secrets, ["loud", "quiet"])  # "all" is too short to hide
        self.cap.requests.clear()
        one = make_notifiers(f"problems={base}/loud")
        one.send("T", "M", "activity")  # for nobody: no failure
        self.assertEqual(self.cap.requests, [])
        self.cap.status = 500
        with self.assertRaises(NotifyError):
            one.send("T", "M", "hard")
        with self.assertRaises(NotifyError):  # the one for news does not count as "arrived somewhere"
            make_notifiers(f"problems={base}/loud news={base}/quiet").send("T", "M", "hard")
        for text in ("errors=https://a.test/secret", "https://a.test/x errors=https://a.test/secret", "problems=news=https://a.test/secret",
                     "problems= https://a.test/secret", "https://a.test/secret news=", "https://a.test/secret problems= https://a.test/x", "news="):
            with self.assertRaisesRegex(ValueError, "only problems= or news= can be before") as ctx:
                make_notifiers(text)
            self.assertNotIn("secret", str(ctx.exception))

    def test_which_addresses_are_refused(self):
        self.assertIsNone(make_notifiers("  "))
        self.assertIsInstance(make_notifiers("https://a.test/x"), WebhookNotifier)
        self.assertEqual(addresses("mailto://a:b@c.test?name=My App https://x/y"), ["mailto://a:b@c.test?name=My App", "https://x/y"])
        for text, why in (("https://a.test/x https://a.test/x", "twice"), (" ".join(f"https://a.test/{n}" for n in range(6)), "at most 5"),
                          ("ntfys://secret, ntfys://b", "no comma"),
                          ("https://a.test/x ntfys://a/secret/c", "address 2: ")):
            with self.assertRaises(ValueError) as ctx:
                make_notifiers(text)
            self.assertIn(why, str(ctx.exception))
            self.assertNotIn("secret", str(ctx.exception))
        # a person's own address is one address: it is checked as one
        self.assertEqual(make_notifier("https://a.test/x http://10.0.0.1/y")._client.base_url, "https://a.test")

    def test_no_url_no_notifier(self):
        self.assertIsNone(make_notifier(""))

    def test_other_schemes_need_apprise(self):
        try:
            import apprise  # noqa: F401
        except ImportError:
            with self.assertRaises(ValueError) as ctx:
                make_notifier("discord://id/token")
            self.assertIn("Apprise", str(ctx.exception))
        else:
            self.assertIsInstance(make_notifier("json://localhost/"), AppriseNotifier)


if __name__ == "__main__":
    unittest.main()
