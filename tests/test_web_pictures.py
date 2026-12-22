"""Profile pictures from Mealie, passed on by Companion."""

import unittest
from unittest import mock

from companion.people import SEE
from companion.web import pictures
from companion.web.pictures import EMPTY, KEEP, RETRY_AFTER, Pictures
from tests.fake_mealie import FakeMealie, new_id
from tests.test_web_guard import Clock
from tests.test_web_people import PeopleWeb

PICTURE, OTHER = (b"RIFF\x10\x00\x00\x00WEBPVP8 " + tail for tail in (b"one", b"two"))
MEDIA = "/api/media/users/"


class PicturePageTests(PeopleWeb):
    def setUp(self):
        super().setUp()
        self.alex_id = next(p["user"]["id"] for p in self.fake.people if p["user"]["username"] == "alex")

    def test_your_own_in_the_menu(self):
        self.fake.pictures[self.alex_id] = PICTURE
        b = self.start()
        self.assertEqual(b.get("/").text.count(f'<img src="/picture/{self.alex_id}" alt="">'), 2)  # in the menu, and in what it opens
        r = b.get(f"/picture/{self.alex_id}")
        self.assertEqual((r.status_code, r.data, r.content_type), (200, PICTURE, "image/webp"))
        self.assertEqual(r.headers["Cache-Control"], "private, max-age=60")
        self.assertEqual(r.headers["X-Content-Type-Options"], "nosniff")
        [asked] = [q for q in self.fake.requests if q["path"].startswith(MEDIA)]
        self.assertIsNone(asked["auth"])  # Mealie needs no token for it, so it gets none

    def test_without_a_picture_the_letter_shows(self):
        b = self.start()
        self.assertIn(">A<img", b.get("/").text)
        r = b.get(f"/picture/{self.alex_id}")
        self.assertEqual((r.status_code, r.data, r.content_type), (200, *EMPTY))

    def test_who_may_see_whose(self):
        b = self.start()
        self.fake.pictures.update({self.robin_id: PICTURE, self.alex_id: OTHER})
        self.assertIn(f'src="/picture/{self.robin_id}"', b.get("/people").text)
        self.assertEqual(b.get(f"/picture/{self.robin_id}").data, PICTURE)
        for unknown in (new_id(), "x", ".."):
            self.assertEqual(b.get(f"/picture/{unknown}").status_code, 404)
        self.assertEqual(self.robin.get(f"/picture/{self.robin_id}").status_code, 403)  # no access to anything yet
        self.allow(SEE)
        self.assertEqual(self.robin.get(f"/picture/{self.robin_id}").data, PICTURE)
        r = self.robin.get(f"/picture/{self.alex_id}")
        self.assertEqual((r.status_code, r.headers["Cache-Control"]), (404, "no-store"))
        self.assertEqual(self.browser().get(f"/picture/{self.alex_id}").headers["Location"], "/sign-in")


class PicturesTests(unittest.TestCase):
    def setUp(self):
        self.fake = FakeMealie().start()
        self.addCleanup(self.fake.stop)
        self.clock, self.id = Clock(), new_id()
        self.pictures = Pictures(self.clock)

    def get(self, user_id=None):
        return self.pictures.get(self.fake.url, user_id or self.id)[0]

    def test_a_new_picture_shows_up(self):
        self.fake.pictures[self.id] = PICTURE
        self.assertEqual((self.get(), self.get(), self.fake.count("GET", MEDIA)), (PICTURE, PICTURE, 1))
        self.fake.pictures[self.id] = OTHER
        self.clock.now += KEEP + 1
        self.assertEqual(self.get(), OTHER)
        del self.fake.pictures[self.id]
        self.clock.now += KEEP + 1
        self.assertEqual(self.get(), EMPTY[0])

    def test_mealie_away(self):
        self.fake.pictures[self.id] = PICTURE
        self.get()
        self.clock.now += KEEP + 1
        self.fake.fail_next("GET", MEDIA, "drop")
        self.assertEqual(self.get(), PICTURE)  # the one from before stays
        asked = self.fake.count("GET", MEDIA)
        self.assertEqual(self.get(new_id()), EMPTY[0])  # nobody else waits for Mealie now
        self.assertEqual(self.fake.count("GET", MEDIA), asked)
        self.clock.now += RETRY_AFTER + 1
        self.get()
        self.assertEqual(self.fake.count("GET", MEDIA), asked + 1)

    def test_only_a_real_and_small_picture(self):
        self.fake.pictures[self.id] = b"<html>sign in first</html>"
        self.assertEqual(self.get(), EMPTY[0])
        big = new_id()
        self.fake.pictures[big] = PICTURE + b"x" * 100
        with mock.patch.object(pictures, "MAX_BYTES", 50):
            self.assertEqual(self.get(big), EMPTY[0])

    def test_no_redirect_and_no_odd_ids(self):
        self.fake.fail_next("GET", MEDIA, ("redirect", "http://evil.example/x.webp"))
        self.assertEqual(self.get(), EMPTY[0])
        asked = self.fake.count("GET")
        for odd in ("..", "", "../../admin", self.id + "/x"):
            self.assertEqual(self.pictures.get(self.fake.url, odd), EMPTY)
        self.assertEqual(self.fake.count("GET"), asked)

    def test_memory_has_a_limit(self):
        ids = [new_id() for _ in range(3)]
        self.fake.pictures.update({i: PICTURE for i in ids})
        with mock.patch.object(pictures, "MAX_TOTAL", 2 * len(PICTURE)):
            self.assertEqual([self.get(i) for i in ids], [PICTURE] * 3)
            self.assertEqual(len(self.pictures._kept), 2)


if __name__ == "__main__":
    unittest.main()
