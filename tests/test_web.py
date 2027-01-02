"""The web page against the fake Mealie: first start, sign-in, Home, connect again."""

import contextlib
import html
import io
import json
import re
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

from companion import ai_pause
from companion import __main__ as main_mod
from companion.config import NotSetUp, copy_docker_values, load_config, load_saved, save_changes
from companion.history import TAG_DELETED, ActivityLog
from companion.log import get_logger
from companion.options import BY_KEY, OPTIONS
from companion.people import NO_ACCESS, PERMISSIONS, person_mark
from companion.state import State, acquire_lock, iso
from companion.store import WRITTEN, SnapshotStore, write_json
from companion.waiting import TagQueue
from companion.web import start_web, web_port
from companion.web.app import FORM_COOKIE, SESSION_COOKIE, create_app
from companion.web.settings_page import MORE, SLUGS
from companion.web.site import Site
from tests.fake_mealie import TOKEN, FakeMealie
from tests.test_web_guard import Clock

NOW = datetime(2026, 12, 15, 18, 0, tzinfo=timezone.utc)
HOME = "http://10.0.0.2:9926"
PASSWORD = "correct horse"


class WebTest(unittest.TestCase):
    def setUp(self):
        self.fake = FakeMealie().start()
        self.addCleanup(self.fake.stop)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.data = Path(tmp.name)
        self.fake.add_person("alex", PASSWORD, admin=True)
        self.fake.add_person("robin", PASSWORD)
        self.fake.add_person("companion", "bot-password", user=self.fake.user)
        self.clock = Clock()
        waits = mock.patch("companion.httpclient.pause")  # no real waiting between two tries
        waits.start(), self.addCleanup(waits.stop)
        self.logs = io.StringIO()
        import logging
        handler = logging.StreamHandler(self.logs)
        logger = get_logger()
        old = (logger.level, logger.propagate)
        logger.addHandler(handler), logger.setLevel("INFO")
        logger.propagate = False
        self.addCleanup(lambda: (logger.removeHandler(handler), logger.setLevel(old[0]),
                                 setattr(logger, "propagate", old[1])))

    def site(self, *, start=None):
        self.page = Site(self.data, start=start, tz=timezone.utc, now=lambda: NOW, clock=self.clock)
        self.app = create_app(self.page)
        return self.page

    def connected(self, **env):
        copy_docker_values(load_config({"DATA_DIR": str(self.data), "MEALIE_URL": self.fake.url,
                                        "MEALIE_TOKEN": TOKEN, "DRY_RUN": "false", **env}))
        return self.site()

    def browser(self, address="10.0.0.50", base=HOME):
        return Browser(self.app.test_client(), address, base)

    def signed_in(self, name="alex"):
        b = self.browser()
        self.assertEqual(b.sign_in(name).status_code, 303)
        return b


class Browser:
    def __init__(self, client, address, base):
        self.client, self.address, self.base = client, address, base

    def get(self, path, **headers):
        return self.client.get(path, base_url=self.base, headers=headers, environ_base={"REMOTE_ADDR": self.address})

    def post(self, path, data, page=None, **headers):
        text = self.get(page or path).get_data(as_text=True)
        found = re.search(r'name="form_token" value="(\w+)"', text)
        return self.raw_post(path, {"form_token": found.group(1) if found else "", **data}, **headers)

    def raw_post(self, path, data, **headers):
        return self.client.post(path, base_url=self.base, data=data, headers=headers,
                                environ_base={"REMOTE_ADDR": self.address})

    def sign_in(self, name, password=PASSWORD, **headers):
        return self.post("/sign-in", {"name": name, "password": password}, **headers)


class FirstStartTests(WebTest):
    def test_all_four_steps(self):
        site = self.site(start={"MEALIE_TOKEN": "", "PARSER": "brute", "NOTIFY_URL": "ntfy://h/topic-123"})
        b = self.browser()
        self.assertEqual(b.get("/").headers["Location"], "/setup")
        self.assertIn("Step 1 of 4", b.get("/setup").text)
        r = b.post("/setup", {"code": site.setup_code.lower()})
        self.assertEqual(r.headers["Location"], "/setup/mealie")
        self.assertEqual(b.get("/setup/account").headers["Location"], "/setup/mealie")  # not skipped
        r = b.post("/setup/mealie", {"url": self.fake.url.removeprefix("http://") + "/"})
        self.assertEqual(r.headers["Location"], "/setup/account")
        page = b.get("/setup/account").text
        self.assertIn("Found Mealie v3.33.0", page)
        self.assertIn('name="dry_run" checked', page)
        r = b.post("/setup/account", {"name": "companion", "password": "bot-password", "dry_run": "on"})
        self.assertEqual(r.headers["Location"], "/sign-in?done=1", r.text)
        self.assertTrue(site.connected.is_set())

        config = load_saved(self.data)
        self.assertEqual((config.mealie_url, config.dry_run, config.parser), (self.fake.url, True, "brute"))
        self.assertEqual(config.notify_url, "ntfy://h/topic-123")
        self.assertEqual(self.fake.api_tokens[1], (config.token, "Mealie Companion"))
        self.assertEqual((self.data / "secrets.yml").stat().st_mode & 0o777, 0o600)
        for file in self.data.rglob("*"):
            if file.is_file():
                self.assertNotIn("bot-password", file.read_text())
                self.assertEqual(config.token in file.read_text(), file.name == "secrets.yml", file)
        self.assertNotIn("bot-password", self.logs.getvalue())
        self.assertFalse((self.data / "status.json").exists())  # would look like a used data folder

        self.assertIn("Step 4 of 4", b.get("/sign-in?done=1").text)
        self.assertEqual(b.sign_in("alex").headers["Location"], "/")
        self.assertIn("Alex", b.get("/").text)
        self.assertEqual(b.get("/setup").headers["Location"], "/sign-in")  # closed for good
        self.assertEqual(b.get("/setup/account").headers["Location"], "/sign-in")

    def at_account(self, **start):
        site = self.site(start={"MEALIE_URL": self.fake.url, **start})
        b = self.browser()
        b.post("/setup", {"code": site.setup_code})
        self.assertIn(self.fake.url, b.get("/setup/mealie").text)  # filled in from Docker
        b.post("/setup/mealie", {"url": self.fake.url})
        return b

    def test_wrong_codes(self):
        site = self.site()
        b = self.browser()
        for _ in range(5):
            self.assertEqual(b.post("/setup", {"code": "AAAA-AAAA"}).status_code, 401)
        self.assertEqual(b.post("/setup", {"code": site.setup_code}).status_code, 429)
        self.assertEqual(b.get("/setup/mealie").headers["Location"], "/setup")

    def test_code_is_needed_in_this_browser(self):
        self.at_account()
        other = self.browser()
        self.assertEqual(other.get("/setup/account").headers["Location"], "/setup")
        self.assertEqual(other.raw_post("/setup/account", {"name": "x", "password": "y"}).status_code, 400)

    def test_only_from_home(self):
        self.site()
        self.assertEqual(self.browser("8.8.8.8").get("/setup").status_code, 403)
        self.assertEqual(self.browser("172.18.0.5").get("/setup", **{"X-Forwarded-For": "8.8.8.8"}).status_code, 403)
        self.assertEqual(self.browser().get("/setup").status_code, 200)

    def test_address_mistakes_are_explained(self):
        site = self.site()
        b = self.browser()
        b.post("/setup", {"code": site.setup_code})
        for url, words in (("", "Fill in"), ("ftp://x", "must start with"), ("http://127.0.0.1:9", "IP address"),
                           ("http://bad host", "not a valid address"), (self.fake.url + "/api", "without /api"),
                           (self.fake.url + "/other", "not Mealie")):
            with self.subTest(url):
                r = b.post("/setup/mealie", {"url": url})
                self.assertEqual(r.status_code, 400)
                self.assertIn(words, r.text)
        self.fake.fail_next("GET", "/api/app/about", ("redirect", "https://recipes.example.test/"))
        self.assertIn("final address", b.post("/setup/mealie", {"url": self.fake.url}).text)
        self.fake.fail_next("GET", "/api/app/about", ("body", b"<html>hello</html>"))
        self.assertIn("not Mealie", b.post("/setup/mealie", {"url": self.fake.url}).text)

    def test_untested_version_is_said(self):
        self.fake.version = "v9.0.0"
        self.assertIn("not tested with this version", self.at_account().get("/setup/account").text)

    def test_pasted_token_for_single_sign_on(self):
        b = self.at_account()
        self.assertIn("does not accept", b.post("/setup/account", {"token": "wrong-token"}).text)
        self.assertIn("one long line", b.post("/setup/account", {"token": "two words"}).text)
        self.assertEqual(b.post("/setup/account", {"token": f" {TOKEN} "}).status_code, 303)
        config = load_saved(self.data)
        self.assertEqual((config.token, config.dry_run), (TOKEN, False))  # the box was not ticked

    def test_wrong_password_saves_nothing(self):
        b = self.at_account()
        r = b.post("/setup/account", {"name": "companion", "password": "nope-nope"})
        self.assertEqual(r.status_code, 401)
        self.assertIn('value="companion"', r.text)
        self.assertNotIn("nope-nope", r.text + self.logs.getvalue())
        self.assertFalse((self.data / "settings.yml").exists())

    def test_mistake_in_a_docker_value_is_named(self):
        b = self.at_account(NOTIFY_URL="nothing://x")
        r = b.post("/setup/account", {"name": "companion", "password": "bot-password"})
        self.assertIn("NOTIFY_URL", r.text)
        self.assertFalse((self.data / "settings.yml").exists())

    def test_docker_decides_the_dry_run_box(self):
        self.assertFalse(self.site(start={"DRY_RUN": "false"}).dry_run_first)
        self.assertTrue(self.site(start={"DRY_RUN": "true"}).dry_run_first)
        self.assertTrue(self.site(start={}).dry_run_first)


class SignInTests(WebTest):
    def test_existing_install_only_asks_to_sign_in(self):
        self.connected()
        b = self.browser()
        self.assertEqual(b.get("/").headers["Location"], "/sign-in")
        page = b.get("/sign-in").text
        for secret in (self.fake.url, "3.33", "0.1.0", "Setup code"):
            self.assertNotIn(secret, page)
        r = b.sign_in("ALEX@example.test")
        self.assertEqual((r.status_code, r.headers["Location"]), (303, "/"))
        cookie = next(c for c in r.headers.getlist("Set-Cookie") if c.startswith(SESSION_COOKIE))
        self.assertIn("HttpOnly", cookie)
        self.assertIn("SameSite=Lax", cookie)
        self.assertNotIn("Secure", cookie)
        self.assertEqual(b.get("/").status_code, 200)
        self.assertEqual(b.get("/sign-in").headers["Location"], "/")
        self.assertNotIn(PASSWORD, self.logs.getvalue())

    def test_mealie_hears_who_is_really_signing_in(self):
        self.connected()
        self.signed_in()
        sent = next(r for r in self.fake.requests if r["path"] == "/api/auth/token")
        self.assertEqual(sent["for"], "10.0.0.50")

    def test_sign_out(self):
        self.connected()
        b = self.signed_in()
        sid = b.client.get_cookie(SESSION_COOKIE, domain="10.0.0.2").value
        self.assertEqual(b.post("/sign-out", {}, page="/").status_code, 303)
        b.client.set_cookie(SESSION_COOKIE, sid, domain="10.0.0.2")
        self.assertEqual(b.get("/").headers["Location"], "/sign-in")

    def test_limit_stays_below_mealies_lock(self):
        self.connected()
        for i in range(3):
            r = self.browser(f"10.0.1.{i}").sign_in("alex", "wrong-one")
        self.assertEqual(r.status_code, 429)
        self.assertIn("15 minutes", r.text)
        self.assertEqual(self.browser("10.0.2.1").sign_in("alex").status_code, 429)  # even the right one
        self.assertEqual(self.fake.people[0]["wrong"], 3)
        for minute in range(16, 600, 16):
            self.clock.now = 1000 + minute * 60
            self.browser(f"10.0.3.{minute % 250}").sign_in("alex", "wrong-one")
        self.assertEqual(self.fake.people[0]["wrong"], 4)  # Mealie locks at 5
        log = self.logs.getvalue()
        self.assertIn("Failed sign-in from 10.0.1.0: wrong name or password", log)
        self.assertIn("Failed sign-in from 10.0.2.1: too many tries", log)
        self.assertNotIn("wrong-one", log)

    def test_limit_can_be_changed_while_running(self):
        self.connected()
        path = self.data / "settings.yml"
        path.write_text(path.read_text().replace("SIGNIN_TRIES: 3", "SIGNIN_TRIES: 1")
                        .replace("SIGNIN_WAIT_MINUTES: 15", "SIGNIN_WAIT_MINUTES: 40"))
        r = self.browser().sign_in("alex", "wrong-one")
        self.assertIn("40 minutes", r.text)

    def test_owner_gets_one_message_about_wrong_passwords(self):
        self.connected(NOTIFY_URL="ntfy://h/topic-123")
        sent, done = [], threading.Event()
        notifier = mock.Mock(send=lambda *a: (sent.append(a), done.set()))
        with mock.patch("companion.web.site.check_notify_url", return_value=notifier):
            for name in ("alex", "robin"):
                for i in range(3):
                    self.browser(f"10.0.{len(name)}.{i}").sign_in(name, "wrong-one")
            self.assertTrue(done.wait(5))
            time.sleep(0.1)
        self.assertEqual(len(sent), 1)
        self.assertIn("10.0.4.2", sent[0][1])

    def test_message_can_be_switched_off(self):
        site = self.connected(NOTIFY_URL="ntfy://h/topic-123", NOTIFY_SIGNIN="off")
        with mock.patch("companion.web.site.check_notify_url") as make:
            for i in range(3):
                self.browser(f"10.0.4.{i}").sign_in("alex", "wrong-one")
        make.assert_not_called()
        self.assertEqual(site._next_alert, 0.0)

    def test_locked_and_single_sign_on_accounts(self):
        self.connected()
        self.fake.people[0]["wrong"] = 5
        self.assertIn("locked this account", self.browser().sign_in("alex").text)
        self.fake.add_person("sso", PASSWORD, admin=True, sso=True)
        self.assertIn("single sign-on", self.browser().sign_in("sso").text)

    def test_mealie_down(self):
        self.connected()
        for _ in range(5):  # not counted as wrong
            self.fake.fail_next("POST", "/api/auth/token", 500)
            self.assertEqual(self.browser().sign_in("alex").status_code, 502)
        self.signed_in()

    def test_what_mealie_says_is_not_repeated(self):
        self.connected()
        self.fake.fail_next("POST", "/api/auth/token", ("body", PASSWORD.encode()))
        r = self.browser().sign_in("alex")
        self.assertEqual(r.status_code, 502)
        self.assertNotIn(PASSWORD, r.text + self.logs.getvalue())

    def test_not_an_admin(self):
        self.connected()
        b = self.signed_in("robin")
        for path in ("/", "/connect"):
            r = b.get(path)
            self.assertEqual(r.status_code, 403)
            self.assertIn("ask your household admin", r.text)
        r = b.raw_post("/connect", {"token": TOKEN})
        self.assertIn(r.status_code, (400, 403))

    def test_another_mealie_group(self):
        self.connected()
        self.fake.add_person("other", PASSWORD, admin=True, group_id="another-group")
        r = self.browser().sign_in("other")
        self.assertEqual(r.status_code, 403)
        self.assertNotIn(SESSION_COOKIE, str(r.headers))

    def test_lost_admin_and_removed_user(self):
        self.connected()
        b = self.signed_in()
        person = self.fake.people[0]["user"]
        person["admin"] = False
        self.assertEqual(b.get("/").status_code, 200)  # asked again every few minutes
        self.clock.now += 301
        self.assertEqual(b.get("/").status_code, 403)
        person["admin"] = True
        self.clock.now += 301
        self.assertEqual(b.get("/").status_code, 200)
        self.fake.fail_next("GET", "/api/users/self", 503)
        self.clock.now += 301
        self.assertEqual(b.get("/").status_code, 200)  # Mealie down: stays signed in
        self.fake.tokens.clear()
        self.clock.now += 301
        self.assertEqual(b.get("/").headers["Location"], "/sign-in")

    def test_session_ends_with_mealies(self):
        self.connected()
        b = self.signed_in()
        self.clock.now += 48 * 3600 + 1
        self.assertEqual(b.get("/").headers["Location"], "/sign-in")

    def test_token_never_goes_to_a_new_address(self):
        self.connected()
        b = self.signed_in()
        other = FakeMealie().start()
        self.addCleanup(other.stop)
        path = self.data / "settings.yml"
        path.write_text(path.read_text().replace(self.fake.url, other.url))
        self.clock.now += 301
        self.assertEqual(b.get("/").headers["Location"], "/sign-in")
        self.assertEqual(other.requests, [])


class ProtectionTests(WebTest):
    def test_every_page_needs_an_admin_unless_listed(self):
        self.connected()
        b = self.browser()
        for rule in self.app.url_map.iter_rules():
            if rule.endpoint in ("static", "sign_in", "sign_out"):
                continue
            with self.subTest(rule.rule):
                r = b.get(rule.rule)
                if rule.endpoint.startswith("api_"):  # for access keys: see test_api
                    self.assertTrue(rule.rule.startswith("/api/v1/"))
                    self.assertEqual((r.status_code, r.json["error"]), (401, "no_key"))
                    continue
                self.assertEqual((r.status_code, r.headers["Location"]), (302, "/sign-in"))

    def test_forms_need_their_token_and_our_origin(self):
        self.connected()
        b = self.browser()
        good = {"name": "alex", "password": PASSWORD}
        self.assertEqual(b.raw_post("/sign-in", good).status_code, 400)
        self.assertEqual(b.raw_post("/sign-in", {**good, "form_token": "x"}).status_code, 400)
        for origin in ("http://evil.example", "null", "http://10.0.0.2:9925"):
            self.assertEqual(b.sign_in("alex", Origin=origin).status_code, 400)
        self.assertEqual(self.fake.count("POST"), 0)
        self.assertEqual(b.sign_in("alex", Origin=HOME).status_code, 303)

    def test_unknown_host_name(self):
        self.connected(PUBLIC_ADDRESS="https://companion.example.test")
        self.assertEqual(self.browser(base="http://evil.example").get("/sign-in").status_code, 421)
        self.assertEqual(self.browser(base="https://companion.example.test").get("/sign-in").status_code, 200)

    def test_https_cookie_behind_the_proxy(self):
        self.connected(PUBLIC_ADDRESS="https://companion.example.test", TRUSTED_PROXY="172.18.0.5")
        b = self.browser("172.18.0.5", "https://companion.example.test")
        r = b.sign_in("alex", "wrong-one", **{"X-Forwarded-For": "198.51.100.7", "X-Forwarded-Proto": "https"})
        self.assertIn("Failed sign-in from 198.51.100.7", self.logs.getvalue())
        r = b.sign_in("alex")
        self.assertTrue(all("Secure" in c for c in r.headers.getlist("Set-Cookie")))

    def test_proxy_that_is_not_trusted_is_mentioned_once(self):
        self.connected()
        for _ in range(3):
            self.browser("172.18.0.5").get("/sign-in", **{"X-Forwarded-For": "198.51.100.7"})
        self.assertEqual(self.logs.getvalue().count("not in TRUSTED_PROXY"), 1)

    def test_headers(self):
        self.connected()
        for path in ("/sign-in", "/nothing-here", "/static/style.css"):
            r = self.browser().get(path)
            self.assertIn("default-src 'none'", r.headers["Content-Security-Policy"])
            self.assertEqual(r.headers["X-Frame-Options"], "DENY")
            r.close()
        self.assertEqual(self.browser().get("/sign-in").headers["Cache-Control"], "no-store")

    def test_pages_fit_the_content_policy(self):
        """No inline scripts or styles, no outside files: the browser would refuse them."""
        folder = Path(main_mod.__file__).parent / "web"
        for file in (folder / "templates").glob("*.html"):
            text = file.read_text()
            self.assertNotRegex(text, r"<script(?! src=\"\{\{ asset\()|<style|\sstyle=|\son\w+=|src=\"http", file.name)
        self.assertNotRegex((folder / "static" / "style.css").read_text(), r"@import|url\(")

    def test_appearance_is_kept_in_the_browser(self):
        self.connected()
        b = self.signed_in()
        self.assertNotIn("data-theme", b.get("/").text)
        r = b.post("/view", {"theme": "dark", "back": "/settings/ai"}, page="/")
        self.assertEqual((r.status_code, r.headers["Location"]), (303, "/settings/ai"))
        text = b.get("/").text
        self.assertIn('data-theme="dark"', text)
        b.post("/sign-out", {}, page="/")
        self.assertIn('data-theme="dark"', b.get("/sign-in").text)  # also when signed out
        self.assertEqual(self.signed_in().get("/").text.count("data-theme"), 0)  # another browser
        r = b.sign_in("alex")
        for bad in ({"theme": "<script>"}, {"menu": "slim"}):
            r = b.post("/view", {**bad, "back": "//evil.example"}, page="/")
            self.assertEqual((r.headers["Location"], r.headers.getlist("Set-Cookie")), ("/", []))
        b.post("/view", {"theme": "auto"}, page="/")
        self.assertNotIn("data-theme", b.get("/").text)

    def test_license_and_source_on_every_page(self):
        self.connected()
        for page in (self.browser().get("/sign-in"), self.signed_in().get("/"), self.signed_in("robin").get("/"),
                     self.browser().get("/nothing-here")):
            if page.status_code != 302:
                self.assertIn("AGPL-3.0 license", page.text)
                self.assertIn("Source code", page.text)

    def test_script_only_from_our_own_file(self):
        self.connected()
        r = self.signed_in().get("/")
        self.assertIn("script-src 'self';", r.headers["Content-Security-Policy"])
        src = re.search(r'<script src="([^"]+)" defer></script>', r.text).group(1)
        file = self.browser().get(src)
        self.assertIn("javascript", file.headers["Content-Type"])
        file.close()

    def test_both_dark_blocks_are_the_same(self):
        css = (Path(main_mod.__file__).parent / "web/static/style.css").read_text()
        blocks = re.findall(r"\{(color-scheme:dark;[^}]*)\}", css)
        self.assertEqual(len(blocks), 2)
        self.assertEqual(*blocks)

    def test_crash_shows_no_details(self):
        self.connected()
        b = self.signed_in()
        with mock.patch("companion.web.app.home.build", side_effect=RuntimeError("secret detail")):
            r = b.get("/")
        self.assertEqual(r.status_code, 500)
        self.assertNotIn("secret detail", r.text)
        self.assertIn("secret detail", self.logs.getvalue())


class HomeTests(WebTest):
    def status(self, **changes):
        write_json(self.data / "status.json", {
            "startedAt": iso(NOW - timedelta(days=1)), "updatedAt": iso(NOW), "staleSeconds": 1800,
            "lastGoodCycle": iso(NOW - timedelta(minutes=1)), "lastCycle": {"at": iso(NOW - timedelta(minutes=1))},
            "mealieVersion": "v3.33.0", "dryRun": False, "ai": {"stage": "off"}, "problems": [], **changes})

    def home(self, **env):
        self.connected(**env)
        return self.signed_in().get("/").text

    def snapshot(self, rid, name, at, feature="parse", status=WRITTEN, **more):
        SnapshotStore(self.data).save({"recipeId": rid, "slug": name.lower().replace(" ", "-"), "name": name,
                                       "feature": feature, "status": status, "old": {}, "sent": {}, **more}, now=at)

    def test_nothing_yet(self):
        page = self.home()
        self.assertIn("Starting", page)
        self.assertIn('class="big start"', page)
        self.assertIn("Nothing is waiting", page)
        self.assertIn("has not changed anything yet", page)

    def test_all_good(self):
        self.status()
        self.snapshot("r1", "Lemon Orzo", NOW - timedelta(hours=1))
        self.snapshot("r1", "Lemon Orzo", NOW - timedelta(minutes=50), "tags")
        self.snapshot("r2", "Oat Muffins", NOW - timedelta(hours=2))
        self.snapshot("r3", "Old Chili", NOW - timedelta(days=1))
        self.snapshot("r4", "Failed Pie", NOW - timedelta(hours=3), status="failed")
        page = self.home()
        self.assertIn("All good", page)
        self.assertIn('class="big ok"', page)
        self.assertIn("Last check 1 minute ago. 2 recipes changed today.", page)
        self.assertIn(f'href="{self.fake.url}/g/home/r/lemon-orzo"', page)
        self.assertIn("Yesterday, 18:00", page)
        self.assertIn("Failed, nothing changed", page)
        self.assertIn("Connected", page)
        self.assertNotIn("Dry run is on", page)

    def test_added_and_removed_bubbles(self):
        self.status()
        tags = {"old": {"tags": [{"name": "Coal"}, {"name": "<b>Old</b>"}]}, "sent": {"tags": [{"name": "Main"}]}}
        self.snapshot("r1", "Lemon Orzo", NOW, "tags", status="undone", **tags)
        page = self.home()
        self.assertIn('<span class="sm ok">Added</span><span class="pill ok">Main</span></span>', page)
        self.assertIn('<span class="sm bad">Removed</span><span class="pill bad">Coal</span>'
                      '<span class="pill bad">&lt;b&gt;Old&lt;/b&gt;</span></span>', page)
        self.assertIn('<span class="pill">Undone since</span>', page)
        self.assertNotIn("+Main", page)

    def test_failed_change_has_no_bubbles(self):
        self.status()
        self.snapshot("r1", "Lemon Orzo", NOW, "tags", status="failed", sent={"tags": [{"name": "Main"}]})
        page = self.home()
        self.assertIn("Failed, nothing changed", page)
        self.assertNotIn(">Added<", page)

    def test_own_mealie_link(self):
        self.status()
        self.snapshot("r1", "Lemon Orzo", NOW)
        page = self.home(MEALIE_LINK="https://recipes.example.test")
        self.assertIn('href="https://recipes.example.test/g/home/r/lemon-orzo"', page)
        self.assertNotIn(self.fake.url, page)

    def test_recipe_text_is_only_text(self):
        self.status()
        self.snapshot("r1", "<script>alert(1)</script>", NOW)
        TagQueue(self.data).want_name("<img src=x>", kind="tag", recipe_id="r1", recipe_name="x", now=NOW)
        page = self.home()
        self.assertNotIn("<script>", page)
        self.assertNotIn("<img src=x>", page)
        self.assertIn("&lt;script&gt;", page)

    def test_waiting_list(self):
        self.status()
        for i in range(7):
            TagQueue(self.data).want_name(f"Name {i}", kind="tag", recipe_id="r1", recipe_name="Pie",
                                          now=NOW + timedelta(seconds=i))
        page = self.home()
        self.assertIn("recipes changed today. 7 things need your OK.</p>", page)
        self.assertIn("<h2>Needs your OK</h2>", page)
        self.assertNotIn("All good", page)  # Companion is fine, but you are not done
        self.assertIn('class="big look"', page)
        self.assertIn("7 new names", page)
        self.assertIn('href="/waiting">Look at them</a>', page)
        self.assertIn('<span class="num">7<', page)

    def test_problems_dry_run_and_ai(self):
        self.status(problems=[{"code": "mealie_unreachable", "level": "soft", "message": "Mealie is away"}],
                    dryRun=True, ai={"stage": "on", "answering": False})
        page = self.home(DRY_RUN="true", AI_BASE_URL="http://ai.test/v1", AI_MODEL="small:1b", AI_TAGS="true")
        self.assertIn('class="big bad"', page)
        for words in ("<h2>Mealie is not answering</h2>", "Mealie is away", "Not reachable", "Not answering",
                      "Dry run is on"):
            self.assertIn(words, page)
        self.assertNotIn("changed today", page)

    def test_boxes_open_their_settings(self):
        self.status()
        site = self.connected(AI_BASE_URL="http://ai.test/v1", AI_MODEL="small:1b", AI_TAGS="true")
        b = self.signed_in()
        page = b.get("/").text
        for slug in ("mealie", "ai", "notifications"):
            self.assertIn(f'<a href="/settings/{slug}" class="card">', page)
            self.assertEqual(b.get(f"/settings/{slug}").status_code, 200)
        self.assertNotIn("small:1b", page)  # long names do not fit; it is in the settings
        self.signed_in("robin")  # known from now on
        for can, links in ((["see"], ()), (["see", "settings"], ("mealie", "ai"))):  # notifications: admins only
            with self.subTest(can=can):
                people = site.people
                uid = next(p["user"]["id"] for p in self.fake.people if p["user"]["username"] == "robin")
                people.save_person(uid, NO_ACCESS, {k: k in can for k in PERMISSIONS}, person_mark(people.load(), uid))
                page = self.signed_in("robin").get("/").text
                self.assertEqual(re.findall(r'<a href="/settings/([a-z]+)" class="card">', page), list(links))

    def test_ai_is_not_ready_before_the_first_check(self):
        self.status(ai={"stage": "on", "answering": True}, lastCycle=None, lastGoodCycle=None)
        page = self.home(AI_BASE_URL="http://ai.test/v1", AI_MODEL="small:1b", AI_TAGS="true")
        self.assertEqual(page.count(">Not checked yet<"), 2)  # Mealie and the AI
        self.assertNotIn(">Ready<", page)

    def test_color_of_the_top_box(self):
        ai = {"AI_BASE_URL": "http://ai.test/v1", "AI_MODEL": "small:1b", "AI_TAGS": "true"}
        down = {"stage": "on", "answering": False}

        def problem(level, code="x"):
            return {"problems": [{"code": code, "level": level, "message": "Hm"}]}
        for tone, title, status, env in (
                ("ok", "All good", {}, {}),
                ("ok", "All good", {"ai": {"stage": "on", "answering": True}}, ai),
                ("ok", "All good", {"ai": down}, {}),  # the AI is switched off since
                ("look", "Needs a look", problem("warning"), {}),
                ("bad", "The AI is not answering", {"ai": down}, ai),
                ("bad", "The AI is not answering", {"ai": down, **problem("warning")}, ai),
                ("bad", "Mealie is not answering", {"ai": down, **problem("soft", "mealie_unreachable")}, ai),
                ("bad", "Something is wrong", problem("soft", "cycle_error"), {}),
                ("bad", "Something is wrong", problem("hard", "token"), {})):
            with self.subTest(title=title, status=status):
                for file in ("settings.yml", "secrets.yml"):  # else the first settings stay
                    (self.data / file).unlink(missing_ok=True)
                self.status(**status)
                page = self.home(**env)
                self.assertIn(f'<div class="big {tone}"><svg class="i"', page)
                self.assertIn(f"<h2>{title}</h2>", page)
                self.assertNotIn('d=""', page)  # every state has its own icon

    def test_a_paused_ai_is_shown_calmly(self):
        ai = {"AI_BASE_URL": "http://ai.test/v1", "AI_MODEL": "small:1b", "AI_TAGS": "true"}
        self.status(ai={"stage": "on", "answering": False})
        ai_pause.start(self.data, "overloaded", "Many <b>jobs</b>", 15, NOW)
        page = self.home(**ai)
        for words in ('<div class="big ok">', "<h2>All good</h2>", "The AI is paused: it has too much to do (“Many &lt;b&gt;jobs&lt;/b&gt;”).",
                      '<span class="pill ">Paused</span>'):
            self.assertIn(words, page)
        self.assertNotIn("Not answering", page)
        self.assertNotIn("<b>jobs", page)
        ai_pause.start(self.data, "", "", 15, NOW)
        self.assertIn("The AI is paused. Companion goes on by itself after that. Nothing waits for it now.", self.home(**ai))
        ai_pause.end(self.data, NOW)
        self.assertIn("<h2>The AI is not answering</h2>", self.home(**ai))
        ai_pause.start(self.data, "", "", 15, NOW - timedelta(minutes=16))  # over by itself
        self.assertIn("<h2>The AI is not answering</h2>", self.home(**ai))
        ai_pause.start(self.data, "", "x", 15, NOW)
        self.status(ai={"stage": "on", "answering": True}, problems=[{"code": "x", "level": "hard", "message": "Hm"}])
        self.assertIn('<div class="big bad">', self.home(**ai))  # a real problem stays red

    def test_a_paused_ai_that_is_off_is_not_mentioned(self):
        self.status(ai={"stage": "off"})
        ai_pause.start(self.data, "", "x", 15, NOW)
        self.assertNotIn("aused", self.home())

    def test_skipped_recipes_are_shown(self):
        self.status()
        state = State.load(self.data)
        state.set_cutoff(None, reason="test")
        state.add_skip("r1", name="Pot <b>Roast</b>", updated_at="x", reason="locked by its owner", now=NOW)
        state.save()
        page = self.home()
        for words in ("Needs a look", "1 recipe was skipped.", "Pot &lt;b&gt;Roast", "locked by its owner"):
            self.assertIn(words, page)

    def test_stuck_service_is_not_all_good(self):
        self.status(lastGoodCycle=iso(NOW - timedelta(hours=2)), lastCycle={"at": iso(NOW - timedelta(hours=2))})
        page = self.home()
        self.assertIn("Something is wrong", page)
        self.assertIn('class="big bad"', page)
        self.assertIn("no good cycle for 120 min", page)
        self.assertIn("Last check 2 hours ago", page)

    def test_damaged_files_do_not_break_the_page(self):
        self.status()
        (self.data / "waiting").mkdir()
        (self.data / "waiting" / "tags.json").write_text("{broken")
        folder = self.data / "snapshots" / "r1"
        folder.mkdir(parents=True)
        (folder / "20261215T170000.000000Z-parse.json").write_text("[]")
        self.assertIn("Waiting", self.home())
        self.assertEqual((self.data / "waiting" / "tags.json.damaged").read_text(), "{broken")

    def test_other_events(self):
        self.status()
        ActivityLog(self.data).add(TAG_DELETED, now=NOW - timedelta(minutes=5), name="Coal", reason="junk")
        self.assertIn("Deleted the unused tag Coal", self.home())


class ConnectAgainTests(HomeTests):
    """Only the helpers of HomeTests, plus these."""

    def test_new_token_old_one_removed_rest_kept(self):
        site = self.site(start={"POLL_SECONDS": "77"})
        b = self.browser()
        b.post("/setup", {"code": site.setup_code})
        b.post("/setup/mealie", {"url": self.fake.url})
        b.post("/setup/account", {"name": "companion", "password": "bot-password"})
        old = load_saved(self.data).token
        b.sign_in("alex")
        self.status(problems=[{"code": "token", "level": "hard", "message": "Mealie refused the token"}])
        page = b.get("/").text
        self.assertIn("Connect again", page)
        self.assertIn("Something is wrong", page)
        self.assertEqual(b.post("/connect", {"name": "companion", "password": "no"}).status_code, 401)
        r = b.post("/connect", {"name": "companion", "password": "bot-password"})
        self.assertEqual(r.headers["Location"], "/?connected=1", r.text)
        config = load_saved(self.data)
        self.assertNotEqual(config.token, old)
        self.assertEqual(config.poll_seconds, 77)
        self.assertEqual(list(self.fake.api_tokens), [2])
        self.assertNotIn(old, self.fake.tokens)
        self.assertIn(config.token, self.fake.tokens)

    def test_admin_can_get_in_while_the_token_is_dead(self):
        self.connected()
        self.fake.token = "another-token"
        b = self.signed_in()
        self.assertEqual(b.get("/connect").status_code, 200)
        self.assertIn("lost its connection", self.browser().sign_in("robin").text)


for _name in [n for n in dir(HomeTests) if n.startswith("test_")]:
    setattr(ConnectAgainTests, _name, None)


class SettingsTests(WebTest):
    def form(self, b, slug, **changes):
        """The form as a browser sends it, with some fields changed (None: switched off)."""
        text = b.get(f"/settings/{slug}").text
        data = {}
        for tag in re.findall(r"<input[^>]*>", text[text.index("data-settings"):]):
            a = dict(re.findall(r'(\w+)="([^"]*)"', tag))
            if a.get("type") in ("radio", "checkbox") and not re.search(r"\schecked>", tag):
                continue
            if "name" in a:
                data[a["name"]] = html.unescape(a.get("value", "on" if a.get("type") == "checkbox" else ""))
        data.update(changes)
        return {k: v for k, v in data.items() if v is not None}

    def save(self, b, slug, **changes):
        return b.raw_post(f"/settings/{slug}", self.form(b, slug, **changes))

    def test_every_option_is_on_one_page(self):
        self.connected()
        b = self.signed_in()
        shown = []
        for slug in SLUGS:
            text = b.get(f"/settings/{slug}").text
            shown += re.findall(r'<div class="f(?: wide)?" id="(\w+)"', text)
            self.assertIn('aria-current="page"', text)
            self.assertEqual(b.raw_post(f"/settings/{slug}", self.form(b, slug)).headers["Location"], f"/settings/{slug}")
            self.assertIn(f'href="/settings/{slug}"', b.get("/settings").text)
        self.assertCountEqual(shown, [o.key for o in OPTIONS if o.key not in ("MEALIE_URL", "MEALIE_TOKEN", "AI_TAGS",
                                                                              "TAG_CLEANUP", "TIDY_WITHOUT_AI_TAGS")])  # on /tags/options
        self.assertEqual(b.get("/settings/nothing").status_code, 404)
        self.assertLessEqual(MORE, set(BY_KEY))

    def test_every_choice_has_plain_words(self):
        from companion import plain_words, tagsettings
        known = {o.key: o for o in (*OPTIONS, *tagsettings.OPTIONS)}
        for o in known.values():
            if o.kind == "choice" and o.key != "sorting":  # that one is a button
                words = plain_words.plain(o.key, o.choices)["words"]
                self.assertEqual([c for c in o.choices if words[c] == c], [], o.key)
        for key, names in plain_words.CHOICES.items():
            self.assertEqual(set(names), set(known[key].choices), key)
        self.assertLessEqual(set(plain_words.HELP), set(known))
        self.connected()
        page = self.signed_in().get("/settings/parsing").text
        self.assertIn('value="middle-exact"', page)
        self.assertIn("“4-5 cups” becomes 4 1/2 cups.", page)

    def test_the_measurements_page(self):
        self.connected()
        b = self.signed_in()
        page = b.get("/settings/measurements").text
        view, more = page.split('<details class="adv"')
        for words in ("Where to show it", "What to add", "2 pounds (905 g)", "1.4 kg (1400 g)", "1500 g (1.5 kg)", "Nothing is added now: everything under “Where to show it” is off."):
            self.assertIn(words, view)
        self.assertEqual([k for k in BY_KEY if f'id="{k}"' in more], ["MEASURE_LINES_ALWAYS", "MEASURE_WEIGHTS", "MEASURE_VOLUMES", "MEASURE_TEMPERATURES", "MEASURE_LENGTHS"])
        self.assertRegex(view, r'name="MEASURE_OTHER"[^>]* checked')
        self.assertNotRegex(view, r'name="MEASURE_(?:SMALLER|BIGGER)"[^>]* checked')
        self.save(b, "measurements", MEASURE_STEPS="true")
        self.assertNotIn("Nothing is added now", b.get("/settings/measurements").text)
        self.save(b, "measurements", MEASURE_OTHER=None)
        self.assertIn("“The other system”, “Smaller units” and “Bigger units” are all off", b.get("/settings/measurements").text)
        self.save(b, "measurements", MEASURE_SMALLER="true")
        self.assertNotIn("Nothing is added now", b.get("/settings/measurements").text)
        self.save(b, "measurements", MEASURE_WEIGHTS=None, MEASURE_VOLUMES=None)
        self.assertIn("the kinds of measurement this is for are off", b.get("/settings/measurements").text)

    def test_only_admins(self):
        self.connected()
        for path in ("/settings", "/settings/ai"):
            self.assertEqual(self.signed_in("robin").get(path).status_code, 403)
            self.assertEqual(self.browser().get(path).headers["Location"], "/sign-in")

    def test_save(self):
        self.connected(POLL_SECONDS="77")
        b = self.signed_in()
        r = self.save(b, "parsing", PARSER="brute", CREATE_FOODS="true", REVIEW_TAG="")
        self.assertEqual((r.status_code, r.headers["Location"]), (303, "/settings/parsing?saved=1"))
        c = load_saved(self.data)
        self.assertEqual((c.parser, c.create_foods, c.review_tag, c.poll_seconds), ("brute", "any", "", 77))
        self.assertIn("Saved.", b.get("/settings/parsing?saved=1").text)
        for given, want in (("false", "off"), ("list", "list"), ("any", "any"), ("off", "off")):
            self.save(b, "parsing", CREATE_FOODS=given)
            self.assertEqual(load_saved(self.data).create_foods, want)

    def test_mistakes_stay_in_the_form_and_save_nothing(self):
        self.connected()
        b = self.signed_in()
        r = self.save(b, "parsing", MIN_CONFIDENCE="<b>7", PARSER="brute")
        self.assertEqual(r.status_code, 400)
        self.assertIn("&lt;b&gt;7", r.text)
        self.assertIn('id="e-MIN_CONFIDENCE"', r.text)
        self.assertIn("\u201cLowest confidence\u201d must be a number", r.text)
        self.assertIn('<details class="adv" open>', r.text)
        self.assertEqual(load_saved(self.data).parser, "nlp")

    def test_only_this_group_can_be_changed(self):
        self.connected()
        b = self.signed_in()
        self.save(b, "parsing", PARSER="brute", LOG_LEVEL="DEBUG", MEALIE_URL="http://evil.example")
        c = load_saved(self.data)
        self.assertEqual((c.parser, c.log_level, c.mealie_url), ("brute", "INFO", self.fake.url))

    def test_secrets_are_never_shown(self):
        self.connected(AI_BASE_URL="http://ai.test/v1", AI_MODEL="m", AI_API_KEY="old-ai-key-123")
        b = self.signed_in()
        for slug in SLUGS:
            text = b.get(f"/settings/{slug}").text
            self.assertNotIn("old-ai-key-123", text)
            self.assertNotIn(TOKEN, text)
        self.save(b, "ai", AI_MODEL="m2")
        self.assertEqual(load_saved(self.data).ai_api_key, "old-ai-key-123")
        r = self.save(b, "ai", AI_BASE_URL="http://other.test/v1")
        self.assertEqual(r.status_code, 400)
        self.assertIn("\u201cAI key\u201d must be entered again", r.text)
        r = self.save(b, "ai", AI_API_KEY="new-ai-key-456", AI_TIMEOUT_SECONDS="x")
        self.assertNotIn("new-ai-key-456", r.text)
        self.save(b, "ai", AI_BASE_URL="http://other.test/v1", AI_API_KEY="new-ai-key-456")
        self.assertEqual(load_saved(self.data).ai_api_key, "new-ai-key-456")
        self.save(b, "ai", remove_AI_API_KEY="on")
        self.assertEqual(load_saved(self.data).ai_api_key, "")
        self.assertNotIn("ai-key", self.logs.getvalue())

    def test_changed_somewhere_else(self):
        self.connected()
        b = self.signed_in()
        data = self.form(b, "parsing", PARSER="brute")
        save_changes(self.data, {"RANGES": "low"})
        r = b.raw_post("/settings/parsing", data)
        self.assertEqual(r.status_code, 409)
        self.assertIn("changed somewhere else", r.text)
        self.assertEqual((load_saved(self.data).parser, load_saved(self.data).ranges), ("nlp", "low"))
        self.assertEqual(self.save(b, "parsing", PARSER="brute").status_code, 303)

    def test_turning_the_dry_run_off_asks_first(self):
        self.connected(DRY_RUN="true")
        b = self.signed_in()
        self.assertIn('href="/settings/running#DRY_RUN"', b.get("/").text)
        r = self.save(b, "running", DRY_RUN=None, POLL_SECONDS="60")
        self.assertIn("Turn the dry run off?", r.text)
        self.assertIn('value="60"', r.text)
        self.assertTrue(load_saved(self.data).dry_run)
        self.assertEqual(self.save(b, "running", DRY_RUN=None, confirm="yes").status_code, 303)
        self.assertFalse(load_saved(self.data).dry_run)
        self.assertEqual(self.save(b, "running", DRY_RUN="true").status_code, 303)  # on needs no question

    def test_public_address_cannot_lock_you_out(self):
        self.connected(PUBLIC_ADDRESS="https://companion.example.test")
        b = self.browser(base="https://companion.example.test")
        b.sign_in("alex")
        r = self.save(b, "web-page", PUBLIC_ADDRESS="https://other.example.test")
        self.assertEqual(r.status_code, 400)
        self.assertIn("lock you out", r.text)
        self.assertEqual(self.save(self.signed_in(), "web-page", PUBLIC_ADDRESS="").status_code, 303)

    def test_forms_need_their_token(self):
        self.connected()
        b = self.signed_in()
        self.assertEqual(b.raw_post("/settings/parsing", {"PARSER": "brute"}).status_code, 400)
        self.assertEqual(load_saved(self.data).parser, "nlp")

    def test_mealie_at_another_address(self):
        self.connected(POLL_SECONDS="77")
        b = self.signed_in()
        self.assertIn(self.fake.url, b.get("/settings/mealie").text)
        other = self.fake.url.replace("127.0.0.1", "localhost")
        self.assertNotEqual(other, self.fake.url)
        login = {"name": "companion", "password": "bot-password"}
        self.assertEqual(b.post("/connect", {**login, "url": "ftp://x"}).status_code, 400)
        self.assertEqual(load_saved(self.data).mealie_url, self.fake.url)
        self.assertEqual(b.post("/connect", {**login, "url": other}).status_code, 303)
        c = load_saved(self.data)
        self.assertEqual((c.mealie_url, c.poll_seconds), (other, 77))
        self.assertIn(c.token, self.fake.tokens)

    def test_links_to_mealie(self):
        public, home = "https://recipes.example.test", "http://10.0.0.2:9925"
        site = self.connected()
        c = load_saved(self.data)
        for use, link, link_home, at_home, want in (
                ("public", public, "", True, public), ("public", "", "", False, c.mealie_url),
                ("public", "", home, False, home), ("home", public, home, False, home),
                ("home", public, "", False, c.mealie_url), ("auto", public, home, True, home),
                ("auto", public, home, False, public), ("auto", "", "", False, c.mealie_url)):
            config = replace(c, mealie_link_use=use, mealie_link=link, mealie_link_home=link_home)
            self.assertEqual(site.mealie_link(config, at_home), want, (use, link, link_home, at_home))

    def test_automatic_link_by_visitor(self):
        self.connected(MEALIE_LINK="https://recipes.example.test", MEALIE_LINK_USE="auto", TRUSTED_PROXY="172.18.0.5",
                       PUBLIC_ADDRESS="https://companion.example.test")
        link = 'href="https://recipes.example.test"'
        self.assertNotIn(link, self.signed_in().get("/").text)
        b = self.browser("172.18.0.5", "https://companion.example.test")
        away = {"X-Forwarded-For": "8.8.8.8", "X-Forwarded-Proto": "https"}
        b.sign_in("alex", **away)
        self.assertIn(link, b.get("/", **away).text)
        self.assertNotIn(link, b.get("/", **{**away, "X-Forwarded-For": "10.0.0.50"}).text)
        self.assertIn(link, b.get("/").text)  # the proxy does not say who: count as away


class ServiceTests(WebTest):
    def test_port_setting(self):
        self.assertEqual([web_port({"WEB_PORT": v}) for v in ("", "8000", "off", "0")], [9926, 8000, None, None])
        for bad in ("abc", "70000", "-1"):
            with self.assertRaises(ValueError):
                web_port({"WEB_PORT": bad})

    def test_real_server(self):
        from companion.web.server import WebServer
        self.assertIsNone(start_web(self.connected(), None))  # switched off
        server = WebServer(self.page, 0, "127.0.0.1")
        self.addCleanup(server.stop)
        with urllib.request.urlopen(f"http://127.0.0.1:{server.port}/sign-in", timeout=5) as r:
            self.assertIn("Sign in with your Mealie account", r.read().decode())
            self.assertNotIn("waitress", str(r.headers).lower())
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            urllib.request.urlopen(f"http://127.0.0.1:{server.port}/sign-in", data=b"x" * 100_000, timeout=5)
        self.assertEqual(ctx.exception.code, 413)

    def test_port_in_use_is_logged_not_fatal(self):
        import socket
        with socket.socket() as s:
            s.bind(("0.0.0.0", 0))
            s.listen()
            self.assertIsNone(start_web(self.connected(), s.getsockname()[1]))
        self.assertIn("cannot use port", self.logs.getvalue())

    def test_only_a_crash_is_logged_not_a_normal_stop(self):
        from companion.web.server import WebServer
        for stopped in (False, True):
            server = WebServer(self.connected(), 0, "127.0.0.1")
            server.stop()
            server._thread.join(5)
            server._stopping = stopped
            # What select() raises when the socket is closed while it waits (seen on a real stop).
            with mock.patch.object(server._server, "run", side_effect=OSError(9, "Bad file descriptor")), \
                    mock.patch("companion.web.server.log") as log:
                server._run()
            self.assertEqual(log.exception.called, not stopped)

    def test_only_missing_connection_means_not_set_up(self):
        env = {"DATA_DIR": str(self.data)}
        for more in ({}, {"MEALIE_URL": self.fake.url}, {"MEALIE_TOKEN": TOKEN}, {"DRY_RUN": "true"}):
            with self.assertRaises(NotSetUp) as ctx:
                load_config({**env, **more})
            self.assertNotIn(TOKEN, str(ctx.exception) + repr(ctx.exception))
        for more in ({"PARSER": "x"}, {"MEALIE_URL": "nonsense"}, {"MEALIE_TOKEN_FILE": "/not/there"}):
            with self.assertRaises(Exception) as ctx:
                load_config({**env, **more})
            self.assertNotIsInstance(ctx.exception, NotSetUp)

    def test_healthcheck_while_waiting_for_setup(self):
        env = {"DATA_DIR": str(self.data)}
        with contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(main_mod.healthcheck(env), 1)  # not running at all
            lock = acquire_lock(self.data)
            self.addCleanup(lock.close)
            self.assertEqual(main_mod.healthcheck(env), 0)
            self.assertEqual(main_mod.healthcheck({**env, "MEALIE_URL": self.fake.url, "MEALIE_TOKEN": TOKEN}), 1)
        self.assertIn("not set up yet", out.getvalue())

    def test_commands_say_where_to_set_up(self):
        with contextlib.redirect_stderr(io.StringIO()) as err:
            self.assertEqual(main_mod.main(["status"], {"DATA_DIR": str(self.data)}), 1)
        self.assertIn("web page", err.getvalue())


if __name__ == "__main__":
    unittest.main()
