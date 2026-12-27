"""What else a recipe's page says: nutrition, serving size, cuisine and diet (page_data.py, and its part of the page From the recipe's page)."""

import copy
import html
import json
import random
import re
import unittest

from companion import author, page_data, tagsettings as ts
from companion.config import save_changes
from companion.history import recipe_changes
from companion.page_data import KEY, NOTE_KEY, NUTRITION, amount, offers, taken
from companion.state import stop_writes
from companion.store import SnapshotStore
from companion.tagsettings import TagSettings
from companion.writer import MARKERS, verify_answer
from tests import test_author
from tests.test_author import URL
from tests.test_web import NOW, WebTest

PAGE_DATA = {"@type": "Recipe", "name": "Apple Pie", "author": "Jane Doe", "recipeCuisine": "Italian, Klingon", "suitableForDiet": ["https://schema.org/VeganDiet"],
             "nutrition": {"@type": "NutritionInformation", "calories": "540 kcal", "fatContent": "12 g", "sodiumContent": "0.54 g", "sugarContent": "2-3 g", "servingSize": "1 slice"}}
FULL = dict.fromkeys(NUTRITION)


def recipe(**more):
    return {"id": "1", "updatedAt": "x", "nutrition": None, "tags": [], "recipeIngredient": [{"note": "2 cups flour", "display": "2 cups flour"}], "recipeInstructions": [], **more}


def found(data, there=(), settings=None, own=(), **more):
    return offers(recipe(**more), taken(data), [{"id": n, "name": n, "slug": n} for n in there], settings or TagSettings(), own)


class ReadTests(unittest.TestCase):
    def test_clear_amounts(self):
        for key, text, want in (("calories", "540", "540"), ("calories", "540 kcal", "540"), ("calories", "540 Calories", "540"), ("calories", "540Cal", "540"),
                                ("calories", "540 calories per serving", "540"), ("calories", "2260 kJ", "540"), ("fatContent", "12 g", "12"), ("fatContent", "12.50g", "12.5"),
                                ("fatContent", "12 grams of fat", "12"), ("fatContent", ".5 g", "0.5"), ("fatContent", "500 mg", "0.5"), ("fatContent", "12", "12"),
                                ("fatContent", "0 g", "0"), ("fatContent", "100 g", "100"), ("sodiumContent", "540 mg", "540"), ("sodiumContent", "0.54 g", "540"),
                                ("cholesterolContent", "30 milligrams", "30"), ("proteinContent", "0.125 g", "0.125")):
            self.assertEqual((amount(key, text) or [None])[0], want, (key, text))

    def test_what_is_not_clear(self):
        for key, texts in {"calories": ("", "kcal", "2-3 kcal", "1,200 kcal", "1.200 kcal", "540 kcal / 2260 kJ", "540 g", "-5", "99999 kcal", "about 540", "~540", "100 calories from fat", "٣", "1e3", "NaN"),
                           "fatContent": ("<1 g", "less than 1 g", "12,5 g", "1 - 2 g", "12 %", "12 kcal", "12 g saturated fat", "3000 g", "12 oz", "12 mcg", "12 g 3 g", "1/2 g", "−5 g"),
                           "sodiumContent": ("540", "540 g", "540 sodium"), "cholesterolContent": ("30",)}.items():
            for text in texts:
                self.assertIsNone(amount(key, text), (key, text))

    def test_the_shapes(self):
        self.assertEqual(taken({"nutrition": [{"calories": 540, "fatContent": ["12 g", "12 g"], "sugarContent": ["1 g", "2 g"], "fiberContent": {"value": 3}, "proteinContent": True}]})["nutrition"],
                         {"calories": "540", "fatContent": "12 g", "sugarContent": "1 g / 2 g"})
        for bad in (None, "x", 3, [], [{}, {}], {"calories": None}):
            self.assertEqual(taken({"nutrition": bad})["nutrition"], {})
        for diet in ("https://schema.org/GlutenFreeDiet", "http://schema.org/GlutenFreeDiet/", "schema:GlutenFreeDiet", "GlutenFreeDiet", "Gluten-free diet", {"@id": "https://schema.org/GlutenFreeDiet"}):
            self.assertEqual([x["name"] for x in found({"suitableForDiet": diet})["list"]], ["Gluten Free"], diet)
        self.assertEqual(found({"suitableForDiet": "https://evil.example/VeganDiet"})["list"], [])

    def test_only_what_is_empty(self):
        got = found(PAGE_DATA, nutrition={**FULL, "calories": "100", "fatContent": ""}, extras={KEY: "1 cup"})
        self.assertEqual([x["id"] for x in got["list"] if x["kind"] != "tag"], ["fatContent", "sodiumContent"])
        self.assertIn("Sugar “2-3 g”: not one clear amount", got["left"])
        self.assertNotIn("sodiumContent", [x["id"] for x in found(PAGE_DATA, nutrition={"calories": None})["list"]])  # an older Mealie

    def test_a_serving_size_that_can_not_be_used_is_said(self):
        for size in ("<b>1 slice</b>", "www.example.com", "1 slice (<30 g)", "-"):
            got = found({"nutrition": {"servingSize": size}})
            self.assertEqual(got["list"], [])
            self.assertEqual([x.startswith("Serving size “") for x in got["left"]], [True], size)
            self.assertEqual(found({"nutrition": {"servingSize": size}}, extras={KEY: "1 cup"})["left"], [])
        self.assertEqual(found({"nutrition": {"servingSize": "1 slice"}})["left"], [])

    def test_tags(self):
        def tags(data, *there, **more):
            return {x["name"]: x["on"] for x in found(data, there, **more)["list"] if x["kind"] == "tag"}
        self.assertEqual(tags({"recipeCuisine": ["Italian", "italian", "klingon"]}, "italian"), {"italian": True, "Klingon": False})
        self.assertEqual(tags({"recipeCuisine": "Italian"}, "Italian", tags=[{"id": "1", "name": "italian"}]), {})
        self.assertEqual(tags({"recipeCuisine": "Italian"}, "Italian", settings=TagSettings(never=("Italian",))), {})
        self.assertEqual(tags({"recipeCuisine": "Italian"}, "Italian", settings=TagSettings(by_hand=("Italian",))), {"Italian": False})
        self.assertEqual(tags({"recipeCuisine": "Italian"}, "Italian", settings=TagSettings(cuisine_as_categories=True)), {})
        self.assertEqual(tags({"recipeCuisine": "Italian, French"}, "Italian", "French", settings=TagSettings(one_of=(("Italian", "French"),))), {"Italian": True, "French": False})
        self.assertEqual(tags({"recipeCuisine": "Hands off"}, "Hands off", own=("Hands off",)), {})
        flour = found({"suitableForDiet": "GlutenFreeDiet"}, ["Gluten Free"])["list"][0]
        self.assertEqual((flour["on"], flour["why"]), (False, "Check this first: the ingredients have flour."))
        rice = [{"note": "2 cups rice", "display": "2 cups rice"}]
        self.assertEqual(tags({"suitableForDiet": "GlutenFreeDiet"}, "Gluten Free", recipeIngredient=rice), {"Gluten Free": True})

    def test_random_garbage(self):
        r = random.Random(153)
        parts = [None, True, 0, -1.5, 1e300, float("nan"), 10 ** 400, "", "12 g", "540", "\ud800", "\x00", "<b>", "x" * 9000, "&#" + "1" * 4900 + ";", "https://schema.org/VeganDiet", "Italian"]
        keys = [*NUTRITION, "servingSize", "@id", "nutrition", "recipeCuisine", "suitableForDiet"]

        def make(depth):
            kind = r.random()
            if depth == 0 or kind < 0.4:
                return r.choice(parts)
            return [make(depth - 1) for _ in range(r.randrange(4))] if kind < 0.6 else {r.choice(keys): make(depth - 1) for _ in range(r.randrange(9))}
        some = 0
        for _ in range(5000):
            more = taken({k: make(3) for k in ("nutrition", "recipeCuisine", "suitableForDiet")})
            json.dumps(more, ensure_ascii=False).encode()
            got = offers(recipe(), more, [], TagSettings())
            some += bool(got["list"])
            self.assertEqual(offers(recipe(), json.loads(json.dumps(more)), [], TagSettings()), got)
            offers(recipe(), make(3), [], TagSettings())  # a damaged file
        self.assertGreater(some, 300)

    def test_the_answer_is_compared(self):
        def problems(sent, after):
            return [p for p in verify_answer({"nutrition": sent}, {}, {"nutrition": after}) if "nutrition" in p]
        self.assertEqual(problems(None, FULL), [])
        self.assertEqual(problems({**FULL, "calories": "540"}, {**FULL, "calories": "540"}), [])
        for after in (None, FULL, {**FULL, "calories": "541"}, {**FULL, "calories": "540", "fatContent": "1"}):
            self.assertEqual(problems({**FULL, "calories": "540"}, after), ["nutrition differs"])


class PageTests(WebTest):
    text, look, seen, patches, ask, send = (getattr(test_author.PageTests, n) for n in ("text", "look", "seen", "patches", "ask", "send"))

    def start(self, **env):
        b = test_author.PageTests.start(self, **env)
        self.fake.pages[URL] = copy.deepcopy(PAGE_DATA)
        self.live["nutrition"] = {**FULL, "proteinContent": "7"}
        self.fake.add_tag("Italian")
        return b

    def add(self, b, page, *on):
        seen = re.findall(r'name="seen" value="(\w+)"', page)[-1]
        self.assertEqual(b.post("/author", {"do": "add", "id": self.live["id"], "seen": seen, "on": list(on)}).status_code, 303)
        return html.unescape(self.text(b))

    def box(self, page, name):
        return re.search(rf'<input type="checkbox" name="on" value="{re.escape(name)}"([^>]*)>', page)[1].strip()

    def test_add_what_is_ticked_and_undo(self):
        b = self.start()
        page = self.look(b)
        self.assertEqual(self.fake.count("POST", "/api/recipes/test-scrape-url"), 1)
        self.assertEqual([self.box(page, x) for x in ("calories", "serving", "tag:Italian", "tag:Klingon", "tag:Vegan")], ["checked", "checked", "checked", "", ""])
        for words in ("Calories: 540 kcal", "Sodium: 540 mg", "The page says “0.54 g”.", "Sugar “2-3 g”: not one clear amount", "Serving size: 1 slice", "and for this recipe it is off", "Jane Doe"):
            self.assertIn(words, html.unescape(page))
        before = copy.deepcopy(self.live)
        page = self.add(b, page, "calories", "sodiumContent", "serving", "tag:Italian", "tag:Klingon")
        self.assertIn("Added to Apple Pie", page)
        self.assertEqual(self.patches(), 1)
        self.assertEqual(self.live["nutrition"], {**FULL, "proteinContent": "7", "calories": "540", "sodiumContent": "540"})
        self.assertEqual((self.live["extras"][KEY], self.live["extras"]["mine"], author.kept(self.live)), ("1 slice", "stays", None))
        self.assertEqual([t["name"] for t in self.live["tags"]], ["Italian", "Klingon"])
        self.assertEqual(self.live["settings"], before["settings"])
        self.assertIn('value="fatContent"', page)
        self.assertNotIn('value="calories"', page)
        history = html.unescape(self.text(b, "/history"))
        for words in ("Filled in from the recipe's page", "Nutrition: Calories 540 kcal, Sodium 540 mg", "Serving size: 1 slice"):
            self.assertIn(words, history)
        [change] = recipe_changes(self.data)
        self.assertIn("old tags, nutrition values and serving size back", b.post("/history", {"do": "ask", "id": change.id}).text)
        b.post("/history", {"do": "undo", "id": change.id})
        self.assertEqual([self.live[k] for k in ("nutrition", "extras", "tags")], [before[k] for k in ("nutrition", "extras", "tags")])

    def test_with_the_author_undone_step_by_step(self):
        b = self.start()
        self.live["nutrition"] = None
        self.fake.patch_mutator = lambda r: r.update(nutrition=r["nutrition"] or dict(FULL))  # as Mealie does
        page = self.look(b)
        page = self.add(b, page, "calories")
        b.post("/author", {"do": "keep", "id": self.live["id"], "seen": self.seen(page)})
        self.assertEqual((author.names(author.kept(self.live)), self.live["nutrition"]["calories"]), ("Jane Doe", "540"))
        b.post("/history", {"do": "undo", "id": recipe_changes(self.data)[0].id})
        self.assertEqual((author.kept(self.live), self.live["nutrition"]["calories"]), (None, "540"))
        b.post("/history", {"do": "undo", "id": next(c.id for c in recipe_changes(self.data) if c.feature == page_data.FEATURE)})
        self.assertEqual((self.live["nutrition"], self.live["extras"]), (FULL, {"mine": "stays"}))
        self.assertNotIn("has stopped changing recipes", self.text(b, "/"))

    def test_an_edit_since_is_asked_about(self):
        b = self.start()
        self.add(b, self.look(b), "calories")
        self.live["nutrition"]["calories"] = "600"
        self.live["updatedAt"] = self.fake.now()
        page = html.unescape(b.post("/history", {"do": "undo", "id": recipe_changes(self.data)[0].id}).text + self.text(b, "/history"))
        self.assertIn("Someone edited this recipe", page)
        self.assertEqual(self.live["nutrition"]["calories"], "600")

    def test_what_changed_since_is_refused(self):
        b = self.start()
        for change in ({"orgURL": "https://example.com/other"}, {"nutrition": {**FULL, "calories": "1"}}, {"name": "Pie"}):
            old = {k: self.live[k] for k in change}
            page = self.look(b)
            self.live.update(change, updatedAt=self.fake.now())
            self.assertIn("different now from what you saw", self.add(b, page, "calories"), change)
            self.live.update(old)
        page = self.look(b)
        self.fake.pages[URL]["nutrition"]["calories"] = "10 kcal"
        self.look(b)  # in another window
        self.assertIn("different now from what you saw", self.add(b, page, "calories"))
        page = self.look(b)
        self.assertIn("different now from what you saw", self.add(b, page, "calories", "proteinContent"))
        self.assertIn("nothing was ticked", self.add(b, page))
        self.assertEqual(self.patches(), 0)

    def test_where_nothing_is_written(self):
        b = self.start(DRY_RUN="true", LEAVE_ALONE_TAG="Hands off")
        page = self.look(b)
        self.assertEqual(self.box(page, "calories"), "checked")
        self.assertNotIn('value="add"', page)
        self.assertIn("the dry run is on", self.add(b, page, "calories", "tag:Klingon"))
        save_changes(self.data, {"DRY_RUN": "false"})
        for change, words in (({"tags": [self.fake.add_tag("Hands off")]}, "leave it alone"), ({"extras": {MARKERS["easy"]: "x"}}, "Easy to follow copy")):
            old = {k: self.live[k] for k in change}
            self.live.update(change)
            self.assertIn(words, self.add(b, page, "calories"))
            self.assertNotIn('value="add"', self.text(b))
            self.live.update(old)
        stop_writes(self.data, "test", NOW)
        self.assertIn("has stopped changing recipes", self.add(b, page, "calories", "tag:Klingon"))
        self.assertEqual((self.patches(), self.fake.count("POST", "/api/organizers/tags")), (0, 0))

    def last(self, page):
        return re.findall(r'name="seen" value="(\w+)"', page)[-1]

    def test_one_for_real_in_a_dry_run(self):
        b = self.start(DRY_RUN="true")
        before, settings, page = copy.deepcopy(self.live), (self.data / "settings.yml").read_text(), self.look(b)
        card, yes = self.ask(b, "add", self.last(page), "sodiumContent", "serving", "tag:Italian", "tag:Klingon")
        for words in ("Do Apple Pie for real?", "Sodium: 540 mg", "The page says “0.54 g”.", "Serving size: 1 slice", "Tag: Italian", "Tag: Klingon", "The dry run stays on for all others",
                      "Only this new tag stays in Mealie then: Klingon."):
            self.assertIn(words, card)
        for words in ("Calories", "Vegan"):  # not ticked
            self.assertNotIn(words, card)
        self.assertEqual(yes["on"], ["sodiumContent", "serving", "tag:Italian", "tag:Klingon"])
        self.assertEqual((self.patches(), self.fake.count("POST", "/api/organizers/tags")), (0, 0))
        page = self.send(b, yes)
        for words in ("Added to Apple Pie", "The dry run is still on for all other recipes."):
            self.assertIn(words, page)
        self.assertEqual((self.live["nutrition"], self.live["extras"][KEY]), ({**FULL, "proteinContent": "7", "sodiumContent": "540"}, "1 slice"))
        self.assertEqual([t["name"] for t in self.live["tags"]], ["Italian", "Klingon"])
        self.assertEqual((self.patches(), (self.data / "settings.yml").read_text()), (1, settings))
        self.assertIn("different now from what you saw", self.send(b, yes))  # pressed twice
        b.post("/history", {"do": "undo", "id": recipe_changes(self.data)[0].id})  # also in a dry run
        self.assertEqual([self.live[k] for k in ("nutrition", "extras", "tags")], [before[k] for k in ("nutrition", "extras", "tags")])
        self.assertIn("Klingon", [t["name"] for t in self.fake.tags])  # as the question said
        self.assertIn("different now from what you saw", self.send(b, yes))
        self.assertEqual(self.patches(), 2)

    def test_for_real_only_as_the_question_said(self):
        b = self.start(DRY_RUN="true", LEAVE_ALONE_TAG="Hands off")
        page = self.look(b)
        card, yes = self.ask(b, "add", self.last(page), "calories")
        self.assertNotIn("new tag", card)
        self.assertIn("the dry run is on", self.send(b, {k: v for k, v in yes.items() if k != "sure"}))  # no question
        for change in ({"on": ["calories", "tag:Klingon"]}, {"on": ["fatContent"]}, {"on": []}, {"sure": "x"}, {"do": "keep"}, {"seen": self.seen(page)}):
            self.assertIn("different now from what you saw", self.send(b, {**yes, **change}), change)
        for on, words in ((["calories", "proteinContent"], "different now"), ([], "nothing was ticked")):
            self.assertEqual(b.post("/author", {"do": "ask", "what": "more", "id": self.live["id"], "seen": yes["seen"], "on": on}, page=self.at).status_code, 303)
            self.assertIn(words, html.unescape(self.text(b)))
        for change, words in (({"updatedAt": self.fake.now()}, "different now"), ({"nutrition": {**FULL, "calories": "1"}}, "different now"), ({"orgURL": URL + "2"}, "different now"),
                              ({"tags": [self.fake.add_tag("Hands off")]}, "leave it alone"), ({"extras": {MARKERS["easy"]: "x"}}, "Easy to follow copy")):
            old = {k: self.live[k] for k in change}
            self.live.update(change)
            self.assertIn(words, self.send(b, yes))
            self.live.update(old)
        stop_writes(self.data, "test", NOW)
        self.assertIn("has stopped changing recipes", self.send(b, yes))
        self.assertEqual((self.patches(), recipe_changes(self.data)), (0, []))

    def test_the_card_says_what_mealie_does_not_show(self):
        b = self.start(DRY_RUN="true")
        seen, shows, off, size = self.last(self.look(b)), "Mealie only shows it when “Show nutrition values” is on", "for this recipe it is off", "Mealie does not show the serving size"
        for on, there in (("calories", (True, True, False)), ("serving", (False, False, True)), ("tag:Italian", (False, False, False))):
            card, _ = self.ask(b, "add", seen, on)
            self.assertEqual((shows in card, off in card, size in card), there, on)
        self.live["settings"]["showNutrition"] = True
        card, _ = self.ask(b, "add", self.last(self.text(b)), "calories", "serving")
        self.assertEqual((shows in card, off in card, size in card), (True, False, True))

    def test_the_dry_run_off_since_the_page_was_opened(self):
        b = self.start(DRY_RUN="true")
        _, yes = self.ask(b, "add", self.last(self.look(b)), "calories", "tag:Klingon")
        save_changes(self.data, {"DRY_RUN": "false"})
        self.assertIn("the dry run is off now", self.send(b, yes))
        self.assertEqual((self.patches(), self.fake.count("POST", "/api/organizers/tags")), (0, 0))

    def test_a_new_tag_that_stays_is_named(self):
        made, maybe = "The new tag “{}” is in Mealie now.", "The new tag “{}” may be in Mealie now: Mealie did not say whether it was made."
        tags, patch = "/api/organizers/tags", "/api/recipes/"
        real, edit = self.fake.add_tag, []

        def add_tag(name):
            if edit:
                self.live["updatedAt"] = self.fake.now()
            return real(name)
        for dry in ("true", "false"):
            for faults, changed, words, not_words in (
                    ([("PATCH", patch, 403)], False, [made.format("Klingon"), made.format("Vegan")], ["may be"]),
                    ("edit", False, ["the recipe was not changed", made.format("Klingon"), made.format("Vegan")], ["nothing was changed", "may be"]),
                    ([("POST", tags, 500)], False, [maybe.format("Klingon")], ["Vegan” ", "is in Mealie now"]),
                    ([("POST", tags, "lost")], False, [maybe.format("Klingon")], ["Vegan” ", "is in Mealie now"]),
                    ([("POST", tags, ("body", b"[]"))], False, [maybe.format("Klingon")], ["Vegan” ", "is in Mealie now"]),
                    ([("POST", tags, 403)], False, ["did not expect (403)"], ["The new tag"]),
                    ([("GET", patch, 500)] * 9, False, [], ["The new tag"])):
                with self.subTest(dry=dry, faults=faults):
                    self.setUp()
                    b, real = self.start(DRY_RUN=dry), self.fake.add_tag
                    self.fake.add_tag = add_tag
                    seen, on = self.last(self.look(b)), ("calories", "tag:Klingon", "tag:Vegan")
                    yes = self.ask(b, "add", seen, *on)[1] if dry == "true" else {"do": "add", "id": self.live["id"], "seen": seen, "on": list(on)}
                    edit[:] = [1] if faults == "edit" else []
                    for fault in faults if faults != "edit" else ():
                        self.fake.fail_next(*fault)
                    b.post("/author", yes, page="/")
                    edit.clear()
                    self.fake.faults.clear()
                    page = html.unescape(self.text(b))
                    for w in words:
                        self.assertIn(w, page)
                    for w in not_words:
                        self.assertNotIn(w, page)
                    self.assertEqual((self.live["nutrition"]["calories"], self.live["tags"]), (None, []))

    def test_a_recipe_that_someone_else_locked(self):
        for dry in ("true", "false"):
            with self.subTest(dry=dry):
                self.setUp()
                b = self.start(DRY_RUN=dry)
                self.fake.user["admin"] = False
                page = self.look(b)
                yes = {"do": "add", "id": self.live["id"], "seen": self.last(page), "on": ["tag:Klingon"]}
                cards = [self.ask(b, "add", self.last(page), "tag:Klingon")[1], self.ask(b, "keep", self.seen(page))[1]] if dry == "true" else [yes]
                self.live.update(userId="someone else", settings={**self.live["settings"], "locked": True})
                asks = [{"do": "ask", "what": what, "id": self.live["id"], "seen": yes["seen"], "on": yes["on"]} for what in ("more", "author")] if dry == "true" else []
                for data in (*cards, *asks):
                    self.assertIn("Its owner locked this recipe in Mealie", self.send(b, data), data)
                self.assertEqual((self.patches(), self.fake.count("POST", "/api/organizers/tags")), (0, 0))
                self.fake.user["admin"] = True  # an admin may
                page = self.text(b)
                self.assertIn("Added to", self.send(b, self.ask(b, "add", self.last(page), "tag:Klingon")[1] if dry == "true" else {**yes, "seen": self.last(page)}))

    def test_for_real_when_the_tags_or_the_page_changed_since(self):
        b = self.start(DRY_RUN="true")
        _, yes = self.ask(b, "add", self.last(self.look(b)), "tag:Klingon")
        self.fake.add_tag("Klingon")  # not new any more
        self.assertIn("different now from what you saw", self.send(b, yes))
        _, yes = self.ask(b, "add", self.last(self.text(b)), "tag:Klingon")
        ts.save(self.data, ts.parse({"remove": ["Klingon"]}))
        self.assertIn("different now from what you saw", self.send(b, yes))
        _, yes = self.ask(b, "add", self.last(self.text(b)), "calories")
        self.fake.pages[URL]["nutrition"]["calories"] = "10 kcal"
        self.look(b)  # in another window
        self.assertIn("different now from what you saw", self.send(b, yes))
        self.assertEqual((self.patches(), self.fake.count("POST", "/api/organizers/tags")), (0, 0))

    def test_a_lost_answer_can_be_undone(self):
        b = self.start()
        page = self.look(b)
        self.fake.fail_next("PATCH", "/api/recipes/", "lost")
        self.add(b, page, "calories")
        self.assertEqual(self.live["nutrition"]["calories"], "540")
        [change] = recipe_changes(self.data)
        b.post("/history", {"do": "undo", "id": change.id})
        self.assertEqual((self.live["nutrition"], NOTE_KEY in self.live["extras"]), ({**FULL, "proteinContent": "7"}, False))

    def test_a_wrong_answer_stops_writing(self):
        b = self.start()
        page = self.look(b)
        self.fake.patch_mutator = lambda r: r["nutrition"].update(fatContent="99")
        self.assertIn("nutrition differs", self.add(b, page, "calories"))
        self.assertIn("nutrition", SnapshotStore(self.data).history(self.live["id"])[0][1]["old"])

    def test_broken_tag_settings_and_an_answer_from_before(self):
        b = self.start()
        (self.data / "tags.yml").write_text("[half")
        page = html.unescape(self.look(b))
        self.assertIn("mistake in tags.yml", page)
        self.assertIn('value="calories"', page)
        self.assertIn('value="keep"', page)
        path = self.data / author.FILE
        path.write_text(json.dumps({k: {n: v for n, v in x.items() if n != "more"} for k, x in json.loads(path.read_text()).items()}))
        page = self.text(b)
        self.assertIn('value="keep"', page)
        self.assertNotIn('name="on"', page)

    def test_a_page_with_nothing_more(self):
        b = self.start()
        self.fake.pages[URL] = {"name": "Pie", "nutrition": {"fatContent": "<1 g"}, "recipeCuisine": "<script>"}
        page = self.look(b)
        self.assertIn("nothing about nutrition, cuisine or diet that can be added", page)
        self.assertIn("&lt;1 g", page)
        self.assertNotIn("“<script>", page)


if __name__ == "__main__":
    unittest.main()
