"""Messages per person: which address is allowed, who hears what, and how messages are kept and sent."""

import dataclasses
import io
import json
import logging
import stat
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

from companion import health, my_notify as my
from companion.config import Config, load_config
from companion.health import HARD, SOFT, WARNING, Problem
from companion.log import RedactingFormatter
from companion.loop import Companion
from companion.mealie import MealieClient
from companion.notify import NotifyError
from companion.options import BY_KEY, check, notify_servers
from companion.people import APPROVE, DELETE_TAGS, NO_ACCESS, PERMISSIONS, SEE, SETTINGS, People, person_mark
from tests.fake_mealie import TOKEN, FakeMealie
from tests.test_loop import Clock

DISCORD = "discord://123456789012345678/" + "AbCdEf0123" * 6
GOOD = {
    "ntfy": ["ntfys://ntfy.sh/my-topic", "ntfy://ntfy.sh/a", "ntfys://tk_abc123@ntfy.sh/topic", "ntfys://me:pa%40ss@ntfy.sh/t"],
    "Discord": [DISCORD], "Telegram": ["tgram://123456789:" + "A" * 35 + "/-1001234567", "tgram://123456789:" + "A" * 35 + "/@family"],
    "Pushover": ["pover://" + "u" * 30 + "@" + "a" * 30], "Pushbullet": ["pbul://o." + "x" * 32], "Prowl": ["prowl://" + "a" * 40],
    "Slack": ["slack://T00000000/B00000000/XXXXXXXXXXXXXXXXXXXXXXXX"], "Google Chat": ["gchat://AAAAAAAA/" + "B" * 30 + "/" + "C" * 30],
}
# Everything that would make the server call something at home, or read a file.
BAD = ["http://192.168.1.1/", "https://example.com/hook", "http://127.0.0.1:9925/api", "ntfy://192.168.1.5/topic",
       "ntfys://ntfy.sh@192.168.1.5/topic", "ntfys://ntfy.sh:22/topic", "ntfys://ntfy.sh.evil.com/t", "ntfys://ntfy.sh/a/b",
       "ntfys://x@y@10.0.0.1/ntfy.sh/t", "ntfys://10.0.0.1/?x=ntfy.sh/t", "json://127.0.0.1/x", "gotify://10.0.0.1/token", "file:///etc/passwd", "mailto://a:b@c.com?smtp=10.0.0.1",
       DISCORD + ",json://127.0.0.1/x", DISCORD + " json://127.0.0.1/x", DISCORD + "\njson://127.0.0.1", DISCORD + ";json://127.0.0.1",
       DISCORD + "?template=/data/secrets.yml", DISCORD + "#x", DISCORD + "\\@10.0.0.1", "pbul://o." + "x" * 32 + "?rto=9999",
       "DISCORD" + DISCORD[7:] + "?a=b", "ntfys://ntfy.sh/tøpic", "javascript://ntfy.sh/x", "://x", "x" * 600 + "://"]


class AddressTests(unittest.TestCase):
    def test_known_services(self):
        for name, urls in GOOD.items():
            for url in urls:
                my.check_address(url, False, "")
                self.assertEqual(my.service_name(url), name)
        self.assertEqual(set(GOOD), set(my.SERVICES))

    def test_everything_else_is_refused(self):
        for url in BAD:
            with self.assertRaises(ValueError, msg=url) as ctx:
                my.check_address(url, False, "")
            self.assertNotIn(url, str(ctx.exception))

    def test_an_admin_may_use_any(self):
        my.check_address("http://192.168.1.1/hook", True, "")

    def test_servers_an_admin_added(self):
        servers = check(BY_KEY["NOTIFY_SERVERS"], " https://NTFY.home.lan/ , 192.168.1.20:8080, matrix://")
        self.assertEqual(servers, "192.168.1.20:8080, ntfy.home.lan, matrix://")
        for url in ("ntfys://ntfy.home.lan/t", "ntfy://ntfy.home.lan/t", "https://ntfy.home.lan/hook?a=b", "ntfy://192.168.1.20:8080/t",
                    "gotify://192.168.1.20:8080/Atoken", "matrix://user:pass@matrix.example.com/room"):
            my.check_address(url, False, servers)
        for url in ("ntfy://ntfy.home.lan:22/t", "ntfy://192.168.1.20/t", "ntfy://192.168.1.21:8080/t", "ntfy://ntfy.home.lan@10.0.0.1/t",
                    "json://ntfy.home.lan/x", "gotify://192.168.1.20:8080/A?x=y", "matrix://a/b,json://10.0.0.1/", "matrix://a/b?template=/x"):
            with self.assertRaises(ValueError, msg=url):
                my.check_address(url, False, servers)
        self.assertIn("ntfy.home.lan", my.allowed_names(servers))

    def test_a_server_list_with_a_mistake(self):
        for text in ("http://", "json://", "ntfy.sh/topic", "a b", "host:99999", "host:0", "*", "-x-"):
            with self.assertRaises(ValueError, msg=text):
                notify_servers(text)

    def test_what_people_copy(self):
        hook = DISCORD[len("discord://"):]
        slack = GOOD["Slack"][0][len("slack://"):]
        for typed, url in (("my-topic", "ntfys://ntfy.sh/my-topic"), (" ntfy.sh/my-topic ", "ntfys://ntfy.sh/my-topic"),
                           ("https://ntfy.sh/my-topic/", "ntfys://ntfy.sh/my-topic"), (f"https://discord.com/api/webhooks/{hook}", DISCORD),
                           (f"https://hooks.slack.com/services/{slack}", GOOD["Slack"][0]),
                           (f"https://chat.googleapis.com/v1/spaces/AAAAAAAA/messages?key={'B' * 30}&token={'C' * 30}", GOOD["Google Chat"][0]),
                           ("https://example.com/x", "https://example.com/x")):
            self.assertEqual(my.tidy_address(typed), url)
        self.assertRegex(my.new_topic(), r"^mealie-[a-z2-9]{20}$")

    def test_apprise_reads_one_service_out_of_each(self):
        """Only where Apprise is installed (the image has it)."""
        try:
            import apprise
        except ImportError:
            self.skipTest("Apprise is not installed")
        for name in set(GOOD) - {"ntfy"}:
            for url in GOOD[name]:
                a = apprise.Apprise()
                self.assertTrue(a.add(url), name)
                self.assertEqual(len(a), 1, name)

    def test_the_log_hides_an_address_but_no_words(self):
        f = RedactingFormatter("%(message)s", "")
        with mock.patch.object(my, "add_secrets", f.add_secrets):
            my._mask(DISCORD), my._mask("ntfys://ntfy.sh/sign-in")
        said = f.format(logging.LogRecord("x", 20, "", 0, f"Failed sign-in {DISCORD} {'AbCdEf0123' * 6}", (), None))
        self.assertEqual(said, "Failed sign-in *** ***")


class Box:
    """Stands in for every service: remembers what was sent where."""

    def __init__(self):
        self.sent, self.fail = [], {}

    def make(self, url):
        box = self

        class One:
            def send(self, title, message, level, link=""):
                if url in box.fail:
                    raise box.fail[url]
                box.sent.append((url.rpartition("/")[2], title.removeprefix("Mealie Companion: "), message, level, link))
        return One()

    def to(self, who):
        return [s[1:] for s in self.sent if s[0] == who]


class CourierTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.data, self.clock, self.box = Path(tmp.name), Clock(), Box()  # 2026-12-13 12:00 UTC
        self.people = People(self.data)
        self.config = Config(dry_run=False, mealie_url="http://m", token="t", data_dir=self.data)
        self.courier = self.new()

    def new(self):
        return my.Courier(self.data, now=self.clock, tz=timezone.utc, make=self.box.make)

    def person(self, name, *can, admin=False, **settings):
        self.people.signed_in(name, name.title(), name, admin)
        if can:
            self.people.save_person(name, NO_ACCESS, {k: k in can for k in PERMISSIONS}, person_mark(self.people.load(), name))
        self.courier.settings.save(name, {"url": f"ntfys://ntfy.sh/{name}", **settings})

    def check(self, problems=(), due=None, unsure=(), total=None, courier=None, **config):
        problems = {p.code: p for p in problems}
        (courier or self.courier).check(dataclasses.replace(self.config, **config), problems, set(problems) if due is None else due,
                                        set(unsure), total or {})

    def note(self, event=my.REVIEW, text="Soup needs a look.", **more):
        self.courier.note(event, text, **{"recipe": "Soup", "owner": "robin", **more})


class WhoHearsWhat(CourierTest):
    ALL_ON = {"events": dict.fromkeys(my.EVENTS, True)}

    def test_only_what_someone_may_do(self):
        wanted = {SEE: {my.REVIEW, my.PROCESSED, my.FOODS, my.SKIPPED}, APPROVE: {my.SUGGESTION, my.TAGS}, DELETE_TAGS: {my.UNUSED}}
        for who, can in (("see", [SEE]), ("approve", [APPROVE]), ("delete", [DELETE_TAGS]), ("all", list(PERMISSIONS))):
            self.person(who, *can, **self.ALL_ON)
        self.person("boss", admin=True, **self.ALL_ON)
        self.person("nobody", **self.ALL_ON)
        for event in my.EVENTS:
            self.courier.note(event, event)
        self.check()
        told = {who: {line for _, text, _, _ in self.box.to(who) for line in text.split("\n")} for who in ("see", "approve", "delete", "all", "boss", "nobody")}
        base = wanted[SEE] | {my.PROBLEMS, my.AI}
        self.assertEqual(told, {"see": base, "approve": base | wanted[APPROVE], "delete": base | wanted[DELETE_TAGS],
                                "all": base | wanted[APPROVE] | wanted[DELETE_TAGS], "boss": set(my.EVENTS), "nobody": set()})

    def test_own_choice_and_start_values(self):
        self.person("robin", SEE, APPROVE, events={my.REVIEW: False, my.PROCESSED: True})
        for event in (my.REVIEW, my.PROCESSED, my.SUGGESTION, my.FOODS):
            self.note(event, event)
        self.check()
        self.assertEqual(self.box.to("robin"), [("1 recipe", "processed\nsuggestion", "review", "")])

    def test_losing_a_permission_counts_at_once(self):
        self.person("robin", SEE, APPROVE)
        self.box.fail["ntfys://ntfy.sh/robin"] = NotifyError("network")
        self.note(my.SUGGESTION)
        self.check()
        self.assertEqual(self.courier.state_of("robin")["waiting"], 1)
        self.people.save_person("robin", NO_ACCESS, {}, person_mark(self.people.load(), "robin"))
        self.box.fail.clear()
        self.clock.advance(3600)
        self.check()
        self.assertEqual((self.box.sent, self.courier.state_of("robin")["waiting"]), ([], 0))

    def test_only_my_recipes(self):
        self.person("robin", SEE, recipes=my.MY_RECIPES)
        self.person("sam", SEE)
        self.note(), self.note(recipe="Pie", text="Pie", owner="sam"), self.note(recipe="Bun", text="Bun", owner="")
        self.check()
        self.assertEqual([m[1] for m in self.box.to("robin")], ["Soup needs a look."])
        self.assertEqual(self.box.to("sam")[0][0], "3 recipes")

    def test_together_or_one_each_and_the_dry_run(self):
        self.person("robin", SEE, grouping=my.EACH)
        self.note(), self.note(recipe="Pie", text="Pie")
        self.check(dry_run=True, public_address="https://c.example.com")
        self.assertEqual([(t, link) for t, _, _, link in self.box.to("robin")],
                         [("Soup (dry run, nothing changed)", "https://c.example.com/"), ("Pie (dry run, nothing changed)", "https://c.example.com/")])

    def test_error_details_are_for_admins(self):
        self.person("robin", SEE, **self.ALL_ON), self.person("boss", admin=True, **self.ALL_ON)
        self.note(my.SKIPPED, "Soup was skipped.", title="recipe skipped", details="(HTTP 500 at http://10.0.0.1)")
        self.check()
        self.assertEqual([self.box.to(w)[0][1] for w in ("robin", "boss")], ["Soup was skipped.", "Soup was skipped. (HTTP 500 at http://10.0.0.1)"])

    def test_switched_off_for_everyone_or_a_break(self):
        self.person("robin", SEE), self.person("sam", SEE, on=False)
        self.note()
        self.check(notify_people=False)
        self.note()
        self.check()
        self.assertEqual([s[0] for s in self.box.sent], ["robin"])


class Problems(CourierTest):
    AWAY = Problem(health.UNREACHABLE, SOFT, "Mealie is not answering (http://10.0.0.9)", "2026-12-13T12:00:00Z")
    STOPPED = Problem(health.WRITES_STOPPED, HARD, "Writing stopped: secret detail", "2026-12-13T12:00:00Z")
    AI = Problem(my.AI, WARNING, "3 recipes wait (connection refused)", "2026-12-13T12:00:00Z")

    def test_details_for_who_can_fix_it(self):
        on = {"events": {my.AI: True, my.VERSION: True}}
        self.person("boss", admin=True, **on), self.person("set", SETTINGS, **on), self.person("robin", SEE, **on)
        self.check([self.AWAY, self.STOPPED, self.AI])
        texts = {w: [m[1] for m in self.box.to(w)] for w in ("boss", "set", "robin")}
        self.assertEqual(sorted(texts["boss"]), sorted([self.AWAY.message, self.STOPPED.message, self.AI.message]))
        self.assertEqual(texts["set"], [my.PLAIN["mealie"][1], my.PLAIN["companion"][1], self.AI.message])
        self.assertEqual(texts["robin"], [my.PLAIN["mealie"][1], my.PLAIN["companion"][1], my.PLAIN[my.AI][1]])
        self.assertTrue(all("tell your household admin" in t for t in texts["robin"]))

    def test_once_and_once_when_it_is_over(self):
        self.person("robin", SEE)
        self.check([self.AWAY], due=set())  # Mealie is away for a moment: not yet
        self.assertEqual(self.box.sent, [])
        two = [self.AWAY, Problem(health.TOKEN, HARD, "token", "")]
        self.check(two), self.check(two), self.check([self.AWAY], due=set())
        self.assertEqual(len(self.box.sent), 1)
        self.check()
        self.assertEqual([m[1] for m in self.box.to("robin")], [my.PLAIN["mealie"][1], my.PLAIN_OVER["mealie"]])
        self.check()
        self.assertEqual(len(self.box.sent), 2)

    def test_a_restart_says_nothing_twice_and_no_false_all_clear(self):
        self.person("robin", SEE, events={my.AI: True})
        self.check([self.AI])
        again = self.new()
        self.check(unsure={my.AI}, courier=again)
        self.assertEqual(len(self.box.sent), 1)
        self.check(courier=again)
        self.assertEqual(self.box.to("robin")[1][1], my.PLAIN_OVER[my.AI])

    def test_a_mere_warning_is_not_for_everyone(self):
        bad_settings = Problem(health.SETTINGS, WARNING, "not used: X", "")
        self.person("robin", SEE), self.person("set", SETTINGS)
        self.check([bad_settings, Problem(health.VERSION, WARNING, "v9", "")])
        self.assertEqual([(s[0], s[2]) for s in self.box.sent], [("set", "not used: X")])

    def test_switched_off_in_between(self):
        self.person("robin", SEE)
        self.check([self.AWAY])
        self.courier.settings.save("robin", {"events": {my.PROBLEMS: False}})
        self.check()
        self.assertEqual(len(self.box.sent), 1)


class Sending(CourierTest):
    def test_quiet_hours_hold_and_then_send_one_message(self):
        self.person("robin", SEE, APPROVE, quiet=True, quietFrom="11:00", quietTo="13:30")
        self.note(), self.check(public_address="https://c")
        self.clock.advance(1200)
        self.note(my.SUGGESTION, "Pie waits.", recipe="Pie"), self.check(public_address="https://c")
        self.assertEqual(self.box.sent, [])
        self.clock.advance(4800)
        self.check()
        (title, text, level, link), = self.box.to("robin")
        self.assertEqual((title, level, link), ("2 messages", "review", "https://c/waiting"))
        self.assertIn("Soup needs a look.", text), self.assertIn("Pie waits.", text)
        self.check()
        self.assertEqual(len(self.box.sent), 1)

    def test_quiet_over_midnight(self):
        mine = {"quiet": True, "quietFrom": "22:00", "quietTo": "07:00"}
        at = lambda h: self.clock().replace(hour=h)
        self.assertEqual([my.in_quiet_hours(mine, at(h)) for h in (21, 22, 0, 6, 7, 12)], [False, True, True, True, False, False])
        self.assertFalse(my.in_quiet_hours({**mine, "quiet": False}, at(23)))

    def test_a_failure_waits_longer_each_time_and_holds_nobody_else_up(self):
        self.person("robin", SEE), self.person("sam", SEE)
        url = "ntfys://ntfy.sh/robin"
        self.box.fail[url] = NotifyError("auth (HTTP 401)")
        self.note(), self.check()
        self.assertEqual([s[0] for s in self.box.sent], ["sam"])
        self.assertIn("refuses", self.courier.state_of("robin")["lastError"])
        self.box.fail.clear()
        self.check()
        self.assertEqual(len(self.box.sent), 1)
        self.clock.advance(121)
        self.check()
        self.assertEqual([s[0] for s in self.box.sent], ["sam", "robin"])
        state = self.courier.state_of("robin")
        self.assertEqual((state["waiting"], state["lastError"], bool(state["lastOk"])), (0, "", True))

    def test_old_messages_are_dropped_and_the_list_has_an_end(self):
        self.person("robin", SEE, grouping=my.EACH)
        self.box.fail["ntfys://ntfy.sh/robin"] = NotifyError("timeout")
        for n in range(my.MAX_QUEUE + 9):
            self.note(recipe=f"R{n}")
        self.check()
        self.assertEqual(self.courier.state_of("robin")["waiting"], my.MAX_QUEUE)
        self.box.fail.clear()
        self.clock.advance(3 * 86400)
        self.check()
        self.assertEqual((self.box.sent, self.courier.state_of("robin")["waiting"]), ([], 0))

    def test_many_at_once_become_one_of_a_size_ntfy_takes(self):
        self.person("robin", SEE, grouping=my.EACH)
        for n in range(40):
            self.note(recipe=f"Recipe {n}", text="x" * 300)
        self.check()
        (title, text, _, _), = self.box.to("robin")
        self.assertEqual(title, "40 messages")
        self.assertLess(len(text.encode()), 4000)
        self.assertIn("… and more", text)

    def test_someone_removed_while_sending(self):
        self.person("robin", SEE), self.person("sam", SEE)
        self.note()
        everyone = self.courier._everyone
        with mock.patch.object(self.courier, "_everyone", lambda c: everyone(c)):
            self.courier._deliver_notes(everyone(self.config), self.courier._notes, self.config)
            self.courier._send({"sam": everyone(self.config)["sam"]}, self.config)
        self.assertEqual([s[0] for s in self.box.sent], ["sam"])

    def test_an_address_of_a_former_admin_stops(self):
        self.person("boss", admin=True, url="http://192.168.1.1/boss")
        self.note(), self.check()
        self.assertEqual(len(self.box.sent), 1)
        self.people.signed_in("boss", "Boss", "boss", False)
        self.people.save_person("boss", "look", {}, person_mark(self.people.load(), "boss"))
        self.note(), self.check()
        self.assertEqual(len(self.box.sent), 1)
        self.assertIn("not allowed", self.courier.state_of("boss")["lastError"])

    def test_files_are_private_and_damage_never_stops_the_service(self):
        self.person("robin", SEE)
        self.box.fail["ntfys://ntfy.sh/robin"] = NotifyError("timeout")
        self.note(), self.check()
        for name in (my.SETTINGS_FILE, my.OUTBOX_FILE):
            self.assertEqual(stat.S_IMODE((self.data / name).stat().st_mode), 0o600, name)
        self.assertNotIn("ntfy.sh", (self.data / my.OUTBOX_FILE).read_text())
        self.box.fail.clear()
        (self.data / my.OUTBOX_FILE).write_text("{")
        self.note(), self.check()
        self.assertEqual(len(self.box.sent), 1)
        for damage in ("{", "[1]"):
            (self.data / my.SETTINGS_FILE).write_text(damage)
            self.note(), self.check()
            self.assertEqual((self.data / my.SETTINGS_FILE).read_text(), damage)
        self.assertEqual(len(self.box.sent), 1)

    def test_strange_values_in_the_file(self):
        (self.data / my.SETTINGS_FILE).write_text(json.dumps({"a": {"url": 5, "events": {"review": "yes", "x": True}, "quietTo": "99:99", "summary": "often"}, "b": 3}))
        self.assertEqual(self.courier.settings.load(), {"a": {**my.START, "events": {}}})


class Summary(CourierTest):
    def test_the_day_of_a_summary(self):
        def at(text):
            return datetime.fromisoformat(text)
        for now, time_, last, want in (
                ("2026-03-02 08:00", "08:00", "2026-03-01", "2026-03-02"), ("2026-03-02 07:59", "08:00", "2026-03-01", ""), ("2026-03-02 23:00", "08:00", "2026-03-02", ""),
                ("2026-03-02 00:03", "23:59", "2026-02-28", "2026-03-01"), ("2026-03-02 00:03", "23:59", "2026-03-01", ""), ("2026-03-02 01:59", "23:59", "2026-02-28", "2026-03-01"),
                ("2026-03-02 02:00", "23:59", "2026-02-28", ""),  # too late: with the next one
                ("2026-03-02 03:00", "08:00", "2026-02-27", ""),  # was off for days: not in the middle of the night
                ("2026-03-02 09:00", "08:00", "2026-03-03", ""), ("2026-03-02 09:00", "08:00", "2027-03-02", "2026-03-02")):  # the clock was wrong
            with self.subTest(now=now, at=time_, last=last):
                self.assertEqual(my.summary_day(at(now), time_, last), want)
        self.assertEqual((my.first_summary_day(at("2026-03-02 12:00"), "08:00"), my.first_summary_day(at("2026-03-02 07:00"), "08:00")), ("2026-03-02", "2026-03-01"))

    def test_just_before_midnight_comes_every_day(self):
        self.person("robin", SEE, summary=my.DAILY, summaryTime="23:59")
        for _ in range(6 * 144):  # every 10 minutes and a bit, six days
            self.check(total={})
            self.clock.advance(607)
        self.assertEqual(len(self.box.to("robin")), 6)

    def test_counts_from_the_persons_own_last_summary(self):
        self.person("robin", SEE, summary=my.DAILY, summaryTime="08:00")
        self.check(total={"parsed": 10})  # 12:00: the first one comes tomorrow
        self.clock.advance(19 * 3600)
        self.check(total={"parsed": 12})
        self.assertEqual(self.box.sent, [])
        self.clock.advance(3600)
        self.check(total={"parsed": 12, "review": 1}), self.check(total={"parsed": 13})
        self.assertEqual(self.box.to("robin"), [("daily summary", "Since the last summary: 2 recipes done, 1 needs a look.", "summary", "")])
        self.clock.advance(86400)
        self.check(total={"parsed": 13, "review": 1})
        self.assertIn("1 recipe done", self.box.to("robin")[1][1])

    def test_only_with_news(self):
        self.person("robin", SEE, APPROVE, summary=my.NEWS), self.person("sam", SEE, summary=my.DAILY)
        self.check()
        self.clock.advance(86400)
        self.check()
        self.assertEqual(self.box.sent, [("sam", "daily summary", "Nothing new, and nothing waits for you.", "summary", "")])
        with mock.patch.object(my, "count_waiting", lambda _, kinds: len(kinds)):
            self.clock.advance(86400)
            self.check([Problems.AWAY], due=set())
        self.assertEqual(self.box.to("robin")[0][1], "Waiting for you: 7 things.\n" + my.PLAIN["mealie"][1])


class LoopTests(unittest.TestCase):
    """The service really tells people, also without a NOTIFY_URL."""

    def setUp(self):
        self.fake = FakeMealie().start()
        self.addCleanup(self.fake.stop)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.data, self.clock, self.box = Path(tmp.name), Clock(), Box()
        self.fake.add_unit("cup", "cups", standard=(1, "cup")), self.fake.add_food("flour"), self.fake.add_food("sugar")
        config = Config(dry_run=False, mealie_url=self.fake.url, token=TOKEN, data_dir=self.data, settle_seconds=0)
        self.comp = Companion(config, MealieClient(self.fake.url, TOKEN, timeout=2, retries=0, sleep=lambda s: None), now=self.clock, tz=timezone.utc)
        self.comp.people.make = self.box.make
        People(self.data).signed_in("boss", "Boss", "boss", True)
        self.comp.people.settings.save("boss", {"url": "ntfys://ntfy.sh/boss", "events": {my.PROCESSED: True}, "summary": my.DAILY})

    def test_recipes_problems_and_summary(self):
        self.comp.cycle()
        self.fake.add_recipe("Range Cake", ["2 cups flour", "2-3 cups sugar"])
        self.comp.cycle()
        (title, text, level, _), = self.box.to("boss")
        self.assertEqual((title, level), ("1 recipe", "review"))
        self.assertIn("Range Cake: 1 of 2 ingredient lines linked.", text), self.assertIn(
            "Range Cake needs a look: 1 of 2 ingredient lines stays as written: “2-3 cups sugar” (Mealie was not sure enough). You can link it by hand in Mealie.", text)
        self.clock.advance(86400)
        self.comp.cycle()
        self.assertIn("1 recipe done, 1 needs a look", self.box.to("boss")[1][1])
        self.fake.version = "v9.9.9"
        self.comp._next_self_test = None
        self.comp.cycle()
        self.assertIn("9.9.9", self.box.to("boss")[2][1])

    def test_a_bug_in_messages_does_not_stop_the_loop(self):
        with mock.patch.object(my.Courier, "_everyone", side_effect=RuntimeError("bug")), self.assertLogs("companion", "ERROR"):
            self.assertTrue(self.comp.cycle()["good"])


class OptionTests(unittest.TestCase):
    def test_in_the_settings(self):
        base = {"MEALIE_URL": "http://mealie:9000", "MEALIE_TOKEN": "abc"}
        c = load_config({**base, "NOTIFY_PEOPLE": "false", "NOTIFY_SERVERS": "ntfy.lan"})
        self.assertEqual((c.notify_people, c.notify_servers, c.summary()["NOTIFY_SERVERS"]), (False, "ntfy.lan", "ntfy.lan"))
        self.assertTrue(load_config(base).notify_people)


if __name__ == "__main__":
    unittest.main()
