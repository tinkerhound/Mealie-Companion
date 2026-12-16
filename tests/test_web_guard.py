"""Who is asking: addresses behind a proxy, host names, the sign-in limit, sessions, the setup code."""

import unittest

from companion.options import BY_KEY, check
from companion.web.guard import (DAY, FormTokens, Sessions, TryLimit, code_matches, host_allowed, new_setup_code,
                                 parse_ip, same_origin, visitor)


class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


class VisitorTests(unittest.TestCase):
    def test_headers_from_a_stranger_are_not_believed(self):
        v = visitor("203.0.113.9", "10.0.0.1", "https", "172.18.0.5")
        self.assertEqual((v.address, v.https), ("203.0.113.9", False))
        self.assertEqual(visitor("172.18.0.5", "198.51.100.7", "https", "").address, "172.18.0.5")

    def test_trusted_proxy(self):
        v = visitor("172.18.0.5", "198.51.100.7", "https", "172.18.0.0/16")
        self.assertEqual((v.address, v.https, v.untrusted_proxy), ("198.51.100.7", True, ""))

    def test_made_up_first_address_is_ignored(self):
        # The visitor sent "1.1.1.1"; our proxy added the real address at the end.
        self.assertEqual(visitor("172.18.0.5", "1.1.1.1, 198.51.100.7", "", "172.18.0.5").address, "198.51.100.7")
        self.assertEqual(visitor("172.18.0.5", "1.1.1.1, 198.51.100.7, 172.18.0.9", "", "172.18.0.0/16").address,
                         "198.51.100.7")
        self.assertEqual(visitor("172.18.0.5", "1.1.1.1, rubbish", "", "172.18.0.5").address, "172.18.0.5")

    def test_untrusted_proxy_is_noticed(self):
        self.assertEqual(visitor("172.18.0.5", "198.51.100.7", "", "").untrusted_proxy, "172.18.0.5")
        self.assertEqual(visitor("172.18.0.5", "", "", "").untrusted_proxy, "")

    def test_at_home(self):
        self.assertTrue(visitor("192.168.1.20", "", "", "").at_home)
        self.assertTrue(visitor("172.18.0.5", "192.168.1.20", "", "").at_home)
        self.assertFalse(visitor("8.8.8.8", "", "", "").at_home)
        self.assertFalse(visitor("172.18.0.5", "8.8.8.8", "", "").at_home)
        self.assertFalse(visitor("172.18.0.5", "rubbish", "", "").at_home)
        self.assertFalse(visitor("172.18.0.5", "", "", "", forwarded="for=8.8.8.8").at_home)
        self.assertFalse(visitor("", "", "", "").at_home)

    def test_address_spellings(self):
        for text, ip in (("1.2.3.4:80", "1.2.3.4"), ("[::1]:80", "::1"), ("::ffff:10.0.0.1", "10.0.0.1"),
                         ("fe80::1%eth0", "fe80::1")):
            self.assertEqual(str(parse_ip(text)), ip)
        self.assertIsNone(parse_ip("evil.example"))


class HostTests(unittest.TestCase):
    def test_only_names_nobody_else_can_own(self):
        for host in ("10.0.0.2:9926", "localhost", "tower", "tower.local:9926", "nas.lan", "[::1]:9926"):
            self.assertTrue(host_allowed(host, ""), host)
        for host in ("evil.example", "evil.example:9926", "", "tower.local.evil.example"):
            self.assertFalse(host_allowed(host, ""), host)
        self.assertTrue(host_allowed("Companion.Example.com", "https://companion.example.com"))
        self.assertFalse(host_allowed("example.com", "https://companion.example.com"))

    def test_origin(self):
        self.assertTrue(same_origin("http://10.0.0.2:9926", "10.0.0.2:9926", ""))
        self.assertTrue(same_origin("", "10.0.0.2:9926", ""))
        self.assertTrue(same_origin("https://c.example.com", "c.example.com", "https://c.example.com"))
        self.assertTrue(same_origin("https://c.example.com:8443", "c.example.com", ""))  # proxy drops the port
        for origin in ("http://evil.example", "http://10.0.0.2:9925", "null"):
            self.assertFalse(same_origin(origin, "10.0.0.2:9926", ""), origin)

    def test_settings_are_checked(self):
        proxy, public = BY_KEY["TRUSTED_PROXY"], BY_KEY["PUBLIC_ADDRESS"]
        self.assertEqual(check(proxy, " 172.18.0.5,10.1.2.3/8 "), "172.18.0.5, 10.0.0.0/8")
        self.assertEqual(check(public, "https://c.example.com/"), "https://c.example.com")
        for option, bad in ((proxy, "swag"), (proxy, "0.0.0.0/0"), (proxy, "::/0"), (public, "c.example.com"),
                            (public, "https://example.com/companion"), (BY_KEY["SIGNIN_TRIES"], "5"),
                            (BY_KEY["SIGNIN_TRIES"], "0"), (BY_KEY["SIGNIN_WAIT_MINUTES"], "0")):
            with self.assertRaises(ValueError, msg=bad):
                check(option, bad)


class LimitTests(unittest.TestCase):
    def setUp(self):
        self.clock = Clock()
        self.limit = TryLimit(self.clock)

    def wrong(self, name="sam", address="10.0.0.1", tries=3, wait=900):
        return self.limit.start(name, address, tries, wait)

    def test_three_then_wait(self):
        self.assertEqual([self.wrong() for _ in range(3)], [0, 0, 0])
        self.assertEqual(self.wrong(), 900)
        self.clock.now += 899
        self.assertEqual(self.wrong(), 1)
        self.clock.now += 2
        self.assertEqual(self.wrong(), 0)

    def test_never_five_for_one_name_in_a_day(self):
        passed = 0
        for minute in range(0, 24 * 60, 5):
            self.clock.now = 1000 + minute * 60
            passed += self.wrong(address=f"10.0.{minute // 250}.{minute % 250}") == 0
        self.assertEqual(passed, 4)
        self.clock.now = 1000 + 2 * DAY
        self.assertEqual(self.wrong(), 0)

    def test_by_address_over_many_names(self):
        self.assertEqual([self.wrong(name=f"n{i}") for i in range(3)], [0, 0, 0])
        self.assertGreater(self.wrong(name="other"), 0)
        self.assertEqual(self.wrong(name="other", address="10.0.0.2"), 0)

    def test_name_spelling_does_not_matter(self):
        for name in ("Sam", " sam ", "SAM"):
            self.assertEqual(self.wrong(name, f"10.0.0.{len(name)}"), 0)
        self.assertGreater(self.wrong("sam", "10.9.9.9"), 0)

    def test_email_and_username_count_as_one_once_known(self):
        self.wrong()
        self.limit.succeeded("sam", "10.0.0.1", "id-1", ("sam", "sam@example.test"))
        for i, name in enumerate(("sam", "sam@example.test", "Sam")):
            self.assertEqual(self.wrong(name, f"10.0.1.{i}"), 0)
        self.assertGreater(self.wrong("SAM@example.test", "10.0.1.9"), 0)

    def test_good_sign_in_clears_the_name_but_not_the_visitor(self):
        self.wrong("sam"), self.wrong("sam")
        self.wrong("own-account")
        self.limit.succeeded("own-account", "10.0.0.1", "id-2")
        self.assertEqual(self.wrong("robin"), 0)  # third wrong one from this address
        self.assertGreater(self.wrong("robin"), 0)

    def test_no_answer_is_not_a_wrong_password(self):
        for _ in range(10):
            self.assertEqual(self.wrong(), 0)
            self.limit.refund("sam", "10.0.0.1")

    def test_ipv6_visitor_is_a_whole_network(self):
        for i in range(3):
            self.assertEqual(self.wrong(f"n{i}", f"2001:db8:1:2::{i + 1}"), 0)
        self.assertGreater(self.wrong("x", "2001:db8:1:2:ffff::1"), 0)

    def test_flood_of_names_does_not_fill_the_memory(self):
        from companion.web import guard
        for i in range(guard.MAX_ENTRIES + 500):
            self.wrong(f"n{i}", f"10.{i // 65536}.{i // 256 % 256}.{i % 256}", tries=4)
        self.assertLessEqual(len(self.limit._tries), guard.MAX_ENTRIES + 2)


class SessionTests(unittest.TestCase):
    def test_ends_and_keeps_no_readable_id(self):
        clock = Clock()
        sessions = Sessions(clock)
        sid = sessions.add(user_id="1", name="Sam", admin=True, token="t", mealie_url="http://m", seconds=60)
        self.assertEqual(sessions.get(sid).name, "Sam")
        self.assertNotIn(sid, repr(sessions._sessions))
        self.assertNotIn("token", repr(sessions.get(sid)))
        self.assertIsNone(sessions.get("other"))
        self.assertIsNone(sessions.get(""))
        clock.now += 61
        self.assertIsNone(sessions.get(sid))

    def test_form_token_belongs_to_one_browser(self):
        forms = FormTokens()
        self.assertTrue(forms.ok("a" * 30, forms.make("a" * 30)))
        for browser, token in (("b" * 30, forms.make("a" * 30)), ("", forms.make("")), ("a" * 30, ""),
                               ("a" * 30, "ü"), ("a" * 30, FormTokens().make("a" * 30))):
            self.assertFalse(forms.ok(browser, token))

    def test_setup_code(self):
        code = new_setup_code()
        self.assertRegex(code, r"^[A-Z2-9]{4}-[A-Z2-9]{4}$")
        self.assertNotEqual(code, new_setup_code())
        self.assertTrue(code_matches(f" {code.lower().replace('-', ' ')} ", code))
        for bad in ("", code[:4], code + "A", "ÄÖÜ"):
            self.assertFalse(code_matches(bad, code))


if __name__ == "__main__":
    unittest.main()
