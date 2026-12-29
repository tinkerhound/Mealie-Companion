"""Same recipes: which pairs are found, and the page. It never changes anything in Mealie."""

import html
import json
import os
import random
import re
import threading
import time
import unittest
from unittest import mock

from companion import same_recipes, server
from companion.people import APPROVE, NO_ACCESS, PERMISSIONS, SEE, person_mark
from companion.same_recipes import LIKELY, MOST, WEAK, compare, ingredients, name_words, page_key, pair_key
from companion.state import stop_writes
from companion.store import file_lock, write_json
from companion.web import same_page
from companion.writer import MARKERS
from tests.test_web import NOW, WebTest

PAGE = "/same-recipes"
PANCAKES = ["2 cups flour", "2 tablespoons sugar", "1 teaspoon salt", "3 eggs", "1 1/2 cups milk", "50 grams butter"]
OATS = ["1 banana", "1 cup rolled oats", "2 eggs", "1 pinch cinnamon"]


def put_away_at_once(*args, really=same_page.put_away):
    with mock.patch.object(same_page, "file_lock", lambda path, timeout: file_lock(path, timeout=0)):
        return really(*args)


def lines(*texts):
    return {"recipeIngredient": [{"note": t, "food": None, "quantity": 0} for t in texts]}


def foods(recipe):
    return ingredients(recipe)["foods"]


def item(name, texts=(), url="", rid=None):
    return {"id": rid or name, "name": name, "page": page_key({"orgURL": url}), **ingredients(texts if isinstance(texts, dict) else lines(*texts))}


def parsed(*parts):
    return {"recipeIngredient": [{"quantity": q, "unit": {"name": unit} if unit else None, "food": {"name": food}, "note": note} for q, unit, food, note in parts]}


def one_of(result):
    (pair,), _ = result
    return pair["a"], pair["b"]


def one(a, b):
    pairs, _ = compare([a, b])
    return pairs[0] if pairs else None


REFERENCE = 0.045  # seconds of processor time that ``reference`` takes on the Mac the limits are for, with nothing beside it


def reference():
    """How slow is this computer right now? The same kind of work as comparing recipes, and always as much."""
    a, b, began = {f"a{n}" for n in range(12)}, {f"a{n}" for n in range(6, 18)}, time.process_time()
    for _ in range(100_000):
        len(a & b) / len(a | b)
    return time.process_time() - began


def quick(test, seconds, work):
    """What ``work()`` gives, when it takes less than ``seconds`` of processor time. A busy computer needs more for the same work, so it gets as much
    more as ``reference`` needs, and two more tries: something else may have come in between. Work that really is too slow is so every time."""
    said = []
    for _ in range(3):
        before, began = reference(), time.process_time()
        out = work()
        took = time.process_time() - began
        limit = seconds * max(1, before / REFERENCE, reference() / REFERENCE)
        if took < limit:
            return out
        said.append(f"{took:.1f} s, and at most {limit:.1f} s")
    test.fail(f"too slow, three times: {'; '.join(said)}")


def split_in_two(text="Salt and pepper to taste", first="to taste", second="to taste", pepper="pepper", **more):
    """Pancakes in which Companion made two lines of "salt and pepper to taste"."""
    recipe = lines(*PANCAKES)
    recipe["recipeIngredient"] += [{"quantity": 0, "unit": None, "food": {"name": f}, "note": note, "originalText": text, **more} for f, note in (("salt", first), (pepper, second))]
    return recipe


class CompareTests(unittest.TestCase):
    def test_names(self):
        for a, b in (("The Best Easy Pancakes Recipe", "Pancake"), ("Pancakes (copy 2)", "Pancakes"), ("Pancakes - Copy", "pancakes"), ("Copy of Pancakes", "Pancakes"),
                     ("Crème Brûlée", "Creme Brulee"), ("Grandma's Pie", "Grandma’s pies"), ("Mac and Cheese", "Mac & Cheese"),
                     ("Mac &amp; Cheese", "Mac & Cheese"), ("PIZZA 🍕", "Pizza"), ("Soßenkuchen", "Sossenkuchen"), ("\u202eChili\u202c", "Chili"), ("Борщ", "БОРЩ")):
            self.assertEqual(name_words(a), name_words(b), a)
        for a, b in (("Chocolate Cake", "Carrot Cake"), ("Vegan Pancakes", "Pancakes"), ("Chicken Chili", "Chili Chicken"), ("Soup 1", "Soup 2"), ("Best Recipe", "Easy Recipe"),
                     ("दाल", "दिल"), ("ブタ", "フタ"), ("Soup (Vegan)", "Soup"), ("Pizza Dough (9)", "Pizza Dough (12)")):
            self.assertNotEqual(name_words(a), name_words(b), a)
        for none in ("!!!", "🍕", "", "\u200f"):
            self.assertEqual(name_words(none), (), none)
        self.assertIsNone(one(item("🍕"), item("🍔")))
        self.assertIsNone(one(item("红烧牛肉面条", PANCAKES), item("红烧羊肉面条", OATS)))
        quick(self, 2, lambda: compare([item(f"{'a' * 20000} {n}{' ' * 20000}x", rid=str(n)) for n in range(5)]))

    def test_a_number_behind_the_name_is_only_a_copy_when_the_name_without_it_is_there(self):
        nine, twelve, plain = item("Pizza Dough (9)"), item("Pizza Dough (12)"), item("Pizza dough")
        self.assertIsNone(one(nine, twelve))
        self.assertEqual(one_of(compare([plain, twelve])), ("Pizza dough", "Pizza Dough (12)"))
        self.assertEqual(len(compare([nine, twelve, plain])[0]), 3)

    def test_addresses(self):
        base = page_key({"orgURL": "https://www.example.com/pie/?utm_source=x&id=2#top"})
        self.assertEqual(base, page_key({"orgURL": "http://example.com/pie?id=2"}))
        self.assertNotEqual(base, page_key({"orgURL": "http://example.com/pie?id=3"}))
        self.assertEqual(base, page_key({"orgURL": "HTTPS://Example.com/pie/?id=2&fbclid=1&si=a#comments"}))
        for a, b in (("http://e.com/recipe.php?12", "http://e.com/recipe.php?13"), ("http://e.com/#/recipe/1", "http://e.com/#/recipe/2"), ("http://e.com:81/pie", "http://e.com:82/pie"),
                     ("http://e.com/Pie", "http://e.com/pie"), ("http://e.com/pie", "http://shop.e.com/pie")):
            self.assertNotEqual(page_key({"orgURL": a}), page_key({"orgURL": b}), a)
        self.assertEqual(page_key({"orgURL": "https://e.com/cr%C3%A8me"}), page_key({"orgURL": "https://e.com/crème"}))
        soup = page_key({"orgURL": "https://site.example.com/r/soup"})
        for same in ("https://m.site.example.com/r/soup", "https://amp.site.example.com/r/soup/", "https://site.example.com/r/soup/amp/", "https://site.example.com/r/soup/print",
                     "https://site.example.com/r/soup?print=true", "https://site.example.com/r/soup?amp", "site.example.com/r/soup", "www.site.example.com/r/soup?ref=home&si=Ab1"):
            self.assertEqual(page_key({"orgURL": same}), soup, same)
        for a, b in (("/view?ref=12", "/view?ref=13"), ("/pie?ref=12", "/pie?ref=13"), ("/view?si=12", "/view?si=13"), ("/recipe.php?ref=pie", "/recipe.php?ref=stew"), ("/?ref=pie", "/?ref=stew"),
                     ("/print/12", "/print/13"), ("/r?print=12", "/r?print=13"), ("/r?amp=1", "/r?amp=2"), ("/print", "/amp")):
            self.assertNotEqual(page_key({"orgURL": f"https://e.com{a}"}), page_key({"orgURL": f"https://e.com{b}"}), a)
        self.assertEqual(page_key({"orgURL": "https://m.co/pie"}), "m.co/pie?")
        for none in ("Mum's book, p.12/13", "and/or", "https://example.com/en/", "https://example.com/index.html?utm_source=x", "http://x:99999/pie", "", None, "Grandma's book", "https://example.com/", "http://[x"):
            self.assertEqual(page_key({"orgURL": none}), "", none)

    def test_text_and_parsed_lines_give_the_same(self):
        read = {"recipeIngredient": [{"quantity": 1.5, "unit": {"name": "cup"}, "food": {"name": "yellow onions"}, "note": "chopped"},
                                       {"quantity": None, "unit": None, "food": {"name": "salt"}, "note": ""}, {"title": "Sauce", "note": "", "food": None}]}
        self.assertEqual(foods(read), foods(lines("1 1/2 cups chopped yellow onion (about 2)", "salt, to taste")))
        self.assertEqual(foods(lines("1½ cups milk", "½ cup oil", "2,5 dl water", "1/0 cup rice", "3 cloves")),
                         {"milk": "1.50 cup", "oil": "0.50 cup", "dl water": "2.50", "ric": "1/0 cup", "clov": "3.00 clove"})
        # lines that are only text can have the quantity 1 in Mealie; the text says the amount
        self.assertEqual(foods({"recipeIngredient": [{"quantity": 1, "unit": None, "food": None, "note": "3 cups flour"}, {"quantity": 2, "unit": {"name": "Tbsp."}, "food": None, "note": "oil"}]}),
                         {"flour": "3.00 cup", "oil": "2.00 tbsp"})
        self.assertNotEqual(foods(lines("1 cup sugar")), foods(lines("1 tablespoon sugar")))
        for text, food, amount in (("1-1/2 cups flour", "flour", "1.50 cup"), ("2 and 1/2 cups milk", "milk", "2.50 cup"), ("1 / 2 cup milk", "milk", "0.50 cup"), ("2 T milk", "milk", "2.00 tbsp"),
                                   ("1 (28 oz) can beans", "bean", "1.00 can (28.00 oz)"), ("1 28-oz can beans", "bean", "1.00 can (28.00 oz)"), ("1 - 28 oz can beans", "bean", "1.00 can (28.00 oz)"),
                                   ("2 x 400 g tins beans", "bean", "2.00 can (400.00 g)"), ("2-3 cups milk", "milk", "2.00 cup"), ("1 cup (2 sticks) butter", "butter", "1.00 cup"),
                                   ("2 lb skinless, boneless chicken thighs", "chicken thigh", "2.00 lb"), ("4 lb lean, organic beef", "lean organic beef", "4.00 lb"),
                                   ("3 cloves, crushed", "clov", "3.00 clove"), ("1 tsp ground cloves", "ground clov", "1.00 tsp"), ("1 cup half-and-half", "half and half", "1.00 cup")):
            self.assertEqual(foods(lines(text)), {food: amount}, text)
        self.assertEqual(foods(lines("2 cups flour", "1/4 cup flour")), {"flour": "0.25 cup + 2.00 cup"})
        quick(self, 5, lambda: [foods(lines(text)) for text in ("(" * 100000, "1" + " " * 100000 + "x", "1 and 1/2 " * 10000)])

    def test_exactly_the_same_only_when_nothing_but_the_spelling_and_order_differs(self):
        rest = ["1 onion", "2 cups rice", "3 carrots", "1 tsp salt", "2 bay leaves"]
        for a, b in (("1-1/2 cups flour", "1½ cup flour"), ("2 and 1/2 cups milk", "2.5 cups milk"), ("1 T sugar", "1 tablespoon sugar"), ("2 x 400 g tins tomatoes", "2 × 400g cans tomatoes"),
                     ("Crème fraîche", "creme fraiche"), (".5 tsp cayenne", "1/2 tsp cayenne"), (",5 dl cream", "0.5 dl cream"), ("1 (.25 oz) packet yeast", "1 (0.25 oz) packet yeast"), ("1 can tomatoes,400 g", "1 can tomatoes, 400 g"),
                     ("1,000 g flour", "1000 g flour"), ("one egg", "1 egg"), ("a pinch of nutmeg", "1 pinch nutmeg")):
            got = one(item("Ann's dinner", [*rest, a]), item("Monday", [b, *rest]))
            self.assertEqual((got["level"], got["why"], got["copy"]), (LIKELY, "Exactly the same ingredients.", True), a)
        for text, part in (("1 cup butter, softened", (1, "cup", "butter", "softened")), ("1 (28 oz) can tomatoes", (1, "can", "tomatoes", "28 oz")), ("2 large eggs", (2, None, "eggs", "large")),
                           ("1/3 cup oil", (0.333, "cup", "oil", "")), ("2 lb boneless, skinless chicken breasts", (2, "pound", "chicken breast", "boneless, skinless"))):
            got = one(item("Monday", [*rest, text]), item("Ann's dinner", {"recipeIngredient": lines(*rest)["recipeIngredient"] + parsed(part)["recipeIngredient"]}))
            self.assertEqual((got["why"], got["copy"]), ("Exactly the same ingredients.", True), text)
        for a, b in (("1-1/2 cups flour", "1 cup flour"), ("1 (28 oz) can tomatoes", "1 (14 oz) can tomatoes"), ("2 x 400 g tins tomatoes", "2 x 800 g tins tomatoes"), ("1 T sugar", "1 t sugar"),
                     ("2 lb skinless, boneless chicken breasts", "2 lb skinless, boneless chicken thighs"), ("1 cup cheese, cheddar", "1 cup cheese, feta"), ("2-3 cloves garlic", "2 cloves garlic"),
                     ("1 cup chocolate milk", "1 cup milk chocolate"), ("1 cup oil or 2 cups lard", "1 cup lard or 2 cups oil"), ("1.000 g flour", "1 g flour"), ("two cups milk", "three cups milk"),
                     ("one 1/2-inch piece ginger", "1 1/2-inch piece ginger"), ("1 cup 2% milk", "1 cup 1% milk"), ("2 eggs", "2 eggs, separated"), ("1/0 cup oil", "0/1 cup oil"),
                     ("1 cup nuts (toasted), 1 cup figs", "1 cup nuts, 1 cup figs (toasted)"), ("1 cup flour + 2 tbsp", "1 cup flour - 2 tbsp"), ("5 dates", "5 dates (2 eggs)"),
                     (".5 tsp cayenne", "5 tsp cayenne"), ("1 (.25 oz) packet yeast", "1 (25 oz) packet yeast"), (",5 dl cream", "5 dl cream"), ("approx.5 tsp cayenne", "approx 5 tsp cayenne"), ("1-.5 cup oil", "1-5 cup oil")):
            got = one(item("Stew", [*rest, a]), item("Stew (1)", [*rest, b])) or one(item("Stew", [*rest, a]), item("Stew", [*rest, b], rid="b"))
            self.assertNotIn("xactly", got["why"], a)
            self.assertFalse(got["copy"], a)
        twice = ["2 cups flour", "1 cup sugar", "1 egg", "1 cup milk", "1/2 cup butter"]
        self.assertIsNone(one(item("Coffee Cake", [*twice, "1/4 cup flour", "1/4 cup sugar"]), item("Snack Cake", [*twice, "1 1/2 cups flour", "1 cup sugar"])))
        cans = ["1 onion", "2 cloves garlic", "1 tsp basil"]
        self.assertIsNone(one(item("Red Sauce", ["1 (28 oz) can tomatoes", "1 (6 oz) can tomato paste", *cans]), item("Marinara", ["1 (14 oz) can tomatoes", "1 (12 oz) can tomato paste", *cans])))

    def test_another_food_is_less_likely_and_named(self):
        rest = ["1 onion", "2 cloves garlic", "1 egg", "1 cup breadcrumbs", "1/2 cup ketchup", "1 tsp salt", "1/2 tsp pepper", "1 tbsp worcestershire"]
        beef, turkey = ["2 lb ground beef", *rest], ["2 lb ground turkey", *rest]
        for a, b, level, why in (
                (item("Mum's Meatloaf", beef), item("Turkey Loaf", turkey), WEAK, "Almost the same ingredients; only here: ground beef / ground turkey."),
                (item("Meatloaf", beef, "https://e.com/x"), item("Turkey Loaf", turkey, "https://e.com/x"), LIKELY,
                 "The same web address and almost the same ingredients; only here: ground beef / ground turkey."),
                (item("Meatloaf", beef), item("Dinner", rest), WEAK, "Almost the same ingredients; only in the first: ground beef."),
                (item("Meatloaf", beef[1:]), item("Dinner", turkey), WEAK, "Almost the same ingredients; only in the second: ground turkey."),
                (item("Meatloaf", beef), item("Dinner", ["3 lb ground beef", *rest]), LIKELY, "Almost the same ingredients and amounts."),
                (item("Bowl", ["1 can beans, black", *rest]), item("Dinner", ["1 can beans, kidney", *rest]), WEAK, "Almost the same ingredients; only here: beans (black) / beans (kidney)."),
                (item("Punch", ["1 cup rum, dark", *rest]), item("Dinner", ["1 cup rum, light", *rest]), WEAK, "Almost the same ingredients; only here: rum (dark) / rum (light)."),
                (item("Bowl", ["3 carrots, sliced", *rest]), item("Dinner", ["3 carrots, cut into chunks", *rest]), LIKELY, "Almost the same ingredients and amounts."),
                (item("Stew", ["1 fig", "1 lime", "1 plum", "1 kale", "1 leek", *rest]), item("Stew", ["1 rye", *rest], rid="b"), WEAK,
                 "The same name and similar ingredients; only here: fig, lime, plum and 2 more / rye.")):
            got = one(a, b)
            self.assertEqual((got["level"], got["why"], got["copy"]), (level, why, False))

    def test_the_same_name_with_a_line_more_or_less_is_likely(self):
        rest = ["1 onion", "2 cloves garlic", "1 egg", "1 cup breadcrumbs", "1/2 cup ketchup", "1 tsp salt", "1/2 tsp pepper"]
        beef, turkey = ["2 lb ground beef", *rest], ["2 lb ground turkey", *rest]
        for a, b, level, end in ((beef, [*beef, "1 tbsp parsley"], LIKELY, "; only in the second: parsley."), ([*beef, "1 tbsp parsley"], beef, LIKELY, "; only in the first: parsley."),
                                 (beef, turkey, WEAK, "; only here: ground beef / ground turkey."), ([*beef, "1 can beans, black"], [*beef, "1 can beans, kidney"], WEAK, "beans (black) / beans (kidney).")):
            got = one(item("Meatloaf", a, rid="a"), item("Meatloaf", b, rid="b"))
            self.assertEqual((got["level"], got["copy"]), (level, False), end)
            self.assertTrue(got["why"].startswith("The same name and ") and got["why"].endswith(end), got["why"])
        other = [*rest[:3], "2 cups breadcrumbs", "1 cup ketchup", "2 tsp salt", "1 tsp pepper"]  # by two authors, and a line more
        self.assertEqual(one(item("Meatloaf", rest, "https://a.com/p"), item("Meatloaf", [*other, "1 tbsp parsley"], "https://b.com/p"))["level"], WEAK)

    def test_likely_pairs(self):
        same_page_ = "https://example.com/p"
        for a, b, why, copy in (
                (item("Pancakes", PANCAKES), item("Pancakes (1)", PANCAKES), "The same name and exactly the same ingredients.", True),
                (item("Pancakes", PANCAKES), item("Best Pancakes", [*PANCAKES[:3], "1 egg", "2 cups milk", "1 cup butter"]), "The same name and similar ingredients.", False),
                (item("Pancakes", PANCAKES, same_page_), item("Sunday Breakfast", PANCAKES, same_page_), "The same web address and exactly the same ingredients.", True),
                (item("Pancakes", PANCAKES), item("Sunday Breakfast", [*PANCAKES[:-1], "60 grams butter"]), "Almost the same ingredients and amounts.", False),
                (item("Spaghetti Carbonara", PANCAKES), item("Spagetti Carbonara", PANCAKES), "Nearly the same name and exactly the same ingredients.", True),
                (item("Pie", url=same_page_), item("Tart", url=same_page_), "The same web address, but the ingredients could not be compared.", False)):
            got = one(a, b)
            self.assertEqual((got["level"], got["why"], got["copy"]), (LIKELY, why, copy), b["name"])

    def test_weak_pairs(self):
        got = one(item("Pancakes", PANCAKES, rid="a"), item("Pancakes", OATS, rid="b"))
        self.assertEqual((got["level"], got["copy"]), (WEAK, False))
        self.assertIn("but other ingredients", got["why"])
        self.assertEqual(one(item("Pancakes"), item("Easy Pancakes"))["level"], WEAK)
        mine, other = item("Pancakes", PANCAKES, "https://a.com/p"), [*PANCAKES[:3], "1 egg", "2 cups milk", "1 cup butter"]
        got = one(mine, item("Best Pancakes", other, "https://b.com/p"))  # by two authors
        self.assertEqual((got["level"], got["why"]), (WEAK, "The same name and similar ingredients, but from two web pages, so these may be two recipes for the same dish."))
        self.assertEqual(one(mine, item("Best Pancakes", PANCAKES, "https://b.com/p"))["level"], LIKELY)
        self.assertEqual(one(mine, item("Best Pancakes", other))["level"], LIKELY)
        self.assertEqual(one(item("Soup", PANCAKES, "https://e.com/x"), item("Salad", OATS, "https://e.com/x"))["level"], WEAK)

    def test_no_pairs(self):
        other_amounts = ["1 cup flour", "1 tablespoon sugar", "2 teaspoons salt", "1 egg", "3 cups milk", "100 grams butter"]
        for a, b in ((item("Chocolate Cake", [*PANCAKES, "1 cup cocoa"]), item("Carrot Cake", [*other_amounts, "3 carrots"])),
                     (item("Pancakes", PANCAKES), item("Waffles", other_amounts)),
                     (item("Toast", ["1 slice bread", "1 teaspoon butter"]), item("Bread and Butter", ["1 slice bread", "1 teaspoon butter"])),
                     (item("A dish", ["flour", "sugar", "salt", "eggs", "milk", "butter"]), item("Other one", ["flour", "sugar", "salt", "eggs", "milk", "butter"])),
                     (item("Beef Stew"), item("Beet Stew")), (item("Noodle Salad", PANCAKES), item("Noodles Salat", OATS)), (item("!!!"), item("???"))):
            self.assertIsNone(one(a, b), a["name"])

    def test_an_address_that_many_have_says_nothing(self):
        self.assertEqual(compare([item(name, url="https://e.com/book") for name in ("Soup", "Salad", "Bread", "Stew", "Pudding")])[0], [])
        many = [item(f"Dish {n}", url="https://e.com/book") for n in range(100)]
        self.assertEqual(compare(many), ([], []))  # and the page does not say there are more
        self.assertEqual(one_of(compare([*many, item("Dish 7", url="https://e.com/book", rid="again")])), ("Dish 7", "again"))

    def test_5000_recipes_and_every_close_list_is_found(self):
        rnd = random.Random(1)
        pantry = [f"{a}{b}" for a in ("red", "blue", "old", "wild", "sea", "sun", "ice", "oak") for b in ("nut", "bean", "root", "leaf", "corn", "fig", "plum", "rye", "kale", "mint")]
        items = [item(f"Dish {chr(97 + i % 26)}{i}", [f"{rnd.randint(1, 9)} cups {f}" for f in rnd.sample(pantry, rnd.randint(5, 14))]) for i in range(4900)]
        items += [{**x, "id": f"again {n}", "name": f"Else {n}", "foods": dict(list(x["foods"].items())[:-1]) if len(x["foods"]) > 5 else x["foods"]} for n, x in enumerate(items[:100])]
        with mock.patch.object(same_recipes, "_alike", wraps=same_recipes._alike) as looked:
            compare(items)
        self.assertLess(looked.call_count, 1_000_000)  # of the 12.5 million pairs there are
        pairs, more = quick(self, 10, lambda: compare(items))
        self.assertEqual(more, [])
        self.assertLessEqual({pair_key(items[n]["id"], f"again {n}") for n in range(100)}, {pair_key(x["a"], x["b"]) for x in pairs})
        self.assertLess(len(pairs), 110)

    def test_salt_and_pepper_as_two_lines_is_the_same_recipe(self):
        whole, split = item("Pancakes", [*PANCAKES, "Salt and pepper to taste"]), item("Breakfast", split_in_two())
        for a, b in ((whole, split), (split, whole), (split, item("Second", split_in_two()))):
            got = one(a, b)
            self.assertEqual((got["level"], got["copy"], got["why"]), (LIKELY, True, "Exactly the same ingredients."))
        typed = item("Third", [*PANCAKES, "salt, to taste", "pepper, to taste"])  # two lines from the start
        self.assertEqual(one(typed, split)["why"], "Exactly the same ingredients.")
        said = {(x["a"], x["b"]): x["why"] for x in compare([whole, split, typed])[0]}
        self.assertEqual([said["Pancakes", "Breakfast"], said["Breakfast", "Third"]], ["Exactly the same ingredients."] * 2)

    def test_black_pepper_for_the_pepper_next_to_salt(self):
        for text, note in (("Salt and pepper to taste", "to taste"), ("Salt and pepper", ""), ("Salt and black pepper to taste", "to taste")):
            whole, split = item("Pancakes", [*PANCAKES, text]), item("Breakfast", split_in_two(text, note, note, "black pepper"))
            self.assertEqual(one(whole, split)["why"], "Exactly the same ingredients.", text)
        for pepper, text in (("white pepper", "Salt and pepper to taste"), ("black pepper", "Salt and white pepper to taste"), ("black bean", "Salt and bean to taste"), ("black pepper", "Parsley and pepper to taste")):
            self.assertNotIn("joined", ingredients(split_in_two(text, pepper=pepper)), text)

    def test_salt_and_pepper_that_does_not_say_the_same(self):
        whole = item("Pancakes", [*PANCAKES, "Salt and pepper to taste"])
        for name, other in (("a note was changed", split_in_two(second="white, to taste")), ("a word is gone", split_in_two(first="", second="")), ("an amount", split_in_two(quantity=1)),
                            ("a unit", split_in_two(unit={"name": "pinch"})), ("a title between them", split_in_two(title="Sauce"))):
            with self.subTest(name):
                self.assertNotIn("joined", ingredients(other))
                self.assertFalse((one(whole, item("Breakfast", other)) or {}).get("copy"))
        kosher = item("Breakfast", split_in_two("Kosher salt and pepper", "Kosher", ""))
        self.assertIn("joined", kosher)
        self.assertFalse((one(whole, kosher) or {}).get("copy"))
        less = split_in_two()
        less["recipeIngredient"][0] = {**less["recipeIngredient"][0], "note": "9 cups flour"}  # another amount somewhere else
        got = one(whole, item("Breakfast", less))
        self.assertFalse((got or {}).get("copy"))

    def test_too_many_pairs(self):
        items = [item("Pancakes", PANCAKES, rid=f"{n:04}") for n in range(2000)]
        pairs, more = quick(self, 10, lambda: compare(items))
        self.assertEqual((len(pairs), more), (MOST, [LIKELY, "name"]))
        put_away = {pair_key(x["a"], x["b"]) for x in pairs}
        pairs, _ = compare(items, put_away)  # these make room for others
        self.assertEqual(len([x for x in pairs if pair_key(x["a"], x["b"]) not in put_away]), MOST)


    def test_the_same_foods_everywhere_and_stop(self):
        """The slowest there is: every recipe has to be compared with every other one."""
        items = [item(f"Dish {n}", [f"{1 if k < 7 else n + 2} cups f{chr(97 + k)}x" for k in range(12)]) for n in range(3000)]
        self.assertEqual(quick(self, 25, lambda: compare(items)), ([], []))  # about 9 on a Mac with some other work

        class Enough(Exception):
            pass

        def stopped():
            calls = []

            def each():
                calls.append(1)
                if len(calls) > 7000:
                    raise Enough
            with self.assertRaises(Enough):
                compare(items, each=each)
        quick(self, 10, stopped)


class PageTests(WebTest):
    def start(self, **env):
        self.connected(**env)
        return self.signed_in()

    def recipe(self, name, texts=PANCAKES, **more):
        made = self.fake.add_recipe(name, texts)
        live = self.fake.recipes[made["slug"]]
        live.update(more)
        return live

    def finish(self):
        for _ in range(1500):
            if not self.page.jobs.busy():
                return
            time.sleep(0.02)
        self.fail("the job did not end")

    def text(self, b, path=PAGE):
        r = b.get(path)
        self.assertEqual(r.status_code, 200)
        return html.unescape(r.text)

    def look(self, b):
        self.assertEqual(b.post(PAGE, {"do": "look"}).status_code, 303)
        self.finish()
        return self.text(b)

    def pairs(self, page):
        return [tuple(re.findall(r'rel="noopener noreferrer">([^<]*)</a></bdi>', row)) for row in page.split('<div class="card list">')[-1].split("</form>") if 'name="pair"' in row]

    def test_it_lists_pairs_and_changes_nothing(self):
        b = self.start(DRY_RUN="true")
        self.recipe("Pancakes", orgURL="https://www.example.com/pancakes")
        self.recipe("Pancakes (1)")
        self.recipe("Pancake", OATS)
        self.recipe("Tomato Soup", ["2 tomatoes", "1 onion"])
        before = json.dumps(self.fake.recipes)
        self.assertIn(f'href="{PAGE}"', b.get("/").text)
        self.assertIn(f'href="{PAGE}"', b.get("/whats-missing").text)
        self.fake.requests.clear()
        self.assertIn("Nobody looked yet", self.text(b))
        self.assertFalse([r for r in self.fake.requests if r["path"].startswith("/api/recipes")])
        stop_writes(self.data, "test", NOW)
        page = self.look(b)
        self.assertEqual(self.pairs(page), [("Pancakes", "Pancakes (1)")])
        self.assertIn("One looks like a copy of the other.", page)
        self.assertIn("4 recipes compared: 1 pair is likely the same", page)
        self.assertIn(f'href="{self.fake.url}/g/home/r/pancakes" target="_blank"', page)
        self.assertRegex(page, r"added 1\d Dec 2026, example\.com")
        weak = self.text(b, f"{PAGE}?kind=weak")
        self.assertEqual(len(self.pairs(weak)), 2)
        self.assertNotIn("copy of the other", weak)
        self.assertEqual(len(self.pairs(self.text(b, f"{PAGE}?kind=nonsense"))), 1)
        self.assertEqual(json.dumps(self.fake.recipes), before)
        self.assertEqual({r["method"] for r in self.fake.requests}, {"GET"})

    def test_a_second_look_only_reads_what_changed(self):
        b = self.start()
        made = [self.recipe(n) for n in ("Pancakes", "Pancakes (1)", "Else")]
        self.look(b)
        self.fake.requests.clear()
        made[1].update(name="Soup", recipeIngredient=[], updatedAt=self.fake.now())
        del self.fake.recipes["else"]
        self.assertEqual(self.pairs(self.look(b)), [])
        self.assertEqual(sum(r["path"].startswith("/api/recipes/") for r in self.fake.requests), 1)

    def test_a_food_that_was_merged_or_renamed_is_seen(self):
        """Mealie may not give the recipes a new time for that."""
        b = self.start()
        peas, pea, salt = (self.fake.add_food(n) for n in ("chick pea", "garbanzo", "salt"))

        def line(food):
            return {"quantity": 2, "unit": None, "food": food, "note": "", "display": food["name"], "referenceId": food["id"], "title": None, "originalText": None}
        first, second = self.recipe("Hummus"), self.recipe("Hummus (1)")
        first["recipeIngredient"], second["recipeIngredient"] = [line(peas), line(salt)], [line(pea), line(salt)]
        self.recipe("Tomato Soup", ["2 tomatoes", "1 onion"])
        self.assertEqual(self.pairs(self.look(b)), [])
        self.fake.really_merge(pea, peas)
        self.fake.requests.clear()
        page = self.look(b)
        self.assertEqual(self.pairs(page), [("Hummus", "Hummus (1)")])
        self.assertEqual([r["path"] for r in self.fake.requests if r["path"].startswith("/api/recipes/")], [f"/api/recipes/{second['id']}"])
        salt["name"] = "sea salt"
        for r in (first, second):
            r["recipeIngredient"][1]["food"] = salt
        self.fake.requests.clear()
        self.look(b)
        self.assertEqual(sum(r["path"].startswith("/api/recipes/") for r in self.fake.requests), 2)
        self.fake.requests.clear()
        self.look(b)
        self.assertEqual(sum(r["path"].startswith("/api/recipes/") for r in self.fake.requests), 0)

    def test_easy_copies_are_left_out_and_a_duplicate_is_not(self):
        b = self.start(LEAVE_ALONE_TAG="Hands off")
        first = self.recipe("Stew", tags=[self.fake.add_tag("Hands off")])
        self.recipe("Stew (Easy to follow)", extras={MARKERS["easy"]: first["id"]})
        paired = self.recipe("Stew easy")
        write_json(self.data / "easy-pairs.json", {first["id"]: {"copyId": paired["id"]}})
        self.assertEqual(self.pairs(self.look(b)), [])
        again = self.fake._duplicate(first, {})
        page = self.look(b)
        self.assertEqual(self.pairs(page), [("Stew", "Stew")])
        self.assertIn(f'/r/{again["slug"]}"', page)
        self.assertIn("One looks like a copy of the other.", page)

    def test_not_the_same_and_back(self):
        b = self.start(DRY_RUN="true")
        x, y = self.recipe("Pancakes"), self.recipe("Pancakes (1)")
        self.look(b)
        pair = pair_key(x["id"], y["id"])
        before = json.dumps(self.fake.recipes)
        r = b.post(PAGE, {"do": "hide", "pair": pair})
        self.assertEqual((r.status_code, r.headers["Location"]), (303, PAGE))
        page = self.text(b)
        self.assertIn("Pancakes and Pancakes (1) are not listed as the same any more.", page)
        self.assertEqual(self.pairs(page), [])
        self.assertEqual(self.pairs(self.look(b)), [])  # it holds
        self.assertEqual(len(self.pairs(self.text(b, f"{PAGE}?kind=away"))), 1)
        b.post(PAGE, {"do": "show", "pair": pair, "kind": "away"})
        self.assertEqual(len(self.pairs(self.text(b))), 1)
        b.post(PAGE, {"do": "hide", "pair": "x|y"})
        self.assertIn("Nothing was done", self.text(b))
        self.assertEqual(same_page.away(self.data), {})
        self.assertEqual(json.dumps(self.fake.recipes), before)
        with file_lock(self.data / same_page.AWAY_FILE), mock.patch.object(same_page, "put_away", put_away_at_once):
            answer = []
            t = threading.Thread(target=lambda: answer.append(b.post(PAGE, {"do": "hide", "pair": pair}).status_code))
            t.start(), t.join()
        self.assertEqual(answer, [303])
        self.assertIn("Companion was busy, so nothing was saved.", self.text(b))

    def test_put_away_again_after_a_new_look_a_restart_and_an_edit(self):
        b = self.start()
        x, y = self.recipe("Pancakes"), self.recipe("Pancakes (1)")
        self.look(b)
        b.post(PAGE, {"do": "hide", "pair": pair_key(x["id"], y["id"])})
        (self.data / same_page.FILE).unlink()
        x.update(name="Pancake Recipe", updatedAt=self.fake.now())
        page = self.look(b)
        self.assertEqual(self.pairs(page), [])
        self.assertEqual(self.pairs(self.text(b, f"{PAGE}?kind=away")), [("Pancake Recipe", "Pancakes (1)")])
        write_json(self.data / same_page.AWAY_FILE, {"pairs": [{"kind": "food"}]})  # damaged: put aside, and the page still works
        self.assertEqual(len(self.pairs(self.text(b))), 1)
        self.assertTrue((self.data / f"{same_page.AWAY_FILE}.damaged").exists())

    def test_odd_names(self):
        b = self.start()
        for n, name in enumerate(('<script>alert(1)</script> "x"', '<script>alert(1)</script> "x" (1)', "\u202eعجة\u202c", "\u202eعجة\u202c (1)", "W" * 400, "W" * 400 + " copy")):
            self.recipe(name, slug=f"odd-{n}")
        self.look(b)
        raw = b.get(PAGE).text
        self.assertNotIn("<script>alert", raw)
        self.assertEqual(raw.count('name="pair"'), 15)  # all have the same ingredients
        self.assertIn("<bdi", raw)

    def test_mealie_away_or_without_access_in_the_middle(self):
        b = self.start()
        self.recipe("Pancakes"), self.recipe("Pancakes (1)")
        self.assertEqual(len(self.pairs(self.look(b))), 1)
        for n, fault in enumerate((401, "drop")):
            first, second = self.recipe(f"New {n}"), self.recipe(f"Newer {n}")
            self.fake.fail_next("GET", f"/api/recipes/{second['id']}", fault, times=9)
            page = self.look(b)
            self.assertIn("Below is what the last look found.", page)
            self.assertEqual(self.pairs(page), [("Pancakes", "Pancakes (1)")])
            self.assertIn(first["id"], same_page.load(self.data)["read"])  # what was read counts for the next time
            self.fake.faults.clear()

    def test_deleted_in_the_middle_and_another_mealie_in_the_middle(self):
        b = self.start()
        self.recipe("Pancakes")
        gone = self.recipe("Pancakes (1)")
        self.fake.fail_next("GET", f"/api/recipes/{gone['id']}", 404, times=9)
        page = self.look(b)
        self.assertEqual(self.pairs(page), [])
        self.assertNotIn("could not read", page)
        self.fake.faults.clear()
        with mock.patch.object(server, "fresh_mark", side_effect=["a", "b", "b"]):
            self.assertIn("connected to another Mealie in the meantime", self.look(b))
        self.assertNotIn(gone["id"], same_page.load(self.data)["read"])

    def test_two_people_at_once(self):
        b, other = self.start(), self.signed_in()
        self.recipe("Pancakes")
        self.fake.fail_next("GET", "/api/recipes/", ("delay", 0.5), times=1)
        b.post(PAGE, {"do": "look"})
        other.post(PAGE, {"do": "look"})
        self.assertIn("busy", self.text(other).lower())
        self.finish()
        self.assertIn("1 recipe compared", self.text(b))

    def test_who_may_and_the_token(self):
        self.start()
        robin = next(p["user"]["id"] for p in self.fake.people if p["user"]["username"] == "robin")
        b = self.signed_in("robin")
        self.page.people.save_person(robin, NO_ACCESS, {k: k in (SEE, APPROVE) for k in PERMISSIONS}, person_mark(self.page.people.load(), robin))
        self.assertEqual(b.get(PAGE).status_code, 403)
        for do in ("look", "hide"):
            self.assertEqual(b.post(PAGE, {"do": do}, page="/").status_code, 403)
            self.assertEqual(self.signed_in().raw_post(PAGE, {"do": do}).status_code, 400)  # no token
        self.assertNotIn(PAGE, b.get("/").text)
        self.assertIsNone(self.page.jobs.of(same_page.JOB))

    def test_stop_and_trouble(self):
        b = self.start()
        for n in range(4):
            self.recipe(f"Dish {n}")
        self.fake.fail_next("GET", "/api/recipes/", ("delay", 0.3), times=4)
        b.post(PAGE, {"do": "look"})
        b.post(PAGE, {"do": "stop"})
        self.finish()
        self.assertIn("Stopped, as you asked", self.text(b))
        self.assertIn("Nobody looked yet", self.text(b))
        self.fake.faults.clear()
        with mock.patch.object(same_page, "compare", side_effect=lambda items, hidden, each: (self.page.stop_same_recipes(), each())):  # while comparing
            self.assertIn("Stopped, as you asked", self.look(b))
        self.assertIn("Nobody looked yet", self.text(b))
        self.recipe("Pancakes (1)")
        self.fake.fail_next("GET", f"/api/recipes/{self.recipe('Pancakes')['id']}", 500, times=9)
        page = self.look(b)
        self.assertIn("could not read 1 recipe", page)
        self.assertIn("the ingredients could not be compared", self.text(b, f"{PAGE}?kind=weak"))

    def test_another_mealie_and_a_damaged_file(self):
        b = self.start()
        self.recipe("Pancakes"), self.recipe("Pancakes (1)")
        self.look(b)
        self.assertLessEqual({same_page.FILE, same_page.AWAY_FILE}, set(server.BELONGS))
        write_json(self.data / same_page.AWAY_FILE, {"pairs": 3})
        self.assertEqual(len(self.pairs(self.text(b))), 1)
        for damage in ({"read": 1, "rule": same_page.RULE}, {"read": {}, "rule": same_page.RULE, "at": "x"},
                       {"read": {"x": {**ingredients(split_in_two()), "joined": {}, "updatedAt": "x", "copy": False, "uses": {}}}, "rule": same_page.RULE}):
            write_json(self.data / same_page.FILE, damage)
            self.assertIn("Nobody looked yet", self.text(b))

    def test_the_result_of_older_rules_does_not_count(self):
        b = self.start()
        self.recipe("Pancakes"), self.recipe("Pancakes (1)")
        self.look(b)
        write_json(self.data / same_page.FILE, {**same_page.load(self.data), "rule": 1, "more": False})
        self.assertIn("Nobody looked yet", self.text(b))  # its reasons can be wrong
        self.assertFalse((self.data / f"{same_page.FILE}.damaged").exists())
        self.fake.requests.clear()
        self.assertEqual(len(self.pairs(self.look(b))), 1)
        self.assertEqual(sum(r["path"].startswith("/api/recipes/") for r in self.fake.requests), 2)

    def test_an_odd_recipe_does_not_stop_the_others(self):
        b = self.start()
        self.recipe("Pancakes"), self.recipe("Pancakes (1)")
        bad = self.recipe("Pancakes (2)")
        for change, called in (({"slug": None}, "Pancakes (2)"), ({"slug": "x", "name": 5}, "x"), ({"name": None}, "x"), ({"name": "Stew \ud800"}, "x"), ({"slug": None}, "a recipe without a name"),
                               ({"slug": "y", "name": "Stew", "orgURL": "https://e.com/\ud800"}, "Stew"), ({"slug": ""}, "Stew")):
            bad.update(change)
            for _ in range(2):
                page = self.look(b)
                self.assertEqual(self.pairs(page), [("Pancakes", "Pancakes (1)")], change)
                self.assertIn(f"Companion could not read 1 recipe, so the ingredients were not compared there: {called}.", page)
        self.assertEqual(list(self.data.glob("same-recipes*.damaged")), [])

    def test_files_that_cannot_be_read_or_written(self):
        b = self.start()
        x, y = self.recipe("Pancakes"), self.recipe("Pancakes (1)")
        self.look(b)
        pair = pair_key(x["id"], y["id"])
        os.chmod(self.data, 0o500)
        try:
            self.assertEqual(b.post(PAGE, {"do": "hide", "pair": pair}).status_code, 303)
            page = self.text(b)
            self.assertIn("Companion can't read or write its data folder, so nothing was saved. The log says why.", page)
            self.assertEqual(len(self.pairs(page)), 1)
            self.assertIn("Companion can't read or write its data folder. The log says why.", self.look(b))
        finally:
            os.chmod(self.data, 0o700)
        b.post(PAGE, {"do": "hide", "pair": pair})
        for name in (same_page.AWAY_FILE, same_page.FILE):
            os.chmod(self.data / name, 0)
            try:
                self.assertIn("Companion can't read or write its data folder, so this list can't be shown.", self.text(b))
                b.post(PAGE, {"do": "show", "pair": pair})
                self.assertIn("so nothing was saved", self.text(b))
                self.look(b)
            finally:
                os.chmod(self.data / name, 0o600)
        self.assertEqual(list(same_page.away(self.data)), [pair])  # the choice is not lost

    def test_more_than_can_be_listed(self):
        b = self.start()
        for n in range(4):
            self.recipe(f"Pancakes{f' ({n})' if n else ''}")
        with mock.patch("companion.same_recipes.MOST", 3), mock.patch.object(same_page, "MOST", 3):
            page = self.look(b)
        self.assertIn("4 recipes compared: more than 3 pairs are likely the same.", page)
        first = same_page.load(self.data)["pairs"][0]
        b.post(PAGE, {"do": "hide", "pair": pair_key(first["a"], first["b"])})
        self.assertIn("more than 2 pairs are likely the same.", self.text(b))
        self.assertNotIn("more than", self.look(b).split("compared")[0])


if __name__ == "__main__":
    unittest.main()
