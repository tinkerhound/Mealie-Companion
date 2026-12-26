"""Source links: visiting an address (only local fake sites), and the page that lists the recipes whose page is gone."""

import html
import json
import re
import socket
import threading
import time
import unittest
from datetime import timedelta
from unittest import mock

from companion import server, source_links as links
from companion.people import APPROVE, NO_ACCESS, PERMISSIONS, SEE, SETTINGS, person_mark
from companion.source_links import FINE, GONE, UNSURE, Visitor
from companion.state import stop_writes
from companion.store import read_json, write_json
from companion.web import links_page
from companion.writer import MARKERS
from tests.test_web import NOW, WebTest

PAGE = "/source-links"
REAL_LOOKUP = links._lookup
IP, IP2 = "93.184.216.34", "2606:2800:220:1:248:1893:25c8:1946"
OK = b"HTTP/1.1 200 OK\r\nContent-Type: text/html\r\n\r\n<html>"


def says(status, *lines):
    return "\r\n".join([f"HTTP/1.1 {status} Whatever", *lines, "", ""]).encode()


def to(url, status=301):
    return says(status, f"Location: {url}")


class Sites:
    """Web sites in this process. ``pages``: "host/path" -> the answer, a list of answers one after the other, or a function that gets the
    socket; (that, ip) for only one of the site's addresses. ``names``: host -> its addresses, or an error; a host that is not in there does not exist."""

    def __init__(self, test):
        self.pages, self.names, self.asked, self.connected, self.looked_up, self.via = {}, {}, [], [], [], {}
        self.listener = socket.create_server(("127.0.0.1", 0))
        test.addCleanup(self.listener.close)
        threading.Thread(target=self._serve, daemon=True).start()
        for name, own in (("_lookup", self.lookup), ("_connect", self.connect)):
            patch = mock.patch.object(links, name, own)
            patch.start(), test.addCleanup(patch.stop)

    def add(self, url, answer=OK, ips=(IP,)):
        self.names.setdefault(url.split("/")[0], list(ips))
        self.pages[url] = answer

    def lookup(self, host, port):
        self.looked_up.append(host)
        found = self.names.get(host, socket.gaierror(socket.EAI_NONAME, "not known"))
        if isinstance(found, Exception):
            raise found
        return found

    def connect(self, ip, port, timeout):
        self.connected.append((ip, port))
        sock = socket.create_connection(self.listener.getsockname(), timeout)
        self.via[sock.getsockname()] = ip
        return sock

    def _serve(self):
        while True:
            try:
                sock, _ = self.listener.accept()
            except OSError:
                return
            threading.Thread(target=self._answer, args=(sock,), daemon=True).start()

    def _answer(self, sock):
        with sock:
            try:
                got = b""
                while b"\r\n\r\n" not in got:
                    if not (more := sock.recv(8192)):
                        return
                    got += more
                    if got.startswith(b"\x16"):  # https
                        return sock.sendall(says(400))
                text = got.decode("latin-1")
                url = re.search(r"\r\nHost: (\S+)", text)[1] + text.split(" ")[1]
                self.asked.append((url, text))
                answer = self.pages.get((url, self.via[sock.getpeername()])) or self.pages.get(url, says(404))
                if isinstance(answer, list):
                    answer = answer.pop(0) if len(answer) > 1 else answer[0]
                answer(sock) if callable(answer) else sock.sendall(answer)
            except OSError:
                pass

    def urls(self):
        out = [url for url, _ in self.asked]
        self.asked.clear()
        return out


class VisitTests(unittest.TestCase):
    def setUp(self):
        self.sites = Sites(self)
        pause = mock.patch.object(links, "PAUSE", 0)
        pause.start(), self.addCleanup(pause.stop)

    def visit(self, url):
        return Visitor(lambda: False).visit(url)

    def check(self, answer, result, why):
        self.sites.add("a.example.com/pie", answer)
        got = self.visit("http://a.example.com/pie")
        self.assertEqual((got.result, got.why), (result, why))
        return got

    def test_what_each_answer_means(self):
        for status, result, word in ((200, FINE, ""), (204, FINE, ""), (404, GONE, "404"), (410, GONE, "410"), (401, UNSURE, "401"), (403, UNSURE, "403"), (429, UNSURE, "429"),
                                     (500, UNSURE, "500"), (503, UNSURE, "503"), (418, UNSURE, "418"), (300, UNSURE, "300"), (304, UNSURE, "304"), (301, UNSURE, "301")):
            with self.subTest(status):
                self.sites.add("a.example.com/pie", says(status))
                got = self.visit("http://a.example.com/pie")
                self.assertEqual((got.result, got.status), (result, status))
                self.assertIn(word, got.why)
        self.check(says(103, "Link: </a.css>") + says(404), GONE, links.NOT_THERE[404])
        for odd in (b"hello\r\n\r\n", b"HTTP/1.1 404", b"HTTP/1.1 404 Not Found\r\nServer: x", b""):
            with self.subTest(odd):
                self.check(odd, UNSURE, links.ODD)

    def test_what_is_sent(self):
        self.sites.add("a.example.com/p%C3%A2t%C3%A9%20x?q=1&r=%C3%A9")
        self.assertEqual(self.visit("http://a.example.com/pâté%20x?q=1&r=é#top").result, FINE)
        [(_, text)] = self.sites.asked
        self.assertEqual({line.split(":")[0] for line in text.split("\r\n")[1:] if line}, {"Host", "User-Agent", "Accept", "Accept-Language", "Accept-Encoding", "Connection"})
        self.assertNotIn("ealie", text)
        self.assertNotIn("ompanion", text)

    def test_only_the_usual_ports(self):
        self.sites.add("a.example.com:443/x"), self.sites.add("a.example.com/x")
        self.sites.names["a.example.com"] = [IP]
        for port in (0, 21, 22, 8080, 65535):
            self.assertEqual(self.visit(f"http://a.example.com:{port}/x"), links.Answer(UNSURE, links.PORT))
        self.assertEqual((self.sites.connected, self.sites.looked_up), ([], []))
        self.assertEqual(self.visit("http://a.example.com:80/x").result, FINE)
        self.assertEqual(self.visit("http://a.example.com:443/x").result, FINE)
        self.check(to("http://a.example.com:22/x"), UNSURE, links.AWAY)

    def test_addresses_as_a_browser_reads_them(self):
        for path, asked in (("/a/../p", "/p"), ("/./p", "/p"), ("/../../p", "/p"), ("/a/%2E%2e/p", "/p"), ("/a/b/..", "/a/"), ("/a/.", "/a/"), ("/a//b", "/a//b"), ("", "/"), ("/a..b/...", "/a..b/..."),
                            ("/my pie?q=a b", "/my%20pie?q=a%20b")):
            with self.subTest(path):
                self.sites.names["a.example.com"] = [IP]
                self.visit(links.address({"orgURL": f" http://a.example.com{path}#x "}))
                self.assertEqual(self.sites.urls(), [f"a.example.com{asked}"])
        self.sites.add("a.example.com/new%20pie")
        self.check(to("/new pie"), FINE, "")
        self.check(to("/x/.."), UNSURE, links.FRONT)
        for text, address in (("Grandma's book", ""), (None, ""), ("javascript:alert(1)", ""), ("http://[x/y#z", "http://[x/y#z"), ("HTTP://a.example.com/x#y", "http://a.example.com/x")):
            self.assertEqual(links.address({"orgURL": text}), address)

    def test_a_name_that_can_be_written_in_two_ways(self):
        self.sites.names.update({"strasse.example.com": [IP], "xn--caf-dma.example.com": [IP]})
        for host in ("straße.example.com", "caf%C3%A9.example.com", "a⑴b.example.com", "gone-straße.example.com"):
            with self.subTest(host):
                self.assertEqual((self.visit(f"http://{host}/p").result, self.visit(f"http://{host}/p").why), (UNSURE, links.TWO_WAYS))
        self.assertTrue(all(re.fullmatch(r"[a-z0-9.-]+", host) for host in self.sites.looked_up))
        self.assertEqual(self.visit("http://café.example.com/p").result, GONE)
        self.sites.add("strasse.example.com/pie")
        self.assertEqual(self.visit("http://straße.example.com/pie").result, FINE)

    def test_not_found_after_a_redirect(self):
        self.sites.names.update({"consent.example.net": [IP], "www.a.example.com": [IP]})
        self.check(to("http://consent.example.net/c?u=pie"), UNSURE, links.ELSEWHERE)
        self.check(to("http://www.a.example.com/pie"), GONE, links.NOT_THERE[404])
        self.sites.add("consent.example.net/back", to("http://a.example.com/gone"))
        self.check(to("http://consent.example.net/back"), UNSURE, links.ELSEWHERE)
        self.check(b"HTTP/1.1 301 x\r\nLocation: /cr\xe8me\r\n\r\n", UNSURE, links.ODD)
        self.check("HTTP/1.1 301 x\r\nLocation: /crème\r\n\r\n".encode(), GONE, links.NOT_THERE[404])

    def test_the_second_time_at_another_of_its_addresses(self):
        for ips in ([IP2, IP], [IP, IP2], [IP, "93.184.216.35"], [IP]):
            with self.subTest(ips):
                self.sites.connected.clear()
                self.sites.names["a.example.com"] = list(ips)
                visitor = Visitor(lambda: False)
                visitor.visit("http://a.example.com/x"), visitor.visit("http://a.example.com/x")
                self.assertEqual([ip for ip, _ in self.sites.connected], [ips[0], ips[-1]])
        self.assertEqual(links._in_turn([IP2, "2606::2", "2606::3", IP], ""), [IP2, IP, "2606::2", "2606::3"])
        self.assertEqual(links._in_turn([IP2, "2606::2", IP], IP2), [IP, "2606::2", IP2])

    def test_a_kind_of_address_that_does_not_work_leaves_time_for_the_other(self):
        self.sites.add("a.example.com/pie", ips=["2606:2800::1", "2606:2800::2", "2606:2800::3", "2606:2800::4", IP])
        real = self.sites.connect

        def no_answer(ip, port, timeout):
            if ":" in ip:
                time.sleep(timeout)
                raise TimeoutError
            return real(ip, port, timeout)
        self.assertLess(2 * links.CONNECT, links.SECONDS)
        with mock.patch.object(links, "_connect", no_answer), mock.patch.object(links, "SECONDS", 1), mock.patch.object(links, "CONNECT", 0.3):
            self.assertEqual(self.visit("http://a.example.com/pie").result, FINE)

    def test_only_public_addresses(self):
        for ip in ("127.0.0.1", "10.0.0.5", "192.168.1.1", "172.17.0.2", "169.254.169.254", "100.64.0.1", "0.0.0.0", "224.0.0.1", "255.255.255.255",
                   "::1", "fd00::1", "fe80::1", "::ffff:10.0.0.5", "64:ff9b::a00:5", "2002:a00:5::1", "2001:0:a00:5::1", "ff02::1", "nonsense"):
            with self.subTest(ip):
                self.assertFalse(links.public(ip))
                self.sites.names["a.example.com"] = [IP, ip]  # one good one does not make it good
                self.check(OK, UNSURE, links.PRIVATE)
        self.assertTrue(links.public(IP) and links.public(IP2))
        for url in ("http://10.0.0.5/x", "http://127.1/x", "http://nas.local/x", "http://localhost/x", "ftp://a.example.com/x", "http://user@a.example.com/x", "http://[::1]/x", "javascript:alert(1)"):
            with self.subTest(url):
                self.assertEqual((self.visit(url).result, self.visit(url).why), (UNSURE, links.PRIVATE))
        self.assertEqual((self.sites.connected, self.sites.asked), ([], []))

    def test_it_connects_to_the_address_that_was_checked(self):
        self.sites.add("a.example.com/pie", ips=[IP2, IP])
        self.assertEqual(self.visit("http://a.example.com/pie").result, FINE)
        self.assertEqual((self.sites.connected, self.sites.looked_up), ([(IP2, 80)], ["a.example.com"]))
        real = self.sites.connect

        def no_ipv6(ip, port, timeout):
            if ":" in ip:
                raise OSError("no route")
            return real(ip, port, timeout)
        with mock.patch.object(links, "_connect", no_ipv6):
            self.assertEqual(self.visit("http://a.example.com/pie").result, FINE)
        self.assertEqual(self.sites.connected[-1], (IP, 80))

    def test_redirects(self):
        s = self.sites
        s.add("new.example.com/pie")
        s.add("home.example.com/pie", ips=["192.168.1.1"])
        s.add("both.example.com/pie", ips=[IP, "192.168.1.1"])
        for where, result, why in (("http://new.example.com/pie", FINE, ""), ("/other", GONE, links.NOT_THERE[404]), ("/", UNSURE, links.FRONT), ("http://new.example.com", UNSURE, links.FRONT),
                                   ("/en/", UNSURE, links.FRONT), ("/index.html", UNSURE, links.FRONT), ("http://home.example.com/pie", UNSURE, links.AWAY),
                                   ("http://both.example.com/pie", UNSURE, links.AWAY), ("http://192.168.1.1/pie", UNSURE, links.AWAY), ("http://0x7f.1/pie", UNSURE, links.AWAY),
                                   ("file:///etc/passwd", UNSURE, links.AWAY), ("http://[bad/x", UNSURE, links.AWAY), ("http://not-there.example.com/pie", UNSURE, links.NO_LOOKUP),
                                   ("/pie", UNSURE, links.AROUND)):
            with self.subTest(where):
                s.connected.clear()
                self.check(to(where), result, why)
                self.assertEqual({ip for ip, _ in s.connected}, {IP})
        self.assertEqual(len(s.connected), links.HOPS + 1)
        s.add("a.example.com/", to("http://new.example.com/"))  # a front page that moved is no surprise
        s.add("new.example.com/")
        self.assertEqual(self.visit("http://a.example.com").result, FINE)

    def test_names(self):
        self.assertEqual(self.visit("http://a.example.com/pie"), links.Answer(GONE, links.NO_NAME))
        for wrong in (socket.gaierror(socket.EAI_AGAIN, "try again"), socket.gaierror(socket.EAI_FAIL, "failed"), OSError("no")):
            self.sites.names["a.example.com"] = wrong
            self.assertEqual((self.visit("http://a.example.com/pie").result, self.visit("http://a.example.com/pie").why), (UNSURE, links.NO_LOOKUP))
        self.assertEqual(self.visit("http://straße.example.com/pie").result, UNSURE)

    def test_the_real_lookup(self):
        found = [(0, 0, 0, "", (IP, 80)), (0, 0, 0, "", (IP, 80)), (0, 0, 0, "", (IP2, 80, 0, 0))]
        with mock.patch.object(socket, "getaddrinfo", return_value=found) as asked:
            self.assertEqual(REAL_LOOKUP("a.example.com", 80), [IP, IP2])
            self.assertEqual(asked.call_args.args, ("a.example.com.", 80))
            REAL_LOOKUP(IP, 80)
            self.assertEqual(asked.call_args.args, (IP, 80))

    def test_huge_endless_and_slow_answers(self):
        sent = []

        def endless(sock):
            sock.sendall(OK)
            for _ in range(10_000):
                sent.append(sock.send(b"x" * 65536))

        def endless_head(sock):
            sock.sendall(b"HTTP/1.1 200 OK\r\n")
            while True:
                sock.sendall(b"X-More: " + b"x" * 8000 + b"\r\n")

        def drip(sock):
            while True:
                sock.sendall(b"H")
                time.sleep(0.05)

        def early_hints(sock):
            while True:
                sock.sendall(says(103))
                time.sleep(0.05)
        self.check(endless, FINE, "")
        self.assertLess(sum(sent), 50_000_000)
        self.check(endless_head, UNSURE, links.ODD)
        with mock.patch.object(links, "SECONDS", 0.5):
            for slow in (drip, early_hints, lambda sock: time.sleep(3)):
                began = time.monotonic()
                self.assertTrue(self.check(slow, UNSURE, links.SLOW).trouble)
                self.assertLess(time.monotonic() - began, 2)

    def test_no_connection_and_a_bad_certificate(self):
        self.sites.add("a.example.com/pie")
        self.assertEqual(self.visit("https://a.example.com/pie").why, links.NOT_SECURE)  # this fake site can't do https
        self.assertEqual(self.sites.connected, [(IP, 443)])
        bad = links.ssl.SSLCertVerificationError(1, "expired")
        visitor = Visitor(lambda: False)
        self.assertTrue(visitor.tls.check_hostname and visitor.tls.verify_mode == links.ssl.CERT_REQUIRED)
        with mock.patch.object(visitor.tls, "wrap_socket", side_effect=bad) as wrap:
            self.assertEqual(visitor.visit("https://a.example.com/pie").why, links.NOT_SECURE)
        self.assertEqual(wrap.call_args.kwargs, {"server_hostname": "a.example.com"})
        with mock.patch.object(links, "_connect", side_effect=ConnectionRefusedError):
            self.assertEqual(self.visit("http://a.example.com/pie"), links.Answer(UNSURE, links.NO_CONTACT, 0, True))

    def test_a_pause_for_the_same_site_only(self):
        for url in ("a.example.com/1", "www.a.example.com/2", "b.example.com/1"):
            self.sites.add(url)
        self.sites.add("a.example.com/old", to("/1"))
        with mock.patch.object(links, "PAUSE", 0.4):
            visitor, took = Visitor(lambda: False), []
            for url in ("a.example.com/1", "b.example.com/1", "www.a.example.com/2", "a.example.com/old"):
                began = time.monotonic()
                self.assertEqual(visitor.visit(f"http://{url}").result, FINE)
                took.append(time.monotonic() - began > 0.25)
            self.assertEqual(took, [False, False, True, True])
            self.assertGreater(time.monotonic() - began, 0.7)  # also between a redirect and where it goes
            stop = Visitor(lambda: True)
            with self.assertRaises(links.Stopped):
                stop.visit("http://a.example.com/1")


class PageTests(WebTest):
    def setUp(self):
        super().setUp()
        self.sites = Sites(self)
        self.time, self.waited = NOW, []

        def wait(visitor, seconds):  # no real waiting: only the clock goes on
            if visitor.stop():
                raise links.Stopped()
            if seconds > 0:
                self.waited.append(seconds)
                self.time += timedelta(seconds=seconds)
        patch = mock.patch.object(Visitor, "wait", wait)
        patch.start(), self.addCleanup(patch.stop)

    def start(self, **env):
        self.connected(**env)
        self.page.now = lambda: self.time
        return self.signed_in()

    def recipe(self, name, url, answer=None, **more):
        live = self.fake.recipes[self.fake.add_recipe(name, ["2 cups flour"])["slug"]]
        live.update({"orgURL": url, **more})
        if answer is not None:
            self.sites.add(url.split("//")[1], answer)
        return live

    def finish(self):
        for _ in range(1000):
            if not self.page.jobs.busy():
                return
            time.sleep(0.01)
        self.fail("the job did not end")

    def text(self, b, path=PAGE):
        r = b.get(path)
        self.assertEqual(r.status_code, 200)
        return html.unescape(r.text)

    def look(self, b):
        self.assertEqual(b.post(PAGE, {"do": "look"}).status_code, 303)
        self.finish()
        return self.text(b)

    def rows(self, page):
        return dict(re.findall(r'<div><div class="strong">(?:<a [^>]*>)?([^<]*)(?:</a>)?</div><div class="sm">([^<]*)</div>', page))

    def unsure(self, b):
        return self.rows(self.text(b, f"{PAGE}?kind=unsure"))

    def test_it_lists_what_is_gone_and_changes_nothing(self):
        b = self.start(DRY_RUN="true")
        stop_writes(self.data, "test", NOW)
        self.recipe("Fine", "http://a.example.com/fine", OK)
        self.recipe("Pie", "http://a.example.com/pie", says(404))
        self.recipe("Same pie", "http://a.example.com/pie#print")
        self.recipe("Old blog", "http://blog.example.com/stew")
        self.recipe("Walled", "http://wall.example.com/soup", says(403))
        self.recipe("At home", "http://192.168.1.9/soup")
        self.recipe("Grandma", "Grandma's book")
        before = {k: dict(v) for k, v in self.fake.recipes.items()}
        self.assertIn(f'href="{PAGE}"', b.get("/").text)
        self.assertIn(f'href="{PAGE}"', b.get("/whats-missing").text)
        page = self.text(b)
        self.assertIn("Nobody looked yet", page)
        self.assertIn("Companion visits the sites itself, from your server", page)
        self.assertEqual((self.sites.asked, self.sites.looked_up), ([], []))
        self.fake.requests.clear()
        page = self.look(b)
        self.assertEqual(self.rows(page), {"Pie": links.NOT_THERE[404], "Same pie": links.NOT_THERE[404], "Old blog": links.NO_NAME})
        for words in ("Looked at today, 18:02", "Your recipes have 5 web addresses.", "The page of 3 recipes is gone.", f'href="{self.fake.url}/g/home/r/pie" target="_blank"',
                      'href="http://a.example.com/pie" target="_blank" rel="noopener noreferrer"'):
            self.assertIn(words, page)
        self.assertEqual(self.unsure(b), {"Walled": "The site did not let Companion look (403).", "At home": links.PRIVATE})
        self.assertEqual(self.sites.urls().count("a.example.com/pie"), 2)  # once, and once more later
        self.assertTrue(any(w > 100 for w in self.waited))
        self.assertEqual({r["method"] for r in self.fake.requests}, {"GET"})
        self.assertEqual(self.fake.recipes, before)

    def test_gone_once_is_not_gone(self):
        b = self.start()
        self.recipe("Fine", "http://a.example.com/fine", OK)
        self.recipe("Hiccup", "http://b.example.com/pie", [says(404), OK])
        self.recipe("Then busy", "http://c.example.com/pie", [says(404), says(503)])
        self.assertEqual(self.rows(self.look(b)), {})
        self.assertEqual(self.unsure(b), {"Then busy": "The site has a problem of its own (503)."})

    def test_the_second_time_is_later_by_a_clock_that_can_not_be_set(self):
        b = self.start()

        def clock_is_set(sock):
            self.time += timedelta(hours=1)
            sock.sendall(OK)
        self.recipe("Pie", "http://b.example.com/pie", [says(404), OK])
        self.recipe("Fine", "http://a.example.com/fine", clock_is_set)
        self.assertEqual(self.rows(self.look(b)), {})
        self.assertGreater(max(self.waited), links_page.AGAIN - 10)

    def test_a_time_in_the_future_does_not_count(self):
        b = self.start()
        self.recipe("Fine", "http://a.example.com/fine", OK)
        self.recipe("Pie", "http://b.example.com/pie", says(404))
        self.time = NOW + timedelta(days=900)
        self.assertEqual(set(self.rows(self.look(b))), {"Pie"})
        self.time = NOW
        self.sites.pages["b.example.com/pie"] = OK
        self.sites.urls()
        self.assertEqual(self.rows(self.look(b)), {})
        self.assertEqual(set(self.sites.urls()), {"a.example.com/fine", "b.example.com/pie"})

    def test_gone_at_only_one_of_its_addresses(self):
        b = self.start()
        self.recipe("Fine", "http://a.example.com/fine", OK)
        for name, gone in (("Half", (IP2,)), ("All", (IP, IP2))):
            url = f"{name.lower()}.example.com/pie"
            self.recipe(name, f"http://{url}")
            self.sites.add(url, OK, ips=[IP2, IP])
            for ip in gone:
                self.sites.pages[url, ip] = says(404)
        self.assertEqual(set(self.rows(self.look(b))), {"All"})

    def test_gone_before_is_asked_twice_again(self):
        b = self.start()
        self.recipe("Fine", "http://a.example.com/fine", OK)
        self.recipe("Pie", "http://b.example.com/pie", says(404))
        self.look(b)
        self.time += timedelta(days=2)
        self.sites.pages["b.example.com/pie"] = [says(404), OK]
        self.assertEqual(self.rows(self.look(b)), {})
        self.assertEqual(self.unsure(b), {})

    def test_no_recipe_is_silently_left_out(self):
        b = self.start()
        self.recipe("Fine", "http://a.example.com/fine", OK)
        self.recipe("Spaced", "http://b.example.com/my pie")
        self.sites.add("b.example.com/my%20pie", says(404))
        for name, url in (("Slash", "http://b.example.com\\x"), ("Bracket", "http://[bad/x"), ("Quote", 'http://b.example.com/"onclick="x'), ("Port", "http://b.example.com:8080/x")):
            self.recipe(name, url)
        self.recipe("Grandma", "Grandma's book"), self.recipe("None", None)
        page = self.look(b)
        self.assertEqual(set(self.rows(page)), {"Spaced"})
        self.assertIn("6 web addresses", page)
        self.assertIn("1 recipe has a source that is not a web address.", page)
        self.assertEqual(self.unsure(b), {"Slash": links.PRIVATE, "Bracket": links.PRIVATE, "Quote": links.PRIVATE, "Port": links.PORT})
        raw = b.get(f"{PAGE}?kind=unsure").text
        self.assertNotIn('"onclick="', raw)
        self.assertNotIn('href="http://[bad', raw)

    def test_stop_and_go_on(self):
        b = self.start()

        def then_stop(sock):
            self.page.stop_links()
            sock.sendall(says(404))
        self.recipe("One", "http://a.example.com/1", OK)
        self.recipe("Two", "http://b.example.com/2", [then_stop, says(404)])
        self.recipe("Three", "http://c.example.com/3", OK)
        page = self.look(b)
        self.assertIn("Stopped, as you asked.", page)
        self.assertEqual(self.sites.urls(), ["a.example.com/1", "b.example.com/2"])
        self.assertIn("2 addresses were not asked yet: look again for those.", page)
        self.assertIn("No page is gone so far.", page)
        self.assertEqual(self.rows(self.look(b)), {"Two": links.NOT_THERE[404]})
        self.assertNotIn("a.example.com/1", self.sites.urls()[:2])

    def test_a_limit_for_one_look(self):
        b = self.start()
        for n in range(5):
            self.recipe(f"Soup {n}", f"http://s{n}.example.com/x", OK)
        with mock.patch.object(links_page, "LIMIT", 3):
            self.assertIn("2 addresses were not asked yet", self.look(b))
            first = self.sites.urls()
            self.assertEqual(len(first), 3)
            self.assertNotIn("not asked yet", self.look(b))
            self.assertEqual(len(set(self.sites.urls()) - set(first)), 2)
            self.assertIn("in the last 24 hours", self.look(b))
            self.assertEqual(self.sites.urls(), [])
            self.time += timedelta(days=2)
            self.look(b)
            self.assertEqual(self.sites.urls(), first)

    def test_nothing_is_gone_when_companion_is_offline(self):
        b = self.start()
        for n in range(12):
            self.recipe(f"Soup {n}", f"http://s{n}.example.com/x", OK)
        self.recipe("Pie", "http://pie.example.com/x", says(404))
        self.assertEqual(set(self.rows(self.look(b))), {"Pie"})
        names, self.sites.names = self.sites.names, {}  # every name "does not exist"
        self.time += timedelta(days=2)
        page = self.look(b)
        self.assertIn("internet connection or DNS is down", page)
        self.assertEqual(set(self.rows(page)), {"Pie"})  # the last result stays
        self.assertEqual(self.unsure(b), {})
        self.sites.names = dict.fromkeys(names, socket.gaierror(socket.EAI_AGAIN, "try again"))
        self.assertIn("internet connection or DNS is down", self.look(b))
        self.sites.names = names
        self.assertEqual(set(self.rows(self.look(b))), {"Pie"})

    def test_offline_the_first_time_and_half_way(self):
        b = self.start()
        for n in range(3):
            self.recipe(f"Soup {n}", f"http://s{n}.example.com/x")
        page = self.look(b)
        self.assertIn("Nothing could be confirmed", page)  # only dead names, and nothing that works
        self.assertNotIn("Nobody looked yet", page)
        self.assertIn("Looked at today", page)
        self.assertEqual(self.rows(page), {})
        self.assertEqual(set(self.unsure(b).values()), {links_page.NO_PROOF})
        (self.data / links_page.FILE).unlink()
        self.sites.names = {f"s{n}.example.com": socket.gaierror(socket.EAI_AGAIN, "try again") for n in range(3)}
        page = self.look(b)
        self.assertIn("internet connection or DNS is down", page)
        self.assertEqual(set(self.unsure(b).values()), {links.NO_LOOKUP})
        (self.data / links_page.FILE).unlink()
        self.sites.names = {}

        def last_one(sock):
            self.sites.names = {}  # before the answer: Companion may already look for the next one
            sock.sendall(OK)
        self.sites.add("s0.example.com/x", last_one)
        self.assertEqual(self.rows(self.look(b)), {})
        self.assertEqual(self.unsure(b), {"Soup 1": links_page.NO_PROOF, "Soup 2": links_page.NO_PROOF})

    def test_only_not_found_everywhere_is_no_proof(self):
        b = self.start()
        for n in range(3):
            self.recipe(f"Soup {n}", f"http://s{n}.example.com/x", says(404))
        self.assertEqual(self.rows(self.look(b)), {})
        self.assertEqual(set(self.unsure(b).values()), {links_page.NO_PROOF})

    def test_many_dead_sites_in_a_row_are_gone_when_another_page_works(self):
        b = self.start()
        self.recipe("Fine", "http://a.example.com/x", OK)
        for n in range(links_page.SILENT + 2):
            self.recipe(f"Soup {n}", f"http://s{n}.example.com/x")
        self.assertEqual(len(self.rows(self.look(b))), links_page.SILENT + 2)

    def test_a_site_with_trouble_is_left_alone(self):
        b = self.start()
        self.recipe("Fine", "http://a.example.com/x", OK)
        for n in range(6):
            self.recipe(f"Wall {n}", f"http://wall.example.com/{n}", says(403))
            self.recipe(f"Busy {n}", f"http://busy.example.com/{n}", says(429))
            self.recipe(f"Front {n}", f"http://front.example.com/{n}", to("/"))
        self.look(b)
        asked = [u.split("/")[0] for u in self.sites.urls()]
        self.assertEqual({k: asked.count(k) for k in asked}, {"a.example.com": 1, "wall.example.com": links_page.STRIKES, "busy.example.com": 1, "front.example.com": 6})
        self.assertEqual(list(self.unsure(b).values()).count(links_page.LEFT_ALONE), 3 + 5)

    def test_another_address_since(self):
        b = self.start()
        self.recipe("Fine", "http://a.example.com/x", OK)
        pie, stew = self.recipe("Pie", "http://b.example.com/pie", says(404)), self.recipe("Stew", "http://b.example.com/stew", says(404))
        self.assertEqual(set(self.rows(self.look(b))), {"Pie", "Stew"})
        pie["orgURL"], stew["orgURL"] = "http://b.example.com/new-pie", None
        self.sites.add("b.example.com/new-pie")
        page = self.text(b)
        self.assertEqual(self.rows(page), {})
        self.assertIn("1 address was not asked yet: look again for that one.", page)
        self.sites.urls()
        self.assertEqual(self.rows(self.look(b)), {})
        self.assertEqual(self.sites.urls(), ["b.example.com/new-pie"])
        self.assertNotIn("stew", (self.data / links_page.FILE).read_text())

    def test_copies_are_left_out(self):
        b = self.start(LEAVE_ALONE_TAG="Hands off")
        self.recipe("Fine", "http://a.example.com/x", OK)
        self.recipe("Stew", "http://b.example.com/stew", says(404))
        self.recipe("Stew (Easy to follow)", "http://b.example.com/stew", extras={MARKERS["easy"]: "v1"})
        paired = self.recipe("Stew 2", "http://b.example.com/stew")
        write_json(self.data / "easy-pairs.json", {"x": {"copyId": paired["id"]}})
        self.recipe("Mine", "http://b.example.com/mine", says(410), tags=[self.fake.add_tag("Hands off")])
        for _ in range(2):
            self.assertEqual(set(self.rows(self.look(b))), {"Stew", "Mine"})

    def test_while_it_runs(self):
        b = self.start()
        self.page.jobs.start(links_page.JOB, lambda job: time.sleep(0.6) or {"text": ""}, stop=False)
        page = self.text(b)
        for words in ('http-equiv="refresh"', "Visiting the web pages of your recipes", 'value="stop"'):
            self.assertIn(words, page)
        b.post(PAGE, {"do": "stop"})
        self.assertIn("Stopping after this address", self.text(b))
        b.post(PAGE, {"do": "look"})
        self.assertIn("still busy", self.text(b))
        self.finish()

    def test_only_with_the_right_to_change_settings_and_a_token(self):
        b = self.start()
        self.recipe("Pie", "http://a.example.com/pie", OK)
        self.assertEqual(b.raw_post(PAGE, {"do": "look"}).status_code, 400)
        robin = next(p["user"]["id"] for p in self.fake.people if p["user"]["username"] == "robin")
        other = self.signed_in("robin")
        for can, status in (((SEE, APPROVE), 403), ((SEE, SETTINGS), 200)):
            self.page.people.save_person(robin, NO_ACCESS, {k: k in can for k in PERMISSIONS}, person_mark(self.page.people.load(), robin))
            self.assertEqual(other.get(PAGE).status_code, status)
            self.assertEqual(f'href="{PAGE}"' in other.get("/").text, status == 200)
            self.assertEqual(other.post(PAGE, {"do": "look"}, page="/history").status_code, 303 if status == 200 else 403)
            self.finish()
            self.assertEqual(self.sites.urls(), ["a.example.com/pie"] if status == 200 else [])

    def test_mealie_away(self):
        b = self.start()
        self.recipe("Pie", "http://a.example.com/pie", OK)
        self.look(b)
        self.fake.fail_next("GET", "/api/recipes", 401)
        page = self.text(b)
        self.assertIn("did not expect (401)", page)
        self.assertIn("can't be shown while Mealie gives no answer", page)
        self.fake.fail_next("GET", "/api/recipes", 401)
        b.post(PAGE, {"do": "look"}, page="/")
        self.finish()
        self.assertIn("did not expect (401)", self.page.jobs.of(links_page.JOB).error)

    def test_another_mealie(self):
        b = self.start()
        self.recipe("Pie", "http://a.example.com/pie", OK)
        self.look(b)
        self.sites.urls()
        path = self.data / server.SERVER_FILE
        write_json(path, {**read_json(path), "other": {"id": "another", "at": "2026-12-15T00:00:00Z"}})
        self.assertIn("looks like another Mealie", self.text(b))
        self.assertIn(links_page.FILE, server.BELONGS)
        with mock.patch.object(self.fake, "user", {**self.fake.user, "groupId": "another group"}):
            self.look(b)
        self.assertIn("looks like another Mealie", self.page.jobs.of(links_page.JOB).error)
        self.assertEqual(self.sites.asked, [])

    def test_damaged_file_and_names_that_are_only_text(self):
        b = self.start()
        self.recipe("Fine", "http://a.example.com/x", OK)
        self.recipe("<script>alert(1)</script>", "http://a.example.com/pie", says(404))
        url, good = "http://a.example.com/pie", {"at": "2026-12-15T00:00:00Z", "result": GONE, "why": "", "sure": True}
        pages = [{"pages": {url: {**good, **odd}}, "copies": [], "at": good["at"]} for odd in (
            {"at": "x"}, {"at": "0001-01-01T00:00:00+14:00"}, {"at": "0001-01-01T00:00:00Z"}, {"at": "9999-12-31T23:59:59Z"}, {"at": 5}, {"why": 1}, {"why": "\ud800"}, {"result": []})]
        for broken in ("{ broken", "[]", "{}", "[" * 100_000, *map(json.dumps, (
                {"pages": {"x": 1}, "copies": []}, {"pages": {}, "copies": [1]}, {"pages": {}, "copies": [], "at": "0001-01-01T00:00:00Z"}, *pages))):
            with self.subTest(broken[:150]):
                (self.data / links_page.FILE).write_text(broken)
                self.assertIn("Nobody looked yet", self.text(b))
        self.look(b)
        page = b.get(PAGE).text
        self.assertIn("&lt;script&gt;alert(1)", page)
        self.assertNotIn("<script>alert", page)


if __name__ == "__main__":
    unittest.main()
