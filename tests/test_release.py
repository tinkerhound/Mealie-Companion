"""The build, the release notes and the look for a newer version. GitHub is a small fake here."""

import json
import tempfile
import threading
import unittest
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from companion import __version__, release
from companion.config import save_changes
from companion.release import Build, Found, Updates, in_short, news, parse_notes, pieces, read_build
from companion.state import iso
from tests.test_web import NOW, WebTest

OLD, NEW, NEWEST = "a" * 40, "b" * 40, "c" * 40
MINE = Build("someone/a-fork", "dev", OLD, datetime(2026, 12, 14, 9, 0, tzinfo=timezone.utc), 7)
NOTES = """# Changelog

Not shown.

## Unreleased
### Added
- **One** thing, with `CODE` and
  a second line.
### Fixed
- Two.

## v0.9.0
Some words
on two lines.
"""
NEW_NOTES = NOTES.replace("### Fixed\n", "- <script>alert(1)</script> [a link](https://evil.example/x)\n### Fixed\n")


class FakeGitHub:
    """Answers like GitHub's API, and remembers what it was asked."""

    def __init__(self):
        self.runs = []
        self.release = None
        self.notes = NEW_NOTES
        self.status = 200
        self.asked, self.headers = [], []
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                url = urlsplit(self.path)
                fake.asked.append(url.path.removeprefix("/repos/someone/a-fork"))
                fake.headers.append(dict(self.headers))
                status, body = fake.answer(fake.asked[-1], parse_qs(url.query))
                self.send_response(status)
                self.end_headers()
                self.wfile.write(body if isinstance(body, bytes) else json.dumps(body).encode())

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_port}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def stop(self):
        self.server.shutdown()
        self.server.server_close()

    def answer(self, path, query):
        if self.status != 200:
            return self.status, {"message": "no"}
        if path == "/actions/workflows/image.yml/runs":
            assert query["status"] == ["success"]
            return 200, {"workflow_runs": self.runs}
        if path == "/contents/CHANGELOG.md":
            return 200, self.notes.encode()
        if path == "/releases/latest" and self.release:
            return 200, {"tag_name": self.release, "published_at": "2026-12-15T08:00:00Z"}
        if path.startswith("/commits/"):
            return 200, {"sha": NEW}
        return 404, {"message": "Not Found"}

    def add(self, number, sha, branch="dev", event="push"):
        self.runs.insert(0, {"run_number": number, "event": event, "head_branch": branch, "head_sha": sha,
                             "head_commit": {"timestamp": "2026-12-15T09:00:00Z"}})


class NotesTests(unittest.TestCase):
    def test_parse(self):
        self.assertEqual(parse_notes(NOTES), [
            ("Unreleased", [("Added", ["**One** thing, with `CODE` and a second line."]), ("Fixed", ["Two."])]),
            ("v0.9.0", [("", ["Some words on two lines."])])])
        self.assertEqual(parse_notes(""), [])

    def test_a_heading_that_is_there_twice_is_shown_once(self):
        text = "## v1\n### Fixed (dev)\n- One.\n### Added\n- Two.\n### Fixed (dev)\n- Three.\n## v0\n### Added\n- Four."
        self.assertEqual(parse_notes(text), [("v1", [("Fixed (dev)", ["One.", "Three."]), ("Added", ["Two."])]), ("v0", [("Added", ["Four."])])])
        self.assertEqual(news("", text), [("Fixed (dev)", ["One.", "Three."]), ("Added", ["Two.", "Four."])])

    def test_news_is_only_what_this_build_does_not_have(self):
        self.assertEqual([h for h, _ in news(NOTES, NEW_NOTES)], ["Added"])
        self.assertEqual(news(NEW_NOTES, NOTES), [])
        many = "## v1\n" + "\n".join(f"- line {n}" for n in range(release.MAX_NEWS + 50))
        self.assertEqual(sum(len(x) for _, x in news("", many)), release.MAX_NEWS)

    def test_pieces(self):
        self.assertEqual(pieces("**One** and `TWO`, see [this](https://x.example)."),
                         [("b", "One"), ("", " and "), ("code", "TWO"), ("", ", see "), ("", "this"), ("", ".")])
        self.assertEqual(pieces("2 * 3 ** 4"), [("", "2 * 3 ** 4")])

    def test_our_own_changelog_can_be_shown(self):
        versions = parse_notes(release.own_notes())
        self.assertTrue(all(len({h for h, _ in parts}) == len(parts) for _, parts in versions))
        self.assertTrue(versions and all(lines for _, parts in versions for _, lines in parts))


class BuildTests(unittest.TestCase):
    def read(self, text):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "build.json"
            path.write_text(text)
            return read_build(path)

    def test_read(self):
        b = self.read(json.dumps({"repo": "someone/a-fork", "ref": "dev", "commit": OLD, "date": "2026-12-14T04:00:00-05:00", "run": "7"}))
        self.assertEqual((b, iso(b.date)), (MINE, "2026-12-14T09:00:00Z"))
        self.assertTrue(b.known)
        self.assertEqual(in_short(b), f"{__version__} (dev, build aaaaaaa of 2026-12-14)")

    def test_unknown(self):
        empty = '{"repo":"","ref":"","commit":"","date":"","run":""}'  # docker build without the arguments
        for text in (empty, "", "[]", "{", '{"repo":"a/../b","commit":"zz","run":"-1"}'):
            with self.subTest(text):
                self.assertFalse(self.read(text).known)
        self.assertEqual(in_short(self.read(empty)), __version__)
        self.assertFalse(replace(MINE, ref="feature/x").known)

    def test_a_release_is_named_after_its_tag(self):
        b = replace(MINE, ref="v1.2.3-beta.1")
        self.assertEqual((b.version, b.known), ("1.2.3-beta.1", True))
        self.assertEqual(in_short(b), "1.2.3-beta.1 (build aaaaaaa of 2026-12-14)")


class LookTests(unittest.TestCase):
    def setUp(self):
        self.github = FakeGitHub()
        self.addCleanup(self.github.stop)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.data, self.time = Path(tmp.name), NOW

    def updates(self, build=MINE):
        return Updates(self.data, now=lambda: self.time, build=build, github=self.github.url, notes=lambda: NOTES)

    def test_newer(self):
        self.github.add(7, OLD), self.github.add(8, NEW)
        u = self.updates()
        self.assertTrue(u.look())
        f = u.found()
        self.assertEqual((f.newer, f.commit, f.answered, f.failed), (True, NEW, NOW, False))
        self.assertEqual([h for h, _ in f.news], ["Added"])
        self.assertEqual(self.updates().found(), f)  # after a restart, without asking
        sent = json.dumps(self.github.headers)
        self.assertNotIn("Authorization", sent)

    def test_the_same_or_an_older_one_is_the_latest(self):
        self.github.add(6, NEW)  # CI is not quite done with ours yet
        self.updates().look()
        self.assertIs(self.updates().found().newer, False)
        self.github.add(9, OLD)  # built again, the same code
        self.time += timedelta(days=1)
        self.updates().look()
        self.assertIs(self.updates().found().newer, False)
        self.assertNotIn("/contents/CHANGELOG.md", self.github.asked)

    def test_a_pull_request_makes_no_image(self):
        self.github.add(8, NEW, event="pull_request"), self.github.add(9, NEW, branch="main")
        self.updates().look()
        self.assertIs(self.updates().found().newer, False)

    def test_not_too_often(self):
        self.github.add(8, NEW)
        u = self.updates()
        self.assertTrue(u.look())
        self.assertFalse(u.look() or u.look(by_hand=True))
        self.time += timedelta(minutes=1)
        self.assertFalse(u.look())
        self.assertTrue(u.look(by_hand=True))
        self.assertEqual(self.github.asked.count("/contents/CHANGELOG.md"), 1)  # these notes were here already
        self.assertTrue(u.found().news)
        self.time += timedelta(hours=12)
        self.assertTrue(u.look())

    def test_no_answer_keeps_what_was_known(self):
        self.github.add(8, NEW)
        u = self.updates()
        u.look()
        for status in (403, 429, 500, 404):
            self.github.status = status
            self.time += timedelta(hours=12)
            self.assertTrue(u.look())
            f = u.found()
            self.assertEqual((f.newer, f.failed, f.answered, f.asked), (True, True, NOW, self.time))
        self.time += timedelta(hours=1)  # sooner than after a good answer
        self.assertTrue(u.look())

    def test_strange_answers(self):
        for runs in ("x", [{}], [{"run_number": "9", "event": "push", "head_branch": "dev", "head_sha": NEW}],
                     [{"run_number": 9, "event": "push", "head_branch": "dev", "head_sha": "../../x"}]):
            with self.subTest(runs):
                self.github.runs = runs
                self.time += timedelta(days=1)
                self.assertTrue(self.updates().look())
                self.assertEqual((self.updates().found().newer, self.updates().found().failed), (None, True))

    def test_after_an_update_the_old_answer_does_not_count(self):
        self.github.add(8, NEW)
        self.updates().look()
        after = self.updates(replace(MINE, commit=NEW, run=8))
        self.assertEqual(after.found(), Found())
        self.assertTrue(after.look())  # at once
        self.assertIs(after.found().newer, False)

    def test_damaged_file(self):
        for text in ("{", "[]", "{}", json.dumps({"of": OLD, "news": 3})):
            (self.data / release.UPDATE_FILE).write_text(text)
            self.assertEqual(self.updates().found(), Found())

    def test_an_unknown_build_never_asks(self):
        self.assertFalse(self.updates(Build()).look(by_hand=True))
        self.assertEqual(self.github.asked, [])

    def test_releases(self):
        mine = replace(MINE, ref="v1.9.0", run=0)
        for latest, newer in ((None, False), ("v1.9.0", False), ("v1.8.7", False), ("v1.10.0", True)):
            with self.subTest(latest):
                self.github.release = latest
                self.time += timedelta(days=1)
                u = self.updates(mine)
                u.look()
                self.assertIs(u.found().newer, newer)
        self.assertEqual((u.found().version, u.found().commit), ("1.10.0", NEW))
        key = release._version_key
        self.assertTrue(key("v1.0.0-beta.9") < key("v1.0.0-beta.10") < key("v1.0.0") < key("v1.0.1-beta.1"))


class PageTests(WebTest):
    def setUp(self):
        super().setUp()
        self.github = FakeGitHub()
        self.addCleanup(self.github.stop)

    def ready(self, build=MINE, **env):
        self.connected(**env)
        self.page.updates = Updates(self.data, now=self.page.now, build=build, github=self.github.url, notes=lambda: NOTES)
        return self.signed_in()

    def test_newer_one(self):
        self.github.add(8, NEW)
        b = self.ready()
        self.assertIn("Not checked yet", b.get("/version").text)
        self.assertNotIn("newer version of Companion", b.get("/").text)
        self.assertEqual(self.github.asked, [])  # looking at a page asks nobody
        self.assertEqual(b.post("/version", {}).status_code, 303)
        text = b.get("/version").text
        for part in ("Newer one available", "aaaaaaa", "bbbbbbb", "What the newer one brings", "<b>One</b>", "<code>CODE</code>",
                     "&lt;script&gt;", "a link", "https://github.com/someone/a-fork/commit/" + OLD):
            self.assertIn(part, text)
        self.assertNotIn("<script>alert", text)
        self.assertNotIn("evil.example", text)
        self.assertIn("newer version of Companion", b.get("/").text)
        self.assertIn('href="/version"', b.get("/settings").text)

    def test_latest(self):
        self.github.add(7, OLD)
        b = self.ready()
        b.post("/version", {})
        self.assertIn("You have the latest version", b.get("/version").text)
        self.assertNotIn("newer version of Companion", b.get("/").text)

    def test_switched_off(self):
        self.github.add(8, NEW)
        b = self.ready()
        b.post("/version", {})
        asked = len(self.github.asked)
        save_changes(self.data, {"UPDATE_CHECK": "false"})
        self.clock.now += 3600
        text = b.get("/version").text
        self.assertIn("Not checked", text)
        self.assertNotIn("Check now", text)
        self.assertIn("Two.", text)  # the notes of this build stay
        self.assertNotIn("newer version of Companion", b.get("/").text)
        self.assertFalse(self.page.look_for_update(by_hand=True))
        self.assertEqual(len(self.github.asked), asked)

    def test_unknown_build(self):
        text = self.ready(Build()).get("/version").text
        self.assertIn("no note about its build", " ".join(text.split()))
        self.assertNotIn("Check now", text)

    def test_only_with_the_right_to_the_settings(self):
        self.ready()
        robin = self.signed_in("robin")
        self.assertEqual(robin.get("/version").status_code, 403)

    def test_before_the_setup_nobody_is_asked(self):
        self.site()
        self.page.updates = Updates(self.data, build=MINE, github=self.github.url)
        self.assertFalse(self.page.look_for_update())
        self.assertEqual(self.github.asked, [])


if __name__ == "__main__":
    unittest.main()
