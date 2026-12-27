"""The other services, through Apprise: what would really be sent. Own-host ones (Gotify, Matrix, Home Assistant, email)
send to stand-ins on 127.0.0.1; for the hosted ones the HTTP call is replaced. No real account, no network."""

import email
import io
import json
import logging
import re
import socketserver
import threading
import unittest
from email.header import decode_header, make_header
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest import mock

from companion.my_notify import service_name
from companion.notify import NotifyError, make_notifier

try:
    import apprise  # noqa: F401
    import requests
except ImportError:  # the image has it
    apprise = None

LINK = "http://mealie.local/g/home/r/soup_one"
TITLE, TEXT = "Mealie Companion: a & <b>", "Soup <i> & _stew_ *hot*\nsecond line"
TOKEN = "Sekr3tT0ken" * 4
HOSTED = {
    "Discord": "discord://123456789012345678/" + "AbCdEf0123" * 6,
    "Telegram": "tgram://123456789:" + "A" * 35 + "/-1001234567",
    "Pushover": "pover://" + "u" * 30 + "@" + "a" * 30,
    "Slack": "slack://T00000000/B00000000/XXXXXXXXXXXXXXXXXXXXXXXX",
}
HOSTS = {"Discord": "discord.com", "Telegram": "api.telegram.org", "Pushover": "api.pushover.net", "Slack": "hooks.slack.com"}


class Stand:
    """One HTTP server that answers as Gotify, Matrix and Home Assistant need it."""

    def __init__(self):
        self.requests, self.status = [], 200
        stand = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def answer(self):
                body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
                stand.requests.append((self.command, self.path, dict(self.headers), json.loads(body) if body else None))
                reply = json.dumps({"access_token": "t", "user_id": "@me:x", "home_server": "x", "room_id": "!abc:x",
                                    "event_id": "e", "joined_rooms": ["!abc:x"], "versions": ["v1.1"]}).encode()
                self.send_response(stand.status)
                self.send_header("Content-Length", str(len(reply)))
                self.end_headers()
                self.wfile.write(reply)

            do_GET = do_POST = do_PUT = answer

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.at = f"127.0.0.1:{self.server.server_address[1]}"
        threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True).start()

    def stop(self):
        self.server.shutdown()
        self.server.server_close()


class Mailbox(socketserver.ThreadingTCPServer):
    daemon_threads = True

    def __init__(self):
        self.mail = []
        box = self

        class Handler(socketserver.StreamRequestHandler):
            def handle(self):
                self.wfile.write(b"220 stand-in\r\n")
                while line := self.rfile.readline():
                    word = line[:4].upper()
                    if word == b"DATA":
                        self.wfile.write(b"354 go\r\n")
                        data = b""
                        while (more := self.rfile.readline()) not in (b".\r\n", b""):
                            data += more
                        box.mail.append(email.message_from_bytes(data))
                    self.wfile.write(b"221 bye\r\n" if word == b"QUIT" else b"250 ok\r\n")

        super().__init__(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True).start()


@unittest.skipUnless(apprise, "Apprise is not installed")
class HostedTest(unittest.TestCase):
    def sent(self, name, message=TEXT, level="hard", url=""):
        calls = []

        def request(session, method, url, **kw):
            body = kw.get("json") or kw.get("data")
            calls.append((url, json.loads(body) if isinstance(body, str) else dict(body)))
            answer = requests.Response()
            answer.status_code, answer._content = 200, b"ok" if "slack" in url else b'{"ok": true, "status": 1}'
            return answer

        with mock.patch.object(requests.sessions.Session, "request", request):
            make_notifier(url or HOSTED[name]).send(TITLE, message, level, LINK)
        return calls

    @staticmethod
    def words(name, body):
        if name == "Slack":
            return body["attachments"][0]["text"]
        return body[{"Discord": "content", "Telegram": "text", "Pushover": "message"}[name]]

    def test_the_right_service_gets_title_text_and_link(self):
        for name, url in HOSTED.items():
            self.assertEqual(service_name(url), name)
            (to, body), = self.sent(name)
            self.assertIn(f"https://{HOSTS[name]}/", to, name)
            self.assertIn(LINK, self.words(name, body), name)
            self.assertIn("second line", self.words(name, body), name)
            said = json.dumps(body)
            self.assertIn("Mealie Companion", said, name)

    def test_text_is_not_read_as_html(self):
        (_, body), = self.sent("Telegram")
        self.assertIn("Soup &lt;i&gt; &amp; _stew_ *hot*", body["text"])
        self.assertIn("a &amp; &lt;b&gt;", body["text"])

    def test_the_level_is_passed_on(self):
        colours = {level: self.sent("Slack", level=level)[0][1]["attachments"][0]["color"] for level in ("hard", "warning", "review")}
        self.assertEqual(len(set(colours.values())), 3, colours)

    def test_a_long_message_goes_in_parts_within_the_limit_with_the_link(self):
        long = "".join(f"w{i} more line of text\n" for i in range(300))
        for name, limit in (("Discord", 2000), ("Telegram", 4096), ("Pushover", 1024)):
            calls = self.sent(name, long)
            self.assertGreater(len(calls), 1, name)
            for _, body in calls:
                self.assertLessEqual(len(self.words(name, body)), limit, name)
            self.assertIn(LINK, "".join(self.words(name, body) for _, body in calls), name)
            self.assertEqual(len(set(re.findall(r"w\d+", " ".join(self.words(name, body) for _, body in calls)))), 300, name)

    def test_who_chose_to_cut_keeps_that(self):
        (_, body), = self.sent("Discord", "x\n" * 3000, url=HOSTED["Discord"] + "?overflow=truncate")
        self.assertLessEqual(len(body["content"]), 2000)


@unittest.skipUnless(apprise, "Apprise is not installed")
class OwnHostTest(unittest.TestCase):
    def setUp(self):
        self.stand = Stand()
        self.addCleanup(self.stand.stop)

    def send(self, url):
        make_notifier(url).send(TITLE, TEXT, "hard", LINK)
        return self.stand.requests

    def test_gotify(self):
        url = f"gotify://{self.stand.at}/{TOKEN}"
        (method, path, headers, body), = self.send(url)
        self.assertEqual((service_name(url), method, path, headers["X-Gotify-Key"]), ("Gotify", "POST", "/message", TOKEN))
        self.assertEqual((body["title"], body["message"]), (TITLE, f"{TEXT}\n{LINK}"))

    def test_home_assistant(self):
        url = f"hassio://{self.stand.at}/{TOKEN}"
        (method, path, headers, body), = self.send(url)
        self.assertEqual((service_name(url), method, path), ("Home Assistant", "POST", "/api/services/persistent_notification/create"))
        self.assertEqual(headers["Authorization"], f"Bearer {TOKEN}")
        self.assertEqual((body["title"], body["message"]), (TITLE, f"{TEXT}\n{LINK}"))

    def test_matrix(self):
        for url in (f"matrix://me:{TOKEN}@{self.stand.at}/%23kitchen", f"matrix://{TOKEN}@{self.stand.at}/!abc:x"):
            self.stand.requests.clear()
            said = [body for _, path, _, body in self.send(url) if "/send/m.room.message" in path]
            self.assertEqual((service_name(url), len(said)), ("Matrix", 1))
            self.assertIn(LINK, said[0]["body"])
            self.assertIn("Mealie Companion", said[0]["body"])

    def test_email(self):
        box = Mailbox()
        self.addCleanup(box.server_close)
        self.addCleanup(box.shutdown)
        url = f"mailto://127.0.0.1:{box.server_address[1]}?from=companion@example.com&to=cook@example.com"
        make_notifier(url).send(TITLE, TEXT, "hard", LINK)
        mail, = box.mail
        self.assertEqual((service_name(url), mail["To"], str(make_header(decode_header(mail["Subject"])))),
                         ("Email", "cook@example.com", TITLE))
        parts = {p.get_content_type(): p.get_payload(decode=True).decode() for p in mail.walk() if not p.is_multipart()}
        self.assertIn(f"{TEXT}\n{LINK}", parts["text/plain"].replace("\r\n", "\n"))
        self.assertIn("Soup&nbsp;&lt;i&gt;", parts["text/html"])

    def test_a_refusal_is_reported_without_the_token(self):
        self.stand.status = 401
        out = io.StringIO()
        handler = logging.StreamHandler(out)
        notifiers = [make_notifier(f"{scheme}://{self.stand.at}/{TOKEN}") for scheme in ("gotify", "hassio")]
        logging.getLogger("apprise").addHandler(handler)
        self.addCleanup(logging.getLogger("apprise").removeHandler, handler)
        for notifier in notifiers:
            with self.assertRaises(NotifyError) as ctx:
                notifier.send(TITLE, TEXT, "hard")
            self.assertNotIn(TOKEN, str(ctx.exception))
        self.assertIn("401", out.getvalue())
        self.assertNotIn(TOKEN, out.getvalue())


if __name__ == "__main__":
    unittest.main()
