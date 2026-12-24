"""An author who is only a reference: reading the page itself, only when a person asked, and finding the name (page_itself.py, author.named)."""

import html
import json
import re
import time
import unittest
from unittest import mock

from companion import author, page_itself, source_links as links
from companion.author import AuthorStore, kept
from companion.config import load_saved
from companion.history import recipe_changes
from companion.page_itself import _text, find
from companion.store import utc_now
from tests import test_author
from tests.test_author import PAGE_DATA
from tests.test_source_links import IP, Sites, says, to

URL = "http://a.example.com/pie"
REF = "https://a.example.com/#/schema/person/1"
JANE = {"@type": "Person", "@id": REF, "name": "Jane &amp; Co", "sameAs": ["https://x.com/jane"]}
RECIPE = {"@type": "Recipe", "name": "Apple Pie", "author": {"@id": REF}}


def script(*data):
    return "".join(f'<script type="application/ld+json" class="x">{x if isinstance(x, str) else json.dumps(x)}</script>' for x in data)


def page(*data):
    return f"<!DOCTYPE html><html><head>{script(*data)}</head><body>Pie</body></html>"


def answer(body, *lines, kind="text/html; charset=UTF-8", length=True):
    body = body if isinstance(body, bytes) else body.encode()
    return says(200, f"Content-Type: {kind}", *([f"Content-Length: {len(body)}"] if length else []), *lines) + body


def chunks(body, size=700):
    body = body.encode()
    return b"".join(b"%x;a=b\r\n%s\r\n" % (len(body[n:n + size]), body[n:n + size]) for n in range(0, len(body), size)) + b"0\r\n\r\n"


GOOD = page({"@graph": [RECIPE, JANE]})


class FindTests(unittest.TestCase):
    def names(self, text, *refs):
        return {k: v["name"] for k, v in find(text, list(refs) or [REF], URL).items()}

    def test_the_name(self):
        self.assertEqual(find(GOOD, [REF], URL), {REF: {"name": "Jane & Co", "links": ["https://x.com/jane"]}})
        article = {"@type": "Article", "author": {"@id": REF, "name": "Jane & Co"}}
        self.assertEqual(find(page(article, [JANE]), [REF], URL)[REF]["links"], ["https://x.com/jane"])  # the one that has links
        self.assertEqual(self.names(page({**JANE, "@type": "Organization"})), {REF: "Jane & Co"})
        for own, there in (("#jane", URL + "#jane"), (URL + "#jane", "#jane"), ("/#jane", "/#jane")):
            self.assertEqual(self.names(page({**JANE, "@id": there}), own), {own: "Jane & Co"})

    def test_never_someone_else(self):
        review = {"@type": "Review", "author": {"@type": "Person", "name": "Bob"}}
        for data in ({**JANE, "@id": REF + "2"}, {**JANE, "@id": REF.upper()}, {**JANE, "@id": [REF]}, {**RECIPE, "review": [review]}, {"@type": "Person", "name": "Jane"},
                     [JANE, {**JANE, "name": "Bob"}], {**JANE, "name": ""}, {**JANE, "name": "https://a.example.com"}, *({**JANE, "@type": x} for x in ("WebSite", "CreativeWork", "Review", "Blog", "Comment", "Book")),
                     {**JANE, "@type": ["Person", "https://schema.org/ProfilePage"]}, {"publisher": {"@type": "Organization", "name": "Pie Site"}}):
            with self.subTest(data):
                self.assertEqual(self.names(page(data)), {})
        self.assertEqual(self.names(page(JANE, {**JANE, "name": "Bob"})), {})  # also in two scripts
        self.assertEqual(self.names(page({**JANE, "@id": "_:b0"}), "_:b0"), {})

    def test_only_real_scripts(self):
        for text in (f"<!-- {script(JANE)} -->", f"<script>var x = '{script(JANE)[:-9]}'</script>", script(JANE).replace("ld+json", "json"), script(JANE)[:-9],
                     script(JANE).replace("type=", "data-type="), "<!-- " + script(JANE), html.escape(script(JANE))):
            with self.subTest(text[:40]):
                self.assertEqual(self.names(text), {})
        for text in (script(JANE).upper().replace("NAME", "name").replace("@ID", "@id").replace("JANE &AMP; CO", "Jane & Co").replace(REF.upper(), REF),
                     "<!--><SCRIPT src=x></SCRIPT ><!-- <script> -->" + script(JANE).replace('"application/ld+json"', "application/ld+json", 1)):
            self.assertEqual(self.names(text), {REF: "Jane & Co"})

    def test_broken_and_hostile_data(self):
        for bad in ("{half", "", "[" * 500_000, '{"a":' * 100_000, "9" * 10_000, "NaN", "null", '"text"', '{"@id": 1, "@graph": {"@graph": [null]}}'):
            with self.subTest(bad[:10]):
                self.assertEqual(self.names(page(bad, JANE)), {REF: "Jane & Co"})
        self.assertEqual(self.names(page(*[{}] * 49, JANE)), {REF: "Jane & Co"})
        self.assertEqual(self.names(page(JANE, *[{}] * 50)), {})
        self.assertEqual(self.names(page([JANE, *[[]] * author.NODES])), {})
        began = time.monotonic()
        for text in ("<script " * 300_000, "<script>" * 300_000, "<!--" * 600_000, "<!-->" * 500_000, "<script type=" + " " * 2_900_000, script("[" + "[]," * 900_000 + "[]]")):
            self.assertEqual(self.names(text), {})
        self.assertLess(time.monotonic() - began, 10)

    def test_letters(self):
        text = page('{"@id": "%s", "name": "Zoë’s"}' % REF)
        for charset, kind in (("utf-8", "text/html"), ("utf-8", "text/html; charset=UTF-8"), ("cp1252", "text/html; charset=ISO-8859-1"), ("utf-8", "text/html; charset=punycode"),
                              ("utf-8", "text/html; charset=iso-8859-12")):
            self.assertEqual(self.names(_text(text.encode(charset), kind)), {REF: "Zoë’s"})
        self.assertEqual(self.names(_text(('<meta charset="windows-1252">' + text).encode("cp1252"), "text/html")), {REF: "Zoë’s"})
        self.assertEqual(self.names(_text(text.encode("cp1252"), "text/html")), {})  # rather none than "Zo?"


class LookTests(unittest.TestCase):
    def setUp(self):
        self.sites = Sites(self)
        pause = mock.patch.object(links, "PAUSE", 0)
        pause.start(), self.addCleanup(pause.stop)

    def check(self, given, why, url=URL):
        self.sites.add("a.example.com/pie", given)
        found, said = page_itself.look(url, [REF])
        self.assertEqual((said, list(found)), (why, [] if why else [REF]))

    def test_pages_that_are_read(self):
        for given in (answer(GOOD), answer(GOOD, length=False), answer(chunks(GOOD), "Transfer-Encoding: chunked", length=False),
                      answer(chunks(GOOD), "Transfer-Encoding: Chunked", "Content-Length: 3", length=False), answer(GOOD, "Content-Encoding: identity"),
                      answer(GOOD, kind="application/xhtml+xml"), answer(GOOD) + b"more than it said"):
            with self.subTest(given[:120]):
                self.check(given, "")

        def bit_by_bit(sock):
            for n in range(0, len(whole := answer(chunks(GOOD, 50), "Transfer-Encoding: chunked", length=False)), 7):
                sock.sendall(whole[n:n + 7])
        self.check(bit_by_bit, "")
        self.sites.urls()
        self.check(to("http://b.example.com/new"), links.NO_LOOKUP)
        self.sites.add("b.example.com/new", answer(GOOD))
        self.check(to("http://b.example.com/new"), "", URL + "#top")
        self.assertEqual(self.sites.urls(), ["a.example.com/pie", "a.example.com/pie", "b.example.com/new"])

    def test_pages_that_are_not(self):
        chunked = "Transfer-Encoding: chunked"
        cut = GOOD.replace("</html>", "")
        for given, why in ((answer(GOOD, "Content-Encoding: gzip"), links.PACKED), (answer(GOOD, "Transfer-Encoding: gzip, chunked"), links.PACKED),
                           (answer(GOOD, kind="application/pdf"), links.NO_PAGE), (says(200) + GOOD.encode(), links.NO_PAGE),
                           (answer(GOOD, "Content-Length: 99999", length=False), links.CUT), (answer(cut, length=False), links.CUT),
                           (answer(chunks(GOOD)[:-5], chunked, length=False), links.CUT), (answer(chunks(GOOD)[:200], chunked, length=False), links.CUT),
                           (answer("zz\r\n" + GOOD, chunked, length=False), links.ODD), (answer("-5\r\n" + GOOD, chunked, length=False), links.ODD),
                           (answer("5\r\nabcdefgh\r\n", chunked, length=False), links.ODD), (answer("1" * 5000, chunked, length=False), links.ODD),
                           (answer(GOOD, "Content-Length: -5", length=False), links.ODD), (answer(GOOD, "Content-Length: 5"), links.ODD),
                           (answer("ffffffff\r\n", chunked, length=False), links.TOO_BIG), (answer("", f"Content-Length: {page_itself.PAGE + 1}", length=False), links.TOO_BIG),
                           (says(404), links.NOT_THERE[404]), (says(204), "The site gave an unexpected answer (204)."), (says(206) + GOOD.encode(), "The site gave an unexpected answer (206)."),
                           (to("http://10.0.0.1/x"), links.AWAY), (to("http://home.example.com/x"), links.AWAY)):
            with self.subTest(given[:150]):
                self.sites.names["home.example.com"] = ["192.168.1.5"]
                self.check(given, why)
        self.assertEqual({ip for ip, _ in self.sites.connected}, {IP})
        self.sites.names["a.example.com"] = [IP, "10.0.0.1"]
        self.check(answer(GOOD), links.PRIVATE)

    def test_a_page_without_an_end(self):
        def pours(first):
            def send(sock):
                sock.sendall(first)
                while True:
                    sock.sendall(b"3e8\r\n" + b"x" * 1000 + b"\r\n")
            return send
        with mock.patch.object(page_itself, "PAGE", 200_000):
            self.check(pours(answer("", length=False)), links.TOO_BIG)
            self.check(pours(answer("", "Transfer-Encoding: chunked", length=False)), links.TOO_BIG)

    def test_the_time_is_for_everything(self):
        def drips(sock):
            sock.sendall(answer("", length=False))
            while True:
                sock.sendall(b"x")
                time.sleep(0.02)

        def slow_redirect(sock):
            time.sleep(0.15)
            sock.sendall(to(URL))
        for given in (drips, slow_redirect):
            with self.subTest(given.__name__), mock.patch.object(links, "WHOLE", 0.4):
                began = time.monotonic()
                self.check(given, links.SLOW)
                self.assertLess(time.monotonic() - began, 3)
        with mock.patch.object(links, "SECONDS", 0.3):
            self.check(drips, links.SLOW)


class ServiceTests(test_author.ServiceTest):
    comp, add = test_author.ServiceTests.comp, test_author.ServiceTests.add

    def test_the_service_never_visits(self):
        never = AssertionError("a visit")
        with mock.patch.object(links.Visitor, "visit", side_effect=never) as visit, mock.patch.object(page_itself, "look", side_effect=never) as look, \
                mock.patch.object(links, "_connect", side_effect=never) as connect, mock.patch.object(links, "_lookup", side_effect=never) as lookup:
            comp = self.comp()
            live = self.add(comp, data={**PAGE_DATA, "author": {"@id": REF}})
            with self.assertLogs("companion.loop", "INFO") as log:
                self.cycles(comp)
            self.assertIn(author.NOT_PASSED, "\n".join(log.output))
            some = self.add(comp, "https://example.com/2", "Pie 2", {**PAGE_DATA, "author": [test_author.JANE, {"@id": REF}]})
            self.cycles(comp), self.cycles(self.comp())
            for mocked in (visit, look, connect, lookup):
                mocked.assert_not_called()
        entry = AuthorStore(self.data).get(live["id"])
        self.assertEqual((entry["result"], entry["why"], entry["page"], kept(live), comp.state.to_author), ("failed", author.NOT_PASSED, "Apple Pie", None, {}))
        entry = AuthorStore(self.data).get(some["id"])  # not all of them: only a person can keep that
        self.assertEqual((entry["result"], entry["why"], author.names(entry["found"]), kept(some)), ("found", author.PARTLY, "Jane Doe", None))
        self.assertEqual(self.fake.count("POST", "/api/recipes/test-scrape-url"), 2)

    def test_a_name_elsewhere_in_mealies_answer(self):
        comp = self.comp()
        live = self.add(comp, data={**PAGE_DATA, "author": {"@id": "#x"}, "publisher": {"@type": "Organization", "@id": "#x", "name": "Pie Site"}})
        self.cycles(comp)
        self.assertEqual(author.names(kept(live)), "Pie Site")


class PageTests(test_author.WebTest):
    text, look, seen, keep, patches, ask, send = (getattr(test_author.PageTests, x) for x in ("text", "look", "seen", "keep", "patches", "ask", "send"))

    def start(self, *authors, **env):
        b = test_author.PageTests.start(self, **env)
        self.live["orgURL"] = URL
        self.fake.pages[URL] = {**RECIPE, "author": list(authors) or {"@id": REF}, "nutrition": {"calories": "200 kcal"}}
        self.sites = Sites(self)
        self.sites.add("a.example.com/pie", answer(GOOD))
        return b

    def test_found_kept_and_undone(self):
        b = self.start()
        self.assertIn("Companion visits the page once too", html.unescape(self.text(b)))
        shown = html.unescape(self.look(b))
        self.assertIn("Jane & Co", shown)
        self.assertNotIn(author.PARTLY, shown)
        self.assertEqual((self.sites.urls(), self.patches()), (["a.example.com/pie"], 0))
        self.assertIn("Kept with Apple Pie: by Jane & Co.", self.keep(b, shown))
        self.assertEqual(kept(self.live)["authors"], [{"name": "Jane & Co", "links": ["https://x.com/jane"]}])
        b.post("/history", {"do": "undo", "id": recipe_changes(self.data)[0].id})
        self.assertEqual((self.live["extras"], self.sites.urls()), ({"mine": "stays"}, []))

    def test_for_real_in_a_dry_run(self):
        b = self.start({"name": "Al"}, {"@id": "#gone"}, {"@id": REF}, DRY_RUN="true")
        shown = html.unescape(self.look(b))
        self.assertIn(author.PARTLY, shown)
        self.assertLess(shown.index(">Al<"), shown.index("Jane & Co"))
        self.assertIn("the dry run is on", self.keep(b, shown))
        card, yes = self.ask(b, "keep", self.seen(shown))
        self.assertIn(author.PARTLY, card)
        self.assertEqual(self.patches(), 0)
        self.assertIn("Kept with Apple Pie: by Al, Jane & Co.", self.send(b, yes))
        self.assertIn(author.PARTLY, self.text(b))
        self.assertEqual((self.patches(), self.sites.urls()), (1, ["a.example.com/pie"]))

    def test_not_found_and_not_read(self):
        b = self.start()
        for given, words in ((answer(page(RECIPE)), author.NOT_THERE), (answer(page(JANE, {**JANE, "name": "Bob"})), author.NOT_THERE), (says(403), f"{author.NO_VISIT} The site did not let Companion look (403).")):
            self.sites.add("a.example.com/pie", given)
            shown = html.unescape(self.look(b))
            self.assertIn(f"{author.NOT_PASSED} {words} Nothing was changed.", shown)
            self.assertNotIn('value="keep"', shown)
            self.assertIn("200", re.search(r'class="checks".*?</div>', shown, re.S)[0])  # the rest is still offered
        self.sites.names["a.example.com"] = ["192.168.1.5"]
        self.assertIn(links.PRIVATE, self.look(b))
        self.assertEqual((len(self.sites.connected), self.patches()), (3, 0))

    def test_some_of_them_and_a_visit_that_fails(self):
        b = self.start({"name": "Al"}, {"@id": REF})
        self.sites.add("a.example.com/pie", says(403))
        shown = html.unescape(self.look(b))
        self.assertIn(f"{author.PARTLY} {author.NO_VISIT} The site did not let Companion look (403).<", shown)
        self.assertIn('value="keep"', shown)
        self.sites.add("a.example.com/pie", answer(page(RECIPE)))
        self.assertIn(f"{author.PARTLY}<", self.look(b))

    def test_a_reference_that_means_nothing_elsewhere(self):
        b = self.start({"@id": "_:b0"})
        self.assertIn(f"{author.NOT_PASSED} Nothing was changed.", html.unescape(self.look(b)))
        self.fake.pages[URL]["author"] = [{"name": "Al"}, {"@id": "_:b0"}]
        self.assertIn(f"{author.PARTLY}<", self.look(b))
        self.assertEqual((self.sites.urls(), self.sites.looked_up), ([], []))
        self.fake.pages[URL]["author"] = [{"@id": "_:b0"}, {"@id": REF}]
        with mock.patch.object(page_itself, "look", wraps=page_itself.look) as look:
            shown = html.unescape(self.look(b))
        look.assert_called_once_with(URL, [REF])
        self.assertIn("Jane & Co", shown)
        self.assertIn(f"{author.PARTLY}<", shown)

    def test_no_visit_without_a_reason(self):
        b = self.start()
        for given, words in ((None, "does not say who wrote"), ({"@type": "Person"}, "does not say who wrote"), ({"@id": REF, "name": "Al"}, ">Al<"), ({"@id": ""}, "does not say who wrote"),
                             ("Al", ">Al<")):
            with self.subTest(given):
                self.fake.pages[URL]["author"] = given
                self.assertIn(words, self.look(b))
        self.fake.pages.clear()
        self.assertIn(author.NO_RECIPE, self.look(b))
        self.assertEqual((self.sites.urls(), self.sites.looked_up), ([], []))

    def test_stopped_during_the_visit(self):
        self.start()
        store = AuthorStore(self.data)
        with self.assertRaises(KeyboardInterrupt):
            author.ask(self.page._client(self.fake.url, load_saved(self.data).token), store, self.live, utc_now, mock.Mock(side_effect=KeyboardInterrupt))
        self.assertEqual(store.get(self.live["id"])["why"], author.CUT_OFF)
