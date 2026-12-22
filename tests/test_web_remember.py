""""Remember me": what is kept, who can open it, and when it ends."""

import json
import unittest
from datetime import timedelta, timezone
from unittest import mock

from companion import backup
from companion.config import load_saved, save_changes
from companion.store import Busy
from companion.web import remember
from companion.web.app import SESSION_COOKIE, create_app
from companion.web.remember import REMEMBER_FILE, Remembered, SignIn, id_of, key_of
from companion.web.site import Site
from tests.fake_mealie import FakeMealie
from tests.test_web import NOW, PASSWORD, Browser, WebTest

REFRESH = "/api/auth/refresh"
HOUR, DAY = 3600, 24 * 3600


class RememberTests(WebTest):
    def setUp(self):
        super().setUp()
        self.time = NOW

    def site(self, *, start=None):
        self.page = Site(self.data, start=start, tz=timezone.utc, now=lambda: self.time, clock=self.clock)
        self.app = create_app(self.page)
        return self.page

    def later(self, seconds):
        self.time += timedelta(seconds=seconds)
        self.clock.now += seconds

    def remembered(self, name="alex", **env):
        if not hasattr(self, "page"):
            self.connected(**env)
        b = self.browser()
        r = b.post("/sign-in", {"name": name, "password": PASSWORD, "remember": "yes"})
        self.assertEqual(r.status_code, 303)
        self.cookie = r.headers.get_all("Set-Cookie")
        return b

    def restart(self, *browsers):
        """A new Companion with the same data folder; the browsers keep their cookies."""
        self.site()
        for b in browsers:
            sid = b.client.get_cookie(SESSION_COOKIE, domain="10.0.0.2")
            b.client = self.app.test_client()
            b.client.set_cookie(SESSION_COOKIE, sid.value, domain="10.0.0.2")

    def sid(self, b):
        return b.client.get_cookie(SESSION_COOKIE, domain="10.0.0.2").value

    def kept(self):
        path = self.data / REMEMBER_FILE
        return json.loads(path.read_text())["signIns"] if path.exists() else {}

    def signed_out(self, b):
        r = b.get("/")
        self.assertEqual((r.status_code, r.headers.get("Location")), (302, "/sign-in"))

    # --- what is kept ---------------------------------------------------------------------------

    def test_only_when_ticked(self):
        self.connected()
        self.assertIn('name="remember"', self.browser().get("/sign-in").text)
        self.assertNotIn('value="yes" aria-describedby="remember-help" checked', self.browser().get("/sign-in").text)
        b = self.signed_in()
        self.assertFalse((self.data / REMEMBER_FILE).exists())
        self.restart(b)
        self.signed_out(b)

    def test_the_folder_alone_opens_nothing(self):
        b = self.remembered()
        path, sid = self.data / REMEMBER_FILE, self.sid(b)
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        [token] = self.fake.tokens
        for file in self.data.rglob("*"):
            if file.is_file():
                for secret in (token, token.removeprefix("session-"), sid, PASSWORD, key_of(sid).hex()):
                    self.assertNotIn(secret, file.read_text(), file)
        self.assertNotIn(token, self.logs.getvalue())
        self.assertNotIn(token, repr(self.page.remembered.open(sid, 30)))
        self.assertEqual(self.page.remembered.open(sid, 30).token, token)
        self.assertIsNone(self.page.remembered.open(id_of(sid), 30))  # what is in the file is no cookie
        data = backup.make(self.data, load_saved(self.data))
        self.assertNotIn(next(iter(self.kept().values()))["sealed"], json.dumps(data))

    def test_cookie(self):
        self.remembered()
        [cookie] = [c for c in self.cookie if c.startswith(SESSION_COOKIE)]
        self.assertIn(f"Max-Age={30 * DAY}", cookie)
        self.assertIn("HttpOnly", cookie)
        self.assertIn("SameSite=Lax", cookie)

    def test_a_changed_file_does_not_open(self):
        b = self.remembered()
        path, good = self.data / REMEMBER_FILE, self.kept()
        [(rid, row)] = good.items()
        for change in ({"since": (self.time + timedelta(minutes=1)).isoformat()}, {"person": "someone-else"},
                       {"sealed": row["sealed"][:-8] + "AAAAAAA="}, {"sealed": ""}, {"sealed": "%%%"}, {"since": "x"}):
            path.write_text(json.dumps({"signIns": {rid: {**row, **change}}}))
            self.restart(b)
            self.signed_out(b)
        for damaged in ("{ broken", "[]", '{"signIns": {"x": 1}}'):
            path.write_text(damaged)
            self.restart(b)
            self.signed_out(b)
        path.write_text(json.dumps({"signIns": good}))
        self.restart(b)
        self.assertEqual(b.get("/").status_code, 200)

    # --- coming back ------------------------------------------------------------------------------

    def test_after_a_restart(self):
        b, other = self.remembered(), self.browser()
        self.restart(b, )
        self.assertIn("Alex", b.get("/").text)
        self.signed_out(other)
        self.assertEqual(self.fake.count("POST", "/api/auth/token"), 1)

    def test_mealie_decides_who_comes_back(self):
        b, robin = self.remembered(), self.remembered("robin")
        self.fake.people[0]["user"]["admin"] = False
        self.restart(b)
        self.assertEqual(b.get("/").status_code, 403)  # not an admin any more, at the very first page
        self.fake.tokens.clear()  # removed, or the password was changed
        self.restart(b, robin)
        self.signed_out(b)
        self.assertEqual(len(self.kept()), 1)
        self.signed_out(robin)
        self.assertEqual(self.kept(), {})

    def test_moved_to_another_group(self):
        b = self.remembered()
        self.fake.people[0]["user"]["groupId"] = "another-group"
        self.restart(b)
        self.signed_out(b)
        self.assertEqual(self.kept(), {})

    def test_mealie_away_after_a_restart(self):
        b = self.remembered()
        self.restart(b)
        self.fake.fail_next("GET", "/api/users/self", 503)
        for _ in range(2):  # the second one does not ask Mealie
            r = b.get("/")
            self.assertEqual(r.status_code, 503)
            self.assertIn("Mealie is away", r.text)
            self.assertNotIn("Alex", r.text)
        self.assertEqual(b.get("/sign-in").status_code, 200)
        self.later(16)
        self.assertEqual(b.get("/").status_code, 200)

    def test_never_to_another_address(self):
        b = self.remembered()
        other = FakeMealie().start()
        self.addCleanup(other.stop)
        path = self.data / "settings.yml"
        path.write_text(path.read_text().replace(self.fake.url, other.url))
        self.restart(b)
        self.signed_out(b)
        self.assertEqual((other.requests, self.kept()), ([], {}))

    # --- how long ----------------------------------------------------------------------------------

    def test_renewed_until_the_last_day(self):
        b = self.remembered()
        first = self.page.remembered.open(self.sid(b), 30).token
        self.page.renew_sign_ins()
        self.assertEqual(self.fake.count("POST", REFRESH), 0)  # not halfway yet
        for _ in range(29):
            self.later(DAY)
            self.page.renew_sign_ins()
        self.assertEqual(self.fake.count("POST", REFRESH), 29)
        self.assertNotEqual(self.page.remembered.open(self.sid(b), 30).token, first)
        self.assertEqual(b.get("/").status_code, 200)
        self.restart(b)
        self.assertEqual(b.get("/").status_code, 200)
        self.later(DAY)  # 30 days: using it did not make it longer
        self.signed_out(b)
        self.page.renew_sign_ins()
        self.assertEqual(self.kept(), {})

    def test_away_too_long_after_a_restart(self):
        b = self.remembered()
        self.restart(b)
        self.later(3 * DAY)  # nobody could renew the token
        self.signed_out(b)
        self.assertEqual(self.kept(), {})

    def test_renewing_while_mealie_is_away(self):
        b = self.remembered()
        self.later(25 * HOUR)
        self.fake.fail_next("POST", REFRESH, 503)
        self.page.renew_sign_ins()
        self.assertEqual(len(self.kept()), 1)
        self.page.renew_sign_ins()
        self.later(47 * HOUR)
        self.assertEqual(b.get("/").status_code, 200)
        self.later(2 * HOUR)
        self.fake.fail_next("POST", REFRESH, 401)
        self.page.renew_sign_ins()
        self.assertEqual(self.kept(), {})
        self.signed_out(b)

    def test_switched_off(self):
        b = self.remembered()
        save_changes(self.data, {"REMEMBER_DAYS": "0"})
        self.assertNotIn('name="remember"', self.browser().get("/sign-in").text)
        self.signed_out(b)
        self.assertEqual(self.kept(), {})
        self.remembered()  # ticked on a page from before
        self.assertEqual(self.kept(), {})

    def test_fewer_days_count_at_once(self):
        b = self.remembered()
        self.later(DAY + HOUR)
        self.page.renew_sign_ins()
        self.assertEqual(b.get("/").status_code, 200)
        save_changes(self.data, {"REMEMBER_DAYS": "1"})
        self.signed_out(b)

    # --- signing out -------------------------------------------------------------------------------

    def test_sign_out(self):
        b = self.remembered()
        sid = self.sid(b)
        session = self.page.sessions.get(sid)
        b.post("/sign-out", {}, page="/")
        self.assertEqual(self.kept(), {})
        self.page._renew(id_of(sid), session)  # was just being renewed
        self.assertEqual(self.kept(), {})
        self.site()
        b.client = self.app.test_client()
        b.client.set_cookie(SESSION_COOKIE, sid, domain="10.0.0.2")  # someone kept the cookie
        self.signed_out(b)

    def test_sign_out_everywhere(self):
        a = self.remembered()
        self.assertNotIn("Sign out on every device", a.get("/").text)
        lost, robin = self.remembered(), self.remembered("robin")
        self.assertIn("Sign out on every device", a.get("/").text)
        a.post("/sign-out", {"everywhere": "yes"}, page="/")
        self.signed_out(a), self.signed_out(lost)
        self.assertEqual(robin.get("/").status_code, 403)  # still signed in, only without access
        self.restart(lost)
        self.signed_out(lost)
        self.assertEqual(len(self.kept()), 1)

    def test_taken_off_the_people_list(self):
        self.remembered("robin")
        a = self.signed_in()
        robin = next(p["user"]["id"] for p in self.fake.people if p["user"]["username"] == "robin")
        page = f"/people/person/{robin}"
        import re
        seen = re.search(r'name="seen" value="([^"]+)"', a.get(page).text)[1]
        a.post(page, {"do": "forget", "confirm": "yes", "seen": seen})
        self.assertEqual(self.kept(), {})

    def test_a_full_disk_is_no_reason_not_to_sign_in(self):
        self.connected()
        with mock.patch.object(Remembered, "save", side_effect=Busy("x")):
            b = self.remembered()
        self.assertEqual(b.get("/").status_code, 200)
        self.assertIn("Can't remember a sign-in", self.logs.getvalue())
        self.later(2 * DAY + 1)
        self.signed_out(b)

    def test_not_too_many_for_one_person(self):
        self.connected()
        store = self.page.remembered
        with mock.patch.object(remember, "PER_PERSON", 2):
            for n in range(4):
                store.save(SignIn(id_of(f"s{n}"), key_of(f"s{n}"), "p", NOW + timedelta(seconds=n), "t", NOW, "u"), new=True)
        self.assertEqual(set(self.kept()), {id_of("s2"), id_of("s3")})


del WebTest, Browser  # their tests run in test_web

if __name__ == "__main__":
    unittest.main()
