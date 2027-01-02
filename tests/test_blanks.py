"""The page Fill in the blanks: what is suggested, that only blanks are filled, and Undo."""

import copy
import html
import json
import re
import time
from unittest import mock

from companion import blank_rules as rules, merge, server
from companion.config import save_changes
from companion.people import APPROVE, NO_ACCESS, PERMISSIONS, SEE, SETTINGS, UNDO, person_mark
from companion.state import stop_writes
from companion.store import read_json, write_json
from companion.web import blanks_page
from tests.fake_ai import FakeAI
from tests.test_web import NOW, WebTest

PAGE = "/blanks"


def unit(name, plural=None, short="", *others):
    return {"name": name, "pluralName": plural, "abbreviation": short, "aliases": [{"name": x} for x in others]}


class RuleTests(WebTest):
    def test_units(self):
        for names, word in (((("tablespoon", "tablespoons", "T")), "tablespoon"), (("Cups",), "cup"), (("tbs",), "tablespoon"), (("T", "tablespoons"), "tablespoon"),
                            (("tsp.",), "teaspoon"), (("fl oz",), "fluid ounce"), (("ounce", None, "oz"), "ounce"), (("g",), "gram"), (("Litre",), "liter"), (("cup", None, "C"), "cup")):
            self.assertEqual(rules.known_unit(unit(*names)), (word, ""), names)
        for names, why in ((("T",), "more than one"), (("t",), "more than one"), (("c.",), "more than one"), (("C",), "more than one"),
                           (("tablespoon", None, "t"), "two things"), (("teaspoon", None, "", "T"), "two things"), (("ounce", None, "oz", "fl oz"), "two things"),
                           (("tablespoon", None, "tsp"), "two things"), (("cup", None, "", "can"), "two things"), (("heaping tablespoon", None, "tbsp"), "does not know its name"),
                           (("oz", None, "", "fl.oz"), "does not know"), (("cup", None, "c", "metric cup"), "does not know"), (("cup", "heaping cups"), "does not know"), (("pound", None, "lb", "Pfund"), "does not know")):
            word, said = rules.known_unit(unit(*names))
            self.assertEqual(word, "", names)
            self.assertIn(why, said, names)
        for name in ("can", "clove", "pinch", "stick", "package", "glug"):
            self.assertEqual(rules.known_unit(unit(name)), ("", ""), name)
        self.assertEqual([rules.in_words(w) for w in ("tablespoon", "teaspoon", "cup", "gallon", "milligram", "deciliter")],
                         ["1/2 fluid ounce", "1/6 fluid ounce", "1 cup", "16 cups", "0.001 gram", "100 milliliters"])

    def test_labels(self):
        def found(food, *labels):
            return (rules.label_for({"name": food}, rules.shelves([{"id": x, "name": x} for x in labels])) or {}).get("name")
        for food, labels, want in (("Milk", ["Dairy"], "Dairy"), ("eggs", ["🥛 Dairy & Eggs"], "🥛 Dairy & Eggs"), ("milk", ["Fridge", "Meat"], "Fridge"), ("milk", ["Dairy", "Dairy & Eggs"], "Dairy"),
                                   ("onions", ["Produce", "Vegetables"], "Vegetables"), ("onions", ["Produce"], "Produce"), ("apple", ["Fruits and Vegetables"], "Fruits and Vegetables"),
                                   ("milk", ["Dairy", "Dairy products"], "Dairy"), ("beef", ["Meat Products", "Meat"], "Meat"), ("onion", ["Vegetables, frozen"], None), ("onion", ["Vegetables, frozen", "Produce"], "Produce"),
                                   ("milk", ["Dairy-free"], None), ("onion", ["Frozen vegetables"], None), ("peanut butter", ["Dairy"], None), ("coconut milk", ["Dairy"], None),
                                   ("pepper", ["Spices", "Vegetables"], None), ("basil", ["Spices", "Produce"], None), ("flour", ["Dairy"], None),
                                   ("cane sugar", ["Baking"], "Baking"), ("vanilla", ["Baking"], "Baking"), ("vanilla ice cream", ["Baking"], None)):
            self.assertEqual(found(food, *labels), want, (food, labels))
        foods = [rules.key(f) for _, words in rules._SHELVES.values() for f in words.split(",")]
        self.assertEqual(sorted(foods), sorted(set(foods)))  # no food on two shelves


class BlanksTests(WebTest):
    def start(self, **env):
        self.connected(**env)
        self.fake.foods.clear(), self.fake.units.clear()
        self.dairy, self.baking = self.fake.add_label("Dairy"), self.fake.add_label("Baking")
        self.tbsp = self.fake.add_unit("tbsp", "tbsps", "T", aliases=("tablespoon",))
        self.milk, self.flour, self.odd = self.fake.add_food("milk", "milks", aliases=("moo",)), self.fake.add_food("flour"), self.fake.add_food("glorp")
        for x in (self.tbsp, self.milk):
            x.update(description="mine", extras={"a": "b"})
        return self.signed_in()

    def finish(self):
        for _ in range(1000):
            if not self.page.jobs.busy():
                return
            time.sleep(0.01)
        self.fail("the job did not end")

    def text(self, b, path=PAGE):
        r = b.get(path)
        self.assertEqual(r.status_code, 200)
        return html.unescape(r.text)

    def send(self, b, **data):
        r = b.post(PAGE, data)
        self.finish()
        return r

    def ask(self, b, foods=(), units=(), **labels):
        r = b.post(PAGE, {"do": "ask", "food": [f["id"] for f in foods], "unit": [u["id"] for u in units],
                          **{f"label-{f['id']}": x["id"] for f, x in ((self.milk, self.dairy), (self.flour, self.baking))}, **labels})
        found = re.search(r'name="picks" value="([^"]*)"', r.text)
        self.asked = html.unescape(r.text)
        return html.unescape(found[1]) if found else ""

    def all(self, b):
        return self.ask(b, (self.milk, self.flour), (self.tbsp,))

    def puts(self):
        return self.fake.count("PUT", "/api/")

    def filled(self):
        return [i["name"] for x in blanks_page.load(self.data)["filled"] for i in x["items"]]

    def test_fill_and_undo(self):
        b = self.start()
        self.fake.add_unit("T"), self.fake.add_unit("pinch"), self.fake.add_unit("cup", standard=(1, "cup"))
        before = copy.deepcopy((self.tbsp, self.milk, self.flour))
        for page in ("/", "/whats-missing", "/same-foods"):
            self.assertIn(f'href="{PAGE}"', b.get(page).text)
        page = self.text(b)
        for words in ("tbsp</span> = 1/2 fluid ounce", "Not offered: 2 units", "“T” alone can mean", "pinch", "3 foods without a label", "Also where Mealie can convert", "a suggestion for 2"):
            self.assertIn(words, page)
        self.assertNotIn(">cup<", page)
        self.assertEqual(page.count(" checked>"), 3)
        picks = self.all(b)
        for words in ("Fill in 3 blanks?", "1 tbsp = 1/2 fluid ounce", "Dairy</span> (1): milk", "Yes, fill in"):
            self.assertIn(words, self.asked)
        self.assertEqual(self.puts(), 0)
        self.assertEqual(self.send(b, do="fill", picks=picks).status_code, 303)
        page = self.text(b)
        self.assertIn("Filled in the shop label of 2 foods and the standard value of 1 unit.", page)
        self.assertEqual((self.milk["labelId"], self.flour["labelId"], self.tbsp["standardQuantity"], self.tbsp["standardUnit"]), (self.dairy["id"], self.baking["id"], 0.5, "fluid_ounce"))
        for now, was in zip((self.tbsp, self.milk, self.flour), before):
            changed = {"labelId", "label", "standardQuantity", "standardUnit"}
            self.assertEqual({k: v for k, v in now.items() if k not in changed}, {k: v for k, v in was.items() if k not in changed})
        history = self.text(b, "/history")
        for words in ("Filled in the shop label of 2 foods", "They were empty before", "milk: Dairy", "tbsp: 1/2 fluid ounce", "by Alex"):
            self.assertIn(words, history)
        self.send(b, do="fill", picks=picks)  # the same form again, with Back
        self.assertIn("Nothing was changed.", self.text(b))
        self.assertEqual(self.puts(), 3)
        self.send(b, do="undo", n="1", id=self.milk["id"])
        self.assertIsNone(self.milk["labelId"])
        self.assertEqual(self.filled(), ["tbsp", "flour"])
        self.flour["labelId"] = self.dairy["id"]  # someone chose another one since
        self.send(b, do="undo", n="1")
        page = self.text(b)
        self.assertIn("flour: it does not have the shop label any more that Companion gave it", page)
        self.assertEqual((self.flour["labelId"], self.tbsp["standardQuantity"], self.tbsp["standardUnit"]), (self.dairy["id"], None, None))
        self.assertEqual({k: v for k, v in self.tbsp.items()}, before[0])
        self.assertEqual(self.filled(), [])
        self.assertIn("Took back the standard value of 1 unit", self.text(b, "/history"))
        self.send(b, do="undo", n="1")
        self.assertIn("taken back already", self.text(b))
        self.send(b, do="fill", picks=self.all(b))  # an old page still has the button for the first time
        self.assertEqual(self.milk["labelId"], self.dairy["id"])
        self.send(b, do="undo", n="1")
        self.assertIn("taken back already", self.text(b))
        self.assertEqual((self.milk["labelId"], self.tbsp["standardQuantity"]), (self.dairy["id"], 0.5))
        self.send(b, do="undo", n="2")
        self.assertEqual((self.milk["labelId"], self.tbsp["standardQuantity"]), (None, None))

    def test_words_for_a_unit_that_is_its_own_size(self):
        b = self.start()
        self.fake.add_unit("Ounce"), self.fake.foods.clear(), self.fake.add_food("glorp")
        page = self.text(b)
        self.assertIn("Ounce</span> = Mealie’s own ounce", page)
        self.assertNotIn("= 1 ounce", page)
        self.assertIn("Companion has no suggestion yet.", page)

    def test_only_what_is_ticked(self):
        b = self.start()
        self.assertEqual(self.ask(b), "")
        self.assertIn("Tick at least one", self.text(b))
        picks = self.ask(b, [self.milk, self.odd], **{f"label-{self.flour['id']}": self.dairy["id"]})
        self.assertIn("glorp: no label was chosen", self.asked)
        self.assertIn("flour: you chose a label, but it is not ticked", self.asked)
        self.send(b, do="fill", picks=picks)
        self.assertEqual((self.milk["labelId"], self.flour["labelId"], self.tbsp["standardUnit"]), (self.dairy["id"], None, None))

    def test_changed_between_the_question_and_the_yes(self):
        b = self.start()
        for change, words in ((lambda: self.milk.update(labelId=self.baking["id"]), "milk: someone gave it a shop label already"), (lambda: self.milk.update(name="oat milk"), "it is called “oat milk” now"),
                              (lambda: self.fake.foods.remove(self.milk), "milk: not in Mealie any more"), (lambda: self.dairy.update(name="Cheese"), "the label “Dairy” was changed or deleted"),
                              (lambda: self.tbsp.update(standardQuantity=3.0, standardUnit="cup"), "tbsp: someone gave it a standard value already"),
                              (lambda: self.tbsp.update(aliases=[{"name": "tsp"}]), "tbsp: its names are different now")):
            with self.subTest(words):
                saved = copy.deepcopy((self.milk, self.dairy, self.tbsp))
                picks = self.ask(b, (self.milk, self.flour), (self.tbsp,))
                change()
                now = copy.deepcopy((self.milk, self.tbsp))
                self.send(b, do="fill", picks=picks)
                self.assertIn(words, self.text(b))
                self.assertIn(now[words.startswith("tbsp")], (*self.fake.foods, *self.fake.units, self.milk))
                self.assertEqual(self.flour["labelId"], self.baking["id"])  # the others go on
                for item, old in zip((self.milk, self.dairy, self.tbsp), saved):
                    item.clear(), item.update(old)
                self.flour["labelId"] = None
                if self.milk not in self.fake.foods:
                    self.fake.foods.append(self.milk)

    def test_made_up_picks(self):
        b = self.start()
        good = json.loads(self.all(b))
        for odd in ("", "x", "[]", "{}", "[1]", json.dumps([{**good[0], "kind": "recipe"}]), json.dumps([{**good[0], "name": 3}]), json.dumps([{**good[0], "more": "x"}]), "[" * 5000):
            self.send(b, do="fill", picks=odd)
            self.assertIn("the list is different now", self.text(b))
        for row in ({**good[0], "value": "gallon", "shown": "16 cups"}, {**good[0], "value": "x"}, {**good[1], "value": "no-such-label"}, {**good[1], "id": "../recipes/x"}):
            self.send(b, do="fill", picks=json.dumps([row]))
        self.assertEqual(self.puts(), 0)

    def test_dry_run_and_stopped_writes_and_open_merge(self):
        b = self.start()
        picks = self.all(b)
        self.send(b, do="fill", picks=self.ask(b, [self.flour]))
        puts = self.puts()

        def refused(words):
            self.assertIn(words, self.text(b))
            again = self.ask(b, [self.milk])
            self.assertTrue(again)
            self.assertNotIn("Yes, fill in", self.asked)
            for data in ({"do": "fill", "picks": picks}, {"do": "undo", "n": "1"}):
                self.send(b, **data)
                self.assertIn(f"Nothing was changed. {words}", self.text(b))
            self.assertEqual(self.puts(), puts)
        save_changes(self.data, {"DRY_RUN": "true"})
        refused("The dry run is on")
        save_changes(self.data, {"DRY_RUN": "false"})
        with mock.patch.object(merge, "open_record", return_value=("x", {})):
            refused("A merge has to be looked at first")
        stop_writes(self.data, "a test", NOW)
        refused("Companion has stopped changing recipes (a test)")

    def test_dry_run_switched_on_halfway_and_stop(self):
        b = self.start()
        picks = self.all(b)
        self.fake.put_does = lambda item: save_changes(self.data, {"DRY_RUN": "true"})
        self.send(b, do="fill", picks=picks)
        self.assertEqual(self.puts(), 1)
        self.assertIn("The dry run is on", self.text(b))
        save_changes(self.data, {"DRY_RUN": "false"})
        self.fake.put_does = lambda item: self.page.stop_job(blanks_page.JOB)
        self.send(b, do="fill", picks=picks)
        self.assertEqual(self.puts(), 2)
        self.assertIn("Stopped, as you asked", self.text(b))

    def test_another_mealie(self):
        b = self.start()
        picks = self.all(b)
        self.assertTrue(server.check(self.data, self.fake.user, NOW))
        self.fake.user["groupId"] = "another-group"
        self.send(b, do="fill", picks=picks)
        self.assertEqual(self.puts(), 0)
        self.assertIn("another Mealie", self.text(b))

    def test_something_else_changed(self):
        for change in ({"aliases": []}, {"description": ""}, {"extras": {}}, {"pluralName": "x"}):
            with self.subTest(change):
                self.setUp()
                b = self.start()
                picks = self.ask(b, (self.milk, self.flour))
                self.fake.put_does = lambda item, change=change: item.update(change)
                self.send(b, do="fill", picks=picks)
                page = self.text(b)
                self.assertIn(f"Something else about “milk” is different after it was saved: {next(iter(change))}", page)
                self.assertEqual(self.puts(), 1)  # stopped at once
                self.assertIn("Something else about", self.text(b, "/history"))
                self.assertEqual(self.filled(), ["milk"])

    def test_mealie_does_not_save(self):
        b = self.start()
        picks = self.ask(b, (self.milk, self.flour))
        self.fake.put_does = lambda item: item.update(labelId=None, label=None)
        self.send(b, do="fill", picks=picks)
        self.assertIn("Mealie did not save “milk”", self.text(b))
        self.assertEqual(self.puts(), 1)
        self.fake.put_does = None
        self.fake.add_food("milk")  # Mealie refuses a name that is there twice
        self.send(b, do="fill", picks=picks)
        self.assertIn("milk: Mealie refused it (409)", self.text(b))
        self.assertEqual(self.flour["labelId"], self.baking["id"])
        self.assertEqual(self.filled(), ["flour"])

    def test_the_answer_got_lost(self):
        from companion.httpclient import TIMEOUT, HttpError
        from companion.mealie import MealieClient
        b, really = self.start(), MealieClient.update_item

        def lost(client, kind, item):
            really(client, kind, item)
            raise HttpError(TIMEOUT, "no answer")
        with mock.patch.object(MealieClient, "update_item", lost):
            self.send(b, do="fill", picks=self.ask(b, [self.milk]))
        self.assertIn("Filled in the shop label of 1 food.", self.text(b))
        with mock.patch.object(MealieClient, "update_item", side_effect=HttpError(TIMEOUT, "no answer")):
            self.send(b, do="fill", picks=self.ask(b, [self.flour]))
        self.assertIn("Mealie did not save “flour” (timeout)", self.text(b))
        self.assertEqual(self.filled(), ["milk", "flour"])  # it may still come: Undo knows it

    def test_who_may(self):
        b = self.start()
        picks = self.all(b)
        self.assertIn(b.raw_post(PAGE, {"do": "fill", "picks": picks}).status_code, (400, 403))  # no form token
        self.send(b, do="fill", picks=self.ask(b, [self.flour]))
        robin = next(p["user"]["id"] for p in self.fake.people if p["user"]["username"] == "robin")
        self.signed_in("robin")
        for rights, status in (((SEE, APPROVE, UNDO), 403), ((SEE, SETTINGS), 200)):
            self.page.people.save_person(robin, NO_ACCESS, {k: k in rights for k in PERMISSIONS}, person_mark(self.page.people.load(), robin))
            r = self.signed_in("robin")
            self.assertEqual(r.get(PAGE).status_code, status)
            self.assertNotIn(">Undo<", r.get(PAGE).text)
            self.assertEqual(r.post(PAGE, {"do": "undo", "n": "1"}, page="/").status_code, 403)
        self.assertEqual(self.flour["labelId"], self.baking["id"])
        self.assertEqual(self.puts(), 1)

    def test_html_in_names(self):
        b = self.start()
        self.milk["name"], self.dairy["name"], self.tbsp["name"] = "<b>milk", "<i>Dairy", "<u>tbsp"
        self.assertNotRegex(b.get(PAGE).text, "<b>milk|<i>Dairy|<u>tbsp")
        picks = self.ask(b, [self.milk])
        self.assertIn('"<b>milk"', picks)
        self.send(b, do="fill", picks=picks)
        self.assertEqual(self.milk["labelId"], self.dairy["id"])
        self.assertNotRegex(b.get(PAGE).text + b.get("/history").text, "<b>milk|<i>Dairy")

    def test_no_labels_many_foods_and_a_damaged_file(self):
        b = self.start()
        write_json(self.data / blanks_page.FILE, {"ai": 3})
        for n in range(350):
            self.fake.add_food(f"thing {n:03}")
        page = self.text(b)
        self.assertEqual(page.count('name="food"'), 100)
        self.assertIn("Show more (253 left)", page)
        page = self.text(b, f"{PAGE}?show=9999")
        self.assertEqual(page.count('name="food"'), 300)
        self.assertIn("53 more come up", page)
        self.fake.labels.clear()
        page = self.text(b)
        self.assertIn("There are no labels in Mealie yet", page)
        self.assertNotIn("Choose a label", page)

    def with_ai(self, *replies, count=1):
        ai = FakeAI().__enter__()
        self.addCleanup(ai.__exit__)
        b = self.start(AI_BASE_URL=ai.url, AI_MODEL="fake-model")
        self.more = [self.fake.add_food(f"thing {n}") for n in range(count)]
        ai.replies = [r if isinstance(r, str) else json.dumps({"foods": [dict(zip(("food", "label", "sure"), x)) for x in r]}) for r in replies]
        return b, ai

    def test_without_an_ai_a_word_about_it(self):
        b = self.start()
        page = self.text(b)
        self.assertIn('With an AI you can get suggestions for the others. <a href="/settings/ai">Set up the AI</a>', page)
        self.assertNotIn("Ask the AI for the others", page)

    def test_the_ai_suggests(self):
        b, ai = self.with_ai([(1, 2, True), (2, 0, True)])
        self.assertIn("The AI can look at 2 other foods", self.text(b))
        self.send(b, do="ai")
        sent = json.loads(ai.requests[0]["body"]["messages"][1]["content"])["data"]
        self.assertEqual([[x["name"] for x in sent[k]] for k in ("foods", "labels")], [["glorp", "thing 0"], ["Dairy", "Baking"]])
        page = self.text(b)
        self.assertIn("suggests a label for 1 food", page)
        self.assertIn("data-ticks", page)  # page.js: choosing a label ticks the food
        self.assertIn('glorp</span> <span class="pill">AI</span>', page)
        self.assertNotIn("Ask the AI for the others", page)
        self.assertEqual(self.puts(), 0)
        self.fake.add_label("Things")  # one that said "none" can be asked again now
        self.assertIn("The AI can look at 1 other food", self.text(b))
        self.dairy["name"], self.baking["name"] = "Household", "Garden"  # the labels mean something else now
        self.assertNotIn('class="pill">AI<', self.text(b))
        self.dairy["name"], self.baking["name"] = "Dairy", "Baking"
        self.assertIn('class="pill">AI<', self.text(b))
        self.odd["name"] = "glorp juice"  # another name: what was said does not count
        self.assertNotIn('class="pill">AI<', self.text(b))

    def test_wrong_answers(self):
        b, ai = self.with_ai([(1, 9, True), (2, 1, True), (2, 2, True), (3, 1, False), (77, 1, True), (4, -1, True)], count=4)
        self.send(b, do="ai")
        page = self.text(b)
        self.assertIn("suggests a label for 0 foods", page)
        self.assertIn("No usable answer for 4 foods", page)  # 1, 2, 4 and the fifth, which has no answer
        self.assertNotIn('class="pill">AI<', page)
        ai.replies = ["no json"] * 4
        self.send(b, do="ai")
        self.assertEqual(set(read_json(self.data / blanks_page.FILE)["ai"]), {self.more[1]["id"]})

    def test_without_an_ai_and_when_it_is_down(self):
        b = self.start()
        self.assertNotIn("Ask the AI", self.text(b))
        self.send(b, do="ai")
        self.assertIn("This needs the AI", self.text(b))
        self.setUp()
        b, ai = self.with_ai()
        ai.down = True
        self.send(b, do="ai")
        self.assertIn('role="alert"', self.text(b))
