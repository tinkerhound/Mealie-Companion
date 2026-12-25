"""Same recipes: which pairs are found, and the page. It never changes anything in Mealie."""

import html
import json
import random
import re
import threading
import time
import unittest
from unittest import mock

from companion import server
from companion.people import APPROVE, NO_ACCESS, PERMISSIONS, SEE, person_mark
from companion.same_recipes import LIKELY, MOST, WEAK, compare, foods, name_words, page_key, pair_key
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


def item(name, texts=(), url="", rid=None):
    return {"id": rid or name, "name": name, "page": page_key({"orgURL": url}), "foods": foods(lines(*texts))}


def one_of(result):
    (pair,), _ = result
    return pair["a"], pair["b"]


def one(a, b):
    pairs, _ = compare([a, b])
    return pairs[0] if pairs else None


class CompareTests(unittest.TestCase):
    def test_names(self):
        for a, b in (("The Best Easy Pancakes Recipe", "Pancake"), ("Pancakes (1)", "Pancakes"), ("Pancakes - Copy", "pancakes"), ("Copy of Pancakes", "Pancakes"),
                     ("Crème Brûlée", "Creme Brulee"), ("Grandma's Pie", "Grandma’s pies"), ("Mac and Cheese", "Mac & Cheese"),
                     ("Mac &amp; Cheese", "Mac & Cheese"), ("PIZZA 🍕", "Pizza"), ("Soßenkuchen", "Sossenkuchen"), ("\u202eChili\u202c", "Chili"), ("Борщ", "БОРЩ")):
            self.assertEqual(name_words(a), name_words(b), a)
        for a, b in (("Chocolate Cake", "Carrot Cake"), ("Vegan Pancakes", "Pancakes"), ("Chicken Chili", "Chili Chicken"), ("Soup 1", "Soup 2"), ("Best Recipe", "Easy Recipe"),
                     ("दाल", "दिल"), ("ブタ", "フタ"), ("Soup (Vegan)", "Soup")):
            self.assertNotEqual(name_words(a), name_words(b), a)
        for none in ("!!!", "🍕", "", "\u200f"):
            self.assertEqual(name_words(none), (), none)
        self.assertIsNone(one(item("🍕"), item("🍔")))
        self.assertIsNone(one(item("红烧牛肉面条", PANCAKES), item("红烧羊肉面条", OATS)))
        began = time.process_time()
        compare([item(f"{'a' * 20000} {n}{' ' * 20000}x", rid=str(n)) for n in range(5)])
        self.assertLess(time.process_time() - began, 2)

    def test_addresses(self):
        base = page_key({"orgURL": "https://www.example.com/pie/?utm_source=x&id=2#top"})
        self.assertEqual(base, page_key({"orgURL": "http://example.com/pie?id=2"}))
        self.assertNotEqual(base, page_key({"orgURL": "http://example.com/pie?id=3"}))
        self.assertEqual(base, page_key({"orgURL": "HTTPS://Example.com/pie/?id=2&fbclid=1&si=a#comments"}))
        for a, b in (("http://e.com/recipe.php?12", "http://e.com/recipe.php?13"), ("http://e.com/#/recipe/1", "http://e.com/#/recipe/2"), ("http://e.com:81/pie", "http://e.com:82/pie"),
                     ("http://e.com/Pie", "http://e.com/pie"), ("http://e.com/pie", "http://shop.e.com/pie")):
            self.assertNotEqual(page_key({"orgURL": a}), page_key({"orgURL": b}), a)
        self.assertEqual(page_key({"orgURL": "https://e.com/cr%C3%A8me"}), page_key({"orgURL": "https://e.com/crème"}))
        for none in ("https://example.com/en/", "https://example.com/index.html?utm_source=x", "http://x:99999/pie", "", None, "Grandma's book", "https://example.com/", "http://[x"):
            self.assertEqual(page_key({"orgURL": none}), "", none)

    def test_text_and_parsed_lines_give_the_same(self):
        parsed = {"recipeIngredient": [{"quantity": 1.5, "unit": {"name": "cup"}, "food": {"name": "yellow onions"}, "note": "chopped"},
                                       {"quantity": None, "unit": None, "food": {"name": "salt"}, "note": ""}, {"title": "Sauce", "note": "", "food": None}]}
        self.assertEqual(foods(parsed), foods(lines("1 1/2 cups chopped yellow onion (about 2)", "salt, to taste")))
        self.assertEqual(foods(lines("1½ cups milk", "½ cup oil", "2,5 dl water", "1/0 cup rice", "3 cloves")),
                         {"milk": "1.50 cup", "oil": "0.50 cup", "dl water": "2.50", "ric": "", "clov": "3.00 clove"})
        # lines that are only text can have the quantity 1 in Mealie; the text says the amount
        self.assertEqual(foods({"recipeIngredient": [{"quantity": 1, "unit": None, "food": None, "note": "3 cups flour"}, {"quantity": 2, "unit": {"name": "Tbsp."}, "food": None, "note": "oil"}]}),
                         {"flour": "3.00 cup", "oil": "2.00 tbsp"})
        self.assertNotEqual(foods(lines("1 cup sugar")), foods(lines("1 tablespoon sugar")))

    def test_likely_pairs(self):
        same_page_ = "https://example.com/p"
        for a, b, why, copy in (
                (item("Pancakes", PANCAKES), item("Pancakes (1)", PANCAKES), "The same name and exactly the same ingredients.", True),
                (item("Pancakes", PANCAKES), item("Best Pancakes", [*PANCAKES[:3], "1 egg", "2 cups buttermilk", "1 cup butter"]), "The same name and similar ingredients.", False),
                (item("Pancakes", PANCAKES, same_page_), item("Sunday Breakfast", PANCAKES, same_page_), "The same web address and exactly the same ingredients.", True),
                (item("Pancakes", PANCAKES), item("Sunday Breakfast", [*PANCAKES, "1 teaspoon vanilla"]), "Almost the same ingredients and amounts.", False),
                (item("Spaghetti Carbonara", PANCAKES), item("Spagetti Carbonara", PANCAKES), "Nearly the same name and exactly the same ingredients.", True),
                (item("Pie", url=same_page_), item("Tart", url=same_page_), "The same web address, but the ingredients could not be compared.", False)):
            got = one(a, b)
            self.assertEqual((got["level"], got["why"], got["copy"]), (LIKELY, why, copy), b["name"])

    def test_weak_pairs(self):
        got = one(item("Pancakes", PANCAKES, rid="a"), item("Pancakes", OATS, rid="b"))
        self.assertEqual((got["level"], got["copy"]), (WEAK, False))
        self.assertIn("but other ingredients", got["why"])
        self.assertEqual(one(item("Pancakes"), item("Easy Pancakes"))["level"], WEAK)
        mine, other = item("Pancakes", PANCAKES, "https://a.com/p"), [*PANCAKES[:3], "1 egg", "2 cups buttermilk", "1 cup butter"]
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
        self.assertEqual(compare(many), ([], False))  # and the page does not say there are more
        self.assertEqual(one_of(compare([*many, item("Dish 7", url="https://e.com/book", rid="again")])), ("Dish 7", "again"))

    def test_5000_recipes_and_every_close_list_is_found(self):
        rnd = random.Random(1)
        pantry = [f"{a}{b}" for a in ("red", "blue", "old", "wild", "sea", "sun", "ice", "oak") for b in ("nut", "bean", "root", "leaf", "corn", "fig", "plum", "rye", "kale", "mint")]
        items = [item(f"Dish {chr(97 + i % 26)}{i}", [f"{rnd.randint(1, 9)} cups {f}" for f in rnd.sample(pantry, rnd.randint(5, 14))]) for i in range(4900)]
        items += [{**x, "id": f"again {n}", "name": f"Else {n}", "foods": dict(list(x["foods"].items())[:-1]) if len(x["foods"]) > 5 else x["foods"]} for n, x in enumerate(items[:100])]
        began = time.process_time()
        pairs, more = compare(items)
        self.assertLess(time.process_time() - began, 10)
        self.assertFalse(more)
        self.assertLessEqual({pair_key(items[n]["id"], f"again {n}") for n in range(100)}, {pair_key(x["a"], x["b"]) for x in pairs})
        self.assertLess(len(pairs), 110)

    def test_too_many_pairs(self):
        items = [item("Pancakes", PANCAKES, rid=f"{n:04}") for n in range(2000)]
        began = time.process_time()
        pairs, more = compare(items)
        self.assertLess(time.process_time() - began, 10)
        self.assertEqual((len(pairs), more), (MOST, True))
        put_away = {pair_key(x["a"], x["b"]) for x in pairs}
        pairs, _ = compare(items, put_away)  # these make room for others
        self.assertEqual(len([x for x in pairs if pair_key(x["a"], x["b"]) not in put_away]), MOST)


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
        for name in ('<script>alert(1)</script> "x"', '<script>alert(1)</script> "x" (1)', "\u202eعجة\u202c", "\u202eعجة\u202c (1)", "W" * 400, "W" * 400 + " copy"):
            self.recipe(name)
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
        for damage in ({"read": 1}, {"read": {}, "rule": 1, "at": "x"}):
            write_json(self.data / same_page.FILE, damage)
            self.assertIn("Nobody looked yet", self.text(b))


if __name__ == "__main__":
    unittest.main()
