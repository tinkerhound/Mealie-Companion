"""A word that is no food in Mealie waits for a person, and one answer finishes only the lines that have it (food_words.py, spelling.py)."""

import copy
import html
import io
import json
import re
import threading
import time
import unittest
from datetime import datetime, timedelta, timezone
from unittest import mock

from companion import ai_foods, commands, food_words, mealie_backup, spelling
from companion.catalog import Catalog
from companion.config import load_saved, save_changes
from companion.food_words import FoodWords, guess
from companion.known_foods import Food, FoodListStore, KnownFoods, built_in
from companion.loop import Companion
from companion.preview import PreviewStore
from companion.waiting import FOOD_WORD, count_waiting, list_waiting
from tests.fake_ai import FakeAI
from tests.test_loop import Recorder
from tests.test_web import NOW, WebTest

NAMES = [(n, f.name) for f in built_in() for n in f.names] + [("Oreo", "Oreo")]


class SpellingTests(unittest.TestCase):
    def test_what_is_close(self):
        for word, means in (("oerio", ["Oreo"]), ("cinamon", ["cinnamon"]), ("tomatos", ["tomato"]), ("brocolli", ["broccoli"]), ("Jalepeno", ["jalapeño"]), ("choclate", ["chocolate"]),
                            ("vanila extract", ["vanilla extract"]), ("beaf", ["beef"]), ("zorbles", []), ("xy", []), ("", []), ("fgi", [])):
            self.assertEqual(spelling.near(word, NAMES), means, word)

    def test_short_words_are_not_guessed_at(self):
        for word, name in (("ham", "jam"), ("lime", "lemon"), ("pea", "tea"), ("corn", "cork oil"), ("rice", "mice"), ("milk", "silk")):
            self.assertEqual(spelling.near(word, [(name, name)]), [], word)

    def test_another_consonant_makes_another_word(self):
        for word, name in (("bran", "bean"), ("cloves", "chives"), ("cord", "corn"), ("mild", "milk"), ("shallot", "scallop"), ("rapini", "rotini"), ("radish", "relish")):
            self.assertEqual(spelling.near(word, [(name, name)]), [], word)
        for word, name in (("bazil", "basil"), ("ginjer", "ginger"), ("suagr", "sugar"), ("tumeric", "turmeric"), ("samon", "salmon"), ("chixken", "chicken")):
            self.assertEqual(spelling.near(word, [(name, name)]), [name], word)

    def test_a_word_of_a_food_on_the_list_is_no_mistake(self):
        oreo = Catalog([{"id": "1", "name": "Oreo"}], [])
        for word in ("cloves", "pita", "bran", "caster", "damson", "mung", "harina", "palm"):
            self.assertEqual(guess(word, oreo, KnownFoods())[0], [], word)
        for word, means in (("tomatoe", "tomato"), ("potatoe", "potato"), ("parsely", "parsley"), ("oerio", "Oreo"), ("onoins", "onion"), ("black peper", "black pepper"), ("pork lion", "pork loin"),
                            ("feta", "feta cheese"), ("mozarella", "mozzarella cheese")):
            self.assertEqual(guess(word, oreo, KnownFoods()), ([means], "spelling"), word)
        self.assertEqual(guess("zorbel", oreo, KnownFoods([Food("zorble")])), (["zorble"], "spelling"))
        self.assertEqual(guess("zorbel", oreo, KnownFoods([Food("zorble"), Food("zorbel bread")])), ([], ""))  # his own list counts too

    def test_the_piece_of_the_line(self):
        self.assertEqual(spelling.piece("2 cups Choclate chips, chopped", ["chocolate chips"]), "Choclate chips")
        self.assertEqual(spelling.piece("1 cup rice", ["ice"]), "")
        self.assertEqual(spelling.piece("1 cup tomatto or tomatoo", ["tomato"]), "")  # which of the two?

    def test_a_food_goes_by_mealies_name_and_is_there_once(self):
        catalog = Catalog([{"id": "1", "name": "Beetroot"}], [])
        self.assertEqual(guess("beetrot", catalog, KnownFoods()), (["Beetroot"], "spelling"))
        self.assertEqual(guess("kale", catalog, KnownFoods()), ([], "list"))
        self.assertEqual(guess("mozarella", catalog, KnownFoods()), (["mozzarella cheese"], "spelling"))
        self.assertEqual(guess("beetrot", Catalog([], []), KnownFoods(blocked=["beet"])), ([], ""))


class WordsTest(WebTest):
    def setUp(self):
        super().setUp()
        ai_foods._silent.clear()
        self.ai = FakeAI()
        self.ai.__enter__()
        self.addCleanup(self.ai.__exit__)

    def start(self, **env):
        self.connected(**{"DRY_RUN": "false", "SETTLE_SECONDS": "0", "BACKFILL": "true", "CREATE_FOODS": "list", "FOOD_NAMES": "as_written", "MEASURE_LINES": "off", **env})
        self.fake.foods.clear(), self.fake.units.clear()
        self.fake.add_unit("cup", "cups")
        for name in ("Oreo", "milk", "flour"):
            self.fake.add_food(name)
        self.config = load_saved(self.data)
        self.loop = Companion(self.config, self.page._client(self.fake.url, self.config.token), notifier=Recorder(), now=lambda: NOW)
        return self.signed_in()

    def with_ai(self, **env):
        return self.start(**{"AI_FOODS": "true", "AI_BASE_URL": self.ai.url, "AI_MODEL": "fake-model", **env})

    def add(self, *lines, name="Cake", steps=("Mix.",)):
        return self.fake.add_recipe(name, list(lines), steps=list(steps))["slug"]

    def line(self, slug="cake", n=0):
        x = self.fake.recipes[slug]["recipeIngredient"][n]
        return x["quantity"], (x["unit"] or {}).get("name"), (x["food"] or {}).get("name"), x["note"]

    def parsed(self):
        return sum(r["path"] == "/api/parser/ingredients" and len(r["body"]["ingredients"]) > 0 and r["body"]["ingredients"] != ["2 cups flour"] for r in self.fake.requests)

    def words(self):
        return FoodWords(self.data).all()

    def known(self):
        return FoodListStore(self.data).load()

    def page_text(self, b, path="/waiting"):
        return html.unescape(b.get(path).text)

    def answer(self, b, do, key="oerio", **data):
        found = re.search(rf'name="id" value="{FOOD_WORD}:{key}"><input type="hidden" name="seen" value="([^"]+)"', b.get("/waiting").text)
        b.post("/waiting", {"id": f"{FOOD_WORD}:{key}", "seen": found[1] if found else "x", "do": do, **data})
        text = re.sub(r"<datalist.*?</datalist>|<head>.*?</head>|<nav.*?</nav>|<header.*?</header>", "", self.page_text(b), flags=re.S)
        return " ".join(re.sub(r"<[^>]+>", "", text).split())


class CardTests(WordsTest):
    def test_the_rest_is_done_and_the_word_waits(self):
        b = self.start()
        self.add("2 cups milk", "3 cups oerio")
        self.add("1 cup Oerio", name="Pie")
        self.loop.cycle()
        self.assertEqual([self.line(), self.line(n=1), self.line("pie")], [(2, "cup", "milk", ""), (3, "cup", None, "oerio"), (1, "cup", None, "Oerio")])
        self.assertEqual({k: (w["guesses"], w["by"], sorted(r["name"] for r in w["recipes"].values())) for k, w in self.words().items()}, {"oerio": (["Oreo"], "spelling", ["Cake", "Pie"])})
        page = self.page_text(b)
        for words in ("I can't find “oerio”", "Did you mean", ">Oreo</span>?", "“3 cups oerio”", "Yes, change it", "No, it is right: add this food", "Something else", "Keep as text", ">Cake</a>", ">Pie</a>"):
            self.assertIn(words, page)
        self.assertNotIn("Suggested by the AI", page)
        self.assertEqual((count_waiting(self.data), [i.kind for i in list_waiting(self.data)]), (1, [FOOD_WORD]))
        self.assertIn("1 food that was not found", self.page_text(b, "/"))
        out = io.StringIO()
        commands.waiting_cmd(self.config, out)
        self.assertIn("answer it on the page Waiting", out.getvalue())

    def test_no_guess_no_yes(self):
        b = self.start()
        self.add("3 cups zorbles")
        self.loop.cycle()
        page = self.page_text(b)
        self.assertIn("It is right: add this food", page)
        for words in ("Did you mean", "word-yes"):
            self.assertNotIn(words, page)
        self.assertIn("Choose one of the answers", self.answer(b, "word-yes:0", "zorble"))
        self.assertEqual(self.line()[2], None)

    def test_a_line_without_an_amount_waits_too(self):
        b = self.start()
        self.fake.parse_results["oerio crumbs for the top"] = {"confidence": {"average": 0.95, "food": 0.9}, "ingredient": {"quantity": 0, "unit": None, "food": {"name": "oerio"}, "note": "crumbs for the top"}}
        self.add("oerio crumbs for the top")
        self.loop.cycle()
        self.assertEqual(self.line(), (0, None, None, "oerio crumbs for the top"))
        self.answer(b, "word-yes:0")
        self.assertEqual(self.line(), (0, None, "Oreo", "crumbs for the top"))
        self.assertEqual(self.fake.recipes["cake"]["recipeIngredient"][0]["originalText"], "oerio crumbs for the top")

    def test_a_mistake_that_mealies_parser_looked_past(self):
        b = self.start(CREATE_FOODS="any")
        oreo = next(f for f in self.fake.foods if f["name"] == "Oreo")
        self.fake.parse_results["3 cups oreoo"] = {"confidence": {"average": 0.95, "food": 0.9}, "ingredient": {"quantity": 3, "unit": self.fake.units[0], "food": oreo, "note": ""}}
        self.add("3 cups oreoo")
        self.loop.cycle()
        self.assertEqual((self.line(), len(self.fake.foods)), ((3, "cup", None, "oreoo"), 3))  # and not made as a new food
        self.answer(b, "word-yes:0", "oreoo")
        self.assertEqual(self.line(), (3, "cup", "Oreo", ""))

    def test_nothing_waits_for_junk_blocked_or_damaged(self):
        self.start()
        FoodListStore(self.data).change(lambda d: d["blocked"].append("zorbles"))
        self.add("3 cups zorbles", "2 cups chopped")
        self.loop.cycle()
        self.assertEqual(self.words(), {})
        (self.data / "food-list.json").write_text("no")
        self.add("3 cups oerio", name="Pie")
        self.loop.cycle()
        self.assertEqual(self.words(), {})

    def test_needs_the_permission_and_the_token(self):
        self.start()
        self.add("3 cups oerio")
        self.loop.cycle()
        b = self.signed_in()
        self.assertEqual(b.raw_post("/waiting", {"id": f"{FOOD_WORD}:oerio", "seen": "x", "do": "word-yes:0"}).status_code, 400)
        robin = self.signed_in("robin")
        self.assertNotEqual(robin.get("/waiting").status_code, 200)
        self.assertEqual(self.line()[2], None)

    def test_the_usual_buttons_do_nothing_here(self):
        b = self.start()
        self.add("3 cups oerio")
        self.loop.cycle()
        for do in ("approve", "reject", "as-is"):
            self.answer(b, do)
            self.assertEqual((self.line()[2], len(self.words())), (None, 1), do)


class AnswerTests(WordsTest):
    def test_yes_finishes_every_line_with_the_word_and_is_learned(self):
        b = self.start()
        self.add("2 cups milk", "3 cups oerio")
        self.add("1 cup Oerio", "2 cups oerio", name="Pie")
        self.loop.cycle()
        before, parsed = copy.deepcopy(self.fake.recipes["cake"]), self.parsed()
        text = self.answer(b, "word-yes:0")
        self.assertIn("“oerio” is Oreo from now on.", text)
        self.assertIn("Done in: Cake, Pie.", text)
        self.assertEqual([self.line(n=1), self.line("pie"), self.line("pie", 1)], [(3, "cup", "Oreo", ""), (1, "cup", "Oreo", ""), (2, "cup", "Oreo", "")])
        after = self.fake.recipes["cake"]
        self.assertEqual(after["recipeIngredient"][0], before["recipeIngredient"][0])
        self.assertEqual(after["recipeIngredient"][1]["originalText"], "3 cups oerio")
        self.assertEqual({k: v for k, v in after.items() if k not in ("recipeIngredient", "updatedAt", "dateUpdated", "extras", "recipeInstructions")}, {k: v for k, v in before.items() if k not in ("recipeIngredient", "updatedAt", "dateUpdated", "extras", "recipeInstructions")})
        self.assertEqual((self.words(), len(self.fake.foods), self.known().word("oerio")["to"]), ({}, 3, "Oreo"))
        self.loop.cycle()
        self.assertEqual(self.parsed(), parsed)  # not parsed again
        self.add("4 cups oerio", name="Tart")
        self.loop.cycle()
        self.assertEqual((self.line("tart"), self.words()), ((4, "cup", "Oreo", ""), {}))
        self.assertIn("Learned word: “oerio” is Oreo", self.page_text(b, "/history"))

    def test_it_is_right_makes_the_food_and_puts_it_on_the_list(self):
        for mode in ("list", "off"):
            with self.subTest(mode):
                self.setUp()
                b = self.start(CREATE_FOODS=mode, FOOD_NAMES="title")
                self.add("3 cups zorbles")
                self.loop.cycle()
                self.assertIn("Zorbles is a new food in Mealie", self.answer(b, "word-add", "zorble"))
                self.assertEqual((self.line(), [f.name for f in self.known().foods]), ((3, "cup", "Zorbles", ""), ["Zorbles"]))
                self.add("1 cup zorbles", name="Pie")
                self.loop.cycle()
                self.assertEqual((self.line("pie"), len(self.fake.foods)), ((1, "cup", "Zorbles", ""), 4))
                self.assertIn("Made by Companion for", self.page_text(b, "/new-foods?since=2000-01-01"))

    def test_another_name_uses_mealies_food_or_the_lists_main_name(self):
        b = self.start()
        self.add("3 cups zorbles", "1 cup florps", "1 cup wibble")
        self.loop.cycle()
        self.assertIn("type the proper name first", self.answer(b, "word-other", "zorble", name="  "))
        self.answer(b, "word-other", "zorble", name=" MILK ")
        self.assertEqual((self.line(), len(self.fake.foods)), ((3, "cup", "milk", ""), 3))
        self.answer(b, "word-other", "florp", name="beetroot")
        self.assertEqual((self.line(n=1), [f.name for f in self.known().foods]), ((1, "cup", "beet", ""), []))
        self.assertIn("does not look like the name", self.answer(b, "word-other", "wibble", name="2 cups"))
        self.assertIn("can't be the name", self.answer(b, "word-other", "wibble", name="a=b"))
        FoodListStore(self.data).change(lambda d: d["blocked"].append("kale"))
        self.assertIn("you blocked", self.answer(b, "word-other", "wibble", name="kale"))
        self.assertEqual((self.line(n=2)[2], len(self.fake.foods)), (None, 4))
        self.add("5 cups beets", name="Soup")  # the plural goes along
        self.loop.cycle()
        self.assertEqual(self.line("soup")[2], "beet")

    def test_the_name_in_mealie_only_with_the_box(self):
        b = self.start()
        self.add("3 cups zorbles", "1 cup florps", "1 cup oerio")
        self.loop.cycle()
        milk = next(f for f in self.fake.foods if f["name"] == "milk")
        self.answer(b, "word-other", "florp", name="milk")
        self.answer(b, "word-yes:0", alias="yes")  # a mistake is no name
        self.assertEqual([f["aliases"] for f in self.fake.foods], [[], [], []])
        self.assertIn("“zorbles” is another name of milk in Mealie now", self.answer(b, "word-other", "zorble", name="milk", alias="yes"))
        self.assertEqual([a["name"] for a in next(f for f in self.fake.foods if f["id"] == milk["id"])["aliases"]], ["zorbles"])

    def test_keep_as_text_is_remembered(self):
        b = self.start()
        self.add("3 cups oerio")
        self.loop.cycle()
        writes = self.fake.count("PATCH")
        self.assertIn("“oerio” stays text", self.answer(b, "word-text"))
        self.add("1 cup oerio", name="Pie")
        self.loop.cycle()
        self.assertEqual((self.line("pie"), self.words(), self.fake.count("PATCH")), ((1, "cup", None, "oerio"), {}, writes + 1))

    def test_a_line_that_a_person_changed_is_left_alone(self):
        b = self.start()
        for n, name in enumerate(("Amount", "Note", "Food", "Gone", "Same")):
            self.add("2 cups milk", f"{n + 1} cups oerio", name=name)
        self.loop.cycle()
        change = {"amount": {"quantity": 9}, "note": {"note": "oerio, crushed"}, "food": {"food": self.fake.foods[1]}}
        for slug, what in change.items():
            self.fake.recipes[slug]["recipeIngredient"][1].update(what)
        del self.fake.recipes["gone"]["recipeIngredient"][1]
        for slug in (*change, "gone"):
            self.fake.recipes[slug]["updatedAt"] = self.fake.now()
        self.fake.recipes["same"]["recipeIngredient"].reverse()  # only at another place
        self.fake.recipes["same"]["updatedAt"] = self.fake.now()
        before = copy.deepcopy({k: self.fake.recipes[k] for k in (*change, "gone")})
        text = self.answer(b, "word-yes:0")
        self.assertIn("because someone changed that line in Mealie: Amount, Food, Gone, Note.", text)
        self.assertEqual({k: self.fake.recipes[k] for k in before}, before)
        self.assertEqual((self.line("same"), self.line("same", 1)), ((5, "cup", "Oreo", ""), (2, "cup", "milk", "")))
        self.assertEqual(self.words(), {})

    def test_not_what_the_page_showed(self):
        b = self.start()
        self.add("3 cups oerio")
        self.loop.cycle()
        seen = re.search(r'name="seen" value="([^"]+)"', b.get("/waiting").text)[1]
        self.add("1 cup oerio", name="Pie")
        self.loop.cycle()
        b.post("/waiting", {"id": f"{FOOD_WORD}:oerio", "seen": seen, "do": "word-yes:0"})
        self.assertIn("different now from what you saw", self.page_text(b))
        self.assertEqual((self.line()[2], self.known().words), (None, {}))

    def test_a_dry_run_only_says_it(self):
        for env in ({"DRY_RUN": "true"}, {"DRY_RUN_PARTS": "ingredients"}):
            with self.subTest(env):
                self.setUp()
                b = self.start(**env)
                self.add("3 cups oerio")
                self.loop.cycle()
                before = copy.deepcopy(self.fake.recipes["cake"])
                self.assertIn("I can't find “oerio”", self.page_text(b))
                self.assertIn("Dry run is on, so nothing was changed. This line would get the food Oreo in: Cake.", self.answer(b, "word-yes:0"))
                self.assertIn("oerio would be made as a new food in Mealie", self.answer(b, "word-add"))
                self.assertIn("would become another name of milk", self.answer(b, "word-other", name="milk", alias="yes"))
                self.assertIn("would stay text", self.answer(b, "word-text"))
                self.assertEqual((self.fake.recipes["cake"], len(self.fake.foods), self.known().words, len(self.words())), (before, 3, {}, 1))
                self.assertEqual([r["method"] for r in self.fake.requests if r["method"] in ("PATCH", "PUT")], [])

    def test_from_a_dry_run_to_real(self):
        b = self.start(DRY_RUN="true")
        self.add("3 cups oerio")
        self.loop.cycle()
        save_changes(self.data, {"DRY_RUN": "false"})
        self.answer(b, "word-yes:0")  # before the service did the recipe
        self.assertEqual((self.line(), self.words(), self.known().word("oerio")["to"]), ((0, None, None, "3 cups oerio"), {}, "Oreo"))
        self.config = load_saved(self.data)
        Companion(self.config, self.page._client(self.fake.url, self.config.token), notifier=Recorder(), now=lambda: NOW).cycle()
        self.assertEqual(self.line(), (3, "cup", "Oreo", ""))

    def test_leave_alone_stop_and_refused(self):
        b = self.start(LEAVE_ALONE_TAG="Hands off")
        self.add("3 cups oerio"), self.add("1 cup oerio", name="Pie")
        self.loop.cycle()
        self.fake.recipes["cake"]["tags"] = [self.fake.add_tag("Hands off")]
        text = self.answer(b, "word-yes:0")
        self.assertIn("Still waiting: Cake:", text)
        self.assertEqual((self.line()[2], self.line("pie")[2], [list(r["name"] for r in w["recipes"].values()) for w in self.words().values()]), (None, "Oreo", [["Cake"]]))
        self.fake.recipes["cake"]["tags"] = []
        from companion.state import stop_writes
        stop_writes(self.data, "a test", NOW)
        self.assertIn("Companion has stopped changing recipes", self.answer(b, "word-yes:0"))
        self.assertEqual(self.line()[2], None)

    def test_a_recipe_that_is_gone(self):
        b = self.start()
        self.add("3 cups oerio"), self.add("1 cup oerio", name="Pie")
        self.loop.cycle()
        del self.fake.recipes["cake"]
        self.assertIn("Done in: Pie.", self.answer(b, "word-yes:0"))
        self.assertEqual(self.words(), {})


    def test_nothing_is_learned_or_made_when_nothing_was_written(self):
        b = self.start(LEAVE_ALONE_TAG="Hands off")
        self.add("3 cups oerio", "2 cups zorbles")
        self.loop.cycle()
        self.fake.recipes["cake"]["tags"] = [self.fake.add_tag("Hands off")]
        text = self.answer(b, "word-add", "zorble")
        self.assertIn("No recipe was changed, so Companion did not learn what “zorbles” is.", text)
        self.assertIn("Still waiting: Cake:", text)
        self.fake.recipes["cake"]["tags"] = []
        for line in self.fake.recipes["cake"]["recipeIngredient"]:
            line["quantity"] = 9
        self.fake.recipes["cake"]["updatedAt"] = self.fake.now()
        self.assertIn("No recipe was changed", self.answer(b, "word-yes:0"))
        self.assertIn("No recipe was changed", self.answer(b, "word-add", "zorble"))
        self.assertEqual((self.known().words, self.known().foods, len(self.fake.foods), self.words()), ({}, (), 3, {}))


class ManyRecipesTests(WordsTest):
    def many(self, n=8):
        b = self.start()
        for i in range(n):
            self.add("3 cups oerio", name=f"R{i}")
        self.loop.cycle(), self.loop.cycle()
        self.assertEqual(len(self.words()["oerio"]["recipes"]), n)
        return b

    def ended(self):
        for _ in range(200):
            if not (job := self.page.jobs.of("all")).running:
                return job
            time.sleep(0.05)
        self.fail("it did not end")

    def done(self):
        return sum(r["recipeIngredient"][0]["food"] is not None for r in self.fake.recipes.values())

    def held(self, b, then):
        """Answers, and does ``then`` while the third recipe is at its turn."""
        there, go, n, write = threading.Event(), threading.Event(), [0], food_words._write

        def slow(*args, **more):
            n[0] += 1
            if n[0] == 3:
                there.set(), go.wait(10)
            return write(*args, **more)
        with mock.patch.object(food_words, "_write", slow):
            page = self.answer(b, "word-yes:0")
            self.assertTrue(there.wait(10))
            try:
                then()
            finally:
                go.set()
            return page, self.ended()

    def test_progress_and_the_outcome_once(self):
        b = self.many()
        _, job = self.held(b, lambda: self.assertIn("2 of 8 recipes done.", self.page_text(b)))
        self.assertEqual((job.error, job.done, job.total, self.done()), ("", 8, 8, 8))
        self.assertIn("“oerio” is Oreo from now on.", self.page_text(b))
        self.assertNotIn("“oerio” is Oreo from now on.", self.page_text(b))
        self.assertEqual({(x["recipeIngredient"][0]["quantity"], x["recipeIngredient"][0]["originalText"]) for x in self.fake.recipes.values()}, {(3, "3 cups oerio")})

    def test_stop_and_go_on(self):
        b = self.many()
        _, job = self.held(b, lambda: b.post("/waiting", {"do": "stop"}))
        self.assertEqual((self.done(), len(self.words()["oerio"]["recipes"])), (3, 5))
        self.assertIn("Stopped, as you asked. The other 5 recipes still wait.", job.result["lines"])
        self.page_text(b)
        self.answer(b, "word-yes:0")
        self.assertEqual((self.done(), self.words()), (8, {}))

    def test_a_dry_run_that_is_switched_on_meanwhile(self):
        _, job = self.held(self.many(), lambda: save_changes(self.data, {"DRY_RUN": "true"}))
        self.assertEqual(self.done(), 3)
        self.assertIn("The dry run is on", " ".join(job.result["lines"]))

    def test_an_old_page(self):
        b = self.many()
        b.post("/waiting", {"id": f"{FOOD_WORD}:oerio", "seen": "x", "do": "word-yes:0"})
        self.assertIn("different now from what you saw", self.ended().error)
        self.assertEqual((self.done(), self.known().words), (0, {}))


class EasyCopyTests(WordsTest):
    """The easy copy is made while the word still waits."""
    STEPS = ("Melt the butter in a pot. Stir in the sugar.", "Add the flour and the oerio and mix until smooth.", "Bake at 350°F for 30 minutes.")

    def cycles(self, n):
        for _ in range(n):
            self.at += timedelta(minutes=10)
            self.loop.cycle()

    def pair(self, line="3 cups oerio", make=True, **env):
        from tests.test_everything import Smart
        b = self.with_ai(EASY="true", EASY_FOR="new", MEASURE_LINES="amount", **env)
        self.at = NOW
        self.loop.now = lambda: self.at
        self.ai.replies = Smart(self.ai)
        self.fake.add_food("butter")
        self.cycles(1)
        self.add("1 cup butter", line, "2 cups flour", steps=self.STEPS)
        self.cycles(6)
        found = re.search(r'name="id" value="(easy:[^"]+)"><input type="hidden" name="seen" value="([^"]+)"', b.get("/waiting").text)
        self.assertTrue(found)
        if make:
            b.post("/waiting", {"id": found[1], "seen": found[2], "do": "approve"})
            self.cycles(3)
            self.copy = next(s for s in self.fake.recipes if s != "cake")
        return b

    def approve_change(self, b):
        found = re.search(r'name="id" value="(easy-sync:[^"]+)"><input type="hidden" name="seen" value="([^"]+)"', b.get("/waiting").text)
        self.assertTrue(found, "no change waits")
        way = re.search(r'name="on" value="([^"]+)"', b.get("/waiting?kind=easy-sync").text)
        b.post("/waiting", {"id": found[1], "seen": found[2], "do": "approve", **({"choose": "yes", "on": way[1]} if way else {})})

    def test_auto_writes_the_copy_and_undo_too(self):
        with mock.patch.object(mealie_backup, "fresh_backup_there", return_value=True):
            b = self.pair(EASY_SYNC="auto")
            before = {s: copy.deepcopy(self.fake.recipes[s]["recipeIngredient"]) for s in ("cake", self.copy)}
            asked, parsed = len(self.ai.requests), self.parsed()
            self.answer(b, "word-yes:0")
            self.cycles(4)
            self.assertEqual([self.line(s, 1) for s in ("cake", self.copy)], [(3, "cup", "Oreo", "(720 ml)")] * 2)
            self.assertEqual([x["originalText"] for x in self.fake.recipes[self.copy]["recipeIngredient"]], [x["originalText"] for x in before[self.copy]])
            self.assertEqual([self.line(self.copy, n) for n in (0, 2)], [self.line("cake", n) for n in (0, 2)])
            out = io.StringIO()
            self.assertEqual(commands.undo_cmd(self.config, "cake", False, out), 0, out.getvalue())
            self.cycles(4)
            self.assertEqual(self.fake.recipes["cake"]["recipeIngredient"], before["cake"])
            self.assertEqual(self.line(self.copy, 1), (3, "cup", None, "oerio (720 ml)"))
            self.assertEqual((len(self.ai.requests), self.parsed(), list(self.words())), (asked, parsed, ["oerio"]))

    def test_ask_asks(self):
        for line in ("3 cups oerio", "oerio crumbs for the top"):
            with self.subTest(line):
                self.setUp()
                self.fake.parse_results["oerio crumbs for the top"] = {"confidence": {"average": 0.95, "food": 0.9}, "ingredient": {"quantity": 0, "unit": None, "food": {"name": "oerio"}, "note": "crumbs for the top"}}
                b = self.pair(line, EASY_SYNC="ask")
                asked = len(self.ai.requests)
                self.answer(b, "word-yes:0")
                self.cycles(4)
                self.assertEqual((self.line(n=1)[2], self.line(self.copy, 1)[2]), ("Oreo", None))
                self.approve_change(b)
                self.assertEqual(self.line(self.copy, 1), self.line(n=1))
                self.cycles(3)
                self.assertNotIn("easy-sync:", b.get("/waiting").text)
                self.assertEqual(len(self.ai.requests), asked)

    def test_off_leaves_it(self):
        b = self.pair(EASY_SYNC="off")
        self.answer(b, "word-yes:0")
        self.cycles(4)
        self.assertEqual((self.line(n=1)[2], self.line(self.copy, 1)[2]), ("Oreo", None))

    def test_undo_does_not_ask_for_a_waiting_version_again(self):
        b = self.pair(make=False)
        self.answer(b, "word-yes:0")
        self.cycles(3)
        asked = len(self.ai.requests)
        self.assertEqual(commands.undo_cmd(self.config, "cake", False, io.StringIO()), 0)
        self.cycles(4)
        self.assertEqual((len(self.ai.requests), self.line(n=1)[2]), (asked, None))


class UndoTests(WordsTest):
    def test_the_first_write_takes_the_card_along(self):
        b = self.start(MEASURE_LINES="amount")
        self.add("2 cups milk", "3 cups oerio"), self.add("1 cup oerio", name="Pie")
        self.loop.cycle()
        before = self.words()
        self.assertEqual(commands.undo_cmd(self.config, "cake", False, io.StringIO()), 0)
        while self.line(n=1)[0]:  # the measurements were a change of their own
            self.assertEqual(commands.undo_cmd(self.config, "cake", False, io.StringIO()), 0)
        self.assertEqual([r["name"] for r in self.words()["oerio"]["recipes"].values()], ["Pie"])
        self.assertEqual(commands.undo_cmd(self.config, "cake", False, io.StringIO(), back=True), 0)
        self.assertEqual(self.words(), before)
        self.assertEqual(commands.undo_cmd(self.config, "cake", False, io.StringIO()), 0)
        while self.line("pie")[0]:
            self.assertEqual(commands.undo_cmd(self.config, "pie", False, io.StringIO()), 0)
        self.loop.cycle()
        self.assertEqual(self.words(), {})
        self.answer(b, "word-yes:0")
        self.assertEqual(self.known().words, {})

    def test_the_line_goes_back_and_the_word_is_forgotten(self):
        b = self.start()
        self.add("2 cups milk", "3 cups zorbles")
        self.loop.cycle()
        waiting, before = copy.deepcopy(self.fake.recipes["cake"]["recipeIngredient"]), self.words()
        self.answer(b, "word-add", "zorble")
        self.assertEqual(self.line(n=1)[2], "zorbles")
        out = io.StringIO()
        self.assertEqual(commands.undo_cmd(self.config, "cake", False, out), 0)
        self.assertIn("New foods stay in Mealie: zorbles", out.getvalue())
        self.assertIn("Companion forgot that “zorbles” is zorbles. The word waits for your answer again.", out.getvalue())
        self.assertEqual(self.fake.recipes["cake"]["recipeIngredient"], waiting)
        self.assertEqual((self.known().words, self.known().foods, self.words()), ({}, (), before))
        out = io.StringIO()
        self.assertEqual(commands.undo_cmd(self.config, "cake", False, out, back=True), 0)
        self.assertEqual((self.line(n=1)[2], self.words(), self.known().word("zorbles")["to"]), ("zorbles", {}, "zorbles"))
        parsed = self.parsed()
        self.loop.cycle()
        self.assertEqual(self.parsed(), parsed)

    def test_on_the_page(self):
        b = self.start()
        self.add("3 cups oerio")
        self.loop.cycle()
        self.answer(b, "word-yes:0")
        change = max((self.data / "snapshots").rglob("*-words*.json"))
        rid = self.fake.recipes["cake"]["id"]
        from companion.web import history_page
        done = history_page.undo_change(self.config, self.loop.client, f"{rid}/{change.name}")
        self.assertIn("Companion forgot that “oerio” is Oreo. The word waits for your answer again.", done["lines"])
        self.assertEqual((self.line()[2], len(self.words())), (None, 1))


class OnlyThatLineTests(WordsTest):
    def test_the_other_measurement_of_that_line(self):
        b = self.start(MEASURE_LINES="amount", MEASURE_GRAMS="true", MEASURE_NOTE="true")
        self.add("2 cups milk", "3 cups flouer")
        self.loop.cycle()
        first = self.line()
        self.assertEqual(self.line(n=1), (3, "cup", None, "flouer (720 ml)"))
        self.assertIn("flouer", self.fake.recipes["cake"]["notes"][0]["text"])
        self.answer(b, "word-yes:0", "flouer")
        self.assertEqual((self.line(), self.line(n=1)), (first, (3, "cup", "flour", "(720 ml / about 375 g)")))
        notes = [n["text"] for n in self.fake.recipes["cake"]["notes"]]
        self.assertEqual(len(notes), 1)
        self.assertIn("flour", notes[0])
        self.assertNotIn("flouer", notes[0])
        writes = self.fake.count("PATCH")
        self.loop.cycle(), self.loop.cycle()
        self.assertEqual(self.fake.count("PATCH"), writes)
        line = self.fake.recipes["cake"]["recipeIngredient"][1]  # the size is still known as Companion's own
        line["quantity"] = 1
        self.fake.recipes["cake"]["updatedAt"] = self.fake.now()
        self.loop.cycle(), self.loop.cycle()
        self.assertEqual(self.line(n=1), (1, "cup", "flour", "(240 ml / about 125 g)"))
        self.assertEqual(self.line(), first)

    def test_measurements_that_are_off_now_stay_as_they_are(self):
        b = self.start(MEASURE_LINES="amount")
        self.add("3 cups oerio")
        self.loop.cycle()
        save_changes(self.data, {"MEASURE_LINES": "off"})
        self.answer(b, "word-yes:0")
        self.assertEqual(self.line(), (3, "cup", "Oreo", "(720 ml)"))

    def test_a_substitute_goes_along(self):
        b = self.start()
        self.fake.parse_results["3 cups oerio or milk"] = {"confidence": {"average": 0.95, "food": 0.9}, "ingredient": {"quantity": 3, "unit": self.fake.units[0], "food": {"name": "oerio"}, "note": "or milk", "substitutions": [{"note": "or milk"}]}}
        slug = self.add("3 cups oerio or milk")
        self.fake.recipes[slug]["recipeIngredient"][0]["substitutions"] = []
        self.loop.cycle()
        self.answer(b, "word-yes:0")
        milk = next(f["id"] for f in self.fake.foods if f["name"] == "milk")
        self.assertEqual(self.line()[2], "Oreo")
        self.assertEqual([s["substituteFoodId"] for s in self.fake.recipes[slug]["recipeIngredient"][0]["substitutions"]], [milk])

    def test_no_question_to_the_ai_after_an_answer(self):
        """Steps, tags and all the rest are switched on: the answer starts none of it again."""
        b = self.with_ai(CLEANUP="true", AI_TAGS="true", STEP_NAMES="missing", EASY="true", EASY_FOR="new", MEASURE_LINES="amount")
        self.add("2 cups milk", "3 cups oerio", steps=("Mix the milk and the oerio in a bowl.", "Bake it for 20 minutes."))
        for _ in range(6):
            self.loop.cycle()
        asked, parsed = len(self.ai.requests), self.parsed()
        self.assertGreater(asked, 0)
        self.assertIn("“oerio” is Oreo", self.answer(b, "word-yes:0"))
        for _ in range(6):
            self.loop.cycle()
        self.assertEqual((self.line(n=1)[2], len(self.ai.requests), self.parsed()), ("Oreo", asked, parsed))


class AiTests(WordsTest):
    def said(self, *foods):
        self.ai.replies = [json.dumps({"food": x}) for x in foods]

    def test_asked_once_when_the_spelling_finds_nothing(self):
        b = self.with_ai()
        self.add("3 cups zorbles", "2 cups oerio")
        self.said("rutabaga")
        self.loop.cycle(), self.loop.cycle()
        self.assertEqual(len(self.ai.requests), 1)  # not about oerio
        page = self.page_text(b)
        self.assertIn("rutabaga</span>?", page)
        self.assertIn("Suggested by the AI", page)
        self.assertEqual((self.line()[2], self.known().words), (None, {}))  # nothing on a guess alone
        self.answer(b, "word-yes:0", "zorble")
        self.assertEqual((self.line()[2], len(self.ai.requests)), ("rutabaga", 1))

    def test_no_idea_and_nonsense_are_kept_too(self):
        for reply in ("", "2 cups", "zorbles", "a=b", "one two three four five six"):
            with self.subTest(reply):
                self.setUp()
                b = self.with_ai()
                self.add("3 cups zorbles")
                self.said(reply)
                self.loop.cycle(), self.loop.cycle()
                self.assertEqual((len(self.ai.requests), self.words()["zorble"]["guesses"], FoodWords(self.data).asked()), (1, [], {"zorble": ""}))
                self.assertNotIn("Did you mean", self.page_text(b))

    def test_not_asked_when_off_or_in_a_dry_run_that_says_so(self):
        for env in ({"AI_FOODS": "false"}, {"DRY_RUN": "true", "AI_DURING_DRY_RUN": "false"}):
            with self.subTest(env):
                self.setUp()
                self.with_ai(**env)
                self.add("3 cups zorbles")
                self.loop.cycle(), self.loop.cycle()
                self.assertEqual((self.ai.requests, len(self.words())), ([], 1))

    def test_a_silent_ai_is_asked_later(self):
        self.with_ai()
        self.add("3 cups zorbles")
        self.ai.down = True
        self.loop.cycle(), self.loop.cycle()
        self.assertEqual((FoodWords(self.data).asked(), len(self.ai.requests)), ({}, 1))
        self.ai.down = False
        ai_foods._silent.clear()
        self.said("rutabaga")
        self.loop.cycle()
        self.assertEqual(self.words()["zorble"]["guesses"], ["rutabaga"])


if __name__ == "__main__":
    unittest.main()
