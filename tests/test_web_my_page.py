"""The page "My notifications", and what admins see of it."""

import html
import json
import re

from companion import my_notify as my
from companion.notify import NotifyError
from companion.people import APPROVE, DELETE_TAGS, SEE, SETTINGS, TAGS, UNDO
from tests.test_my_notify import DISCORD, Box
from tests.test_web_people import PeopleWeb as Base

PATH = "/my-notifications"


class MyPage(Base):
    def start(self, **env):
        b = super().start(**env)
        self.box = Box()
        self.page.messages.make = self.box.make
        self.allow(SEE, APPROVE)
        return b

    def mine(self):
        return self.page.messages.settings.of(self.robin_id)

    def click(self, b, do, text="Where", **fields):
        data = {**self.form(b.get(PATH).text, text), **fields, "do": do}
        return b.raw_post(PATH, data)

    def test_set_up_ntfy_and_test_it(self):
        self.start()
        page = html.unescape(self.robin.get("/").text)
        self.assertIn(f'href="{PATH}"', page)
        self.assertNotIn("What you hear about", self.robin.get(PATH).text)
        page = self.after(self.robin, self.click(self.robin, "make"))
        topic = re.search(r"mealie-[a-z2-9]{20}", page)[0]
        self.assertEqual(self.mine()["url"], f"ntfys://ntfy.sh/{topic}")
        self.assertNotIn(topic, self.robin.get(PATH).text)  # shown once, or after a click
        self.assertIn(topic, self.after(self.robin, self.click(self.robin, "show")))
        self.assertIn("Sent.", self.after(self.robin, self.click(self.robin, "test")))
        self.assertEqual(self.box.to(topic)[0][0], "test message")
        self.assertNotIn(topic, self.logs.getvalue())
        page = self.after(self.robin, self.click(self.robin, "remove"))
        self.assertEqual((self.mine()["url"], "Set up ntfy for me" in page), ("", True))

    def test_an_address_of_my_own(self):
        self.start(NOTIFY_SERVERS="ntfy.home.lan")
        for bad in ("http://10.0.0.1/x", "ntfy://10.0.0.1/x", DISCORD + ",json://10.0.0.1", "", "discord://1/2"):
            r = self.click(self.robin, "address", address=bad)
            self.assertEqual(r.status_code, 400, bad)
            self.assertIn('role="alert"', r.text)
            self.assertNotIn("NOTIFY_URL", r.text)
            if bad:
                self.assertNotIn(html.escape(bad), r.text)
        self.assertEqual(self.mine()["url"], "")
        for typed, url in ((f"https://discord.com/api/webhooks/{DISCORD[10:]}", DISCORD), ("ntfys://ntfy.home.lan/t", "ntfys://ntfy.home.lan/t")):
            self.assertNotIn(url, self.after(self.robin, self.click(self.robin, "address", address=typed)))
            self.assertEqual(self.mine()["url"], url)
        self.assertIn("ntfy.home.lan", self.robin.get(PATH).text)

    def test_the_choices(self):
        self.start()
        self.click(self.robin, "make")
        page = self.robin.get(PATH).text
        shown = set(re.findall(r'name="event-(\w+)"', page))
        self.assertEqual(shown, {my.SUGGESTION, my.TAGS, my.REVIEW, my.PROCESSED, my.FOODS, my.SKIPPED, my.PROBLEMS, my.AI})
        form = {"event-processed": "true", "event-signin": "true", "event-unused": "true", "on": "true", "recipes": "mine",
                "grouping": "per-recipe", "summary": "news", "summaryTime": "7:30", "quiet": "true", "quietFrom": "22:00", "quietTo": "06:00"}
        seen = {"seen": self.form(page, "What you hear about")["seen"][0], "form_token": self.form(page, "Where")["form_token"][0]}
        self.assertIn("Saved.", self.after(self.robin, self.robin.raw_post(PATH, {**seen, **form, "do": "save"})))
        mine = self.mine()
        self.assertEqual({k: v for k, v in mine.items() if k not in ("url", "events")}, {
            "on": True, "recipes": "mine", "grouping": "per-recipe", "summary": "news", "summaryTime": "07:30", "quiet": True, "quietFrom": "22:00", "quietTo": "06:00"})
        self.assertEqual(mine["events"], {k: k == "processed" for k in shown})  # nothing they may not hear is stored
        r = self.robin.raw_post(PATH, {**seen, **form, "do": "save"})  # made from what it was before
        self.assertEqual(r.status_code, 409)
        self.assertIn("changed somewhere else", r.text)
        seen["seen"] = self.form(self.robin.get(PATH).text, "What you hear about")["seen"][0]
        r = self.robin.raw_post(PATH, {**seen, **form, "quietTo": "26:00", "event-foods": "true", "do": "save"})
        self.assertEqual((r.status_code, self.mine()), (400, mine))
        self.assertIn('value="26:00"', r.text)
        self.assertRegex(r.text, r'name="event-foods"[^>]* checked')

    def test_events_follow_the_permissions(self):
        b = self.start()
        self.click(self.robin, "make"), self.click(b, "make")
        names = lambda who: set(re.findall(r'name="event-(\w+)"', who.get(PATH).text))
        self.allow(TAGS, UNDO, SETTINGS)
        self.assertFalse(names(self.robin) & {my.SUGGESTION, my.TAGS, my.UNUSED, my.VERSION, my.SIGNIN})
        self.allow(DELETE_TAGS)
        self.assertTrue({my.UNUSED} <= names(self.robin))
        self.assertEqual(names(b), set(my.EVENTS))
        self.allow()
        self.assertEqual(self.robin.get(PATH).status_code, 403)

    def test_too_many_tests_and_a_failure(self):
        self.start()
        self.click(self.robin, "make")
        self.box.fail[self.mine()["url"]] = NotifyError("auth (HTTP 403)")
        self.assertIn("Not sent: the service refuses it", self.after(self.robin, self.click(self.robin, "test")))
        for _ in range(4):
            self.click(self.robin, "test")
        self.assertEqual(self.click(self.robin, "test").status_code, 429)
        self.clock.now += 601
        self.assertEqual(self.click(self.robin, "test").status_code, 303)

    def test_what_an_admin_sees_and_can_do(self):
        b = self.start()
        self.assertNotIn("Own messages", self.person_page(b))
        self.click(self.robin, "make")
        topic = my.topic_of(self.mine()["url"])
        page = self.person_page(b)
        self.assertIn("gets messages on ntfy", page), self.assertNotIn(topic, page)
        r = b.raw_post(f"/people/person/{self.robin_id}", {**self.form(page, "Own messages"), "do": "no-messages"})
        self.assertIn("gets no more messages", self.after(b, r))
        self.assertEqual(self.mine()["url"], "")
        self.click(self.robin, "make")
        form = {**self.form(self.person_page(b), "Take off the list"), "do": "forget", "confirm": "yes"}
        b.raw_post(f"/people/person/{self.robin_id}", form)
        self.assertEqual(json.loads((self.data / my.SETTINGS_FILE).read_text()), {})

    def test_switched_off_by_the_admin(self):
        b = self.start(NOTIFY_PEOPLE="false")
        for who in (self.robin, b):
            self.assertNotIn(PATH, who.get("/").text)
            self.assertEqual(who.get(PATH).status_code, 403)
        self.assertEqual(self.robin.raw_post(PATH, {**self.form(self.robin.get("/").text, "Sign out"), "do": "make"}).status_code, 403)
        self.assertEqual(self.mine()["url"], "")

    def test_wrong_passwords_go_to_admins_who_want_it(self):
        b = self.start()
        self.click(self.robin, "make"), self.click(b, "make")
        stranger = self.browser(address="10.0.0.77")
        for _ in range(4):
            stranger.sign_in("alex", "wrong")
        state = self.page.messages.state_of
        boss = next(uid for uid in self.page.people.load()["people"] if uid != self.robin_id)
        self.assertEqual((state(boss)["waiting"], state(self.robin_id)["waiting"]), (1, 0))

    def test_a_damaged_file(self):
        b = self.start()
        (self.data / my.SETTINGS_FILE).write_text("{")
        self.assertEqual(self.robin.get(PATH).status_code, 500)
        self.assertEqual(b.get(f"/people/person/{self.robin_id}").status_code, 200)


del Base
