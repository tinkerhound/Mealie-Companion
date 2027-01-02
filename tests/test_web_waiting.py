"""The Waiting page: look, approve, reject, ask again, all at once."""

import html
import io
import json
import re
import threading
import time
import unittest
from unittest import mock

from companion import commands, tag_cleanup, tagsettings as ts
from companion.ai import AiClient
from companion.as_is import AsIsStore
from companion.cleanup_feature import SuggestionStore, suggest
from companion.config import save_changes
from companion.easy import EasyStore, basis
from companion.easy_sync import first_baseline
from companion.health import HARD
from companion.httpclient import HttpError, JsonClient
from companion.loop import Companion
from companion.history import DELETE_REJECTED, NAME_APPROVED, NAME_REJECTED, TAG_DELETED, ActivityLog, recipe_changes
from companion.people import APPROVE, NO_ACCESS, PERMISSIONS, SEE, SETTINGS, person_mark
from companion.state import stop_writes, write_lock, writes_stopped
from companion.state import State
from companion.store import SnapshotStore, write_json
from companion.tag_cleanup import look_for_unused
from companion.tagging import Picks, TagSuggestionStore, save_suggestion
from companion.waiting import TagQueue, count_waiting, list_waiting
from companion.web import waiting_page
from companion import step_names, titles
from tests.fake_ai import FakeAI
from tests.test_loop import Clock
from tests.test_tagging import reply
from tests.test_web import NOW, WebTest, load_saved

STEPS = ["mix butter and sugar good until creamy", "add the flour then bake 12 minutes at 350°F",
         "Preheat nothing, grease the pan first."]
GOOD = {"steps": [{"text": "Grease the pan.", "from": [3]}, {"text": "Mix the butter and sugar until creamy.", "from": [1]},
                  {"text": "Add the flour. Bake at 350°F for 12 minutes.", "from": [2]}], "additions": ["nothing <new>"]}


class WaitingTests(WebTest):
    def start(self, ai=True, **env):
        if ai:
            self.ai = FakeAI()
            self.ai.__enter__()
            self.addCleanup(self.ai.__exit__)
            env = {"AI_BASE_URL": self.ai.url, "AI_MODEL": "m", **env}
        self.connected(**env)
        self.config = load_saved(self.data)
        self.client = self.page._client(self.fake.url, self.config.token)
        return self.signed_in()

    def recipe(self, name="Butter Cookies", **more):
        self.fake.add_recipe(name, ["1 cup butter", "1 cup sugar", "2 cups flour"], steps=STEPS, **more)
        return next(self.client.get_recipe(r["id"]) for r in self.client.iter_recipes() if r["name"] == name)

    def live(self, recipe):
        return self.client.get_recipe(recipe["id"])

    def steps_wait(self, name="Butter Cookies"):
        r = self.recipe(name)
        self.ai.replies = [json.dumps(GOOD)]
        suggest(AiClient.from_config(self.config), SuggestionStore(self.data), r)
        return r

    def tags_wait(self, name="Butter Cookies", tags=("Easy", "Christmas"), categories=("Dessert",)):
        r = self.recipe(name)
        save_suggestion(TagSuggestionStore(self.data), r, Picks(list(categories), list(tags), dropped=["Vegan: butter"]), "m")
        return r

    def names_wait(self, name="Butter Cookies"):
        r = self.recipe(name)
        self.ai.replies = [json.dumps({"names": [{"step": 1, "name": "Mix"}, {"step": 2, "name": "Simmer"}]})]
        step_names.suggest(AiClient.from_config(self.config), step_names.NameSuggestionStore(self.data), r)
        return r

    def titles_wait(self, name="Cake Recipe", new="Cake"):
        r = self.recipe(name)
        titles.TitleStore(self.data).save(titles.suggestion(r, new, NOW))
        return r

    def test_a_no_waits_for_the_yes_that_is_being_written(self):
        """Never "nothing is changed" while it is."""
        self.start(ai=False, DRY_RUN="false")
        def no(what, r):
            item, out = f"tags:{r['id']}", io.StringIO()
            if what == "command":
                return commands.tags_reject_any_cmd(self.config, r["slug"], out, self.client), out.getvalue()
            seen = waiting_page.mark(TagSuggestionStore(self.data).get(r["id"]))
            time.sleep(0.2)  # the page looked before the write was done
            args = (self.config, item, seen) if what == "reject" else (self.config, self.client, item, seen)
            with self.assertRaises(waiting_page.CantDo) as caught:
                getattr(waiting_page, what)(*args)
            return commands.REFUSED, str(caught.exception)
        for n, what in enumerate(("reject", "leave_as_is", "command")):
            with self.subTest(what):
                r = self.tags_wait(f"Cookies {n}")
                seen = waiting_page.mark(TagSuggestionStore(self.data).get(r["id"]))
                self.fake.fail_next("PATCH", "/api/recipes", ("delay", 1))
                before = self.fake.count("PATCH")
                yes = threading.Thread(target=waiting_page.approve, args=(self.config, self.client, f"tags:{r['id']}", seen))
                yes.start()
                while self.fake.count("PATCH") == before and yes.is_alive():
                    time.sleep(0.01)
                code, said = no(what, r)
                yes.join()
                self.assertEqual(code, commands.REFUSED)
                self.assertRegex(said, "(?i)not waiting|no tag suggestion waiting|does not wait")
                self.assertIn("Easy", [t["name"] for t in self.live(r)["tags"]])
                self.assertFalse(TagSuggestionStore(self.data).was_rejected(r["id"]))
                self.assertNotIn(r["id"], AsIsStore(self.data).all())

    def test_a_no_while_companion_is_busy(self):
        self.start(ai=False, DRY_RUN="false")
        r = self.tags_wait()
        seen = waiting_page.mark(TagSuggestionStore(self.data).get(r["id"]))
        with write_lock(self.data), mock.patch.object(waiting_page, "LOCK_WAIT", 0.1), mock.patch.object(commands, "LOCK_WAIT", 0.1):
            with self.assertRaisesRegex(waiting_page.CantDo, "busy"):
                waiting_page.reject(self.config, f"tags:{r['id']}", seen)
            out = io.StringIO()
            self.assertEqual(commands.tags_reject_any_cmd(self.config, r["slug"], out, self.client), commands.REFUSED)
            self.assertIn("Try again in a minute", out.getvalue())
        self.assertIsNotNone(TagSuggestionStore(self.data).get(r["id"]))

    def test_title_card_approve_reject_and_outdated(self):
        b = self.start(ai=False, DRY_RUN="false")
        r = self.titles_wait()
        page = b.get("/waiting").text
        for words in ("New title for", "Now: Cake Recipe", "Suggested:", "old links to it stop working", "kind=titles"):
            self.assertIn(words, page)
        self.assertNotIn("Suggest again", page)
        self.assertEqual(count_waiting(self.data), 1)
        self.assertIn("is now called Cake", self.click(b, "approve", "Cake Recipe"))
        self.assertEqual(self.live(r)["slug"], "cake")
        history = b.get("/history?kind=titles").text
        for words in ("Title cleaned up", "Was: Cake Recipe", "Now: Cake", "/r/cake"):
            self.assertIn(words, history)
        self.titles_wait("Pie Recipe", "Pie")
        self.assertIn("keeps its name", self.click(b, "reject", "Pie Recipe"))
        other = self.titles_wait("Tart Recipe", "Tart")
        self.fake.recipes[other["slug"]]["name"] = "Lemon Tart Recipe"
        self.assertIn("has another name by now", self.click(b, "approve", "Tart Recipe"))
        self.assertEqual(count_waiting(self.data), 1)

    def test_two_titles_that_collide_approved_at_once_and_html_in_a_name(self):
        b = self.start(ai=False, DRY_RUN="false", APPROVE_ALL="everything")
        self.titles_wait("Easy Stew", "Stew")
        self.titles_wait("Stew Recipe", "Stew")
        self.titles_wait("<b>Pie</b> Recipe", "<b>Pie</b>")
        page = b.get("/waiting").text
        self.assertNotIn("<b>Pie", page)
        self.assertIn("&lt;b&gt;Pie&lt;/b&gt; Recipe", page)
        self.assertEqual(b.raw_post("/waiting", {"do": "approve", "id": "titles:x"}).status_code, 400)  # no form token
        self.all_of(b, "titles")
        self.wait()
        page = b.get("/waiting").text
        self.assertIn("Approved 2 of 3 new titles", page)
        self.assertIn("already a recipe with that name", page)
        names = sorted(r["name"] for r in self.fake.recipes.values())
        self.assertEqual(len(names), len(set(names)))
        self.assertEqual(count_waiting(self.data), 1)

    def test_without_an_ai_a_line_instead_of_suggest_again(self):
        b = self.start(ai=False)
        self.tags_wait()
        page = b.get("/waiting").text
        self.assertNotIn('value="again"', page)
        self.assertIn("“Suggest again” needs an AI. <a", page)

    def test_step_names_card_approve_reject_and_again(self):
        b = self.start(DRY_RUN="false")
        r = self.names_wait()
        page = b.get("/waiting").text
        for words in ("Step names for", "(no name)", "mix butter and sugar", "Why some were left out",
                      "Suggest again", 'kind=names'):
            self.assertIn(words, page)
        self.assertEqual(count_waiting(self.data), 1)
        self.assertIn("has the new step names", self.click(b, "approve", "Butter Cookies"))
        self.assertEqual(self.live(r)["recipeInstructions"][0]["summary"], "Mix")
        self.assertEqual(count_waiting(self.data), 0)
        self.names_wait("Plain Cake")
        self.assertIn("keeps its step names", self.click(b, "reject", "Plain Cake"))
        self.assertEqual(count_waiting(self.data), 0)

    def test_step_names_outdated_after_a_failed_approve(self):
        b = self.start(DRY_RUN="false")
        r = self.names_wait()
        self.fake.recipes[r["slug"]]["recipeInstructions"][0]["text"] = "Something else."
        page = self.click(b, "approve", "Butter Cookies")
        self.assertIn("Outdated", page)
        self.ai.replies = [json.dumps({"names": [{"step": 1, "name": "Something"}]})]
        self.click(b, "again", "Butter Cookies")
        for _ in range(100):
            saved = step_names.NameSuggestionStore(self.data).get(r["id"])
            if saved["names"] == {"1": "Something"}:
                break
            time.sleep(0.05)
        self.assertEqual(saved["names"], {"1": "Something"})

    def test_step_names_all_at_once_escaped_and_twice(self):
        b = self.start(DRY_RUN="false", APPROVE_ALL="everything")
        good, edited = self.names_wait("Pie <i>"), self.names_wait("Jam")
        self.fake.recipes[edited["slug"]]["recipeInstructions"][0]["text"] = "Something else."
        page = b.get("/waiting").text
        self.assertIn("Approve all 2 sets of step names", page)
        self.assertNotIn("Pie <i>", page)
        card = self.card(b, "Pie &lt;i&gt;")
        self.all_of(b, "names")
        self.wait()
        self.assertIn("Approved 1 of 2 sets of step names", b.get("/waiting").text)
        self.assertEqual((self.live(good)["recipeInstructions"][0]["summary"], count_waiting(self.data)), ("Mix", 1))
        b.raw_post("/waiting", {**card, "do": "approve"})  # the same button again
        self.assertIn("not waiting any more", b.get("/waiting").text)

    def unused_wait(self, *names):
        ts.save(self.data, ts.parse({"remove": list(names), "sorting": "reviewed"}))
        for n in names:
            self.fake.add_tag(n)
        TagQueue(self.data).set_deletes(look_for_unused(self.client, ts.load(self.data)))

    def card(self, b, name, path="/waiting"):
        """The fields of the card with this text, as a browser sends them."""
        for form in re.findall(r'<form class="card wait".*?</form>', b.get(path).text, re.S):
            if name in form:
                data = {}
                for tag in re.findall(r"<input[^>]*>", form):
                    a = dict(re.findall(r'([\w-]+)="([^"]*)"', tag))
                    if a.get("type") != "checkbox" or re.search(r"\schecked>", tag):
                        data.setdefault(a["name"], []).append(html.unescape(a.get("value", "")))
                return data
        raise AssertionError(f"no card with {name}")

    def click(self, b, do, name, **changes):
        """Press a button on a card; returns the page after it."""
        r = b.raw_post("/waiting", {**self.card(b, name), "do": do, **changes})
        self.assertEqual(r.status_code, 303, r.text)
        return b.get(r.headers["Location"]).text

    def wait(self):
        end = time.monotonic() + 10
        while self.page.jobs.busy():
            self.assertLess(time.monotonic(), end)
            time.sleep(0.02)

    def names(self, recipe, key="tags"):
        return [t["name"] for t in self.live(recipe).get(key) or []]

    # --- looking ---

    def test_only_admins_and_only_with_a_token(self):
        self.start(ai=False)
        self.assertEqual(self.browser().get("/waiting").headers["Location"], "/sign-in")
        self.assertEqual(self.signed_in("robin").get("/waiting").status_code, 403)
        self.assertEqual(self.signed_in().raw_post("/waiting", {"do": "approve"}).status_code, 400)

    def test_empty(self):
        b = self.start(ai=False)
        page = b.get("/waiting").text
        self.assertIn("Nothing is waiting for you.", page)
        self.assertNotIn('class="num"', page)

    def test_every_kind_is_shown_in_full(self):
        b = self.start()
        self.steps_wait()
        self.tags_wait("Pot Roast", tags=("Easy",), categories=("Main",))
        TagQueue(self.data).want_name("Picnic <b>", kind="tag", recipe_id="r9", recipe_name="Sandwich", now=NOW)
        self.unused_wait("Coal")
        page = b.get("/waiting").text
        for text in ("Clearer steps for", STEPS[0], "Grease the pan.", "(was step 3)", "nothing &lt;new&gt;", "Tags for",
                     "Why some tags were left out", "Vegan: butter", "New tag: Picnic &lt;b&gt;", "Sandwich", "Delete the tag Coal",
                     f'href="{self.fake.url}/g/home/r/pot-roast"'):
            self.assertIn(text, page)
        self.assertIn('<span class="num">4<', page)
        self.assertEqual(count_waiting(self.data), len(list_waiting(self.data)))
        only = b.get("/waiting?kind=tags").text
        self.assertIn("Pot Roast", only)
        self.assertNotIn("Coal", only)
        self.assertEqual(b.get("/waiting?kind=nonsense&show=x").status_code, 200)

    def test_long_list_in_parts(self):
        b = self.start(ai=False)
        for i in range(25):
            TagQueue(self.data).want_name(f"Name {i:02}", kind="tag", recipe_id="r1", recipe_name="Pie", now=NOW)
        page = b.get("/waiting").text
        self.assertEqual(page.count('class="card wait"'), 20)
        self.assertIn("Show more (5 left)", page)
        self.assertEqual(b.get("/waiting?show=40").text.count('class="card wait"'), 25)

    def test_a_damaged_file_is_put_aside(self):
        b = self.start(ai=False)
        (self.data / "suggestions").mkdir()
        (self.data / "suggestions" / "r1.json").write_text("{oops")
        self.assertIn("Nothing is waiting for you.", b.get("/waiting").text)
        self.assertEqual(b.get("/").status_code, 200)
        self.assertEqual((self.data / "suggestions" / "r1.json.damaged").read_text(), "{oops")

    # --- steps ---

    def test_new_words_are_folded_away(self):
        b = self.start()
        r = self.steps_wait()
        self.assertNotIn("not in the recipe</summary>", b.get("/waiting").text)
        store = SuggestionStore(self.data)
        store.save({**store.get(r["id"]), "newWords": ["large", "remaining"]})
        self.assertIn('<details><summary>Show 2 words that were not in the recipe</summary><p class="sm">large, remaining</p>'
                      "</details>", b.get("/waiting").text)

    def test_what_the_ai_added_without_saying_so(self):
        b = self.start()
        r = self.steps_wait()
        self.assertNotIn("without saying so", b.get("/waiting").text)
        store = SuggestionStore(self.data)
        store.save({**store.get(r["id"]), "unsaid": ["discard the <b>solids", "cover"]})
        self.assertIn("The AI added this without saying so: “discard the &lt;b&gt;solids”, “cover”. It is not in the recipe.", b.get("/waiting").text)
        self.assertIn("Butter Cookies has the new steps.", self.click(b, "approve", "Butter Cookies"))  # never in a person's way

    def test_approve_steps(self):
        b = self.start()
        r = self.steps_wait()
        page = self.click(b, "approve", "Butter Cookies")
        self.assertIn("Butter Cookies has the new steps.", page)
        self.assertNotIn("has the new steps", b.get("/waiting").text)  # said once
        self.assertEqual([s["text"] for s in self.live(r)["recipeInstructions"]], [s["text"] for s in GOOD["steps"]])
        self.assertEqual(self.names(r), ["AI enhanced"])
        self.assertEqual(list_waiting(self.data), [])

    def test_reject_steps_works_while_mealie_is_down(self):
        b = self.start()
        r = self.steps_wait()
        before = self.live(r)
        self.fake.stop()
        self.assertIn("keeps its steps", self.click(b, "reject", "Butter Cookies"))
        self.assertTrue(SuggestionStore(self.data).was_rejected(r["id"], before["updatedAt"]))
        self.assertEqual(list_waiting(self.data), [])

    def changes_wait(self):
        r = self.recipe("Butter Cookies")
        self.ai.replies = [json.dumps({"steps": [{"text": f"{s.strip().rstrip('.')}!", "from": [n]} for n, s in enumerate(STEPS, 1)],
                                       "additions": []})]
        suggest(AiClient.from_config(self.config), SuggestionStore(self.data), r)
        return r

    def test_approve_some_changes_of_the_steps(self):
        b = self.start(DRY_RUN="false")
        r = self.changes_wait()
        page = b.get("/waiting").text
        self.assertIn("Switch off a change to keep that part as it is now", page)
        self.assertEqual(self.card(b, "Butter Cookies")["on"], [str(n) for n in range(len(STEPS))])  # all on at first
        for on, words in (([], "every change was switched off"), (["0", "9"], "fit together")):
            page = html.unescape(self.click(b, "approve", "Butter Cookies", on=on))
            self.assertIn(words, page)
        self.assertEqual([s["text"] for s in self.live(r)["recipeInstructions"]], STEPS)
        page = self.click(b, "approve", "Butter Cookies", on=["1"], newSteps="Throw it away.")
        self.assertIn("Butter Cookies has the changes you left on.", page)
        texts = [s["text"] for s in self.live(r)["recipeInstructions"]]
        self.assertEqual(texts, [STEPS[0], f"{STEPS[1].strip().rstrip('.')}!", *STEPS[2:]])
        self.assertEqual(list_waiting(self.data), [])

    def test_links_are_shown_before_and_written_as_shown(self):
        b = self.start(DRY_RUN="false")
        r = self.recipe("Butter <Cake>")
        lines = self.fake.recipes[r["slug"]]["recipeIngredient"]
        for row, food, quantity in zip(lines, ("butter", "<i>sugar", "flour"), (1, 1, 2)):
            row.update(food=self.fake.add_food(food), quantity=quantity, unit=self.fake.add_unit("cup", "cups"), note="")
        n = len(STEPS)
        reply = {"steps": [{"text": "Mix 1 cup butter in.", "from": [1], "uses": []},
                           *({"text": t, "from": [k], "uses": []} for k, t in enumerate(STEPS[1:], 2))], "additions": []}
        old = self.fake.recipes[r["slug"]]["recipeInstructions"]
        old[0]["text"], old[1]["text"] = "mix the butter in", "stir in the flour"
        reply["steps"][1].update(text="stir in the flour", uses=[3])
        reply["steps"][0]["uses"] = [1]
        reply["steps"][-1]["text"] += " Enjoy!"
        self.ai.replies = [json.dumps(reply)]
        suggest(AiClient.from_config(self.config), SuggestionStore(self.data), self.live(r))
        page = html.unescape(b.get("/waiting").text)
        for words in ("New links: 1 cup butter</span>", "New links: 2 cups flour</span>", "their amounts change with the servings",
                      "Step 1 under “Now” keeps the old words: the AI had put in “1 cup butter”", "(same words, only linked ingredients)"):
            self.assertIn(words, page)
        self.click(b, "approve", "Butter &lt;Cake&gt;", on=["1"])
        after = self.live(r)
        self.assertEqual([[x["referenceId"] for x in s["ingredientReferences"]] for s in after["recipeInstructions"]],
                         [[], [lines[2]["referenceId"]]] + [[]] * (n - 2))
        self.assertIn("(1 linked ingredient)", b.get("/history").text)

    def test_some_changes_in_a_dry_run_and_a_stale_page(self):
        b = self.start(DRY_RUN="true")
        r = self.changes_wait()
        card = self.card(b, "Butter Cookies")
        self.assertIn("would get only the changes you left on", self.click(b, "approve", "Butter Cookies", on=["1"]))
        store = SuggestionStore(self.data)
        store.save({**store.get(r["id"]), "warnings": ["new"]})
        b.raw_post("/waiting", {**card, "do": "approve", "on": ["1"]})
        self.assertIn("different now from what you saw", b.get("/waiting").text)
        self.assertEqual([s["text"] for s in self.live(r)["recipeInstructions"]], STEPS)

    def test_one_change_has_no_boxes(self):
        b = self.start(DRY_RUN="false")
        self.steps_wait()
        self.assertNotIn("choose", self.card(b, "Butter Cookies"))

    def test_approve_some_step_names(self):
        b = self.start(DRY_RUN="false")
        r = self.names_wait()
        store = step_names.NameSuggestionStore(self.data)
        store.save({**store.get(r["id"]), "names": {"1": "Mix", "2": "Simmer"}})
        self.assertEqual(self.card(b, "Butter Cookies")["on"], ["1", "2"])
        self.assertIn("every name was switched off", self.click(b, "approve", "Butter Cookies", on=[]))
        self.click(b, "approve", "Butter Cookies", on=["2"])
        self.assertEqual([s["summary"] for s in self.live(r)["recipeInstructions"]][:2], ["", "Simmer"])

    def as_is_form(self, b, name):
        form = next(f for f in re.findall(r'<form class="row".*?</form>', b.get("/waiting").text, re.S) if name in f)
        return dict(re.findall(r'name="([^"]*)" value="([^"]*)"', form))

    def test_leave_as_is_and_ask_again(self):
        b = self.start(DRY_RUN="false")
        r = self.steps_wait()
        save_suggestion(TagSuggestionStore(self.data), self.live(r), Picks(["Dessert"], ["Easy"]), "m")
        self.tags_wait("Pie")
        before, page = self.live(r), b.get("/waiting").text
        self.assertIn('aria-label="Leave Butter Cookies as it is"', page)
        self.assertNotIn("Ask again", page)
        page = self.click(b, "as-is", "Clearer steps for")
        self.assertIn("Butter Cookies stays as it is.", page)
        self.assertEqual([i.title for i in list_waiting(self.data)], ["Tags for Pie"])  # both kinds, only that recipe
        self.assertEqual(self.live(r), before)
        for words in ("1 recipe left as it is", "Ask again", "New ingredients are still read"):
            self.assertIn(words, page)
        self.assertIn("1 recipe left as it is", b.get("/waiting?kind=steps").text)
        form = self.as_is_form(b, "Butter Cookies")
        self.assertEqual(b.raw_post("/waiting", {**form, "do": "ask", "form_token": ""}).status_code, 400)
        self.assertEqual(b.raw_post("/waiting", form | {"do": "ask"}).status_code, 303)
        page = b.get("/waiting").text
        self.assertIn("Companion looks at Butter Cookies again at its next check", page)
        self.assertNotIn("left as it is", page)
        b.raw_post("/waiting", form | {"do": "ask"})  # the same button again
        self.assertIn("is not left as it is any more", b.get("/waiting").text)
        self.assertEqual([r["method"] for r in self.fake.requests if r["method"] in ("PATCH", "PUT", "DELETE")], [])

    def test_the_pages_say_that_the_new_idea_was_not_used(self):
        b, r = self.start(), self.recipe()
        state = State.load(self.data)
        said = {"steps": "Its new idea was not used: <b>.", "easy": "No easy one."}
        state.ai_failed(r["id"], name=r["name"], slug=r["slug"], updated_at=r["updatedAt"], reason="clearer steps: no", now=NOW, said=said)
        state.save()
        for page in ("/", "/waiting", "/waiting?kind=steps"):
            self.assertIn("Its new idea was not used: &lt;b&gt;.", b.get(page).text, page)
        self.assertIn("To ask again: companion suggest butter-cookies", b.get("/").text)
        self.assertNotIn("No easy one.", b.get("/waiting?kind=steps").text)
        self.assertNotIn("not used", b.get("/waiting?kind=tags").text)
        AsIsStore(self.data).leave(self.live(r), NOW)
        for page in ("/", "/waiting"):
            self.assertNotIn("Its new idea", b.get(page).text, page)
        AsIsStore(self.data).forget(r["id"])
        self.ai.replies = [json.dumps(GOOD)]
        suggest(AiClient.from_config(self.config), SuggestionStore(self.data), r)  # there is one now
        for page in ("/", "/waiting"):
            text = b.get(page).text
            self.assertNotIn("Its new idea", text, page)
            self.assertIn("No easy one.", text, page)

    def test_leave_as_is_refusals(self):
        b = self.start(DRY_RUN="false")
        r = self.steps_wait()
        store = SuggestionStore(self.data)
        card = self.card(b, "Butter Cookies")
        store.save({**store.get(r["id"]), "warnings": ["new"]})
        b.raw_post("/waiting", {**card, "do": "as-is"})
        self.assertIn("different now from what you saw", b.get("/waiting").text)
        TagQueue(self.data).want_name("Picnic", kind="tag", recipe_id="r9", recipe_name="Sandwich", now=NOW)
        card = self.card(b, "New tag: Picnic")
        self.assertNotIn("as-is", re.search(r"New tag: Picnic.*?</form>", b.get("/waiting").text, re.S).group(0))
        b.raw_post("/waiting", {**card, "do": "as-is"})
        self.assertIn("not about one recipe", b.get("/waiting").text)
        self.fake.fail_next("GET", f"/api/recipes/{r['id']}", 404)
        self.assertIn("not in Mealie any more", self.click(b, "as-is", "Butter Cookies"))
        self.fake.stop()
        self.assertIn("reach Mealie", self.click(b, "as-is", "Butter Cookies"))
        self.assertEqual(len(list_waiting(self.data)), 2)
        self.assertFalse((self.data / "left-as-is.json").exists())

    def test_leave_as_is_with_a_damaged_list(self):
        b = self.start(DRY_RUN="false")
        self.steps_wait()
        (self.data / "left-as-is.json").write_text('{"recipes": 5}')
        page = b.get("/waiting").text
        self.assertIn("Clearer steps for", page)
        self.assertNotIn("Ask again", page)
        self.assertIn("1 recipe left as it is", self.click(b, "as-is", "Butter Cookies"))

    def test_edited_since_then_ask_again(self):
        b = self.start()
        r = self.steps_wait()
        self.client.patch_recipe(r["slug"], {"description": "new"})
        page = self.click(b, "approve", "Butter Cookies")
        self.assertIn("was edited in Mealie after the AI", page)
        self.assertIn("Outdated", page)
        self.assertNotIn('value="approve"', page)
        self.assertEqual([s["text"] for s in self.live(r)["recipeInstructions"]], STEPS)
        self.ai.replies = [json.dumps(GOOD)]
        self.click(b, "again", "Butter Cookies")
        self.wait()
        page = b.get("/waiting").text
        self.assertIn("There is a new suggestion for Butter Cookies.", page)
        self.assertNotIn("Outdated", page)
        self.assertIn("has the new steps", self.click(b, "approve", "Butter Cookies"))

    def marked(self, b):
        return "Outdated" in b.get("/waiting").text

    def loop(self):
        clock = Clock()
        comp = Companion(load_saved(self.data), self.client, now=clock)

        def cycle():
            clock.advance(3601)  # past the hour between two reads of an older recipe
            comp.cycle()
        cycle()  # the first one chooses what counts as new
        return cycle

    def test_marked_after_an_edit_without_pressing_anything(self):
        for dry, older in (("false", True), ("true", True), ("true", False), ("false", False)):
            with self.subTest(dry=dry, older=older):
                self.setUp()
                b = self.start(DRY_RUN=dry)
                r = self.steps_wait() if older else None
                cycle = self.loop()
                if not older:
                    r = self.recipe()
                    cycle(), cycle()  # it is done, as far as it ever will be
                    self.ai.replies = [json.dumps(GOOD)]
                    suggest(AiClient.from_config(self.config), SuggestionStore(self.data), self.live(r))
                cycle()
                self.assertFalse(self.marked(b))
                self.client.patch_recipe(r["slug"], {"description": "new"})
                cycle()
                page = b.get("/waiting").text
                self.assertIn("Outdated", page)
                self.assertNotIn('value="approve"', page)
                self.assertIn('value="again"', page)

    def test_no_mark_after_companions_own_write(self):
        b = self.start(DRY_RUN="false")
        r = self.steps_wait()
        cycle = self.loop()
        save_suggestion(TagSuggestionStore(self.data), self.live(r), Picks([], ["Easy"]), "m")
        self.assertIn("got: Easy", self.click(b, "approve", "Tags for"))
        self.assertFalse(self.marked(b))  # the version read before the write is older
        cycle()
        self.assertFalse(self.marked(b))
        self.assertIn("has the new steps", self.click(b, "approve", "Butter Cookies"))

    def test_only_steps_are_marked_by_the_version(self):
        b = self.start(DRY_RUN="true")
        rs = [self.names_wait("Names Cake"), self.tags_wait("Tags Cake"), self.titles_wait("Title Cake", "Cake")]
        cycle = self.loop()
        for r in rs:
            self.client.patch_recipe(r["slug"], {"description": "new"})
        cycle()
        self.assertFalse(self.marked(b))  # these can still be approved

    def test_newest_version_unknown_or_damaged(self):
        b = self.start()
        r = self.steps_wait()
        self.client.patch_recipe(r["slug"], {"description": "new"})
        self.assertFalse(self.marked(b))  # nothing has read it yet
        for text in ("{", '{"version": 1, "newest": 5}', '{"version": 1, "newest": {"%s": 5}}' % r["id"]):
            (self.data / "state.json").write_text(text)
            page = b.get("/waiting")
            self.assertEqual(page.status_code, 200)
            self.assertNotIn("Outdated", page.text)

    def test_ask_again_finds_nothing_or_fails(self):
        b = self.start()
        self.steps_wait()
        self.ai.down = True
        self.click(b, "again", "Butter Cookies")
        self.wait()
        self.assertIn("Butter Cookies: The AI server answered with an error (HTTP 503): model not loaded.", b.get("/waiting").text)
        self.assertEqual(len(list_waiting(self.data)), 1)
        self.ai.down = False
        self.ai.replies = [json.dumps({"steps": [{"text": t, "from": [n]} for n, t in enumerate(STEPS, 1)], "additions": []})]
        self.click(b, "again", "Butter Cookies")
        self.wait()
        self.assertIn("nothing to suggest for Butter Cookies any more", b.get("/waiting").text)
        self.assertEqual(list_waiting(self.data), [])

    def test_changed_while_looking(self):
        b = self.start()
        r = self.steps_wait()
        seen = self.card(b, "Butter Cookies")
        store = SuggestionStore(self.data)
        store.save({**store.get(r["id"]), "newSteps": [{"text": "Throw it away."}]})
        for do in ("approve", "reject"):
            b.raw_post("/waiting", {**seen, "do": do})
            self.assertIn("different now from what you saw", b.get("/waiting").text)
        self.assertEqual([s["text"] for s in self.live(r)["recipeInstructions"]], STEPS)
        b.raw_post("/waiting", {**seen, "id": "steps:../../x", "do": "approve"})
        self.assertIn("not waiting any more", b.get("/waiting").text)

    # --- tags ---

    def test_approve_some_tags(self):
        b = self.start()
        r = self.tags_wait()
        self.assertEqual(self.card(b, "Butter Cookies")["on"], ["Dessert", "Easy", "Christmas"])
        page = self.click(b, "approve", "Butter Cookies", on=["Dessert", "Easy"])
        self.assertIn("Butter Cookies got: Dessert, Easy.", page)
        self.assertEqual((self.names(r), self.names(r, "recipeCategory")), (["Easy", "AI enhanced"], ["Dessert"]))
        self.assertNotIn("Christmas", [t["name"] for t in self.client.list_tags()])
        self.assertEqual(list_waiting(self.data), [])

    def test_approve_no_tags_is_not_a_yes(self):
        b = self.start()
        r = self.tags_wait()
        self.assertIn("every tag was switched off", self.click(b, "approve", "Butter Cookies", on=[]))
        self.assertIn("Nothing was changed", self.click(b, "approve", "Butter Cookies", on=["Forged"]))
        self.assertEqual(self.names(r), [])
        self.assertEqual(len(list_waiting(self.data)), 1)

    def test_reject_and_ask_again_for_tags(self):
        b = self.start()
        r = self.tags_wait()
        TagQueue(self.data).want_name("Older", kind="tag", recipe_id="r9", recipe_name="Pie", now=NOW)
        self.ai.replies = [json.dumps(reply(["Dessert"], ["Easter"]))]
        self.click(b, "again", "Butter Cookies")
        self.wait()
        self.assertIn("Easter", self.card(b, "Butter Cookies")["on"])
        page = b.get("/waiting").text
        self.assertLess(page.index("Butter Cookies</a></h2>"), page.index("New tag: Older"))  # the fresh one first
        self.assertIn("keeps its tags", self.click(b, "reject", "Butter Cookies"))
        self.assertTrue(TagSuggestionStore(self.data).was_rejected(r["id"]))
        self.assertEqual(self.names(r), [])

    # --- new names and unused tags ---

    def test_new_name_for_some_recipes(self):
        b = self.start(CLEANUP="true")
        pie, jam = self.recipe("Pie"), self.recipe("Jam")
        for r in (pie, jam):
            TagQueue(self.data).want_name("Picnic", kind="tag", recipe_id=r["id"], recipe_name=r["name"], now=NOW)
        page = self.click(b, "approve", "Picnic", on=[jam["id"]])
        self.assertIn("Picnic is on your tag list now.", page)
        self.assertIn("Put on: Jam", page)
        self.assertEqual((self.names(pie), self.names(jam)), ([], ["Picnic", "AI enhanced"]))
        self.assertIn("Picnic", ts.load(self.data).vocabulary())
        self.assertEqual(ActivityLog(self.data).recent(kind=NAME_APPROVED)[0]["by"], "web")
        self.assertEqual(list_waiting(self.data), [])

    def test_reject_a_new_name(self):
        b = self.start(ai=False)
        TagQueue(self.data).want_name("Picnic", kind="tag", recipe_id="r1", recipe_name="Pie", now=NOW)
        self.assertIn("never list", self.click(b, "reject", "Picnic"))
        self.assertEqual(ts.load(self.data).never, ("Picnic",))
        self.assertEqual(ActivityLog(self.data).recent(kind=NAME_REJECTED)[0]["by"], "web")

    def test_delete_or_keep_an_unused_tag(self):
        b = self.start(ai=False)
        self.unused_wait("Coal", "Ash")
        self.assertIn("Deleted from Mealie: tag Coal.", self.click(b, "approve", "Coal"))
        self.assertIn("Ash stays in Mealie", self.click(b, "reject", "Ash"))
        self.assertEqual([t["name"] for t in self.client.list_tags()].count("Coal"), 0)
        self.assertIn("Ash", [t["name"] for t in self.client.list_tags()])
        log = ActivityLog(self.data)
        self.assertEqual([log.recent(kind=k)[0]["by"] for k in (TAG_DELETED, DELETE_REJECTED)], ["web", "web"])

    def test_a_tag_used_again_is_not_deleted(self):
        b = self.start(ai=False)
        self.unused_wait("Coal")
        r = self.recipe()
        coal = next(t for t in self.client.list_tags() if t["name"] == "Coal")
        self.client.patch_recipe(r["slug"], {"tags": [{k: coal[k] for k in ("id", "name", "slug")}]})
        self.assertIn("used again", self.click(b, "approve", "Coal"))
        self.assertIn("Coal", [t["name"] for t in self.client.list_tags()])

    # --- all at once ---

    def all_of(self, b, kind, **changes):
        page = b.post("/waiting", {"do": "all", "all": kind}).text
        form = re.search(r'<form class="card tint".*?</form>', page, re.S)
        if form is None:
            return page
        data = {a["name"]: html.unescape(a.get("value", "")) for a in (
            dict(re.findall(r'([\w-]+)="([^"]*)"', t)) for t in re.findall(r"<input[^>]*>", form.group(0)))}
        self.assertEqual(b.raw_post("/waiting", {**data, "do": "all", **changes}).status_code, 303)
        return page

    def test_delete_all_unused_asks_first(self):
        b = self.start(ai=False)
        self.unused_wait("Coal", "Ash")
        page = b.get("/waiting").text
        self.assertIn("Delete all 2 unused tags", page)
        page = b.post("/waiting", {"do": "all", "all": "delete-tag"}).text
        self.assertIn("Delete 2 unused tags?", page)
        self.assertEqual(len(self.client.list_tags()), 2)  # only asked
        self.all_of(b, "delete-tag")
        self.wait()
        self.assertIn("Deleted from Mealie: tag Coal, tag Ash.", b.get("/waiting").text.replace("tag Ash, tag Coal", "tag Coal, tag Ash"))
        self.assertEqual(self.client.list_tags(), [])

    def test_all_at_once_only_as_set(self):
        b = self.start()
        self.tags_wait("Pie"), self.tags_wait("Jam")
        self.assertNotIn("Approve all", b.get("/waiting").text)
        self.assertEqual(b.post("/waiting", {"do": "all", "all": "tags"}).status_code, 303)
        self.assertIn("switched off", b.get("/waiting").text)
        self.assertEqual(len(list_waiting(self.data)), 2)

    def test_approve_everything_of_a_kind(self):
        b = self.start(APPROVE_ALL="everything")
        pie, jam, old = self.tags_wait("Pie"), self.tags_wait("Jam"), self.tags_wait("Old")
        self.client.patch_recipe(old["slug"], {"tags": [{k: t[k] for k in ("id", "name", "slug")} for t in [self.fake.add_tag("Mine")]]})
        self.assertIn("Approve all 3 tag suggestions", b.get("/waiting").text)
        self.all_of(b, "tags", seen="something else")
        self.assertIn("different now from what you saw", b.get("/waiting").text)
        self.assertEqual(self.names(pie), [])
        self.all_of(b, "tags")
        self.wait()
        page = b.get("/waiting").text
        self.assertIn("Approved 2 of 3 tag suggestions.", page)
        self.assertIn("Old: Nothing was changed", page)
        self.assertEqual((self.names(pie), self.names(old)), (["Easy", "Christmas", "AI enhanced"], ["Mine"]))
        self.assertEqual([i.title for i in list_waiting(self.data)], ["Tags for Old"])

    def test_all_at_once_leaves_out_what_cant_be_approved(self):
        b = self.start(APPROVE_ALL="everything", ARCHIVE_TAG="Attic")
        pie, jam, old, attic = (self.tags_wait(n) for n in ("Pie", "Jam", "Old", "Attic pie"))
        tag = lambda r, t: self.client.patch_recipe(r["slug"], {"tags": [{k: t[k] for k in ("id", "name", "slug")}]})  # noqa: E731
        tag(attic, self.fake.add_tag("Attic")), tag(old, self.fake.add_tag("Mine"))
        self.assertIn("Approve all 3 tag suggestions", b.get("/waiting").text)
        page = b.post("/waiting", {"do": "all", "all": "tags"}).text
        for words in ("Approve 3 tag suggestions?", "1 more is left out and can't be approved now: 1 archived."):
            self.assertIn(words, html.unescape(page))
        self.assertNotIn("Attic pie", page)
        self.all_of(b, "tags")
        self.wait()
        self.assertIn("Approved 2 of 3 tag suggestions.", b.get("/waiting").text)
        page = b.get("/waiting").text  # read once
        self.assertNotIn("Approved 2 of 3", page)
        self.assertEqual((self.names(old), self.names(attic)), (["Mine"], ["Attic"]))
        self.tags_wait("Tart"), self.tags_wait("Bun")  # now it is known that Old is outdated
        self.assertIn("Approve all 2 tag suggestions", b.get("/waiting").text)
        page = html.unescape(b.post("/waiting", {"do": "all", "all": "tags"}).text)
        self.assertIn("2 more are left out and can't be approved now: 1 archived, 1 outdated.", page)

    def test_the_leave_alone_tag_is_left_out_too(self):
        b = self.start(APPROVE_ALL="everything", LEAVE_ALONE_TAG="Hands off")
        pie, jam, mine = (self.tags_wait(n) for n in ("Pie", "Jam", "My cake"))
        tag = self.fake.add_tag("Hands off")
        self.client.patch_recipe(mine["slug"], {"tags": [{k: tag[k] for k in ("id", "name", "slug")}]})
        said = "1 more is left out and can't be approved now: 1 with your leave alone tag."
        page = html.unescape(b.get("/waiting").text)
        self.assertIn("Approve all 2 tag suggestions", page)
        self.assertIn(said, page)
        self.assertNotIn("This recipe is archived", page)
        self.assertEqual(page.count("This recipe has your leave alone tag, so this can't be approved now."), 1)
        self.assertEqual(page.count('value="approve"'), 2)
        self.assertIn(said, html.unescape(b.post("/waiting", {"do": "all", "all": "tags"}).text))
        self.all_of(b, "tags")
        self.wait()
        self.assertIn("Approved 2 of 2 tag suggestions.", b.get("/waiting").text)
        self.assertEqual(self.names(mine), ["Hands off"])

    def test_archived_after_the_question(self):
        b = self.start(APPROVE_ALL="everything", ARCHIVE_TAG="Attic")
        pie, jam = self.tags_wait("Pie"), self.tags_wait("Jam")
        attic, sent = self.fake.add_tag("Attic"), b.raw_post

        def late(path, data, *a, **kw):
            if data.get("confirm") == "yes":
                self.client.patch_recipe(pie["slug"], {"tags": [{k: attic[k] for k in ("id", "name", "slug")}]})
            return sent(path, data, *a, **kw)
        with mock.patch.object(b, "raw_post", late):
            self.all_of(b, "tags")
        self.wait()
        self.assertIn("different now from what you saw", b.get("/waiting").text)
        self.assertEqual((self.names(pie), self.names(jam)), (["Attic"], []))

    def test_only_what_cant_be_approved_has_no_button(self):
        b = self.start(APPROVE_ALL="everything", ARCHIVE_TAG="Attic")
        attic = self.fake.add_tag("Attic")
        for name in ("Pie", "Jam"):
            self.client.patch_recipe(self.tags_wait(name)["slug"], {"tags": [{k: attic[k] for k in ("id", "name", "slug")}]})
        self.assertNotIn("Approve all", b.get("/waiting").text)
        self.assertEqual(b.post("/waiting", {"do": "all", "all": "tags"}).status_code, 303)
        self.assertEqual(len(list_waiting(self.data)), 2)

    def held(self, target, name):
        """``target.name`` waits in its first call until the second event is set: (it is in there, go on)."""
        inside, go, real = threading.Event(), threading.Event(), getattr(target, name)

        def wait_first(*args, **kw):
            if not inside.is_set():
                inside.set()
                go.wait(10)
            return real(*args, **kw)

        patch = mock.patch.object(target, name, wait_first)
        patch.start(), self.addCleanup(patch.stop), self.addCleanup(go.set)
        return inside, go

    def test_stop_between_two_items(self):
        b = self.start(APPROVE_ALL="everything")
        recipes = [self.tags_wait(n) for n in ("Pie", "Jam", "Old")]
        inside, go = self.held(waiting_page, "approve")
        self.all_of(b, "tags")
        self.assertTrue(inside.wait(10))
        self.assertIn('value="stop">Stop', b.get("/waiting").text)
        self.assertEqual(b.post("/waiting", {"do": "stop"}).status_code, 303)
        page = b.get("/waiting").text
        self.assertIn("Stopping after this one", page)
        self.assertIn('value="stop" disabled', page)
        go.set()
        self.wait()
        page = b.get("/waiting").text
        self.assertIn("Approved 1 of 3 tag suggestions.", page)
        self.assertIn("Stopped: the other 2 were not done and still wait.", page)
        self.assertEqual((sum(bool(self.names(r)) for r in recipes), len(list_waiting(self.data))), (1, 2))
        b.post("/waiting", {"do": "stop"})  # too late: nothing
        self.assertEqual(len(list_waiting(self.data)), 2)

    def test_stop_deleting_tags(self):
        b = self.start(ai=False)
        self.unused_wait("Coal", "Ash", "Soot")
        inside, go = self.held(tag_cleanup, "delete_unused")
        self.all_of(b, "delete-tag")
        self.assertTrue(inside.wait(10))
        b.post("/waiting", {"do": "stop"})
        self.assertIn("0 of 3 items done", b.get("/waiting").text)
        go.set()
        self.wait()
        self.assertIn("Stopped: the other 2 were not done and still wait.", b.get("/waiting").text)
        self.assertEqual((len(self.client.list_tags()), len(list_waiting(self.data))), (2, 2))

    # --- when not to write ---

    def test_dry_run_changes_nothing(self):
        b = self.start(DRY_RUN="true", APPROVE_ALL="everything")
        r, p = self.tags_wait(), self.recipe("Pie")
        self.unused_wait("Coal")
        TagQueue(self.data).want_name("Picnic", kind="tag", recipe_id=p["id"], recipe_name="Pie", now=NOW)
        before = json.dumps([self.fake.recipes, self.client.list_tags(), (self.data / "tags.yml").read_text()], default=str)
        self.assertIn("would get: Dessert, Easy.", self.click(b, "approve", "Butter Cookies", on=["Dessert", "Easy"]))
        self.assertIn("These would be deleted: tag Coal.", self.click(b, "approve", "Coal"))
        self.assertIn("Picnic would go on your tag list.", self.click(b, "approve", "Picnic"))
        self.assertEqual(json.dumps([self.fake.recipes, self.client.list_tags(), (self.data / "tags.yml").read_text()],
                                    default=str), before)
        self.assertEqual(len(list_waiting(self.data)), 3)
        self.assertEqual(self.names(r), [])

    def test_stopped_or_busy(self):
        b = self.start()
        r = self.tags_wait()
        waiting_page.LOCK_WAIT, old = 0.1, waiting_page.LOCK_WAIT
        self.addCleanup(setattr, waiting_page, "LOCK_WAIT", old)
        with write_lock(self.data):
            self.assertIn("busy with another recipe", self.click(b, "approve", "Butter Cookies"))
        stop_writes(self.data, "odd answer", NOW)
        self.assertIn("stopped changing recipes: odd answer", self.click(b, "approve", "Butter Cookies"))
        self.assertEqual(self.names(r), [])

    def test_a_wrong_answer_stops_writing(self):
        b = self.start()
        self.tags_wait()
        real = waiting_page.apply_tags

        def wrong(*a, **k):
            real(*a, **k)
            raise waiting_page.VerifyError("not what was sent")
        waiting_page.apply_tags = wrong
        self.addCleanup(setattr, waiting_page, "apply_tags", real)
        self.assertIn("Companion has stopped changing recipes", self.click(b, "approve", "Butter Cookies"))
        self.assertIn("not what was sent", writes_stopped(self.data)["reason"])

    def test_recipe_gone_or_mealie_down(self):
        b = self.start()
        r = self.tags_wait()
        self.fake.recipes.clear()
        self.assertIn("not in Mealie any more", self.click(b, "approve", "Butter Cookies"))
        self.fake.stop()
        self.assertEqual(len(list_waiting(self.data)), 1)
        self.assertIn("keeps its tags", self.click(b, "reject", "Butter Cookies"))
        self.assertTrue(TagSuggestionStore(self.data).was_rejected(r["id"]))

    # --- one for real, in a dry run ---

    def linked_wait(self, name="Butter Cookies", old=("mix the butter and salt", "stir in the flour", "bake 12 minutes at 350°F"), **recipe):
        """Three changes, two of them with a new link; one step has a name, a link and a section already."""
        r = self.recipe(name, **recipe)
        live = self.fake.recipes[r["slug"]]
        for row, food, quantity in zip(live["recipeIngredient"], ("butter", "salt", "flour"), (1, 1, 2)):
            row.update(food=self.fake.add_food(food), quantity=quantity, unit=self.fake.add_unit("cup", "cups"), note="")
        for step, text in zip(live["recipeInstructions"], old):
            step["text"] = text
        live["recipeInstructions"][0].update(title="The dough", summary="Mix", ingredientReferences=[{"referenceId": live["recipeIngredient"][1]["referenceId"]}])
        self.ai.replies = [json.dumps({"steps": [{"text": "Mix the butter and salt together.", "from": [1], "uses": [1, 2]}, {"text": "Stir in the flour.", "from": [2], "uses": [3]},
                                                 {"text": "Bake at 350°F for 12 minutes.", "from": [3], "uses": []}], "additions": []})]
        suggest(AiClient.from_config(self.config), SuggestionStore(self.data), self.live(r))
        return self.live(r)

    def for_real(self, b, name="Butter Cookies", **changes):
        """The question "Do this one for real?" as text, and what its Yes sends."""
        r = b.raw_post("/waiting", {**self.card(b, name), "do": "real", **changes})
        self.assertEqual(r.status_code, 200, b.get("/waiting").text if r.status_code == 303 else r.text)
        yes = {}
        for tag in re.findall(r"<input[^>]*>", re.search(r'<form class="card tint".*?</form>', r.text, re.S)[0]):
            a = dict(re.findall(r'([\w-]+)="([^"]*)"', tag))
            yes.setdefault(a["name"], []).append(html.unescape(a.get("value", "")))
        return html.unescape(r.text), {**yes, "do": "approve"}

    def send(self, b, data):
        self.assertEqual(b.raw_post("/waiting", data).status_code, 303)
        return html.unescape(b.get("/waiting").text)

    def facts(self, recipe):
        """Everything but the ids of the steps, the times it was saved and Companion's own notes."""
        live = {k: v for k, v in self.live(recipe).items() if k not in ("updatedAt", "dateUpdated", "extras")}
        return {**live, "recipeInstructions": [{k: v for k, v in s.items() if k != "id"} for s in live["recipeInstructions"]]}

    def writes(self):
        return [r for r in self.fake.requests if r["method"] in ("PATCH", "PUT", "DELETE") or r["method"] == "POST" and "/organizers/" in r["path"]]

    def test_steps_for_real_in_a_dry_run_and_undone(self):
        b = self.start(DRY_RUN="true")
        r, other = self.linked_wait(), self.linked_wait("Plum Pie")
        before, plum, settings = self.facts(r), self.live(other), (self.data / "settings.yml").read_text()
        page = html.unescape(b.get("/waiting").text)
        self.assertEqual(page.count('value="real"'), 2)
        card, yes = self.for_real(b)
        for words in ("Do Butter Cookies for real?", "The dry run stays on for all others", "mix the butter and salt", "Mix the butter and salt together.", "The dough", "Mix</span>",
                      "(1 linked ingredient)", "New links: 1 cup butter</span>", "New links: 2 cups flour</span>", "gets the tag “AI enhanced”. Mealie does not have this tag yet",
                      "Only the new tag stays in Mealie then", "Yes, change this one"):
            self.assertIn(words, card)
        for words in ("switched off", "Not yet", "follow copy", "Also waiting"):
            self.assertNotIn(words, card)
        self.assertEqual(self.writes(), [])
        page = self.send(b, yes)
        for words in ("Butter Cookies has the new steps.", "The dry run is still on for all other recipes."):
            self.assertIn(words, page)
        after = self.live(r)
        lines = [x["referenceId"] for x in r["recipeIngredient"]]
        self.assertEqual([(s["text"], s["summary"], s["title"], sorted(x["referenceId"] for x in s["ingredientReferences"])) for s in after["recipeInstructions"]],
                         [("Mix the butter and salt together.", "Mix", "The dough", sorted(lines[:2])), ("Stir in the flour.", "", "", [lines[2]]), ("Bake at 350°F for 12 minutes.", "", "", [])])
        self.assertEqual(self.names(r), ["AI enhanced"])
        self.assertEqual({k: v for k, v in self.facts(r).items() if k not in ("recipeInstructions", "tags")}, {k: v for k, v in before.items() if k not in ("recipeInstructions", "tags")})
        self.assertEqual([i.id for i in list_waiting(self.data)], [f"steps:{other['id']}"])
        self.assertEqual((self.live(other), (self.data / "settings.yml").read_text(), load_saved(self.data).dry_run), (plum, settings, True))
        self.assertIn("not waiting any more", self.send(b, yes))  # pressed twice
        self.assertEqual([w["method"] for w in self.writes()], ["POST", "PATCH"])
        [change] = recipe_changes(self.data)
        b.post("/history", {"do": "undo", "id": change.id})  # also in a dry run
        self.assertEqual(self.facts(r), before)  # links, amounts and temperatures too
        self.assertIn("not waiting any more", self.send(b, yes))

    def test_steps_for_real_while_only_the_steps_are_in_a_dry_run(self):
        b = self.start(DRY_RUN="false", DRY_RUN_PARTS="steps")
        r = self.linked_wait()
        page = html.unescape(b.get("/waiting").text)
        self.assertIn("Still in a dry run: Clearer steps and step names.", page)
        self.assertIn("nothing was changed", html.unescape(self.click(b, "approve", "Butter Cookies")))
        self.assertEqual(self.writes(), [])
        self.assertIn("Butter Cookies has the new steps.", self.send(b, self.for_real(b)[1]))
        self.assertEqual(self.live(r)["recipeInstructions"][0]["text"], "Mix the butter and salt together.")

    def test_steps_for_real_without_what_was_switched_off(self):
        b = self.start(DRY_RUN="true", AI_TAG="")
        r = self.linked_wait()
        self.assertEqual(self.card(b, "Butter Cookies")["on"], ["0", "1", "2"])
        for on, words in (([], "every change was switched off"), (["0", "9"], "fit together")):
            self.assertIn(words, html.unescape(self.click(b, "real", "Butter Cookies", on=on)))
        card, yes = self.for_real(b, on=["1"])
        self.assertIn("The 2 changes you switched off are not in it", card)
        for words, times in (("mix the butter and salt", 2), ("bake 12 minutes at 350°F", 2), ("Stir in the flour.", 1), ("New links: 2 cups flour", 1)):
            self.assertEqual(card.count(words), times, words)
        for words in ("1 cup butter", "Bake at 350", "gets the tag"):
            self.assertNotIn(words, card)
        for on in (["0"], ["0", "1", "2"], []):  # not what the question said
            self.assertIn("different now from what you saw", self.send(b, {**yes, "on": on}))
        self.assertIn("different now from what you saw", self.send(b, {k: v for k, v in yes.items() if k != "choose"}))
        self.assertEqual(self.writes(), [])
        self.assertIn("has the changes you left on", self.send(b, yes))
        self.assertEqual([s["text"] for s in self.live(r)["recipeInstructions"]], ["mix the butter and salt", "Stir in the flour.", "bake 12 minutes at 350°F"])
        self.assertEqual([len(s["ingredientReferences"]) for s in self.live(r)["recipeInstructions"]], [1, 1, 0])
        self.assertEqual(self.names(r), [])

    def test_steps_for_real_only_with_the_answer_to_the_question(self):
        b = self.start(DRY_RUN="true", APPROVE_ALL="everything")
        r = self.linked_wait()
        _, yes = self.for_real(b)
        plain = {k: v for k, v in yes.items() if k != "sure"}
        for data in (plain, {**plain, "sure": ""}, {**plain, "do": "all", "all": "steps", "confirm": "yes"}):
            self.send(b, data)
        self.wait()
        self.assertIn("nothing was changed", self.send(b, plain))
        for change in ({"sure": "x"}, {"sure": self.page.forms.make("x")}, {"card": "x"}, {"card": ""}, {"seen": "x"}, {"id": "steps:x"}):
            self.assertIn("different now from what you saw", self.send(b, {**yes, **change}), change)
        other = self.signed_in()  # another browser
        token = self.card(other, "Butter Cookies")["form_token"]
        self.assertIn("different now from what you saw", self.send(other, {**yes, "form_token": token}))
        for data in (yes, {**yes, "do": "real"}):
            self.assertEqual(b.raw_post("/waiting", {k: v for k, v in data.items() if k != "form_token"}).status_code, 400)
        self.assertEqual((self.writes(), len(list_waiting(self.data))), ([], 1))
        self.assertIn("has the new steps", self.send(b, yes))
        self.assertEqual(self.live(r)["recipeInstructions"][1]["text"], "Stir in the flour.")

    def test_steps_for_real_not_when_something_changed_since(self):
        b = self.start(DRY_RUN="true", LEAVE_ALONE_TAG="hands off", MEASURE_STEPS="false")
        r = self.linked_wait()
        live, store = self.fake.recipes[r["slug"]], SuggestionStore(self.data)
        saved = store.get(r["id"])
        _, yes = self.for_real(b)
        store.save({**saved, "warnings": ["new"]})
        self.assertIn("different now from what you saw", self.send(b, yes))
        store.save(saved)
        for setting, value in (("AI_TAG", "By a robot"), ("MEASURE_STEPS", "true")):
            was = {"AI_TAG": self.config.ai_tag, "MEASURE_STEPS": "false"}[setting]
            save_changes(self.data, {setting: value})
            self.assertIn("different now from what you saw", self.send(b, yes), setting)
            save_changes(self.data, {setting: was})
        tag = self.fake.add_tag("AI enhanced")  # the question said that it would be new
        self.assertIn("different now from what you saw", self.send(b, yes))
        self.fake.tags.remove(tag)
        live["tags"] = [self.fake.add_tag("hands off")]
        self.assertIn("leaves it alone", self.send(b, yes))
        self.assertIn("leaves it alone", html.unescape(self.click(b, "real", "Butter Cookies")))
        live["tags"] = []
        self.assertEqual((self.writes(), len(list_waiting(self.data))), ([], 1))
        live["updatedAt"] = self.fake.now()
        page = self.send(b, yes)
        self.assertIn("was edited in Mealie after the AI made this suggestion", page)
        self.assertIn("Outdated", page)
        self.assertNotIn('value="real"', page)
        self.assertEqual((self.writes(), len(list_waiting(self.data))), ([], 1))

    def test_steps_for_real_not_while_something_is_wrong(self):
        b = self.start(DRY_RUN="true")
        r = self.linked_wait()
        _, yes = self.for_real(b)
        card = {**self.card(b, "Butter Cookies"), "do": "real"}
        waiting_page.LOCK_WAIT, old = 0.1, waiting_page.LOCK_WAIT
        self.addCleanup(setattr, waiting_page, "LOCK_WAIT", old)

        def refused(words):
            for data in (yes, card):
                self.assertIn(words, self.send(b, data))
        write_json(self.data / "status.json", {"problems": [{"code": "self_test", "level": HARD, "message": "Self-test failed"}]})
        refused("Self-test failed")
        write_json(self.data / "status.json", {"problems": []})
        with mock.patch("companion.server.confirm", return_value="Another Mealie?"):
            refused("Another Mealie?")
        with write_lock(self.data):
            refused("busy with another recipe")
        self.fake.recipes[r["slug"]].update(settings={**r.get("settings", {}), "locked": True}, userId="someone")
        refused("locked this recipe")
        stop_writes(self.data, "a test", NOW)
        refused("stopped changing recipes: a test")
        self.assertEqual((self.writes(), len(list_waiting(self.data))), ([], 1))

    def test_a_new_tag_that_stays_when_it_goes_wrong(self):
        b = self.start(DRY_RUN="true")
        r = self.linked_wait()
        _, yes = self.for_real(b)
        with mock.patch.object(type(self.client), "patch_recipe", side_effect=HttpError("server", "no", status=500)):
            page = self.send(b, yes)
        self.assertIn("The new tag “AI enhanced” is in Mealie now.", page)
        self.assertEqual([s["text"] for s in self.live(r)["recipeInstructions"]], [s["text"] for s in r["recipeInstructions"]])
        self.assertEqual(len(list_waiting(self.data)), 1)

    def test_what_waits_too_is_only_named_when_the_words_change(self):
        b = self.start(DRY_RUN="true", AI_TAG="")
        r = self.linked_wait(old=("Mix the butter and salt together.", "stir in the flour", "bake 12 minutes at 350°F"))  # for step 1 only a new link
        names, easy, state = step_names.NameSuggestionStore(self.data), EasyStore(self.data), step_names._state(r["recipeInstructions"])
        names.save({"recipeId": r["id"], "slug": r["slug"], "name": r["name"], "basedOnUpdatedAt": r["updatedAt"], "names": {"2": "Stir"}, "sections": {}, "oldSteps": state, "createdAt": "2026-12-24T00:00:00Z"})
        easy.save({"recipeId": r["id"], "slug": r["slug"], "name": r["name"], "basedOnUpdatedAt": r["updatedAt"], "basis": basis(r), "createdAt": "2026-12-24T00:00:00Z", "oldSteps": state,
                   "items": [{"text": s["text"], "from": n, "title": ""} for n, s in enumerate(r["recipeInstructions"], 1)], "newSteps": state, "model": "m", "language": "en"})
        self.assertIn("made from the old steps: step names and Easy to follow version.", self.for_real(b, "Clearer steps for")[0])
        card, yes = self.for_real(b, "Clearer steps for", on=["0"])
        self.assertIn("New links: 1 cup butter", card)
        self.assertNotIn("made from the old steps", card)
        self.send(b, yes)
        self.assertEqual(names.get(r["id"])["oldSteps"], step_names._state(self.live(r)["recipeInstructions"]))  # it does still fit
        self.assertEqual((easy.get(r["id"])["basis"], easy.get(r["id"]).get("remake")), (basis(self.live(r)), None))

    def lost(self, then):
        """Mealie takes the save, its answer is lost, and then this happens."""
        send = JsonClient._send

        def lose(client, method, *a, **k):
            answer = send(client, method, *a, **k)
            if method == "PATCH":
                then()
                raise HttpError("network", "connection failed", method=method)
            return answer
        return mock.patch.object(JsonClient, "_send", lose), mock.patch("companion.httpclient.pause")

    def test_an_answer_that_got_lost(self):
        for edited in (False, True):
            with self.subTest(edited=edited):
                self.setUp()
                b = self.start(DRY_RUN="true")
                r = self.linked_wait()
                _, yes = self.for_real(b)
                live = self.fake.recipes[r["slug"]]
                (lose, quick) = self.lost((lambda: live.update(description="Edited.", updatedAt=self.fake.now())) if edited else self.fake.stop)
                with lose, quick:
                    page = self.send(b, yes)
                self.assertEqual(live["recipeInstructions"][1]["text"], "Stir in the flour.")
                self.assertIn("Mealie did not say whether it saved the new steps, so Butter Cookies may have been changed. Look at the recipe in Mealie, and at History here.", page)
                self.assertNotIn("nothing was changed", page)
                self.assertIn("Butter Cookies", b.get("/history").text)

    def test_not_reached_before_anything_was_sent(self):
        b = self.start(DRY_RUN="true")
        r = self.linked_wait()
        _, yes = self.for_real(b)
        save = SnapshotStore.save

        def and_gone(*a, **k):
            path = save(*a, **k)
            self.fake.stop()
            return path
        with mock.patch.object(SnapshotStore, "save", and_gone), mock.patch("companion.httpclient.pause"):
            page = self.send(b, yes)
        self.assertIn("can't reach Mealie", page)
        self.assertNotIn("may have been changed", page)
        self.assertEqual(self.fake.recipes[r["slug"]]["recipeInstructions"][1]["text"], "stir in the flour")

    def test_a_wrong_answer_for_real_stops_writing(self):
        b = self.start(DRY_RUN="true")
        self.linked_wait()
        _, yes = self.for_real(b)
        with mock.patch("companion.writer.verify_answer", return_value=["steps differ"]):
            self.assertIn("Companion has stopped changing recipes", self.send(b, yes))
        self.assertIn("steps differ", writes_stopped(self.data)["reason"])

    def test_only_steps_can_be_done_for_real(self):
        b = self.start(DRY_RUN="true", APPROVE_ALL="everything")
        self.tags_wait(), self.names_wait("Pie"), self.titles_wait()
        self.unused_wait("Coal")
        page = b.get("/waiting").text
        self.assertNotIn('value="real"', page)
        for name in ("Butter Cookies", "Pie", "Cake Recipe", "Coal"):
            self.assertIn("only clearer steps can be done for real", self.click(b, "real", name))
            card = self.card(b, name)
            sure = self.page.asked.make(json.dumps(["x"]))
            self.assertIn("different now from what you saw", self.send(b, {**card, "do": "approve", "card": "x", "sure": sure}))
        self.assertEqual((self.writes(), len(list_waiting(self.data))), ([], 4))

    def test_with_the_dry_run_off_there_is_no_question(self):
        b = self.start(DRY_RUN="true")
        r = self.linked_wait()
        _, yes = self.for_real(b)
        save_changes(self.data, {"DRY_RUN": "false"})
        self.assertNotIn("Do this one for real", b.get("/waiting").text)
        for data in (yes, {**self.card(b, "Butter Cookies"), "do": "real"}):
            self.assertIn("the dry run is off now", self.send(b, data))
        self.assertEqual(self.writes(), [])
        self.assertIn("has the new steps", self.click(b, "approve", "Butter Cookies"))
        self.assertEqual(self.live(r)["recipeInstructions"][1]["text"], "Stir in the flour.")

    def test_for_real_needs_both_permissions(self):
        b = self.start(DRY_RUN="true")
        self.linked_wait()
        _, yes = self.for_real(b)
        rid = next(p["user"]["id"] for p in self.fake.people if p["user"]["username"] == "robin")
        self.signed_in("robin")
        for can, status, shown in (((SEE, APPROVE), 200, False), ((SEE, SETTINGS), 403, False), ((SEE, APPROVE, SETTINGS), 200, True)):
            self.page.people.save_person(rid, NO_ACCESS, {k: k in can for k in PERMISSIONS}, person_mark(self.page.people.load(), rid))
            robin = self.signed_in("robin")
            page = robin.get("/waiting")
            self.assertEqual((page.status_code, 'value="real"' in page.text), (status, shown))
            token = re.search(r'name="form_token" value="(\w+)"', robin.get("/").text)[1]
            for data in ({**yes, "do": "real"}, yes):
                r = robin.raw_post("/waiting", {**data, "form_token": token})
                self.assertEqual(r.status_code, (200 if data["do"] == "real" else 303) if shown else 403)
        self.assertIn("different now", html.unescape(robin.get("/waiting").text))  # it was someone else's question
        self.assertEqual(self.writes(), [])

    def cycles(self, clock):
        """The service, for a while."""
        comp = Companion(load_saved(self.data), self.client, now=clock)
        for _ in range(3):
            clock.advance(61)
            comp.cycle()
        return comp

    def test_measurements_that_waited_come_when_the_card_says(self):
        for backfill in (True, False):
            with self.subTest(backfill=backfill):
                self.setUp()
                b, clock = self.start(DRY_RUN="true", MEASURE_STEPS="true", STEP_TIMES="true", BACKFILL=str(backfill).lower(), CLEANUP="false", AI_TAG=""), Clock()
                r = self.linked_wait()
                self.cycles(clock)
                self.assertEqual((self.writes(), len(list_waiting(self.data))), ([], 1))
                card, yes = self.for_real(b)
                words = "Companion adds them by itself once the dry run is off" if backfill else "They come when you do the older recipes again"
                self.assertIn(f"Not yet: the other measurements and step times. {'They waited for your OK on these steps. ' if backfill else ''}{words}.", card)
                self.assertIn(words, self.send(b, yes))
                steps, writes = self.live(r)["recipeInstructions"], len(self.writes())
                self.assertEqual((steps[2]["text"], writes), ("Bake at 350°F for 12 minutes.", 1))
                self.cycles(clock)  # the service adds nothing while the dry run is on
                self.assertEqual((len(self.writes()), self.live(r)["recipeInstructions"]), (1, steps))
                save_changes(self.data, {"DRY_RUN": "false"})
                self.cycles(clock)
                text = self.live(r)["recipeInstructions"][2]["text"]
                self.assertEqual("(175°C)" in text or "(177°C)" in text, backfill, text)

    def test_the_easy_copy_stays_as_it_is(self):
        b, clock = self.start(DRY_RUN="true", EASY="true", EASY_SYNC="auto", CLEANUP="false"), Clock()
        self.cycles(clock)
        r = self.linked_wait()
        copied = self.recipe("Butter Cookies (Easy to follow)")
        EasyStore(self.data).set_pair(r["id"], {"copyId": copied["id"], "names": [r["name"], copied["name"]], "sync": first_baseline(r, self.live(copied), [])})
        step_names.NameSuggestionStore(self.data).save({"recipeId": r["id"], "slug": r["slug"], "name": r["name"], "basedOnUpdatedAt": r["updatedAt"], "names": {"2": "Stir"}, "sections": {},
                                                        "oldSteps": step_names._state(r["recipeInstructions"]), "createdAt": "2026-12-24T00:00:00Z"})
        copied = self.live(copied)
        card, yes = self.for_real(b, name="Clearer steps for")
        for words in ("Its Easy to follow copy stays as it is", "Also waiting for your OK, and made from the old steps: step names."):
            self.assertIn(words, card)
        self.assertIn("has the new steps", self.send(b, yes))
        writes = len(self.writes())
        self.cycles(clock)
        self.assertEqual(len(self.writes()), writes)
        save_changes(self.data, {"DRY_RUN": "false"})
        comp = self.cycles(clock)
        self.assertEqual(comp.easy.pair(r["id"])["checked"], [self.live(r)["updatedAt"], copied["updatedAt"]])  # it did look
        self.assertEqual(self.live(copied), copied)
        self.assertEqual([i.kind for i in list_waiting(self.data) if i.kind == "easy-sync"], [])



del WebTest  # only its helpers here

if __name__ == "__main__":
    unittest.main()
