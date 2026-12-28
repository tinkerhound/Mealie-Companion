"""The page of one recipe, opened from a button in Mealie: ask the AI, come back to it after signing in, and the address of the button."""

import html
import json
import time
import uuid
from unittest import mock

from companion import easy, server, step_names
from companion.as_is import AsIsStore
from companion.cleanup_feature import SuggestionStore
from companion.people import APPROVE, NO_ACCESS, PERMISSIONS, SEE, person_mark
from companion.tagging import TagSuggestionStore
from companion.waiting import TagQueue, list_waiting
from companion.web import recipe_page
from tests.fake_ai import FakeAI
from tests.test_easy import GOOD_EASY, answer
from tests.test_tagging import reply
from tests.test_web import NOW, WebTest
from tests.test_web_waiting import GOOD, STEPS

NAMES = {"names": [{"step": 1, "name": "Mix"}, {"step": 2, "name": "Bake"}]}
ANSWERS = {"steps": json.dumps(GOOD), "names": json.dumps(NAMES), "easy": answer(GOOD_EASY), "tags": json.dumps(reply(["Dessert"], ["Easy"]))}
STORES = {"steps": SuggestionStore, "names": step_names.NameSuggestionStore, "easy": easy.EasyStore, "tags": TagSuggestionStore}
BAD_STEPS = json.dumps({"steps": [{"text": "Bake at 900°F for 99 minutes.", "from": [1, 2, 3]}], "additions": []})


class RecipeWeb(WebTest):
    def start(self, ai=True, **env):
        if ai:
            self.ai = FakeAI().__enter__()
            self.addCleanup(self.ai.__exit__)
            env = {"AI_BASE_URL": self.ai.url, "AI_MODEL": "m", "EASY": "true", **env}
        self.connected(**env)
        self.r = self.recipe()
        self.path = f"/recipe/{self.r['id']}"
        return self.signed_in()

    def recipe(self, name="Butter Cookies", **more):
        return self.fake.add_recipe(name, ["1 cup butter", "1 cup sugar", "2 cups flour"], steps=STEPS, **more)

    def finished(self, b, path=""):
        end = time.monotonic() + 15
        while self.page.jobs.busy():
            self.assertLess(time.monotonic(), end)
            time.sleep(0.02)
        return html.unescape(b.get(path or self.path).text)

    def ask(self, b, kind, *replies, path=""):
        self.ai.replies = list(replies)
        self.assertEqual(b.post(path or self.path, {"kind": kind}, page="/waiting").headers["Location"], path or self.path)
        return self.finished(b, path)

    def writes(self):
        return self.fake.count("PATCH") + self.fake.count("PUT") + self.fake.count("DELETE")

    def refused(self, b, words, kind="steps"):
        """Neither the page nor a form that is sent anyway asks the AI."""
        page = html.unescape(b.get(self.path).text)
        self.assertIn(words, page)
        self.assertNotIn('name="kind"', page)
        self.assertIn(words, self.ask(b, kind))
        self.assertEqual(self.ai.requests, [])
        self.assertEqual(list_waiting(self.data), [])


class AskTests(RecipeWeb):
    def test_a_dough_without_percentages_says_why(self):
        b = self.start(ai=False, BAKERS_PERCENT="true")
        self.assertNotIn("percentages", b.get(self.path).text)  # cookies
        bread = self.fake.add_recipe("Bread", ["500 g flour", "300 g water", "5 g yeast"], steps=["Knead and bake."])
        self.assertIn("No baker's percentages: “500 g flour” is not linked to a food.", html.unescape(b.get(f"/recipe/{bread['id']}").text))

    def test_opening_it_starts_nothing(self):
        b = self.start()
        before = {m: self.fake.count(m) for m in ("POST", "PATCH", "PUT", "DELETE")}
        for path in (self.path, self.path + "?kind=steps", self.path.upper().replace("/RECIPE", "/recipe")):
            page = b.get(path)
            self.assertEqual(page.status_code, 200)
        for words in ("Butter Cookies", "/r/butter-cookies", "Clearer steps", "Step names", "Easy to follow copy", "Tags"):
            self.assertIn(words, page.text)
        self.assertEqual({m: self.fake.count(m) for m in before}, before)
        self.assertIsNone(self.page.jobs.of(recipe_page.JOB))
        self.assertEqual(self.ai.requests, [])

    def test_looking_does_not_take_a_changed_recipe_off_the_as_is_list(self):
        b = self.start()
        AsIsStore(self.data).leave(self.r, NOW)
        self.fake.recipes[self.r["slug"]].update(description="new", updatedAt="2030-01-01T00:00:00+00:00")
        self.assertIn('name="kind"', b.get(self.path).text)
        self.assertIn(self.r["id"], AsIsStore(self.data).all())
        self.assertIn("a suggestion waits", self.ask(b, "steps", ANSWERS["steps"]))
        self.assertEqual(AsIsStore(self.data).all(), {})

    def every_kind(self, dry):
        b = self.start(DRY_RUN=dry)
        recipes, writes = json.dumps(self.fake.recipes, default=str), self.writes()
        for kind in recipe_page.KINDS:
            with self.subTest(kind):
                page = self.ask(b, kind, ANSWERS[kind])
                self.assertIn("waits for your OK.", page)
                self.assertIn(f'href="/waiting?kind={kind}"', page)
                self.assertIn(f"Ask again: {recipe_page.KINDS[kind][0]}", page)
                self.assertIn("Butter Cookies", b.get(f"/waiting?kind={kind}").text)
                self.assertEqual([i.kind for i in list_waiting(self.data)], [kind])
                self.assertEqual((json.dumps(self.fake.recipes, default=str), self.writes()), (recipes, writes))
                STORES[kind](self.data).remove(self.r["id"])  # answered since: not said any more
                self.assertNotIn("waits for your OK", b.get(self.path).text)

    def test_every_kind_waits_and_mealie_is_not_changed(self):
        self.every_kind("false")

    def test_every_kind_in_a_dry_run(self):
        self.every_kind("true")

    def test_a_recipe_outside_only_tag_can_be_asked_about(self):
        b = self.start(ONLY_TAG="Try")
        self.assertIn("a suggestion waits", self.ask(b, "steps", ANSWERS["steps"]))

    def test_a_failed_new_try_keeps_the_old_one(self):
        b = self.start()
        self.ask(b, "steps", ANSWERS["steps"])
        old = SuggestionStore(self.data).get(self.r["id"])
        page = self.ask(b, "steps", *[BAD_STEPS] * 3)
        self.assertIn("did not pass", page)
        self.assertIn("The suggestion from before still waits.", page)
        self.assertEqual(SuggestionStore(self.data).get(self.r["id"]), old)
        self.assertIn("can't use", self.ask(b, "steps", *["not json"] * 3))
        self.assertEqual(SuggestionStore(self.data).get(self.r["id"]), old)

    def test_nothing_to_suggest(self):
        b = self.start()
        page = self.ask(b, "tags", json.dumps(reply()))
        self.assertIn("The AI has nothing to suggest for Butter Cookies.", page)
        self.assertNotIn("from before", page)
        self.ask(b, "tags", ANSWERS["tags"])
        old = [i.id for i in list_waiting(self.data)]
        self.assertTrue(old)
        self.assertIn("The suggestion from before still waits.", self.ask(b, "tags", json.dumps(reply())))
        self.assertEqual([i.id for i in list_waiting(self.data)], old)

    def test_only_a_new_tag_name(self):
        b = self.start()
        page = self.ask(b, "tags", json.dumps(reply(new=[("Shortbread", "tag", "it is one")])))
        self.assertIn("A new tag name for Butter Cookies waits", page)
        self.assertIn('href="/waiting?kind=new-tag"', page)
        self.assertIn("A new tag name waits for your OK", page)  # in its row too
        self.assertEqual(len(TagQueue(self.data).new_names()), 1)

    def test_a_recipe_that_is_not_in_english_gets_no_easy_copy(self):
        b = self.start()
        with mock.patch.object(easy, "language", return_value="nl"):
            self.assertIn("is not in English", self.ask(b, "easy"))
        self.assertEqual(self.ai.requests, [])

    def test_the_result_is_only_on_its_own_page(self):
        b, other = self.start(), self.recipe("Plain Bread")
        self.ask(b, "steps", ANSWERS["steps"])
        self.assertNotIn("a suggestion waits", b.get(f"/recipe/{other['id']}").text)

    def test_names_with_html(self):
        b = self.start()
        r = self.recipe("<script>x</script> & Pie")
        self.ask(b, "tags", ANSWERS["tags"], path=f"/recipe/{r['id']}")
        page = b.get(f"/recipe/{r['id']}").text
        self.assertNotIn("<script>x", page)
        self.assertIn("&lt;script&gt;x&lt;/script&gt; &amp; Pie", page)


class RefusalTests(RecipeWeb):
    def test_leave_alone_tag(self):
        b = self.start(LEAVE_ALONE_TAG="Hands off")
        self.fake.recipes[self.r["slug"]]["tags"] = [self.fake.add_tag("Hands off")]
        for kind in recipe_page.KINDS:
            self.refused(b, "so Companion leaves it alone", kind)

    def test_left_as_it_is(self):
        b = self.start()
        AsIsStore(self.data).leave(self.r, NOW)
        for kind in recipe_page.KINDS:
            self.refused(b, "This recipe is left as it is", kind)

    def test_left_as_it_is_while_the_ai_is_busy(self):
        b, real = self.start(), recipe_page._ask

        def leave_first(*args):
            AsIsStore(self.data).leave(self.r, NOW)
            return real(*args)
        with mock.patch.object(recipe_page, "_ask", leave_first):
            self.assertIn("in the meantime", self.ask(b, "steps", ANSWERS["steps"]))
        self.assertEqual(list_waiting(self.data), [])

    def test_an_easy_copy(self):
        b = self.start()
        easy.EasyStore(self.data).set_pair(str(uuid.uuid4()), {"copyId": self.r["id"]})
        for kind in recipe_page.KINDS:
            self.refused(b, "This is an Easy to follow copy", kind)

    def test_gone(self):
        b = self.start()
        self.path = f"/recipe/{uuid.uuid4()}"
        self.assertEqual(b.get(self.path).status_code, 404)
        self.refused(b, "This recipe is not in Mealie.")

    def test_another_mealie(self):
        b = self.start()
        with mock.patch.object(server, "question", return_value="Is this the same Mealie?"), \
                mock.patch.object(server, "confirm", return_value="Is this the same Mealie?"):
            self.refused(b, "Is this the same Mealie?")

    def test_mealie_away(self):
        b = self.start()
        self.fake.fail_next("GET", f"/api/recipes/{self.r['id']}", 500, times=50)
        page = b.get(self.path)
        self.assertEqual(page.status_code, 503)
        self.assertIn("Mealie gave an answer Companion did not expect", page.text)
        self.assertNotIn('name="kind"', page.text)
        self.assertIn("Mealie gave an answer", self.ask(b, "steps"))
        self.assertEqual(self.ai.requests, [])

    def test_ai_off(self):
        b = self.start(ai=False)
        page = b.get(self.path).text
        self.assertIn("This needs the AI", page)
        self.assertNotIn('name="kind"', page)
        b.post(self.path, {"kind": "steps"}, page="/waiting")
        self.assertIn('role="alert">This needs the AI', b.get(self.path).text)

    def test_busy_with_something_else(self):
        b = self.start()
        with mock.patch.object(self.page.jobs, "busy", return_value=True):
            page = b.get(self.path).text
            self.assertIn("busy with something else", page)
            self.assertIn(" disabled>Ask", page)
            b.post(self.path, {"kind": "steps"})
            self.assertIn("still busy with something else", b.get(self.path).text)
        self.assertEqual(self.ai.requests, [])

    def test_easy_off_and_strange_kinds(self):
        b = self.start(EASY="false")
        self.assertNotIn("Easy to follow copy", b.get(self.path).text)
        for kind in ("easy", "", "titles", "easy-sync", "new-tag"):
            self.assertIn("can't ask for that", self.ask(b, kind), kind)
        self.assertEqual(self.ai.requests, [])

    def test_strange_ids(self):
        b, rid = self.start(), self.r["id"]
        for bad in ("butter-cookies", rid.replace("-", ""), "{" + rid + "}", rid + "0", rid + "%0A", rid + "/x", "..%2Fsettings", "$%7Bid%7D", ""):
            self.assertEqual(b.get("/recipe/" + bad).status_code, 404, bad)

    def test_token_and_permission(self):
        b = self.start()
        self.assertEqual(b.raw_post(self.path, {"kind": "steps"}).status_code, 400)
        robin = self.signed_in("robin")
        who = next(p["user"]["id"] for p in self.fake.people if p["user"]["username"] == "robin")
        self.assertEqual(robin.get(self.path).status_code, 403)
        for can, status in (((SEE,), 403), ((SEE, APPROVE), 200)):
            self.page.people.save_person(who, NO_ACCESS, {p: p in can for p in PERMISSIONS}, person_mark(self.page.people.load(), who))
            self.assertEqual(robin.get(self.path).status_code, status, can)
            if status == 403:
                self.assertEqual(robin.post(self.path, {"kind": "steps"}, page="/").status_code, 403)
        self.assertEqual(self.ai.requests, [])


class SignInReturnTests(RecipeWeb):
    def test_back_to_the_recipe_also_after_a_wrong_password(self):
        self.start(ai=False)
        b = self.browser()
        to = b.get(self.path).headers["Location"]
        self.assertEqual(to, f"/sign-in?recipe={self.r['id']}")
        wrong = b.post(to, {"name": "alex", "password": "no"})
        self.assertIn("Sign in", wrong.text)
        self.assertNotIn("action=", wrong.text.split('<form class="card"')[1].split(">")[0])  # so it goes to the same address again
        self.assertEqual(b.post(to, {"name": "alex", "password": "correct horse"}).headers["Location"], self.path)
        self.assertEqual(b.get(to).headers["Location"], self.path)  # signed in already

    def test_never_anywhere_else(self):
        self.start(ai=False)
        rid = self.r["id"]
        for bad in ("https://evil.example", "//evil.example", f"//evil.example/{rid}", f"{rid}/../../settings", f"{rid}%0d%0aX: y", f"{rid}%0A", "../settings",
                    rid.replace("-", ""), ""):
            r = self.browser().post(f"/sign-in?recipe={bad}", {"name": "alex", "password": "correct horse"})
            self.assertEqual((r.status_code, r.headers["Location"]), (303, "/"), bad)
        r = self.browser().post("/sign-in?next=//evil.example", {"name": "alex", "password": "correct horse", "recipe": rid})
        self.assertEqual(r.headers["Location"], "/")

    def test_other_pages_as_before(self):
        self.start(ai=False)
        for path in ("/waiting", "/recipe/nonsense", "/history"):
            self.assertEqual(self.browser().get(path).headers["Location"], "/sign-in", path)


class ButtonTests(RecipeWeb):
    def address(self, b, **headers):
        page = html.unescape(b.get("/settings", **headers).text)
        self.assertIn("/group/data/recipe-actions", page)
        return page.split('<code class="name">')[1].split("</code>")[0]

    def test_the_address_the_page_is_open_at(self):
        b = self.start(ai=False)
        self.assertEqual(self.address(b), "http://10.0.0.2:9926/recipe/${id}")
        self.assertNotIn("recipe-actions", b.get("/tags").text)

    def test_https_behind_a_proxy(self):
        b = self.start(ai=False, TRUSTED_PROXY="10.0.0.50")
        self.assertEqual(self.address(b, **{"X-Forwarded-For": "10.0.0.77", "X-Forwarded-Proto": "https"}), "https://10.0.0.2:9926/recipe/${id}")

    def test_the_public_address(self):
        b = self.start(ai=False, PUBLIC_ADDRESS="https://companion.example.com:8443")
        self.assertEqual(self.address(b), "https://companion.example.com:8443/recipe/${id}")
