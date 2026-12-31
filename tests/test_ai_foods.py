"""AI_FOODS: the AI picks a food that is in Mealie already (food_fit.py, ai_foods.py)."""

import html
import io
import json
import re
import unittest
from datetime import timedelta
from unittest import mock

from companion import ai, ai_foods, ai_pause, commands
from companion.catalog import Catalog
from companion.config import save_changes
from companion.food_fit import foods_for, use
from companion.lines import ACCEPTED, REJECTED, Pick, Rules, decide_line
from companion.loop import Companion
from companion.mealie import MealieClient
from companion.preview import PreviewStore
from companion.web import older_page
from companion.writer import MARKERS
from tests.fake_ai import FakeAI
from tests.test_lines import result, text_line
from tests.test_loop import Recorder
from tests.test_web import NOW, TOKEN, WebTest, load_saved

FOODS = ("lavender;milk;coconut;mustard;sauce;cranberries;peanut;butter;soda;cream;tartar;parsley;olives;basil;sugar;salt;grape;thyme;oregano;onion;potatoes;"
         "garlic;tomatoes;stock;beef;flour;oil;almonds;lemon curd;vanilla extract").split(";")
CATALOG = Catalog([{"id": n, "name": n} for n in FOODS], [])
CUP = {"id": "u-cup", "name": "cup", "pluralName": "cups", "abbreviation": "", "aliases": []}
LINE, NAME = "1 cup dry lavender buds", "dry lavender buds"


def answer(*lines, said=" ".join(FOODS), same=True):
    return json.dumps({"lines": [{"line": n, "is": said, "same": same, "food": food, "sure": sure} for n, food, sure in lines]})


class MisleadingTests(unittest.TestCase):
    def test_another_product_is_not_even_asked(self):
        catalog = Catalog([{"id": n, "name": n} for n in ("parsley", "beef", "chicken", "ginger", "tomatoes", "spinach", "apple", "honey", "squash", "onion")], [])
        for name in ("Chinese parsley", "Impossible beef", "Tofurky chicken", "jackfruit chicken", "seitan beef", "Japanese ginger", "husk tomatoes",
                     "tree tomato", "Malabar spinach", "New Zealand spinach", "thorn apple", "water apple", "date honey", "agave honey",
                     "crystallized ginger", "glacé ginger", "sushi ginger", "stem ginger", "tinned tomatoes", "butternut squash", "Welsh onion"):
            self.assertEqual(foods_for(name, f"2 cups {name}", catalog), [], name)
        for name, food in (("Italian parsley", "parsley"), ("Roma tomatoes", "tomatoes"), ("Granny Smith apples", "apple"), ("Vidalia onion", "onion")):
            self.assertEqual([f["name"] for f, _ in foods_for(name, f"2 cups {name}", catalog)], [food], name)


class FitTests(WebTest):
    def found(self, name, text=None):
        return [(f["name"], taken) for f, taken in foods_for(name, text or f"1 cup {name}", CATALOG)]

    def test_what_fits(self):
        for name, food, taken in ((NAME, "lavender", "dry, buds"), ("Italian parsley", "parsley", "Italian"), ("dried Mexican oregano", "oregano", "dried Mexican"),
                                  ("Kalamata olives", "olives", "Kalamata"), ("Thai basil leaves", "basil", "Thai, leaves"),
                                  ("pure vanilla extract", "vanilla extract", "pure"), ("homemade lemon curd", "lemon curd", "homemade"),
                                  ("organic chopped Roma tomatoes", "tomatoes", "organic chopped Roma"), ("garlic cloves", "garlic", "cloves")):
            self.assertEqual(self.found(name), [(food, taken)], name)

    def test_another_product_is_not_even_asked(self):
        for name in ("hot sauce", "dry mustard", "dried cranberries", "coconut milk", "peanut butter", "baking soda", "cream of tartar", "cream tartar", "brown sugar",
                     "almond flour", "chicken stock", "red onion", "sweet potatoes", "sun-dried tomatoes", "lemon thyme", "grape leaves", "ground beef", "minced beef",
                     "smoked sea salt", "milk chocolate", "butter beans", "2% milk", "basil/parsley", "tomatoes with basil", "milk substitute", "onion powder", "quinoa flour", "neutral oil"):
            self.assertEqual(self.found(name), [], name)

    def test_not_the_second_food_of_a_line(self):
        for name, text in (("neutral oil or melted butter", "1/3 cup neutral oil or melted butter"), ("Irish butter", "1/3 cup neutral oil or Irish butter"),
                           ("almond milk", "1 cup milk (or milk substitute like almond milk)"), ("Italian parsley", "1 cup basil / Italian parsley"),
                           ("Italian parsley", "1 cup salt and Italian parsley"), ("Thai basil", "1 cup Thai basil paste"), ("Thai basil", "1 cup something else")):
            self.assertEqual(self.found(name, text), [], text)
        self.assertEqual(self.found("Italian parsley", "1 or 2 cups Italian parsley"), [("parsley", "Italian")])
        self.assertEqual(self.found("homemade lemon curd", "1/2 cup (140g) homemade lemon curd or store-bought"), [("lemon curd", "homemade")])

    def decided(self, text, parsed, food):
        """(without the AI, with its choice)"""
        catalog = Catalog(CATALOG.foods.values(), [CUP])
        pick, old, rules = Pick(0, text), text_line(text), Rules(create_foods=True)
        d = decide_line(pick, old, parsed, catalog, rules)
        chosen = [{"line": 0, "text": text, "name": d.unknown_food, "id": food, "food": food}]
        return d, use(chosen, [d], [pick], [parsed], [old], catalog, rules)[0]

    def test_a_word_that_would_be_lost_goes_in_the_note(self):
        d, new = self.decided("1 cup pure vanilla extract", result(1, CUP, CATALOG.foods["vanilla extract"]), "vanilla extract")
        self.assertEqual((d.status, d.unknown_food), (REJECTED, "pure vanilla extract"))
        self.assertEqual((new.status, new.line["food"]["name"], new.line["note"], new.line["quantity"]), (ACCEPTED, "vanilla extract", "pure", 1))

    def test_a_food_there_is_goes_before_a_new_one(self):
        text = "1/2 cup (140g) organic lemon curd or store-bought"
        d, new = self.decided(text, result(0.5, CUP, {"name": "organic lemon curd"}, note="140g or store-bought"), "lemon curd")
        self.assertEqual(d.create_food, "organic lemon curd")
        self.assertEqual((new.create_food, new.line["food"]["name"], new.line["note"], new.line["originalText"]), (None, "lemon curd", "140g, organic, or store-bought", text))

    def test_a_choice_that_does_not_fit_is_not_used(self):
        parsed = result(1, CUP, {"name": NAME})
        for food in ("milk", "gone"):
            d, new = self.decided(LINE, parsed, food)
            self.assertIs(d, new)


class AiFoodsTests(WebTest):
    def setUp(self):
        super().setUp()
        ai_foods._silent.clear()
        self.ai = FakeAI()
        self.ai.__enter__()
        self.addCleanup(self.ai.__exit__)

    def start(self, **env):
        self.connected(**{"DRY_RUN": "true", "SETTLE_SECONDS": "0", "BACKFILL": "true", "CREATE_FOODS": "false", "AI_FOODS": "true", "AI_BASE_URL": self.ai.url, "AI_MODEL": "fake-model", **env})
        self.fake.foods.clear()
        self.fake.units.clear()
        self.fake.add_unit("cup", "cups")
        for name in ("lavender", "milk", "parsley"):
            self.fake.add_food(name)
        self.config = load_saved(self.data)
        self.loop = Companion(self.config, self.page._client(self.fake.url, self.config.token), notifier=Recorder(), now=lambda: NOW)
        return self.signed_in()

    def add(self, *lines, name="Cake"):
        return self.fake.add_recipe(name, list(lines or (LINE,)), steps=["Mix."])["slug"]

    def line(self, slug="cake", n=0):
        x = self.fake.recipes[slug]["recipeIngredient"][n]
        return (x["food"] or {}).get("name"), x["note"]

    def tags(self, slug="cake"):
        return [t["name"] for t in self.fake.recipes[slug]["tags"]]

    def entry(self):
        return PreviewStore(self.data).all()[0]

    def real(self, b, **data):
        found = re.search(r'name="id" value="([^"]+)"><input type="hidden" name="seen" value="([^"]+)"', b.get("/dry-run").text)
        r = b.post("/dry-run", {"id": found[1], "seen": found[2], "do": "real", **data})
        return html.unescape(b.get("/dry-run").text if r.status_code == 303 else r.text)

    def test_written_with_the_words_in_the_note(self):
        b = self.start(DRY_RUN="false")
        self.add(LINE, "2 cups coconut milk", "2 cups milk", "1 cup Italian parsley")
        self.ai.replies = [answer((1, 1, True), (2, 1, True))]
        self.loop.cycle()
        self.assertEqual([self.line(n=n) for n in range(4)], [("lavender", "dry, buds"), (None, "coconut milk"), ("milk", ""), ("parsley", "Italian")])
        saved = self.fake.recipes["cake"]["recipeIngredient"][0]
        self.assertEqual((saved["quantity"], saved["unit"]["name"], saved["originalText"]), (1, "cup", LINE))
        self.assertEqual((self.tags(), len(self.fake.foods), len(self.ai.requests)), (["AI enhanced"], 3, 1))  # one question for all lines
        asked = json.loads(self.ai.requests[0]["body"]["messages"][1]["content"])["data"]["lines"]
        self.assertEqual([x["foods"] for x in asked], [[{"number": 1, "name": "lavender"}], [{"number": 1, "name": "parsley"}]])
        self.assertIn(f"Food chosen by the AI: lavender, for “{NAME}”", html.unescape(b.get("/history").text))
        self.assertEqual(commands.undo_cmd(self.config, "cake", False, io.StringIO()), 0)
        self.assertEqual((self.line(), self.tags()), ((None, LINE), []))

    def test_as_without_the_ai(self):
        """Not sure, none, a number that is not there, two answers, a wrong shape, cut off, an error: the same recipe as with AI_FOODS off."""
        for reply in (answer((1, 1, False)), answer((1, 0, True)), answer((1, 2, True)), answer((1, -1, True)), answer((1, 1, True), (1, 0, True)), answer((7, 1, True)),
                      answer((1, 1, True), same=False), answer((1, 1, True), said="rosemary"), answer((1, 1, True), said="a lavender substitute"),
                      answer(), "no", '{"lines": [{"line": 1, "food": "lavender", "sure": true}]}', (500, {"error": "broken"}), (401, {"error": "no"})):
            with self.subTest(reply=reply):
                ai_foods._silent.clear()
                self.fake.recipes.clear()
                self.start(DRY_RUN="false")
                self.add()
                self.ai.replies = [reply]
                self.loop.cycle()
                self.assertEqual((self.line(), self.tags()), ((None, NAME), []))

    def test_off_or_no_ai_is_as_before(self):
        seen = []
        for env in ({"AI_FOODS": "false"}, {"AI_BASE_URL": "", "AI_MODEL": ""}, {"AI_FOODS": "false", "AI_BASE_URL": "", "AI_MODEL": ""}):
            self.fake.recipes.clear()
            PreviewStore(self.data).clear()
            self.start(**env)
            self.add()
            self.loop.cycle()
            entry = self.entry()
            seen.append({k: v for k, v in entry.items() if k not in ("recipeId", "updatedAt")})
            self.assertNotIn("aiFoods", entry)
        self.assertTrue(seen[0] == seen[1] == seen[2])
        self.assertEqual(self.ai.requests, [])

    def test_a_silent_ai_is_left_alone_for_a_while(self):
        self.start(DRY_RUN="false")
        self.add(name="Cake"), self.add(name="Pie")
        self.ai.down = True
        self.loop.cycle()
        self.assertEqual((len(self.ai.requests), self.line("cake"), self.line("pie")), (1, (None, NAME), (None, NAME)))

    def test_paused_busy_or_not_in_a_dry_run(self):
        self.start()
        self.add()
        recipe = self.loop.client.get_recipe("cake")
        catalog = Catalog(self.fake.foods, self.fake.units)
        ask = lambda config=self.config, now=NOW: ai_foods.choose(config, self.loop.client, recipe, catalog, now)
        ai_pause.start(self.data, "in_use", "", 15, NOW)
        self.assertEqual(ask(), [])
        with ai._ONE_AT_A_TIME:
            self.assertEqual(ask(now=NOW + timedelta(hours=1)), [])
        save_changes(self.data, {"AI_DURING_DRY_RUN": "false"})
        self.assertEqual(ask(load_saved(self.data), NOW + timedelta(hours=1)), [])
        save_changes(self.data, {"DRY_RUN": "false", "DRY_RUN_PARTS": "ingredients"})
        self.assertEqual(ask(load_saved(self.data), NOW + timedelta(hours=1)), [])
        self.assertEqual(self.ai.requests, [])
        self.ai.replies = [answer((1, 1, True))]
        self.assertEqual([c["food"] for c in ask(now=NOW + timedelta(hours=1))], ["lavender"])

    def test_not_asked_about_a_recipe_to_leave_alone(self):
        self.start(DRY_RUN="false", LEAVE_ALONE_TAG="Hands off")
        self.add()
        self.fake.recipes["cake"]["tags"] = [self.fake.add_tag("Hands off")]
        self.loop.cycle()
        self.assertEqual((self.ai.requests, self.line()), ([], (None, LINE)))

    def test_what_the_page_showed_is_written_without_asking_again(self):
        b = self.start()
        self.add()
        self.ai.replies = [answer((1, 1, True))]
        self.loop.cycle()
        page = html.unescape(b.get("/dry-run").text)
        for words in ("1 | cup | lavender  (note: dry, buds)  (food chosen by the AI)", "also get the tag “AI enhanced”"):
            self.assertIn(words, page)
        self.assertEqual(self.line(), (None, LINE))
        self.loop._dry_seen.clear()  # after a restart: it stays what it was
        self.loop.cycle()
        self.ai.down = True
        self.assertIn("Cake is changed in Mealie now", self.real(b))
        self.assertEqual((self.line(), self.tags(), len(self.ai.requests)), (("lavender", "dry, buds"), ["AI enhanced"], 1))

    def test_refused_when_it_would_be_something_else_now(self):
        b = self.start()
        self.add()
        self.ai.replies = [answer((1, 1, True))] * 2
        self.loop.cycle()
        food = next(f for f in self.fake.foods if f["name"] == "lavender")
        food["name"] = "lavender syrup"
        self.assertIn("the result would be different now", self.real(b))
        self.assertEqual((self.line(), len(self.ai.requests)), ((None, LINE), 1))
        food["name"] = "lavender"
        self.fake.recipes["cake"]["updatedAt"] = "2030-01-01T00:00:00+00:00"
        self.loop.previews.clear()
        self.loop.cycle()
        self.fake.recipes["cake"]["updatedAt"] = "2030-01-02T00:00:00+00:00"
        self.assertIn("edited in Mealie in the meantime", self.real(b))
        self.assertEqual(self.line(), (None, LINE))

    def test_a_line_left_as_text_gets_no_ai_tag(self):
        b = self.start()
        self.add(LINE, "2 cups milk")
        self.ai.replies = [answer((1, 1, True))]
        self.loop.cycle()
        self.real(b, choose="yes", on="1")
        self.assertEqual((self.line(), self.line(n=1), self.tags()), ((None, LINE), ("milk", ""), []))

    def test_no_new_food_when_the_ai_finds_one(self):
        self.start(DRY_RUN="false", CREATE_FOODS="true")
        self.add("1 cup Italian parsley", "1 cup Greek okra")
        self.ai.replies = [answer((1, 1, True))]
        self.loop.cycle()
        self.assertEqual((self.line(), sorted(f["name"] for f in self.fake.foods)), (("parsley", "Italian"), ["Greek okra", "lavender", "milk", "parsley"]))

    def test_saved_without_the_tag_when_mealie_refuses_it(self):
        self.start(DRY_RUN="false")
        self.add()
        self.ai.replies = [answer((1, 1, True))]
        with mock.patch("companion.parse_feature._own_tag", side_effect=ai_foods.HttpError("forbidden", "no")), self.assertLogs("companion.parse", "WARNING"):
            self.loop.cycle()
        self.assertEqual((self.line(), self.tags()), (("lavender", "dry, buds"), []))

    def test_the_commands(self):
        self.start()
        self.add()
        self.ai.replies = [answer((1, 1, True))] * 2
        out = io.StringIO()
        commands.dry_run(self.config, "cake", out)
        self.assertIn("food chosen by the AI", out.getvalue())
        self.assertEqual(self.line(), (None, LINE))
        commands.process(self.config, "cake", out, for_real=True)
        self.assertEqual(self.line(), ("lavender", "dry, buds"))
        self.assertIn(MARKERS["parse"], self.fake.recipes["cake"]["extras"])

    def test_older_recipes(self):
        for dry in ("true", "false"):
            self.fake.recipes.clear()
            self.start(DRY_RUN=dry, BACKFILL="false")
            self.add()
            client, user = MealieClient(self.fake.url, TOKEN), {"id": "x", "admin": True}
            item = {k: self.fake.recipes["cake"][k] for k in ("id", "name", "updatedAt")}
            self.ai.replies = [answer((1, 1, True))]
            chosen = older_page._foods_by_ai(self.config, client, item, Catalog(self.fake.foods, self.fake.units), user, lambda: NOW)
            self.assertEqual([c["food"] for c in chosen], ["lavender"])
            self.assertEqual(older_page._foods_by_ai(self.config, client, {**item, "updatedAt": "x"}, Catalog([], []), user, lambda: NOW), [])
        off = older_page.work_mark(self.config)
        save_changes(self.data, {"AI_FOODS": "false"})
        self.assertNotEqual(off, older_page.work_mark(load_saved(self.data)))
