"""The Waiting page: look, approve, reject, ask again, all at once."""

import html
import json
import re
import time
import unittest

from companion import tagsettings as ts
from companion.ai import AiClient
from companion.cleanup_feature import SuggestionStore, suggest
from companion.loop import Companion
from companion.history import DELETE_REJECTED, NAME_APPROVED, NAME_REJECTED, TAG_DELETED, ActivityLog
from companion.state import stop_writes, write_lock, writes_stopped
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


del WebTest  # only its helpers here

if __name__ == "__main__":
    unittest.main()
