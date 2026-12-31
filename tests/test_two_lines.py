"""SPLIT_TWO_FOODS: "Salt and pepper to taste" becomes a line for salt and one for pepper, and undo makes it one line again."""

import copy
import unittest
from unittest import mock

from companion import easy, easy_sync, measure_feature, same_recipes
from companion.catalog import Catalog
from companion.easy import EasyStore, line_pairs
from companion.lines import (ACCEPTED, REJECTED, BuildError, Pick, Rules, build_ingredients, decide_line, each_half, link_second_lines, proof_of_halves, select_lines)
from companion.parse_feature import NOTHING_TO_DO, ParseSettings, process_recipe
from companion.writer import EditedMeanwhile, EditedSince, VerifyError, take_back_undo, undo
from tests.test_easy_sync import SyncTest
from tests.test_lines import CAN, CUP, PEPPER, SALT, TBSP, TSP, food, result, text_line
from tests.test_preview import DryRunPageTests
from tests.test_writer import EndToEnd

RULES, LINE = Rules(split_two=True), "Salt and pepper to taste"
PARSLEY, CHEESE, MACARONI, RICE, BEANS, BUTTER, FLOUR_, OIL, VINEGAR = map(food, (
    "parsley", "cheese", "macaroni", "rice", "beans", "butter", "flour", "oil", "vinegar"))
FOODS = [SALT, PEPPER, PARSLEY, CHEESE, MACARONI, RICE, BEANS, BUTTER, FLOUR_, OIL, VINEGAR]
CATALOG = Catalog(FOODS, [CUP, TBSP, TSP, CAN])


def answer(avg=0.95, **more):
    return result(0, None, SALT, note="to taste", avg=avg, subs=[{"substituteFoodId": PEPPER["id"], "note": None}], **more)


def decide(text, catalog=CATALOG, rules=RULES, res=None, **old):
    return decide_line(Pick(0, text), text_line(text, **old), res or answer(), catalog, rules)


class DecideTests(unittest.TestCase):
    def test_two_lines(self):
        for text, first, second in (
                (LINE, (SALT, "to taste"), (PEPPER, "to taste")), ("Salt & Pepper", (SALT, ""), (PEPPER, "")), ("salt and pepper, as needed.", (SALT, "as needed"), (PEPPER, "as needed")),
                ("Kosher salt and freshly ground black pepper (to taste)", (SALT, "Kosher, to taste"), (PEPPER, "freshly ground black, to taste")),
                ("Pepper and salt", (PEPPER, ""), (SALT, "")), ("butter and flour for the pan", (BUTTER, "for the pan"), (FLOUR_, "for the pan"))):
            with self.subTest(text):
                d = decide(text, title="Stew")
                self.assertEqual(d.status, ACCEPTED, d.reason)
                for line, (what, note), title in ((d.line, first, "Stew"), (d.second, second, None)):
                    self.assertEqual((line["food"]["id"], line["note"], line["originalText"], line["title"]), (what["id"], note, text, title))
                    self.assertEqual((line["quantity"], line["unit"], line["substitutions"]), (0, None, []))
                self.assertFalse(d.review or d.create_food or d.instead)

    def test_anything_less_certain_stays_one_line(self):
        for text in ("1 tsp salt and pepper", "a pinch of salt and pepper", "salt and pepper chips", "macaroni and cheese", "macaroni and cheese for serving", "half and half", "oil and vinegar dressing",
                     "salt and vinegar", "rice and beans", "rice and beans to serve", "salt and paprika to taste", "salt, pepper and parsley to taste", "salt and pepper and parsley", "salt and/or pepper",
                     "salt or pepper", "salt and salt", "freshly ground salt and pepper", "salt and white pepper to taste", "salt and pepper to taste, plus more", "salt and pepper (or parsley)",
                     "salt and a cup pepper", "For serving: salt and pepper", "butter and flour", "salt and black beans"):
            with self.subTest(text):
                self.assertIsNone(decide(text, rules=Rules(split_two=True, create_foods=True)).second)

    def test_one_food_with_that_name_or_two_with_the_same(self):
        both = food("Salt & Pepper")
        d = decide(LINE, Catalog([*FOODS, both], []), res=result(0, None, both, note="to taste"))
        self.assertEqual((d.status, d.line["food"]["id"], d.second), (ACCEPTED, both["id"], None))
        self.assertIsNone(decide(LINE, Catalog([*FOODS, food("Black pepper", aliases=["pepper"])], [])).second)
        sea = food("sea salt")
        self.assertEqual(decide("sea salt and pepper", Catalog([*FOODS, sea], [])).line["food"]["id"], sea["id"])  # the longest name

    def test_the_parser_is_not_sure_of_the_whole_line(self):
        """The real parser says 0.78 for it. Then each half has to be sure by itself."""
        def look(text, halves, whole=answer(avg=0.78), rules=RULES, **old):
            line = text_line(text, **old)
            d = decide_line(Pick(0, text), line, whole, CATALOG, rules)
            picks = each_half(d, whole, line, CATALOG, rules)
            asked.append(picks and [p.text for p in picks])
            return proof_of_halves(d, whole, picks, halves, line, CATALOG, rules) if picks else d
        asked, salt, pepper = [], result(0, None, SALT, note="to taste"), result(0, None, PEPPER, note="to taste")
        d = look(LINE, [salt, pepper], title="Stew")
        self.assertEqual((asked[-1], d.status, d.line["food"]["id"], d.second["food"]["id"], d.line["note"], d.second["note"], d.line["title"], d.second["title"], d.line["originalText"]),
                         (["Salt to taste", "pepper to taste"], ACCEPTED, SALT["id"], PEPPER["id"], "to taste", "to taste", "Stew", None, LINE))
        for halves in ([result(0, None, SALT, note="to taste", avg=0.84), pepper], [salt, result(0, None, PEPPER, note="to taste", avg=0.84)], [pepper, salt], [salt, salt],
                       [salt, result(1, None, PEPPER)], [salt, result(0, None, {"id": None, "name": "peppercorn"})], [salt, {}]):
            d = look(LINE, halves)
            self.assertEqual((d.status, d.second), (REJECTED, None))
        for text, more in ((LINE, dict(rules=Rules())), (LINE, dict(whole=result(1, None, SALT, avg=0.78))), (LINE, dict(whole=answer(avg=None))), (LINE, dict(substitutions=[{"substituteFoodId": PARSLEY["id"]}])),
                           ("salt and paprika to taste", {}), ("rice and beans", {}), ("1 tsp salt and pepper", {})):
            self.assertEqual(look(text, None, **more).status, REJECTED)
            self.assertIsNone(asked[-1])

    def test_mealie_has_only_black_pepper(self):
        black = food("black pepper")
        catalog = Catalog([SALT, black, food("white pepper"), PARSLEY], [CUP, TSP])
        for text, note in ((LINE, "to taste"), ("Pepper & salt", ""), ("salt and freshly ground pepper to taste", "freshly ground, to taste"), ("Salt and black pepper to taste", "to taste")):
            with self.subTest(text):
                d = decide(text, catalog, res=result(0, None, SALT, note="to taste"))
                self.assertEqual(d.status, ACCEPTED, d.reason)
                line = next(x for x in (d.line, d.second) if x["food"]["id"] == black["id"])
                self.assertEqual((line["note"], line["originalText"]), (note, text))
        for text in ("salt and bell pepper to taste", "salt and red pepper to taste", "parsley and pepper to taste", "salt and pepper flakes to taste", "1 tsp salt and pepper"):
            self.assertIsNone(decide(text, catalog, res=result(0, None, SALT, note="to taste")).second, text)
        self.assertIsNone(decide(LINE, Catalog([SALT, food("white pepper")], [])).second)
        whole, old = result(0, None, SALT, note="and pepper to taste", avg=0.78), text_line(LINE)
        d = decide_line(Pick(0, LINE), old, whole, catalog, RULES)
        picks = each_half(d, whole, old, catalog, RULES)
        self.assertEqual([p.text for p in picks], ["Salt to taste", "black pepper to taste"])
        d = proof_of_halves(d, whole, picks, [result(0, None, SALT, note="to taste"), result(0, None, black, note="to taste")], old, catalog, RULES)
        self.assertEqual((d.status, d.second["food"]["id"]), (ACCEPTED, black["id"]))
        new = build_ingredients([old], [d], catalog)
        self.assertEqual([(x["food"]["name"], x["note"], x["originalText"]) for x in new], [("salt", "to taste", LINE), ("black pepper", "to taste", LINE)])

    def test_pepper_alone_is_black_pepper_too(self):
        black, new = food("black pepper"), {"id": None, "name": "pepper"}
        catalog, rules = Catalog([SALT, black, food("white pepper")], [CUP, TSP]), Rules(create_foods=True)

        def one(text, name="pepper", qty=0, unit=None, note="", catalog=catalog, rules=rules):
            return decide_line(Pick(0, text), text_line(text), result(qty, unit, {**new, "name": name}, note=note), catalog, rules)
        for args, note in ((("Pepper to taste", "Pepper", 0, None, "to taste"), "to taste"), (("pepper",), ""), (("1/2 teaspoon pepper", "pepper", 0.5, TSP), ""),
                           (("pepper, plus more", "pepper", 0, None, "plus more"), "plus more"), (("pepper, or to taste", "pepper", 0, None, "or to taste"), "or to taste"),
                           (("freshly ground pepper, to taste", "freshly ground pepper", 0, None, "to taste"), "freshly ground, to taste"),
                           (("freshly ground pepper", "pepper", 0, None, "freshly ground"), "freshly ground")):
            with self.subTest(args[0]):
                d = one(*args)
                self.assertEqual((d.status, d.create_food), (ACCEPTED, None), d.reason)
                self.assertEqual((d.line["food"]["id"], d.line["note"]), (black["id"], note))
        self.assertEqual(one("Pepper to taste", note="to taste", rules=Rules()).line["food"]["id"], black["id"])  # also when it may make no foods
        for args in (("1 pepper", "pepper", 1), ("1 cup pepper", "pepper", 1, CUP), ("fresh pepper", "fresh pepper"), ("red pepper to taste", "red pepper", 0, None, "to taste"), ("peppers", "peppers"),
                     ("pepper, chopped", "pepper", 0, None, "chopped")):
            with self.subTest(args[0]):
                d = one(*args)
                self.assertFalse(d.status == ACCEPTED and (d.line["food"] or {}).get("id") == black["id"], d.reason)
        self.assertEqual(one("Pepper to taste", note="to taste", catalog=Catalog([SALT, food("white pepper")], [])).create_food, "pepper")
        self.assertEqual(one("Pepper to taste", note="to taste", catalog=Catalog([PEPPER, black], [])).line["food"]["id"], PEPPER["id"])

    def test_off_unsure_an_amount_from_the_parser_or_a_substitute_by_hand(self):
        mine = [{"substituteFoodId": PARSLEY["id"], "note": "mine"}]
        for d in (decide(LINE, rules=Rules()), decide(LINE, res=answer(avg=0.6)), decide(LINE, res=result(1, None, SALT)), decide(LINE, substitutions=mine)):
            self.assertEqual((d.status, d.second), (REJECTED, None))


class BuildTests(unittest.TestCase):
    def setUp(self):
        self.old = [text_line("rice"), text_line(LINE, title="Stew"), text_line("beans")]
        self.d = decide_line(Pick(1, LINE), self.old[1], answer(), CATALOG, RULES)

    def test_right_behind_its_own(self):
        new = build_ingredients(self.old, [self.d], CATALOG)
        self.assertEqual([new[0], new[3]], [self.old[0], self.old[2]])
        self.assertEqual([(x["food"]["name"], x["title"]) for x in new[1:3]], [("salt", "Stew"), ("pepper", None)])
        self.assertEqual(new[1]["referenceId"], self.old[1]["referenceId"])
        self.assertEqual(len({x["referenceId"] for x in new}), 4)
        self.assertEqual(select_lines(new[1:3])[0], [])  # done: a second parse sees nothing to do

    def test_only_such_a_line_is_ever_added(self):
        for change in ({"referenceId": None}, {"referenceId": self.old[0]["referenceId"]}, {"food": None}, {"food": food("ghost")}, {"food": SALT}, {"quantity": 1}, {"unit": CUP}, {"title": "x"},
                       {"originalText": "other"}):
            with self.subTest(change):
                d = copy.deepcopy(self.d)
                d.second.update(change)
                with self.assertRaises(BuildError):
                    build_ingredients(self.old, [d], CATALOG)
        rejected = copy.deepcopy(self.d)
        rejected.status = REJECTED
        self.assertEqual(build_ingredients(self.old, [rejected], CATALOG), self.old)

    def test_steps(self):
        ref, other = self.old[1]["referenceId"], self.old[0]["referenceId"]
        steps = [{"text": "a", "ingredientReferences": [{"referenceId": ref}, {"referenceId": other}]}, {"text": "b", "ingredientReferences": [{"referenceId": other}]}, {"text": "c"}]
        before = copy.deepcopy(steps)
        new = link_second_lines(steps, [self.d])
        self.assertEqual([x["referenceId"] for x in new[0]["ingredientReferences"]], [ref, self.d.second["referenceId"], other])
        self.assertEqual((new[1:], steps, self.d.steps), (before[1:], before, 1))


def with_salt(test):
    """Salt and pepper in the made-up Mealie, and what its parser says about the line."""
    test.salt, test.pepper = test.fake.add_food("salt"), test.fake.add_food("pepper")
    test.fake.parse_results[LINE] = result(0, None, test.salt, note="to taste")


class WriteTests(EndToEnd):
    def setUp(self):
        super().setUp()
        with_salt(self)
        self.slug = self.add("Stew", ["2 cups flour", LINE, "1 tbsp sugar"])
        self.recipe = self.fake.recipes[self.slug]
        self.recipe["recipeInstructions"][0]["ingredientReferences"] = [{"referenceId": self.recipe["recipeIngredient"][1]["referenceId"]}]
        self.before = copy.deepcopy(self.recipe)

    def names(self):
        return [x["food"]["name"] if x["food"] else x["note"] for x in self.fake.recipes[self.slug]["recipeIngredient"]]

    def links(self):
        return [[x["referenceId"] for x in s["ingredientReferences"]] for s in self.fake.recipes[self.slug]["recipeInstructions"]]

    def test_write_undo_and_put_back(self):
        out = self.run_parse(self.slug, rules=RULES)
        self.assertFalse(out.review)
        lines = self.fake.recipes[self.slug]["recipeIngredient"]
        self.assertEqual(self.names(), ["flour", "salt", "pepper", "sugar"])
        self.assertEqual(self.links(), [[lines[1]["referenceId"], lines[2]["referenceId"]], []])
        self.assertEqual([s["text"] for s in self.recipe["recipeInstructions"]], [s["text"] for s in self.before["recipeInstructions"]])
        after = copy.deepcopy(lines)
        recipe = self.client.get_recipe(self.slug)
        again = process_recipe(self.client, self.store, recipe, self.catalog(), ParseSettings(rules=RULES), force=True)
        self.assertEqual((again.outcome, self.names()), (NOTHING_TO_DO, ["flour", "salt", "pepper", "sugar"]))  # not split twice
        undo(self.client, self.store, self.slug)
        self.assertEqual(self.fake.recipes[self.slug]["recipeIngredient"], self.before["recipeIngredient"])  # exactly the old list
        self.assertEqual(self.links(), [[self.before["recipeIngredient"][1]["referenceId"]], []])
        take_back_undo(self.client, self.store, self.slug)
        self.assertEqual(self.fake.recipes[self.slug]["recipeIngredient"], after)
        self.assertEqual(self.links()[0], [after[1]["referenceId"], after[2]["referenceId"]])

    def test_an_edit_since_is_asked_about(self):
        self.run_parse(self.slug, rules=RULES)
        live = self.fake.recipes[self.slug]
        live["recipeIngredient"][2]["note"] = "a lot"
        live["updatedAt"] = self.fake.now()
        with self.assertRaises(EditedSince):
            undo(self.client, self.store, self.slug)

    def test_steps_are_only_sent_when_one_links_to_the_line(self):
        self.recipe["recipeInstructions"][0]["ingredientReferences"] = []
        self.run_parse(self.slug, rules=RULES)
        self.assertEqual(set(self.fake.requests[-1]["body"]), {"recipeIngredient", "extras"})

    def test_a_dry_run_an_edit_in_between_and_a_left_line(self):
        out = self.run_parse(self.slug, rules=RULES, dry_run=True)
        self.assertEqual((self.recipe, len(out.write.recipe["recipeIngredient"]), self.fake.count("PATCH")), (self.before, 4, 0))
        recipe = self.client.get_recipe(self.slug)
        self.recipe["updatedAt"] = self.fake.now()
        with self.assertRaises(EditedMeanwhile):
            process_recipe(self.client, self.store, recipe, self.catalog(), ParseSettings(rules=RULES))
        process_recipe(self.client, self.store, self.client.get_recipe(self.slug), self.catalog(), ParseSettings(rules=RULES), leave=frozenset({1}))
        self.assertEqual((self.names(), self.links()), (["flour", LINE, "sugar"], [[self.before["recipeIngredient"][1]["referenceId"]], []]))

    def test_an_answer_without_the_second_line_stops_everything(self):
        real = self.client.patch_recipe

        def loses_one(slug, body, **more):
            got = real(slug, body, **more)
            del got["recipeIngredient"][2]
            return got
        with mock.patch.object(self.client, "patch_recipe", loses_one), self.assertRaises(VerifyError):
            self.run_parse(self.slug, rules=RULES)

    def test_a_recipe_with_an_easy_copy_keeps_the_line(self):
        for pairs in ({"return_value": {self.recipe["id"]: {}}}, {"side_effect": easy.PairsUnreadable(5, "no")}):
            with mock.patch.object(EasyStore, "pairs", **pairs):
                self.assertEqual([bool(d.second) for d in self.run_parse(self.slug, rules=RULES, dry_run=True).decisions], [False] * 3)

    def test_other_measurements_after_it(self):
        self.run_parse(self.slug, rules=RULES)
        settings = measure_feature.MeasureSettings(lines="amount", always=True)
        lines = measure_feature.plan(self.client.get_recipe(self.slug), settings).changes["recipeIngredient"]
        self.assertIn("ml", lines[0]["note"])
        self.assertEqual([x["note"] for x in lines[1:3]], ["to taste", "to taste"])

    def test_a_copy_made_later_and_a_same_recipe(self):
        self.run_parse(self.slug, rules=RULES)
        original = self.client.get_recipe(self.slug)
        target = copy.deepcopy(original)
        for n, x in enumerate(target["recipeIngredient"]):
            x["referenceId"] = f"c{n}"
        self.assertEqual([ref for ref, _ in line_pairs(original, target).values()], ["c0", "c1", "c2", "c3"])
        self.assertEqual(same_recipes.ingredients(original), same_recipes.ingredients(target))
        self.assertIn("pepper", same_recipes.ingredients(original)["foods"])


class CopyTests(SyncTest):
    def test_undo_of_the_split_after_a_copy_was_made_asks_nothing(self):
        """The original gets one line again. That is Companion's own change, so nothing is handed on, and nothing in the copy changes."""
        comp = self.pair_up()
        before = comp.client.get_recipe(self.id)
        after = copy.deepcopy(before)
        after["recipeIngredient"][-1:] = [{**after["recipeIngredient"][-1], "food": {"id": "s", "name": "salt"}, "note": "", "originalText": "x"},
                                          {**after["recipeIngredient"][-1], "food": {"id": "p", "name": "pepper"}, "note": "", "originalText": "x", "referenceId": "new"}]
        for a, b in ((before, after), (after, before)):
            easy_sync.own_write(self.data, a, b, "parse")
            base = EasyStore(self.data).pairs()[self.id]["sync"]
            self.assertEqual([x["ref"] for x in base["original"]["lines"]], [x["referenceId"] for x in b["recipeIngredient"]])
        self.quiet(comp)

    def undone_after_the_copy(self):
        """The copy was made while the original had two lines; then the split was undone: one line there, two in the copy."""
        comp = self.pair_up()
        for recipe, refs in ((self.original(), ("o-s", "o-p")), (self.copied(), ("c-s", "c-p"))):
            before, lines = copy.deepcopy(recipe), recipe["recipeIngredient"]
            for name, ref in zip(("salt", "pepper"), refs):
                item = next((f for f in self.fake.foods if f["name"] == name), None) or self.fake.add_food(name)
                lines.append({**copy.deepcopy(lines[-1]), "quantity": 0, "unit": None, "display": "", "food": copy.deepcopy(item), "note": "to taste", "originalText": LINE, "referenceId": ref})
            self.saved(recipe)
            easy_sync.own_write(self.data, before, copy.deepcopy(recipe), "parse")
        store = EasyStore(self.data)
        pair = store.pairs()[self.id]
        pair["sync"]["refs"].update({"o-s": "c-s", "o-p": "c-p"})
        store.set_pair(self.id, pair)
        before, lines = copy.deepcopy(self.original()), self.original()["recipeIngredient"]
        lines[-2:] = [{**lines[-2], "food": None, "note": LINE, "originalText": None}]
        self.saved(self.original())
        easy_sync.own_write(self.data, before, copy.deepcopy(self.original()), "parse")
        self.quiet(comp)
        return comp

    def ends(self, recipe, n):
        return [((x.get("food") or {}).get("name"), x["note"]) for x in recipe["recipeIngredient"][-n:]]

    def test_an_edit_after_that_undo_does_not_name_pepper_twice(self):
        for text in ("Kosher salt and pepper to taste", "1 tsp salt and pepper", "Salt to taste"):
            with self.subTest(text):
                self.setUp()
                comp = self.undone_after_the_copy()
                count = len(self.copied()["recipeIngredient"])
                self.original()["recipeIngredient"][-1]["note"] = text
                self.saved(self.original())
                self.yes(comp, self.look(comp))
                self.assertEqual(self.ends(self.copied(), 1), [(None, text)])
                self.assertEqual(len(self.copied()["recipeIngredient"]), count - 1)
                self.quiet(comp)

    def test_edited_on_both_sides_the_original_keeps_its_pepper(self):
        comp = self.undone_after_the_copy()
        self.original()["recipeIngredient"][-1]["note"] = "Kosher salt and pepper to taste"
        self.copied()["recipeIngredient"][-2]["quantity"] = 2
        self.saved(self.original()), self.saved(self.copied())
        self.look(comp)
        items = self.queue.of(self.id)
        self.assertTrue(items)
        for item in items:
            self.assertNotIn("to-original", easy_sync.ready_ways(item))

    def test_the_line_goes_from_the_original_and_both_halves_from_the_copy(self):
        comp = self.undone_after_the_copy()
        self.original()["recipeIngredient"].pop()
        self.saved(self.original())
        self.yes(comp, self.look(comp))
        self.assertFalse({"salt", "pepper"} & {name for name, _ in self.ends(self.copied(), 2)})
        self.quiet(comp)

    def test_a_half_that_a_person_changed_stays_in_the_copy(self):
        comp = self.undone_after_the_copy()
        self.copied()["recipeIngredient"][-1]["note"] = "white, to taste"
        self.original()["recipeIngredient"][-1]["note"] = "Kosher salt and pepper to taste"
        self.saved(self.copied()), self.saved(self.original())
        self.look(comp)
        for item in self.queue.of(self.id):
            try:
                self.yes(comp, item)
            except Exception:
                pass
        self.assertEqual(self.ends(self.copied(), 1), [("pepper", "white, to taste")])

    def test_an_edit_of_one_half_in_the_copy_never_takes_the_other_from_the_original(self):
        for change in (lambda lines: lines[-2].update(quantity=2), lambda lines: lines[-1].update(quantity=2), lambda lines: lines.pop(-2), lambda lines: lines.pop()):
            self.setUp()
            comp = self.undone_after_the_copy()
            change(self.copied()["recipeIngredient"])
            self.saved(self.copied())
            self.look(comp)
            for item in self.queue.of(self.id):
                self.assertNotIn("to-original", easy_sync.ready_ways(item))
            self.assertEqual(self.ends(self.original(), 1), [(None, LINE)])


class PageTests(DryRunPageTests):
    def test_what_the_page_shows_is_written_and_undone(self):
        b = self.start()
        with_salt(self)
        slug = self.recipe(lines=["2 cups flour", LINE])
        live = self.fake.recipes[slug]
        live["recipeInstructions"][0]["ingredientReferences"] = [{"referenceId": live["recipeIngredient"][1]["referenceId"]}]
        old = copy.deepcopy(live["recipeIngredient"])
        self.loop.cycle()
        page = b.get("/dry-run").text
        self.assertIn("salt  (note: to taste)  and a second line: pepper  (note: to taste)  (linked in 1 step too)", page)
        button = self.button(page)
        self.press(b, do="real", choose="yes", on=["0", "1"], **button)
        lines = self.fake.recipes[slug]["recipeIngredient"]
        self.assertEqual([x["food"]["name"] for x in lines], ["flour", "salt", "pepper"])
        self.assertIn("pepper", b.get("/history").text)
        undo(self.loop.client, self.loop.store, slug)
        self.assertEqual(self.fake.recipes[slug]["recipeIngredient"], old)

    def test_off_in_the_settings(self):
        b = self.start(SPLIT_TWO_FOODS="false")
        with_salt(self)
        slug = self.recipe(lines=["2 cups flour", LINE])
        self.loop.cycle()
        self.assertNotIn("a second line", b.get("/dry-run").text)
        self.assertEqual(len(self.fake.recipes[slug]["recipeIngredient"]), 2)


for _base in (DryRunPageTests, SyncTest, EndToEnd):  # their own tests run in their own files
    for _name in [n for n in dir(_base) if n.startswith("test_")]:
        for _kind in (PageTests, CopyTests, WriteTests):
            if issubclass(_kind, _base) and _name not in vars(_kind):
                setattr(_kind, _name, None)

del DryRunPageTests, SyncTest, EndToEnd, _base, _kind, _name

if __name__ == "__main__":
    unittest.main()
