"""The page Food list: search, your own foods, blocked foods, learned words, a group into Mealie, and the list as a file (web/food_list_page.py)."""

import io
import json
import re
import time

from companion.known_foods import FoodListStore, built_in
from companion.new_foods import NewFoods
from companion.state import stop_writes
from companion.config import save_changes
from tests.test_food_words import WordsTest
from tests.test_web import NOW

GROUP = "Seaweed"
SEAWEED = [f for f in built_in() if f.group == GROUP]


class FoodListPageTest(WordsTest):
    def go(self, b, do, page="/food-list", **data):
        r = b.post("/food-list", {"do": do, **data}, page="/food-list")
        return self.plain(r.text if r.status_code == 200 else self.page_text(b, r.headers["Location"].partition("#")[0]) if r.status_code == 303 else f"status {r.status_code}")

    def plain(self, text):
        import html
        return " ".join(re.sub(r"<[^>]+>", " ", re.sub(r"<head>.*?</head>|<nav.*?</nav>|<header.*?</header>", "", html.unescape(text), flags=re.S)).split())

    def show(self, b, path="/food-list"):
        return self.plain(b.get(path).text)

    def done(self, b):
        for _ in range(200):
            job = self.page.jobs.of("food-list") or self.page.jobs.of("food-list-names")
            if job and not job.running:
                return self.show(b)
            time.sleep(0.05)
        self.fail("the job did not end")

    def ask_group(self, b, group=GROUP):
        r = b.post("/food-list", {"do": "ask-group", "group": group})
        found = re.search(r'name="seen" value="(\w+)"', r.text)
        return self.plain(r.text) if r.status_code == 200 else self.show(b, r.headers["Location"]), found and found[1]


class PageTests(FoodListPageTest):
    def test_links_and_who_may_see_it(self):
        b = self.start()
        self.assertIn('href="/food-list"', b.get("/").text)
        self.assertIn('href="/food-list"', b.get("/settings/parsing").text)
        text = self.show(b)
        self.assertIn(f"only when it is on this list: {len(built_in())} common foods, and your own", text)
        self.assertNotEqual(self.signed_in("robin").get("/food-list").status_code, 200)
        self.assertEqual(b.raw_post("/food-list", {"do": "save", "name": "Zorble"}).status_code, 400)
        self.assertEqual(self.known().foods, ())

    def test_find(self):
        b = self.start()
        text = self.show(b, "/food-list?q=beetroot")
        self.assertIn("beet Also: beetroot", text)
        self.assertNotIn("is not on the list", text)
        self.assertIn("“zorble” is not on the list", self.show(b, "/food-list?q=zorble"))
        found = re.findall(r'<div class="strong">([^<]+)', b.get("/food-list?q=milk").text)
        self.assertEqual(found[0], "milk")
        self.assertIn("Seaweed", self.show(b, "/food-list?group=Seaweed"))
        self.assertIn(SEAWEED[0].name, self.show(b, "/food-list?group=Seaweed"))
        self.assertNotIn("<b>", b.get("/food-list?q=<b>x</b>").text)

    def test_add_change_and_take_off(self):
        b = self.start()
        self.assertIn("“Oreo Thin” is on your own list, with thin Oreo", self.go(b, "save", name=" Oreo  Thin ", others="thin Oreo, "))
        self.assertEqual([f.line for f in self.known().foods], ["Oreo Thin = thin Oreo"])
        self.assertEqual(len(self.fake.foods), 3)
        self.assertIn('value="Oreo Thin"', b.get("/food-list?edit=Oreo Thin").text)
        self.go(b, "save", name="Oreo Thins", others="", instead="Oreo Thin")
        self.assertEqual([f.line for f in self.known().foods], ["Oreo Thins"])
        self.go(b, "save", name="zorble")
        for name, others, why in (("", "", "type a name first"), ("a=b", "", "one name at a time"), ("2 cups", "", "Nothing was changed"), ("florp", "Oreo thin", "“Oreo Thins” on your own list has one of these names"),
                                  ("florp", "florps", "one name is there twice"), ("x" * 90, "", "longer than")):
            self.assertIn(why, self.go(b, "save", name=name, others=others), name)
        self.assertIn("off your own list", self.go(b, "remove", name="zorble", instead="zorble"))
        self.assertEqual([f.line for f in self.known().foods], ["Oreo Thins"])

    def test_block(self):
        b = self.start()
        self.assertIn("Companion never makes “beet” now", self.go(b, "block", name="beet"))
        self.assertTrue(self.known().is_blocked("beetroot"))
        self.assertIn("Blocked", self.show(b, "/food-list?q=beetroot"))
        self.go(b, "block", name="beetroot")  # the same food: there once
        self.assertEqual(self.known().blocked, ("beetroot",))
        self.go(b, "unblock", name="beet")
        self.assertEqual(self.known().blocked, ())
        self.go(b, "block", name="florp")
        self.assertIn("you blocked it", self.show(b, "/food-list?q=florp"))

    def test_learned_words(self):
        b = self.start()
        self.add("3 cups oerio")
        self.loop.cycle()
        self.answer(b, "word-yes:0")
        self.assertIn("“oerio” is Oreo", self.show(b))
        self.assertIn("does not look like the name", self.go(b, "word", key="oerio", to="2 cups"))
        self.go(b, "word", key="oerio", to="milk")
        self.assertEqual((self.known().word("oerio")["to"], self.line()[2]), ("milk", "Oreo"))
        self.go(b, "forget", key="oerio")
        self.assertEqual(self.known().words, {})
        self.assertIn("was forgotten in the meantime", self.go(b, "forget", key="oerio"))

    def test_a_damaged_list(self):
        b = self.start()
        self.go(b, "save", name="zorble")
        (self.data / "food-list.json").write_text("{")
        self.assertIn("Your own food list is damaged", self.show(b))
        self.assertTrue(self.known().broken)
        self.assertIn("damaged", self.ask_group(b)[0])
        self.go(b, "fresh")
        self.assertFalse(self.known().broken)
        self.assertTrue(list(self.data.glob("food-list.json*damaged*")) or list(self.data.glob("food-list*damaged*")))

    def test_names_by_the_ai_only_after_the_button_and_none_ticked(self):
        b = self.with_ai()
        self.go(b, "save", name="Oreo")
        self.assertEqual(self.ai.requests, [])
        self.ai.replies = [json.dumps({"names": ["Oreo cookie", "2 cups", "beet", "sandwich biscuit"]})]
        self.go(b, "ask-names", name="Oreo")
        self.done(b)
        page = b.get("/food-list?edit=Oreo").text
        self.assertEqual(re.findall(r'<input type="checkbox" name="idea" value="([^"]+)">', page), ["Oreo cookie", "sandwich biscuit"])  # not ticked
        self.assertEqual([f.line for f in self.known().foods], ["Oreo"])
        self.go(b, "save", name="Oreo", instead="Oreo", idea="Oreo cookie")
        self.assertEqual([f.line for f in self.known().foods], ["Oreo = Oreo cookie"])
        self.assertEqual(len(self.ai.requests), 1)


class GroupTests(FoodListPageTest):
    def test_a_whole_group(self):
        b = self.start(NEW_FOODS_PER_DAY="2")
        self.fake.add_food((SEAWEED[0].others or (SEAWEED[0].name,))[0])  # there under any name
        self.go(b, "block", name=SEAWEED[1].name)
        text, seen = self.ask_group(b)
        count = len(SEAWEED) - 2
        self.assertIn(f"Add {count} foods to Mealie?", text)
        self.assertIn("1 is blocked", text)
        self.assertEqual(len(self.fake.foods), 4)
        self.go(b, "add-group", group=GROUP, seen=seen)
        self.assertIn(f"Added {count} foods to Mealie.", self.done(b))
        self.assertEqual({f["name"] for f in self.fake.foods[4:]}, {f.name for f in SEAWEED[2:]})
        self.assertIn(f"Added {count} foods from the food list to Mealie", self.page_text(b, "/history"))
        self.assertIn("Made by Companion from the food list", self.page_text(b, "/new-foods?since=2000-01-01"))
        self.assertEqual(NewFoods(self.data).made_in_a_day(NOW), 0)  # the limit is about recipes
        self.assertIn("Mealie has all foods of this group already", self.ask_group(b)[0])

    def test_not_what_was_shown(self):
        b = self.start()
        _, seen = self.ask_group(b)
        self.fake.add_food(SEAWEED[-1].name)
        self.go(b, "add-group", group=GROUP, seen=seen)
        self.assertIn("different now from what you saw", self.done(b))
        self.assertEqual(len(self.fake.foods), 4)

    def test_dry_run_stop_and_no_right(self):
        b = self.start(DRY_RUN_PARTS="ingredients")
        text, seen = self.ask_group(b)
        self.assertIn(f"Add {len(SEAWEED)} foods to Mealie?", text)
        self.assertIn("The dry run is on", text)
        self.assertNotIn("Yes, add them", text)
        self.assertIn("The dry run is on", self.go(b, "add-group", group=GROUP, seen=seen))
        save_changes(self.data, {"DRY_RUN_PARTS": ""})
        stop_writes(self.data, "a test", NOW)
        self.assertIn("Companion has stopped changing recipes", self.go(b, "add-group", group=GROUP, seen=seen))
        self.assertEqual(len(self.fake.foods), 3)

    def test_without_the_right_to_make_foods(self):
        from unittest import mock
        from companion.httpclient import FORBIDDEN, HttpError
        b = self.start()
        _, seen = self.ask_group(b)
        with mock.patch("companion.mealie.MealieClient.create_food", side_effect=HttpError(FORBIDDEN, "no", status=403)):
            self.go(b, "add-group", group=GROUP, seen=seen)
            self.assertIn("User can manage group data", self.done(b))
        self.assertEqual(len(self.fake.foods), 3)


class FileTests(FoodListPageTest):
    def send(self, b, text):
        page = b.get("/food-list").text
        token = re.search(r'name="form_token" value="(\w+)"', page)[1]
        r = b.raw_post("/food-list", {"form_token": token, "do": "look", "file": (io.BytesIO(text if isinstance(text, bytes) else text.encode()), "list.txt")})
        return r.text if r.status_code == 200 else b.get("/food-list").text

    def test_out_and_in_again(self):
        b = self.start()
        self.go(b, "save", name="Oreo", others="Oreo cookie")
        self.go(b, "save", name="zorble")
        r = b.get("/food-list/own.txt")
        self.assertIn("attachment", r.headers["Content-Disposition"])
        self.assertEqual([x for x in r.text.splitlines() if not x.startswith("#")], ["Oreo = Oreo cookie", "zorble"])
        page = self.send(b, r.text + "florp = florpine\n2x = \nzorble\n")
        text = self.plain(page)
        self.assertIn("Put 3 foods on your own list?", text)
        self.assertRegex(text, r"Line \d+: “zorble” is on line \d+ already\.")
        self.assertEqual(len(self.known().foods), 2)  # only shown
        import html
        data = {k: html.unescape(re.search(rf'name="{k}" value="([^"]*)"', page)[1]) for k in ("text", "seen")}
        self.assertIn("different now from what you saw", self.go(b, "import", **{**data, "text": data["text"] + "kale\n"}))
        self.assertIn("3 foods are on your own list now", self.go(b, "import", **data))
        self.assertEqual(sorted(f.line for f in self.known().foods), ["Oreo = Oreo cookie", "florp = florpine", "zorble"])
        self.assertEqual(len(self.fake.foods), 3)

    def test_a_food_with_the_same_name_is_replaced_after_saying_so(self):
        b = self.start()
        self.go(b, "save", name="Oreo", others="Oreo cookie")
        self.assertIn("are replaced: Oreo", self.plain(self.send(b, "sandwich cookie = Oreo\n")))

    def test_no_list_at_all(self):
        b = self.start()
        for sent in (b"\xff\xfe\x00", "", "= =\n", "x" * 210_000):
            self.assertRegex(self.plain(self.send(b, sent)), "not a text file|no food in it|too big")
        self.assertEqual(self.known().foods, ())


class SameCheckTests(WordsTest):
    def test_a_file_is_checked_as_the_box_is(self):
        from companion.web import food_list_page
        self.start()
        ask = food_list_page.look_at(self.config, "saskatoon berry\n1 cup sugar\nkale\nchopped\nzorble = 2 cups zorble\n")
        self.assertEqual(ask["foods"], ["saskatoon berry", "kale"])
        self.assertEqual([p.partition(":")[0] for p in ask["problems"]], ["Line 2", "Line 4", "Line 5"])
        self.assertIn("“1 cup sugar” does not look like the name of a food", ask["problems"][0])
        with self.assertRaises(food_list_page.CantDo):
            food_list_page.look_at(self.config, "chopped\n")
        text = "kale\nchopped\n"  # nor when someone sends it past the question
        food_list_page.save_file(self.config, text, food_list_page._mark([text, food_list_page._own(self.config)]))
        self.assertEqual([f.name for f in self.known().foods], ["kale"])


if __name__ == "__main__":
    import unittest
    unittest.main()
