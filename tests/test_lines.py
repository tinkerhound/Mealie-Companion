import copy
import unittest
import uuid

from companion.catalog import Catalog, normalize, phrase_in_text
from companion.line_check import numbers
from companion.lines import (ACCEPTED, REJECTED, SKIPPED, UNCHANGED, BuildError, Decision, Pick, Rules,
                             build_ingredients, choose_range_amount, decide_line, decide_lines, is_range,
                             needs_parsing, parsed_line_text, range_amounts,
                             needs_review, second_proof, select_lines, without_bracket, _find_known_food, _in_line_order)


def uid():
    return str(uuid.uuid4())


def unit(name, plural=None, abbr="", aliases=()):
    return {"id": uid(), "name": name, "pluralName": plural, "abbreviation": abbr, "pluralAbbreviation": "",
            "aliases": [{"name": a} for a in aliases], "standardQuantity": 1, "standardUnit": "cup"}


def food(name, plural=None, aliases=()):
    return {"id": uid(), "name": name, "pluralName": plural, "aliases": [{"name": a} for a in aliases]}


CUP = unit("cup", "cups")
TBSP = unit("tablespoon", "tablespoons", "tbsp")
TSP = unit("teaspoon", "teaspoons", "tsp")
GRAM = unit("gram", "grams", "g")
CAN = unit("can", "cans")
FLOUR = food("all-purpose flour", aliases=["flour"])
SUGAR = food("sugar")
SALT = food("salt")
EGG = food("egg", "eggs")
TOMATO = food("tomato", "tomatoes")
LAV_EXTRACT = food("lavender extract")
BROTH = food("chicken broth")
BASIL = food("basil")
BAY_LEAF = food("bay leaf")
CATALOG = Catalog([FLOUR, SUGAR, SALT, EGG, TOMATO, LAV_EXTRACT, BROTH, BASIL, BAY_LEAF], [CUP, TBSP, TSP, GRAM, CAN])


def text_line(note, title=None, **extra):
    line = {"quantity": 0, "unit": None, "food": None, "referencedRecipe": None, "note": note,
            "display": note, "title": title, "originalText": None, "substitutions": [], "referenceId": uid()}
    line.update(extra)
    return line


def result(qty=0, u=None, f=None, note="", avg=0.95, food_conf=0.95, subs=()):
    return {"input": "x",
            "confidence": {"average": avg, "quantity": 1, "unit": 0.9, "food": food_conf, "comment": None},
            "ingredient": {"quantity": qty, "unit": copy.deepcopy(u), "food": copy.deepcopy(f), "note": note,
                           "display": "", "title": None, "originalText": None, "substitutions": list(subs),
                           "referenceId": uid(), "referencedRecipe": None}}


def amount_of(text):
    """(amount, unit) as a parser would read them from the start of the line."""
    first = numbers(text)[0]
    units = Catalog([], [CUP, TBSP, TSP, GRAM, CAN]).units_at_start(text[first.end:])
    return first.value, units[0] if units else None


def decide(text, res, rules=Rules(), line=None):
    line = line or text_line(text)
    return decide_line(Pick(0, text), line, res, CATALOG, rules)


class ParsedLineTextTests(unittest.TestCase):
    def test_already_parsed_line_shown_in_full(self):
        line = text_line("(16 ounces)", quantity=1, unit=unit("bag"), food=food("Oreo Cookies"))
        self.assertEqual(parsed_line_text(line), "1 bag Oreo Cookies (16 ounces)")
        empty_note = text_line("", quantity=4, unit=TBSP, food=food("Butter"))
        self.assertEqual(parsed_line_text(empty_note), "4 tablespoon Butter")
        _, skipped = select_lines([line, empty_note])
        self.assertEqual([d.text for d in skipped], ["1 bag Oreo Cookies (16 ounces)", "4 tablespoon Butter"])


class CatalogTests(unittest.TestCase):
    def test_normalize(self):
        self.assertEqual(normalize("All-Purpose  Flour, sifted"), "all purpose flour sifted")
        self.assertEqual(normalize("Crème Fraîche"), "creme fraiche")

    def test_phrase_in_text(self):
        self.assertTrue(phrase_in_text("all-purpose flour", "2 cups all purpose flour"))
        self.assertTrue(phrase_in_text("cherry tomato", "1 pint cherry tomatoes"))
        self.assertTrue(phrase_in_text("berry", "1 cup berries"))
        self.assertFalse(phrase_in_text("lavender extract", "1 tbsp dried lavender"))

    def test_unit_forms_and_case(self):
        cases = [
            (TBSP, "1 T sugar", True), (TBSP, "1 t sugar", False), (TSP, "1 t salt", True),
            (TSP, "1 T salt", False), (TBSP, "2 tbsp. butter", True), (TBSP, "2 Tbsp butter", True),
            (TSP, "2 Tbsp butter", False), (CUP, "1½cups milk", True), (CUP, "1 c. milk", True),
            (GRAM, "200 g sugar", True), (GRAM, "200g sugar", True), (TSP, "don't stir the salt", False),
            (CUP, "2 cupcakes", False), (CAN, "1 (14 oz) can tomatoes", True),
        ]
        for u, text, want in cases:
            with self.subTest(unit=u["name"], text=text):
                self.assertEqual(CATALOG.unit_in_text(u, text), want)

    def test_find_food_by_name(self):
        self.assertIs(CATALOG.find_food_by_name("Flour"), FLOUR)  # alias
        self.assertIs(CATALOG.find_food_by_name("eggs"), EGG)
        self.assertIs(CATALOG.find_food_by_name("Tomatoes"), TOMATO)
        self.assertIsNone(CATALOG.find_food_by_name("lavender"))


class SelectTests(unittest.TestCase):
    def test_which_lines(self):
        lines = [
            text_line("", title="Dough"),
            text_line("2 cups flour", title="Filling"),
            text_line("1 batch pie crust", referencedRecipe={"id": uid()}),
            text_line("1 cup sugar", unit=CUP, food=SUGAR, quantity=1),
            text_line("   "),
            text_line("cup flour", quantity=2),
            text_line("salt to taste"),
        ]
        picks, skipped = select_lines(lines)
        self.assertEqual([(p.index, p.text) for p in picks], [(1, "2 cups flour"), (6, "salt to taste")])
        reasons = {d.index: d.reason for d in skipped}
        self.assertEqual(reasons[0], "section title only")
        self.assertEqual(reasons[2], "links to another recipe")
        self.assertEqual(reasons[3], "already parsed")
        self.assertEqual(reasons[4], "empty line")
        self.assertIn("amount but no unit", reasons[5])
        self.assertTrue(all(d.status == SKIPPED for d in skipped))
        self.assertTrue(needs_parsing(lines))
        self.assertFalse(needs_parsing(lines[2:4]))


class DecideTests(unittest.TestCase):
    def test_good_line(self):
        d = decide("2 cups flour", result(2, CUP, FLOUR))
        self.assertEqual(d.status, ACCEPTED, d.reason)
        self.assertEqual(d.line["unit"]["id"], CUP["id"])
        self.assertEqual(d.line["food"]["id"], FLOUR["id"])
        self.assertEqual(d.line["display"], "")
        self.assertEqual(d.line["originalText"], "2 cups flour")

    def test_keeps_title_reference_and_original_text(self):
        old = text_line("2 cups flour", title="Dough", originalText="2 cups of flour (sifted)")
        d = decide("2 cups flour", result(2, CUP, FLOUR), line=old)
        self.assertEqual(d.line["title"], "Dough")
        self.assertEqual(d.line["referenceId"], old["referenceId"])
        self.assertEqual(d.line["originalText"], "2 cups of flour (sifted)")

    def test_confidence(self):
        self.assertEqual(decide("2 cups flour", result(2, CUP, FLOUR, avg=0.84)).status, REJECTED)
        self.assertEqual(decide("2 cups flour", result(2, CUP, FLOUR, avg=None)).status, REJECTED)
        self.assertEqual(decide("2 cups flour", result(2, CUP, FLOUR, avg=0.6), Rules(min_confidence=0.5)).status,
                         ACCEPTED)

    def test_ranges(self):
        for text in ("2-3 cups flour", "1 to 2 tsp salt", "½-1 cup sugar", "2 – 3 eggs", "1 or 2 eggs",
                     "1/2 - 3/4 cup sugar"):
            with self.subTest(text=text):
                self.assertTrue(is_range(text))
                self.assertIn("range", decide(text, result(2, CUP, FLOUR)).reason)
        for text in ("1 (14-oz) can tomatoes", "9x13 pan", "1 1/2 cups flour", "2 eggs, beaten"):
            with self.subTest(text=text):
                self.assertFalse(is_range(text))

    def test_range_amounts(self):
        self.assertEqual(range_amounts("4-5 cups water"), (4, 5, "4-5"))
        self.assertEqual(range_amounts("1 to 2 tsp salt"), (1, 2, "1 to 2"))
        self.assertEqual(range_amounts("½-1 cup sugar"), (0.5, 1, "½-1"))
        self.assertEqual(range_amounts("1/2 - 3/4 cup sugar"), (0.5, 0.75, "1/2 - 3/4"))
        self.assertEqual(range_amounts("1 1/2-2 cups flour"), (1.5, 2, "1 1/2-2"))
        self.assertEqual(range_amounts("2,5-3 dl milk"), (2.5, 3, "2,5-3"))
        self.assertIsNone(range_amounts("5-4 cups"))  # not a real range
        self.assertIsNone(range_amounts("2 cups flour"))

    def test_choose_range_amount(self):
        self.assertEqual(choose_range_amount(4, 5, "low", True), 4)
        self.assertEqual(choose_range_amount(4, 5, "high", True), 5)
        self.assertEqual(choose_range_amount(4, 5, "middle", True), 4.5)
        self.assertEqual(choose_range_amount(1, 2, "middle", True), 1.5)
        self.assertEqual(choose_range_amount(0.5, 0.75, "middle", True), 0.75)  # 0.625 -> nearest 1/4
        self.assertEqual(choose_range_amount(0.5, 0.75, "middle-exact", True), 0.625)
        self.assertEqual(choose_range_amount(2, 3, "middle", False), 3)  # whole items, half rounds up
        self.assertEqual(choose_range_amount(2, 3, "middle-exact", False), 2.5)
        self.assertEqual(choose_range_amount(946, 1183, "middle", True), 1065)  # 1064.5 rounds up
        # too small for steps of 1/4: stays in the range, never 0
        self.assertEqual(choose_range_amount(0.125, 0.2, "middle", True), 0.2)

    def test_range_amounts_have_no_more_decimals_than_mealie_keeps(self):
        self.assertEqual(choose_range_amount(1 / 3, 2 / 3, "low", True), 0.333)
        self.assertEqual(choose_range_amount(1 / 3, 2 / 3, "high", True), 0.667)
        self.assertEqual(choose_range_amount(1 / 3, 1 / 2, "middle-exact", True), 0.417)
        self.assertEqual(choose_range_amount(1 / 16, 1 / 8, "middle", True), 0.062)

    def test_range_modes_in_decisions(self):
        text = "4-5 cups (946-1183 ml) water"
        res = result(4, CUP, None, note="(946-1183 ml), water")
        self.assertEqual(decide(text, res).status, REJECTED)  # default: text
        for mode, qty in (("low", 4), ("middle", 4.5), ("middle-exact", 4.5), ("high", 5)):
            with self.subTest(mode=mode):
                d = decide(text, res, Rules(ranges=mode))
                self.assertEqual(d.status, ACCEPTED)
                self.assertEqual(d.line["quantity"], qty)
                self.assertEqual(d.line["unit"]["id"], CUP["id"])
                self.assertTrue(d.line["note"].startswith("recipe says 4-5 cups"))
                self.assertIn("(946-1183 ml)", d.line["note"])
                self.assertTrue(d.review)
                self.assertTrue(needs_review([d]))
        eggs = decide("2-3 eggs", result(2, None, EGG), Rules(ranges="middle"))
        self.assertEqual((eggs.status, eggs.line["quantity"]), (ACCEPTED, 3))
        self.assertEqual(eggs.line["food"]["id"], EGG["id"])
        self.assertTrue(eggs.line["note"].startswith("recipe says 2-3"))
        plain = decide("2 cups flour", result(2, CUP, FLOUR), Rules(ranges="middle"))
        self.assertFalse(plain.review)
        self.assertFalse(needs_review([plain]))

    def test_unit_must_be_known_and_in_text(self):
        self.assertIn("never created", decide("2 knobs butter", result(2, {"name": "knob"}, None)).reason)
        stranger = unit("cup")
        self.assertIn("not a unit in Mealie", decide("2 cups flour", result(2, stranger, FLOUR)).reason)
        d = decide("1 T sugar", result(1, TSP, SUGAR))  # fuzzy match picked the wrong spoon
        self.assertEqual(d.status, REJECTED)
        self.assertIn("does not appear", d.reason)

    def test_quantity_sanity(self):
        self.assertIn("no amount", decide("2 cups flour", result(0, CUP, FLOUR)).reason)
        self.assertIn("does not contain", decide("salt", result(1, None, SALT)).reason)
        self.assertEqual(decide("an egg", result(1, None, EGG)).status, ACCEPTED)
        self.assertEqual(decide("one tomato", result(1, None, TOMATO)).status, ACCEPTED)
        self.assertIn("negative", decide("2 eggs", result(-2, None, EGG)).reason)
        self.assertIn("not a number", decide("2 eggs", result("2", None, EGG)).reason)

    def test_food_must_be_in_text(self):
        d = decide("1 tbsp dried lavender", result(1, TBSP, LAV_EXTRACT))
        self.assertEqual(d.status, REJECTED)
        self.assertIn("lavender extract", d.reason)
        self.assertIn("did not list", decide("2 eggs", result(2, None, food("egg"))).reason)

    def test_unknown_food_kept_in_note_by_default(self):
        d = decide("2 cups blackberries, fresh", result(2, CUP, {"name": "blackberries"}, note="fresh"))
        self.assertEqual(d.status, ACCEPTED)
        self.assertIsNone(d.line["food"])
        self.assertEqual(d.line["note"], "blackberries, fresh")
        self.assertIsNone(d.create_food)

    def test_unknown_food_created_when_allowed(self):
        rules = Rules(create_foods=True)
        d = decide("2 cups blackberries", result(2, CUP, {"name": "blackberries"}), rules)
        self.assertEqual((d.status, d.create_food), (ACCEPTED, "blackberries"))
        self.assertEqual(d.fallback_line["note"], "blackberries")

    def test_new_food_refused_for_bad_names(self):
        rules = Rules(create_foods=True)
        for name, text in (("14 oz tomatoes", "1 can 14 oz tomatoes"), ("basil", "2 tbsp parsley"),
                           ("onion chopped", "1 onion chopped"),
                           ("dry lavender buds", "1 tablespoon (2 g) dry lavender buds")):
            with self.subTest(name=name):
                d = decide(text, result(1, None, {"name": name}), rules)
                self.assertIsNone(d.create_food)
        low = decide("2 cups blackberries", result(2, CUP, {"name": "blackberries"}, food_conf=0.5), rules)
        self.assertIsNone(low.create_food)

    def test_leaves_that_are_a_food_themselves(self):
        catalog = Catalog([food("curry"), food("grapes"), food("celery"), food("ginger"), BASIL], [])
        for name in ("curry leaves", "fresh curry leaves", "grape leaves", "celery leaves", "stem ginger"):
            with self.subTest(name=name):
                self.assertEqual(_find_known_food(name, f"10 {name}", catalog), (None, ""))
        self.assertEqual(_find_known_food("basil leaves", "10 basil leaves", catalog), (BASIL, "leaves"))

    def test_detail_word_links_to_existing_food(self):
        water, oregano, banana, pepper, onion = (food("water"), food("Oregano"), food("banana", "bananas"),
                                                 food("black pepper"), food("onion"))
        catalog = Catalog([water, oregano, banana, pepper, onion, BASIL, BAY_LEAF], [CUP, TSP])
        for name, text, linked, note in (
                ("warm water", "1 1/2 cups warm water", water, "warm"),
                ("hot water", "1 cup hot water", water, "hot"),
                ("dried oregano", "1 teaspoon dried oregano", oregano, "dried"),
                ("ripe bananas", "3 ripe bananas", banana, "ripe"),
                ("chopped onion", "1 chopped onion", onion, "chopped"),
                ("finely chopped onion", "1 finely chopped onion", onion, "finely chopped"),
                ("freshly ground black pepper", "1 teaspoon freshly ground black pepper", pepper, "freshly ground"),
                ("dried bay leaves", "2 dried bay leaves", BAY_LEAF, "dried"),
                ("fresh basil leaves", "4 fresh basil leaves", BASIL, "fresh leaves")):
            for create in (False, True):
                with self.subTest(name=name, create=create):
                    d = decide_line(Pick(0, text), text_line(text), result(*amount_of(text), {"name": name}), catalog,
                                    Rules(create_foods=create))
                    self.assertEqual(d.status, ACCEPTED)
                    self.assertEqual(d.line["food"], linked)
                    self.assertEqual(d.line["note"], note)
                    self.assertIsNone(d.create_food)

    def test_detail_word_keeps_the_rest_of_the_note(self):
        d = decide("2 cups fresh basil, torn", result(2, CUP, {"name": "fresh basil"}, note="torn"))
        self.assertEqual((d.line["food"], d.line["note"]), (BASIL, "fresh, torn"))

    def test_a_food_with_the_whole_name_goes_first(self):
        water, warm = food("water"), food("warm water")
        d = decide_line(Pick(0, "1 cup warm water"), text_line("1 cup warm water"),
                        result(1, CUP, {"name": "warm water"}), Catalog([water, warm], [CUP]), Rules())
        self.assertEqual((d.line["food"], d.line["note"]), (warm, ""))

    def test_other_products_keep_their_whole_name(self):
        plain = ("sauce", "dog", "mustard", "milk", "cranberries", "red pepper", "yogurt", "virgin olive oil",
                 "firm tofu", "curd cottage cheese", "cottage cheese", "grain rice", "rice", "wheat", "beef",
                 "pressed olive oil", "sesame oil", "tomatoes", "flake oats")
        catalog = Catalog([food(n) for n in plain], [CUP])
        for name in ("hot sauce", "hot dog", "dry mustard", "dry milk", "dried cranberries", "crushed red pepper",
                     "frozen yogurt", "extra virgin olive oil", "extra firm tofu", "small curd cottage cheese",
                     "medium grain rice", "shredded wheat", "minced beef", "cold pressed olive oil",
                     "toasted sesame oil", "dried tomatoes", "large flake oats"):
            for create in (False, True):
                with self.subTest(name=name, create=create):
                    d = decide(f"1 cup {name}", result(1, CUP, {"name": name}), Rules(create_foods=create))
                    e = decide_line(Pick(0, f"1 cup {name}"), text_line(f"1 cup {name}"),
                                    result(1, CUP, {"name": name}), catalog, Rules(create_foods=create))
                    for got in (d, e):  # never the shorter food
                        self.assertEqual(got.create_food, name if create else None)
                        self.assertIsNone(got.line["food"])
                        self.assertEqual((got.fallback_line or got.line)["note"], name)

    def test_new_food_gets_the_plain_name(self):
        rules = Rules(create_foods=True)
        for name, text, new, note in (("dried oregano", "1 tsp dried oregano", "oregano", "dried"),
                                      ("ripe bananas", "3 ripe bananas", "bananas", "ripe"),
                                      ("fresh Jalapeño", "1 fresh Jalapeño", "Jalapeño", "fresh"),
                                      ("chopped onion", "1 chopped onion", "onion", "chopped")):
            with self.subTest(name=name):
                text += ", to taste"
                d = decide(text, result(*amount_of(text), {"name": name}, note="to taste"), rules)
                self.assertEqual((d.status, d.create_food), (ACCEPTED, new))
                self.assertEqual(d.line["note"], f"{note}, to taste")
                self.assertEqual(d.fallback_line["note"], f"{name}, to taste")
                self.assertIsNone(d.fallback_line["food"])
                text = text.removesuffix(", to taste")
                old = text_line(text)
                d = decide(text, result(*amount_of(text), {"name": name}), rules, old)
                made = food(new)
                self.assertEqual(build_ingredients([old], [d], CATALOG, {new: made})[0]["food"], made)
                kept = build_ingredients([old], [d], CATALOG, {new: None})[0]
                self.assertEqual((kept["food"], kept["note"]), (None, name))
        self.assertIsNone(decide("1 tsp dried oregano", result(1, TSP, {"name": "dried oregano"})).create_food)
        low = decide("3 ripe bananas", result(3, None, {"name": "ripe bananas"}, food_conf=0.5), rules)
        self.assertIsNone(low.create_food)

    def test_part_word_links_to_existing_food(self):
        d = decide("2 large basil leaves", result(2, None, {"name": "basil leaves"}, note="large"),
                   Rules(create_foods=True))
        self.assertEqual(d.status, ACCEPTED)
        self.assertEqual(d.line["food"]["id"], BASIL["id"])
        self.assertEqual(d.line["note"], "large, leaves")
        self.assertIsNone(d.create_food)

    def test_part_word_never_creates_food(self):
        rules = Rules(create_foods=True)
        for name, text in (("lavender buds", "1 tbsp lavender buds"), ("thyme sprigs", "3 thyme sprigs"),
                           ("celery stalks", "2 celery stalks")):
            with self.subTest(name=name):
                d = decide(text, result(*amount_of(text), {"name": name}), rules)
                self.assertIsNone(d.create_food)
                self.assertIsNone(d.line["food"])
                self.assertIn(name, d.line["note"])

    def test_leaves_matches_leaf(self):
        d = decide("2 bay leaves", result(2, None, {"name": "bay leaves"}), Rules(create_foods=True))
        self.assertEqual(d.line["food"]["id"], BAY_LEAF["id"])
        self.assertEqual(d.line["note"], "")
        self.assertTrue(phrase_in_text("bay leaf", "2 bay leaves"))
        self.assertTrue(phrase_in_text("loaves", "1 loaf"))

    def test_unmatched_food_found_by_alias(self):
        d = decide("2 cups flour", result(2, CUP, {"name": "flour"}), Rules(create_foods=True))
        self.assertEqual(d.line["food"]["id"], FLOUR["id"])
        self.assertIsNone(d.create_food)

    def test_to_taste(self):
        self.assertEqual(decide("salt to taste", result(0, None, SALT, note="to taste")).status, ACCEPTED)
        self.assertEqual(decide("salt to taste", result(0, None, None, note="salt to taste")).status, UNCHANGED)

    def test_substitutions(self):
        subs = [{"substituteFoodId": BROTH["id"], "note": None}]
        old = text_line("1 cup stock", substitutions=[{"substituteFoodId": None, "note": "mine"}])
        d = decide("1 cup stock", result(1, CUP, None, note="stock", subs=subs), line=old)
        self.assertEqual(d.line["substitutions"], [{"substituteFoodId": None, "note": "mine"}])

    def test_count_mismatch(self):
        with self.assertRaises(ValueError):
            decide_lines([Pick(0, "a")], [], [text_line("a")], CATALOG, Rules())


class WrongTypesTests(unittest.TestCase):
    """An answer of the parser that is no answer: the line stays, with a reason, and nothing breaks."""

    def test_a_line_with_the_wrong_kind_of_answer_is_rejected(self):
        good = result(2, CUP, FLOUR)
        self.assertEqual(decide("2 cups flour", good).status, ACCEPTED)
        for part, key, wrong in [("ingredient", k, w) for k, bad in {
                "quantity": ("2", [2], True, float("inf"), float("nan")), "unit": (2, "cup", ["cup"], True, {"id": ["a"], "name": "cup"}, {"name": 5}),
                "food": (1.5, "flour", [FLOUR], {"id": 5, "name": "flour"}), "note": (5, ["x"], {"a": 1}, True),
                "substitutions": (5, "x", [None], [5], [{"note": 5}], [{"substituteFood": "x"}])}.items() for w in bad] + [
                ("confidence", k, w) for k in ("average", "food") for w in ("high", [1], float("nan"), True)]:
            with self.subTest(key, wrong=wrong):
                answer = copy.deepcopy(good)
                answer[part][key] = wrong
                d = decide("2 cups flour", answer)
                self.assertEqual(d.status, REJECTED)
                self.assertTrue(d.reason)
        for answer in (None, "text", 5, [], {"ingredient": "x"}, {"ingredient": [1]}, {**good, "confidence": 0.9}):
            d = decide("2 cups flour", answer)
            self.assertEqual((d.status, bool(d.reason)), (REJECTED, True), answer)


class BuildTests(unittest.TestCase):
    def setUp(self):
        self.old = [text_line("", title="Dough"), text_line("2 cups flour"), text_line("2-3 cups sugar"),
                    text_line("2 cups blackberries"), text_line("salt to taste")]
        picks, _ = select_lines(self.old)
        parsed = [result(2, CUP, FLOUR), result(2, CUP, SUGAR), result(2, CUP, {"name": "blackberries"}),
                  result(0, None, None, note="salt to taste")]
        self.decisions = decide_lines(picks, parsed, self.old, CATALOG, Rules(create_foods=True))

    def test_statuses(self):
        self.assertEqual([d.status for d in self.decisions], [ACCEPTED, REJECTED, ACCEPTED, UNCHANGED])
        self.assertTrue(needs_review(self.decisions))

    def test_build_with_created_food(self):
        made = food("blackberries")
        new = build_ingredients(self.old, self.decisions, CATALOG, {"blackberries": made})
        self.assertEqual(len(new), 5)
        self.assertEqual([l["referenceId"] for l in new], [l["referenceId"] for l in self.old])
        self.assertEqual(new[0], self.old[0])
        self.assertEqual(new[2], self.old[2])  # rejected: unchanged, byte for byte
        self.assertEqual(new[4], self.old[4])
        self.assertEqual(new[1]["food"]["id"], FLOUR["id"])
        self.assertEqual(new[3]["food"]["id"], made["id"])

    def test_build_when_food_creation_failed(self):
        new = build_ingredients(self.old, self.decisions, CATALOG, {})
        self.assertIsNone(new[3]["food"])
        self.assertEqual(new[3]["note"], "blackberries")

    def test_old_list_not_modified(self):
        before = copy.deepcopy(self.old)
        build_ingredients(self.old, self.decisions, CATALOG, {})
        self.assertEqual(self.old, before)

    def test_safety_checks(self):
        def tampered(change):
            ds = copy.deepcopy(self.decisions)
            change(ds[0].line)
            return ds

        cases = [
            (lambda l: l.update(food={"name": "flour"}), "without an id"),
            (lambda l: l.update(unit={**CUP, "id": uid()}), "not known"),
            (lambda l: l.update(referenceId=uid()), "referenceId"),
            (lambda l: l.update(title="New"), "title"),
        ]
        for change, message in cases:
            with self.subTest(message=message):
                with self.assertRaises(BuildError) as ctx:
                    build_ingredients(self.old, tampered(change), CATALOG, {})
                self.assertIn(message, str(ctx.exception))



CREAM, YOGURT = food("sour cream"), food("Greek yogurt")
BUTTER, UNSALTED = food("butter"), food("unsalted butter")
SECOND = Catalog([CREAM, YOGURT, BUTTER, UNSALTED, FLOUR, EGG], [CUP, TBSP, TSP, GRAM, CAN])

STOCK, MILK, OAT, WATER, PEPPER = food("stock"), food("milk"), food("oat milk"), food("water"), food("pepper")
RED, WHITE, HALF, LEMON = food("red wine"), food("white wine"), food("half and half"), food("lemon juice")
SWAPS = Catalog([CREAM, YOGURT, BUTTER, UNSALTED, FLOUR, SALT, STOCK, BROTH, MILK, OAT, WATER, PEPPER, RED, WHITE, HALF, LEMON], [CUP, TBSP, TSP, GRAM, CAN])


class AlternativeTests(unittest.TestCase):
    """What the recipe says can be used in place of a food becomes a substitute in Mealie."""

    def of(self, text, res, rules=Rules(), **old):
        d = decide_line(Pick(0, text), text_line(text, **old), res, SWAPS, rules)
        return d, [SWAPS.foods[x["substituteFoodId"]]["name"] for x in (d.line or {}).get("substitutions") or [] if x["substituteFoodId"]]

    def by_parser(self, *foods, notes=()):
        return [{"substituteFoodId": f["id"], "note": None} for f in foods] + [{"substituteFoodId": None, "note": n} for n in notes]

    def test_in_brackets(self):
        for text, note, names in (
                ("1 cup sour cream (or Greek yogurt)", "or Greek yogurt", ["Greek yogurt"]), ("1 cup sour cream (or use Greek yogurt instead)", "or use Greek yogurt instead", ["Greek yogurt"]),
                ("1 cup sour cream (Greek yogurt works too)", "Greek yogurt works too", ["Greek yogurt"]), ("1 cup sour cream (or milk or oat milk)", "or milk or oat milk", ["milk", "oat milk"]),
                ("1 cup sour cream, softened (or half and half)", "softened, or half and half", ["half and half"]), ("1 cup sour cream (or melted butter), cold", "or melted butter, cold", ["butter"])):
            for said in (note, note.partition(", or")[0] if ", or" in note else "cold" if "cold" in note else ""):  # the parser may leave the bracket out of the note
                with self.subTest(text, note=said):
                    d, got = self.of(text, result(1, CUP, CREAM, note=said))
                    self.assertEqual((d.status, got, d.instead), (ACCEPTED, names, tuple(names)))
                    self.assertEqual(sorted(normalize(d.line["note"]).split()), sorted(normalize(note).split()))  # there, and not twice

    def test_only_the_words(self):
        for said in ("or 1 Tbsp lemon juice", "or to taste", "or more", "or any nut you like", "or sour cream", "or milk and water", "or crème fraîche", "or milk or 2 cups kefir", "or milk or more", "or milk or any nut you like", "or milk, whole", "or milk, chilled", "and milk", "plus milk",
                     "milk", "not milk", "like milk"):
            with self.subTest(said):
                d, got = self.of(f"1 cup sour cream ({said})", result(1, CUP, CREAM, note=said, subs=self.by_parser(MILK)), Rules(create_foods=True))
                self.assertEqual((d.status, got, d.line["note"], d.create_food), (ACCEPTED, [], said, None))

    def test_one_that_mealie_does_not_have(self):
        ghee, sausage = food("ghee"), food("pork sausage")
        catalog = Catalog([*SWAPS.foods.values(), ghee, sausage, food("turkey"), food("chicken")], SWAPS.units.values())
        for text, main, subs, names, note in (
                ("1 cup butter, ghee or schmaltz", BUTTER, [ghee], ["ghee"], "ghee or schmaltz"), ("1 cup butter, schmaltz, or ghee", BUTTER, [ghee], ["ghee"], "schmaltz, or ghee"),
                ("1 cup butter, ghee or vegan spread", BUTTER, [ghee], ["ghee"], "ghee or vegan spread"), ("1 cup butter (or ghee or schmaltz)", BUTTER, [], ["ghee"], "or ghee or schmaltz"),
                ("1 cup butter or turkey or pork sausage", BUTTER, [ghee], ["pork sausage"], "or turkey or pork sausage"),  # turkey sausage?
                ("1 cup butter, ghee or 2 tablespoons schmaltz", BUTTER, [ghee], [], "ghee or 2 tablespoons schmaltz"), ("1 cup butter, ghee or to taste", BUTTER, [ghee], [], "ghee or to taste"),
                ("1 cup butter, ghee or more", BUTTER, [ghee], [], "ghee or more"), ("1 cup butter, ghee or any oil you like", BUTTER, [ghee], [], "ghee or any oil you like"),
                ("1 cup chicken, ground or turkey", food("chicken"), [ghee], [], "ground or turkey"), ("1 cup butter with schmaltz (or ghee or suet)", BUTTER, [], [], "with schmaltz, or ghee or suet")):
            with self.subTest(text):
                main = catalog.find_food_by_name(main["name"])
                d = decide_line(Pick(0, text), text_line(text), result(1, CUP, main, note="with schmaltz" if "with" in text else "", subs=self.by_parser(*subs)), catalog, Rules())
                self.assertEqual((d.status, list(d.instead), d.line and d.line["note"]), (ACCEPTED, names, note), d.reason)

    def test_it_may_belong_to_something_else(self):
        d, got = self.of("1 cup milk with butter (or water)", result(1, CUP, MILK, note="with butter, or water"))
        self.assertEqual((d.status, got), (ACCEPTED, []))
        d, got = self.of("1 cup chicken (or butter) broth", result(1, CUP, BROTH, note="or butter"))
        self.assertEqual((d.status, got), (ACCEPTED, []))
        d, got = self.of("1 cup milk with butter or water", result(1, CUP, MILK, note="with butter", subs=self.by_parser(WATER)))
        self.assertEqual((d.status, got), (REJECTED, []))  # "water" would be lost

    def test_without_brackets(self):
        for text, main, subs, names, note in (
                ("1 cup stock or chicken broth", STOCK, self.by_parser(BROTH), ["chicken broth"], "or chicken broth"),
                ("1 cup stock, chicken broth, or water", STOCK, self.by_parser(BROTH, WATER), ["chicken broth", "water"], "chicken broth, or water"),
                ("1 cup red or white wine", RED, self.by_parser(WHITE), ["white wine"], "or white wine"),
                ("1 cup stock or 2 cups water", STOCK, self.by_parser(notes=["2 cups water"]), [], "or 2 cups water"),
                ("1 cup stock or broth", STOCK, self.by_parser(BROTH), [], "or broth")):  # Mealie's guess: broth is not chicken broth
            with self.subTest(text):
                d, got = self.of(text, result(1, CUP, main, subs=subs))
                self.assertEqual((d.status, got, d.line and d.line["note"]), (ACCEPTED, names, note))

    def test_a_word_that_belongs_to_both_names(self):
        chicken, beef, veg, lemon = food("chicken"), food("beef stock"), food("vegetable broth"), food("lemon", "lemons")
        catalog = Catalog([chicken, beef, veg, lemon, WATER, BROTH, STOCK], [CUP])
        for text, main, subs in (("1 cup chicken or beef stock", chicken, [beef]), ("1 cup chicken (or beef) stock", chicken, []), ("1 cup lemon or lime juice", lemon, []),
                                 ("1 cup chicken, beef or vegetable broth", chicken, [veg])):
            with self.subTest(text):  # it is not chicken
                d = decide_line(Pick(0, text), text_line(text), result(1, CUP, main, subs=self.by_parser(*subs)), catalog, Rules())
                self.assertEqual((d.status, "only a part of the name" in d.reason), (REJECTED, True), d.reason)
        for text, main, subs, names in (("1 cup water or chicken or vegetable broth", WATER, [BROTH, veg], [BROTH["id"], veg["id"]]), ("1 cup water, chicken or vegetable broth", WATER, [BROTH, veg], [BROTH["id"], veg["id"]]),
                                        ("1 cup water (or chicken or vegetable broth)", WATER, [], [BROTH["id"], veg["id"]]), ("1 cup water or vegetable broth", WATER, [veg], [veg["id"]]),
                                        ("1 cup water or chicken or beef stock", WATER, [chicken, beef], [beef["id"]]),  # no chicken stock here, and broth is not the same
                                        ("1 cup chicken (or lemon)", chicken, [], [lemon["id"]])):
            with self.subTest(text):  # and never chicken in place of water
                d = decide_line(Pick(0, text), text_line(text), result(1, CUP, main, subs=self.by_parser(*subs)), catalog, Rules())
                self.assertEqual((d.status, [x["substituteFoodId"] for x in (d.line or {}).get("substitutions") or []]), (ACCEPTED, names), d.reason)
                self.assertIn("or ", d.line["note"])

    def test_the_last_word_goes_with_both(self):
        chicken, meat, c_stock, b_stock, veg, juice, lime = (food("chicken"), food("beef"), food("chicken stock"), food("beef stock"), food("vegetable broth"), food("lemon juice"),
                                                             food("lime juice"))
        catalog = Catalog([chicken, meat, c_stock, b_stock, veg, BROTH, juice, lime, RED, WHITE, WATER, food("lemon"), food("red wine vinegar")], [CUP, TBSP, TSP, CAN])
        unknown = {"name": "dry red"}
        for text, unit_, main, note, name, names, kept in (
                ("2 cups chicken or beef stock", CUP, chicken, "", "chicken stock", ["beef stock"], "or beef stock"),
                ("2 cups chicken or beef stock", CUP, c_stock, "", "chicken stock", ["beef stock"], "or beef stock"),
                ("2 cups chicken or beef stock", CUP, b_stock, "", "chicken stock", ["beef stock"], "or beef stock"),
                ("2 cups chicken (or beef) stock, hot", CUP, chicken, "hot", "chicken stock", ["beef stock"], "or beef stock, hot"),
                ("2 cups chicken or mushroom stock", CUP, chicken, "", "chicken stock", [], "or mushroom stock"),
                ("2 cups chicken or vegetable stock", CUP, chicken, "", "chicken stock", [], "or vegetable stock"),  # there is only vegetable broth
                ("2 cups chicken, beef or vegetable broth", CUP, chicken, "", "", [], ""),  # no beef broth
                ("2 cups low-sodium chicken or vegetable broth", CUP, {"name": "low-sodium chicken"}, "", "chicken broth", ["vegetable broth"], "low sodium, or vegetable broth"),
                ("2 Tbsp fresh lemon or lime juice", TBSP, food("lemon"), "", "lemon juice", ["lime juice"], "fresh, or lime juice"),
                ("2 cups dry red or white wine", CUP, unknown, "", "red wine", ["white wine"], "dry, or white wine")):
            if main.get("id"):
                main = next(f for f in catalog.foods.values() if f["name"] == main["name"])
            with self.subTest(text, parser=main["name"]):
                d = decide_line(Pick(0, text), text_line(text), result(2, unit_, main, note=note), catalog, Rules(create_foods=True))
                if not name:
                    self.assertEqual(d.status, REJECTED)
                    continue
                self.assertEqual((d.status, d.line["food"]["name"], list(d.instead), d.line["note"], d.line["originalText"]), (ACCEPTED, name, names, kept, text), d.reason)
                self.assertEqual((d.create_food, d.unknown_food, d.no_food, [catalog.foods[x["substituteFoodId"]]["name"] for x in d.line["substitutions"]]), (None, "", "", names))
        for text, unit_, main in (
                ("2 cups cooked chicken or beef stock", CUP, chicken), ("2 cups chicken or beef stock cubes", CUP, chicken), ("2 cups chicken, skinless, or beef stock", CUP, chicken),
                ("2 lemon or lime juice", None, food("lemon")), ("2 Tbsp lemon or bottled lemon juice", TBSP, food("lemon")), ("2 cups chicken or 1 cup beef stock", CUP, chicken),
                ("2 cups chicken or more beef stock", CUP, chicken), ("2 cups chicken and veal or beef stock", CUP, chicken), ("2 cups mushroom or beef stock", CUP, {"name": "mushroom"}),
                ("2 cups red wine or cider vinegar", CUP, RED)):
            if main.get("id"):
                main = next(f for f in catalog.foods.values() if f["name"] == main["name"])
            with self.subTest(text):  # not certain: never one of the names with the shared word
                d = decide_line(Pick(0, text), text_line(text), result(2, unit_, main), catalog, Rules(create_foods=True))
                self.assertNotIn(((d.line or {}).get("food") or {}).get("name"), ("chicken stock", "lemon juice", "red wine vinegar", "chicken"))
                self.assertIsNone(d.create_food)

    def test_three_names_with_or_between_all(self):
        stocks = [food("chicken"), food("beef"), *(food(f"{x} stock") for x in ("chicken", "beef", "vegetable")), WATER, food("onion"), food("lemon"), *(food(f"{x} juice") for x in ("lemon", "lime", "orange"))]
        without = [f for f in stocks if f["name"] != "beef stock"]
        for foods, text, said, name, names, note in (
                (stocks, "2 cups chicken or beef or vegetable stock", "chicken", "chicken stock", ("beef stock", "vegetable stock"), "or beef or vegetable stock"),
                (stocks, "2 cups chicken or beef or vegetable stock", "vegetable stock", "chicken stock", ("beef stock", "vegetable stock"), "or beef or vegetable stock"),
                (stocks, "2 cups chicken, or beef, or vegetable stock", "chicken", "chicken stock", ("beef stock", "vegetable stock"), "or beef, or vegetable stock"),
                (stocks, "2 cups lemon or lime or orange juice", "lemon", "lemon juice", ("lime juice", "orange juice"), "or lime or orange juice"),
                (without, "2 cups chicken or beef or vegetable stock", "chicken", "chicken stock", ("vegetable stock",), "or beef or vegetable stock"),
                (stocks, "2 cups onion or chicken or beef stock", "onion", "", (), ""),
                (stocks, "2 cups chicken or 1 cup beef or vegetable stock", "chicken", "", (), ""),
                (stocks, "2 cups chicken or any other or vegetable stock", "chicken", "", (), "")):
            with self.subTest(text, parser=said, foods=len(foods)):
                d = decide_line(Pick(0, text), text_line(text), result(2, CUP, next(f for f in foods if f["name"] == said)), Catalog(foods, [CUP]), Rules(create_foods=True))
                self.assertIsNone(d.create_food)
                if name:
                    self.assertEqual((d.status, d.line["food"]["name"], d.instead, d.line["note"]), (ACCEPTED, name, names, note), d.reason)
                else:
                    self.assertNotIn(((d.line or {}).get("food") or {}).get("name"), ("chicken", "chicken stock"), d.reason)
                    self.assertNotIn("chicken", d.instead)

    def test_two_words_that_may_belong_to_both(self):
        """"White or red wine vinegar" is no white vinegar, and "chicken or beef bone broth" no plain broth."""
        plain = [food(n) for n in ("chicken", "white wine", "white vinegar", "red wine vinegar", "rice wine vinegar", "chicken broth", "beef bone broth", "chicken stock", "beef stock")]
        whole = [food("white wine vinegar"), food("chicken bone broth")]
        for text, unit_, parsed, name, names in (
                ("2 Tbsp white or red wine vinegar", TBSP, ("white vinegar", "white wine", "white"), "white wine vinegar", ("red wine vinegar",)),
                ("2 Tbsp white or rice wine vinegar", TBSP, ("white vinegar", "white"), "white wine vinegar", ("rice wine vinegar",)),
                ("2 cups chicken or beef bone broth", CUP, ("chicken broth", "chicken"), "chicken bone broth", ("beef bone broth",))):
            for said in parsed:
                for known in (True, False):
                    with self.subTest(text, parser=said, known=known):
                        catalog = Catalog([*plain, *(whole if known else [])], [CUP, TBSP])
                        main = next((f for f in catalog.foods.values() if f["name"] == said), {"name": said})
                        d = decide_line(Pick(0, text), text_line(text), result(2, unit_, main), catalog, Rules(create_foods=True))
                        self.assertIsNone(d.create_food)
                        if known:
                            self.assertEqual((d.status, d.line["food"]["name"], d.instead), (ACCEPTED, name, names), d.reason)
                        else:
                            self.assertIsNone((d.line or {}).get("food"), d.reason)
        text = "2 cups chicken or low-sodium beef stock"
        d = decide_line(Pick(0, text), text_line(text), result(2, CUP, plain[0]), Catalog(plain, [CUP]), Rules())
        self.assertEqual((d.status, d.line["food"]["name"]), (ACCEPTED, "chicken stock"), d.reason)

    def test_three_names_with_the_same_last_word(self):
        catalog = Catalog([food("chicken"), BROTH, food("beef broth"), food("vegetable broth")], [CUP])
        for text, words in (("1 cup chicken, beef or vegetable broth", "beef or vegetable broth"), ("1 cup chicken, beef, or vegetable broth", "beef, or vegetable broth")):
            with self.subTest(text):
                d = decide_line(Pick(0, text), text_line(text), result(1, CUP, next(iter(catalog.foods.values()))), catalog, Rules())
                self.assertEqual((d.status, d.line["food"]["name"], d.instead, d.line["note"]), (ACCEPTED, "chicken broth", ("beef broth", "vegetable broth"), words))

    def test_two_foods_with_the_whole_name(self):
        text = "2 cups chicken or beef stock"
        catalog = Catalog([food("chicken"), food("chicken stock"), food("Chicken base", aliases=["chicken stock"]), food("beef stock")], [CUP])
        d = decide_line(Pick(0, text), text_line(text), result(2, CUP, next(iter(catalog.foods.values()))), catalog, Rules())
        self.assertEqual(d.status, REJECTED)

    def test_salt_and_pepper(self):
        """Mealie's parser says that pepper can replace the salt."""
        for text in ("salt and pepper", "salt & pepper", "salt, pepper", "salt plus pepper", "salt and pepper or water", "salt and/or pepper"):
            with self.subTest(text):
                d, got = self.of(text, result(0, None, SALT, subs=self.by_parser(PEPPER)))
                self.assertEqual((d.status, got), (REJECTED, []))

    def test_by_hand_and_an_older_mealie(self):
        text, mine = "1 cup sour cream (or Greek yogurt)", [{"substituteFoodId": MILK["id"], "note": "mine"}]
        d, _ = self.of(text, result(1, CUP, CREAM), substitutions=copy.deepcopy(mine))
        self.assertEqual((d.line["substitutions"], d.instead, d.line["note"]), (mine, (), "or Greek yogurt"))
        old = text_line(text)
        del old["substitutions"]
        d = decide_line(Pick(0, text), old, result(1, CUP, CREAM), SWAPS, Rules())
        self.assertEqual((d.status, d.line["substitutions"], d.instead, d.line["note"]), (ACCEPTED, [], (), "or Greek yogurt"))

    def test_a_food_that_mealie_does_not_have(self):
        text, res = "1 cup kefir (or Greek yogurt)", result(1, CUP, {"name": "kefir"}, note="or Greek yogurt")
        d, got = self.of(text, res)  # nothing to be a substitute for
        self.assertEqual((d.status, got, d.line["note"]), (ACCEPTED, [], "kefir, or Greek yogurt"))
        d, got = self.of(text, res, Rules(create_foods=True))
        self.assertEqual((d.create_food, got, d.fallback_line["substitutions"]), ("kefir", ["Greek yogurt"], []))

    def test_two_foods_with_that_name(self):
        catalog = Catalog([CREAM, YOGURT, food("Yoghurt", aliases=["greek yogurt"])], [CUP])
        text = "1 cup sour cream (or Greek yogurt)"
        self.assertEqual(decide_line(Pick(0, text), text_line(text), result(1, CUP, CREAM), catalog, Rules()).line["substitutions"], [])


GILL = unit("gill", "gills")
OUNCE = unit("ounce", "ounces", "oz")
POUND = unit("pound", "pounds", "lb")
BUTTER_, PEANUT, CHEDDAR = food("butter"), food("peanut"), food("cheddar cheese", aliases=["cheddar"])
CRUMBS, RED_ONION, ONION = food("bread crumbs"), food("red onion"), food("onion")


class DashTests(unittest.TestCase):
    """What stands behind a dash with spaces around it is a remark, when that is certain. Issue #185."""

    def go(self, text, res, foods=(), units=(), rules=Rules(create_foods=True)):
        catalog = Catalog([FLOUR, SUGAR, SALT, BUTTER_, *foods], [CUP, TBSP, TSP, OUNCE, POUND, *units])
        return decide_line(Pick(0, text), text_line(text), res, catalog, rules)

    def test_what_the_parser_gets(self):
        for text, sent, remark in [
                ("1 lb Bread Crumbs — United Kingdom", "1 lb Bread Crumbs", "United Kingdom"),
                ("1 lb Bread Crumbs - United Kingdom", "1 lb Bread Crumbs", "United Kingdom"),
                ("5 ozs Suet – Australia-S.Africa", "5 oz Suet", "Australia-S.Africa"),
                ("butter - softened", "butter", "softened"),
                ("2 eggs - beaten", "2 eggs", "beaten"),
                ("1 cup sugar (fine - not icing) - sifted", "1 cup sugar (fine - not icing)", "sifted")]:
            with self.subTest(text):
                self.assertEqual((Pick(0, text).sent, Pick(0, text).remark), (sent, remark))

    def test_not_a_remark(self):
        for text in ("1 - 2 cups flour", "½ - 1 cup flour", "1 – 1 1/2 cups flour", "2 cups all-purpose flour", "2 cups all - purpose flour", "1 cup sugar - free syrup",
                     "2 tbsp extra - virgin olive oil", "Topping - 2 cups sugar", "Topping - sugar", "1 cup - sugar", "8 oz. - cream cheese", "1 cup flour - 120 g",
                     "1 cup flour - two spoons", "1 cup butter - or margarine", "1 cup sugar (fine - not icing)", "1 cup sugar (fine - not", "1 cup sugar —", "— 1 cup sugar",
                     "1 cup half - and - half", "Salt and pepper - softened", "2 cups flour—sifted"):
            with self.subTest(text):
                self.assertEqual((Pick(0, text).sent, Pick(0, text).remark), (text, ""))

    def test_the_remark_goes_to_the_note(self):
        text = "1 lb Bread Crumbs — United Kingdom"
        d = self.go(text, result(1, POUND, {"id": None, "name": "Bread Crumbs"}))
        self.assertEqual((d.status, d.create_food, d.line["note"], d.fallback_line["note"], d.line["originalText"], d.text),
                         (ACCEPTED, "Bread Crumbs", "United Kingdom", "Bread Crumbs, United Kingdom", text, text))
        d = self.go("1 lb Bread Crumbs, fine — United Kingdom", result(1, POUND, CRUMBS, note="fine"), [CRUMBS])
        self.assertEqual((d.status, d.line["food"]["id"], d.line["note"]), (ACCEPTED, CRUMBS["id"], "fine, United Kingdom"))
        d = self.go(text, result(1, POUND, {"id": None, "name": "Bread Crumbs"}), rules=Rules())
        self.assertEqual((d.status, d.line["food"], d.line["note"]), (ACCEPTED, None, "Bread Crumbs, United Kingdom"))
        self.assertEqual(self.go(text, result(1, POUND, CRUMBS, avg=0.84), [CRUMBS]).status, REJECTED)

    def test_it_may_be_the_food(self):
        new = lambda name: {"id": None, "name": name}  # noqa: E731
        for text, res, foods in [
                ("1 cup Campbell's - tomato soup", result(1, CUP, new("Campbell's")), [TOMATO]),
                ("1 cup butter - peanut", result(1, CUP, BUTTER_), [PEANUT]),
                ("1 cup butter - salted", result(1, CUP, BUTTER_), []),
                ("1 onion - red", result(1, None, ONION), [ONION]),
                ("1 onion - deep red", result(1, None, ONION), [ONION, food("deep red onion")]),
                ("1 cup cheese - cheddar", result(1, CUP, new("cheese")), [CHEDDAR]),
                ("1 cup stuff - whatever", result(1, CUP, None, note="stuff"), [])]:
            with self.subTest(text):
                d = self.go(text, res, foods)
                self.assertEqual((d.status, d.line, d.create_food), (REJECTED, None, None))
                self.assertIn("behind the dash", d.reason)

    def test_no_new_food_when_the_side_is_not_certain(self):
        for text, name in (("Topping - 2 cups syrup", "syrup"), ("Topping - 2 cups syrup", "Topping - syrup"), ("2 cups Topping - 100 g syrup", "Topping")):
            with self.subTest(text, name=name):
                self.assertEqual(self.go(text, result(2, CUP, {"id": None, "name": name}, note=text)).status, REJECTED)
        self.assertEqual(self.go("Topping - 2 cups sugar", result(2, CUP, SUGAR, note="Topping")).status, ACCEPTED)  # as before: nothing is lost
        d = self.go("1 - 2 cups syrup", result(1, CUP, {"id": None, "name": "syrup"}), rules=Rules(create_foods=True, ranges="low"))
        self.assertEqual((d.status, d.create_food), (ACCEPTED, "syrup"))

    def test_short_forms(self):
        for text in ("5 ozs sugar", "5 ozs. sugar", "5ozs sugar", "5 OZS sugar", "5 oz sugar"):
            self.assertEqual(self.go(text, result(5, OUNCE, SUGAR)).status, ACCEPTED, text)
        for text in ("5 lbs sugar", "5 lbs. sugar"):
            self.assertEqual(self.go(text, result(5, POUND, SUGAR)).status, ACCEPTED, text)
        self.assertEqual(self.go("5 ozs sugar", result(5, POUND, SUGAR)).status, REJECTED)
        self.assertEqual([u["id"] for u in Catalog([], [OUNCE, POUND]).units_at_start("ozs. x")], [OUNCE["id"]])

    def test_an_old_unit(self):
        for text, name in (("1 tea-cup flour", "tea-cup flour"), ("1 tea cup flour", "tea cup flour"), ("1 wine-glass sherry", "wine-glass sherry")):
            self.assertIn("is a unit that Mealie does not have", self.go(text, result(1, None, {"id": None, "name": name}), []).reason, text)
        text, brandy = "¼ gill Brandy — Australia-S.Africa", food("brandy")
        for name in ("gill Brandy", "Brandy"):
            for foods in ([], [brandy]):
                for rules in (Rules(), Rules(create_foods=True)):
                    d = self.go(text, result(0.25, None, {"id": None, "name": name}), foods, rules=rules)
                    self.assertEqual((d.status, d.reason), (REJECTED, "'gill' is a unit that Mealie does not have"))
        d = self.go(text, result(0.25, None, {"id": None, "name": "gill Brandy"}), [brandy], [GILL])
        self.assertEqual((d.status, d.line["quantity"], d.line["unit"]["id"], d.line["food"]["id"], d.line["note"]), (ACCEPTED, 0.25, GILL["id"], brandy["id"], "Australia-S.Africa"))
        d = self.go("a gill of brandy", result(1, None, {"id": None, "name": "gill of brandy"}), [], [GILL])
        self.assertEqual((d.status, d.create_food, d.line["unit"]["id"]), (ACCEPTED, "brandy", GILL["id"]))
        self.assertEqual(self.go("1 cup brandy (2 gills)", result(1, CUP, brandy, note="2 gills"), [brandy]).status, ACCEPTED)


class ClearOrTests(unittest.TestCase):
    """The parser is sure of the line and names no substitute, but the words are clear. Issue #180."""
    FOODS = {n: food(n) for n in ("olive oil", "butter", "almond", "almond butter", "peanut butter", "milk", "cream", "dark chocolate", "lemon juice", "lime", "lime juice", "water", "chicken stock",
                                  "red wine", "wine", "shallot", "onion", "oil", "flour", "sunflower oil", "ground turkey", "pork", "garlic powder",
                                  "soy sauce", "fish", "thyme", "basil", "cooking spray", "chicken", "vegetable", "coconut milk", "lemon", "corn tortilla", "turkey", "ground beef", "stock")}

    def go(self, text, main, note=""):
        catalog = Catalog(list(self.FOODS.values()), [CUP, TBSP])
        d = decide_line(Pick(0, text), text_line(text), result(1, CUP, self.FOODS[main], note=note), catalog, Rules())
        return d, [catalog.foods[x["substituteFoodId"]]["name"] for x in (d.line or {}).get("substitutions") or []]

    def test_clear(self):
        for text, main, note, want, kept in (
                ("1 cup olive oil or melted butter", "olive oil", "or melted butter", "butter", "or melted butter"),
                ("1 cup butter or olive oil", "butter", "or olive oil", "olive oil", "or olive oil"), ("1 cup onion or shallots", "onion", "or shallots", "shallot", "or shallots"),
                ("1 cup chicken stock or water", "chicken stock", "or water", "water", "or water"), ("1 cup lemon juice or lime juice", "lemon juice", "or lime juice", "lime juice", "or lime juice"),
                ("1 cup olive or sunflower oil", "olive oil", "or sunflower oil", "sunflower oil", "or sunflower oil")):
            with self.subTest(text, note=note):
                d, got = self.go(text, main, note)
                self.assertEqual((d.status, d.line and d.line["food"]["name"], got, d.line and d.line["note"], d.line and d.line["quantity"]), (ACCEPTED, main, [want], kept, 1), d.reason)

    def test_words_that_the_parser_lost(self):
        for note, status in (("", REJECTED), ("melted", REJECTED), ("or butter", ACCEPTED)):  # "melted" is only a detail
            d, got = self.go("1 cup olive oil or melted butter", "olive oil", note)
            self.assertEqual((d.status, got), (status, []), note)

    def test_not_clear(self):
        for text, main in (("1 cup almond or peanut butter", "almond"), ("1 cup milk or dark chocolate", "milk"), ("1 cup lemon juice or lime", "lemon juice"), ("1 cup olive oil or other oil", "olive oil"),
                           ("1 cup olive oil or more butter", "olive oil"), ("1 cup olive oil or 2 tbsp butter", "olive oil"), ("1 cup flour with olive oil or butter", "olive oil"),
                           ("1 cup flour and olive oil or butter", "olive oil"), ("1 cup olive oil or butter for the pan", "olive oil"), ("1 cup olive oil or butter, or water", "olive oil"),
                           ("1 cup olive oil or ghee", "olive oil"), ("1 cup olive oil or oil", "oil"),
                           ("1 cup ground turkey or pork", "ground turkey"), ("1 cup ground beef or turkey", "ground beef"), ("1 cup garlic powder or onion", "garlic powder"), ("1 cup soy sauce or fish", "soy sauce"),
                           ("1 cup peanut butter or almond", "peanut butter"), ("1 cup peanut butter or chopped almond", "peanut butter"), ("1 cup dried thyme or basil", "thyme"), ("1 cup corn tortilla or flour", "corn tortilla"),
                           ("1 cup olive oil or cooking spray", "olive oil"), ("1 cup chicken or vegetable", "chicken"), ("1 cup coconut milk or cream", "coconut milk"), ("1 cup red wine or stock", "red wine")):
            for note in ("", text[text.index(" or ") + 1:]):
                with self.subTest(text, note=note):
                    self.assertEqual(self.go(text, main, note)[1], [])


class PackageTests(unittest.TestCase):
    """"package", "pkg" and "pack" are one unit, and the size is never lost. Issue #183."""
    OREO, CHEESE = food("Oreo cookies"), food("cream cheese")

    def go(self, text, res, *units):
        return decide_line(Pick(0, text), text_line(text), res, Catalog([self.OREO, self.CHEESE, SUGAR], [OUNCE, POUND, CUP, *units]), Rules())

    def test_one_unit(self):
        for name in ("pack", "package", "pkg", "Package"):
            u = unit(name)
            for word in ("package", "packages", "pack", "packs", "pkg", "pkgs", "pkg.", "Package"):
                with self.subTest(name, word=word):
                    n = 1 if word == "pack" else 2  # "2 pack": see below
                    d = self.go(f"{n} {word} cream cheese", result(n, u, self.CHEESE), u)
                    self.assertEqual((d.status, d.line and d.line["unit"]["id"], d.line and d.line["quantity"]), (ACCEPTED, u["id"], n))
            for text in ("2 packets cream cheese", "2 cream cheese", "2 packed cream cheese", "2 boxes cream cheese"):
                self.assertIn("does not appear in the line", self.go(text, result(2, u, self.CHEESE), u).reason, text)

    def test_a_pack_of_16_is_not_16_packs(self):
        for u in (unit("pack"), unit("package")):
            for text, n in (("16 pack cream cheese", 16), ("16-pack cream cheese", 16), ("12 - pack cream cheese", 12), ("6-package cream cheese", 6), ("Six pack cream cheese", 6), ("2 pack cream cheese", 2)):
                self.assertIn("how many are in one", self.go(text, result(n, u, self.CHEESE), u).reason, text)
                self.assertEqual(self.go(text, result(1, u, self.CHEESE, note=str(n)), u).status, REJECTED, text)
            for text, n in (("16 packs cream cheese", 16), ("1-pack cream cheese", 1), ("1/2 pack cream cheese", 0.5), ("2 pkg cream cheese", 2)):
                self.assertEqual(self.go(text, result(n, u, self.CHEESE), u).line["quantity"], n, text)

    def test_the_size_becomes_the_amount(self):
        pack = unit("pack")
        for text, note, want in (("16 oz. package regular Oreo cookies", "regular", "regular, package"), ("8 oz. package cream cheese", "", "package"), ("8 oz pkg cream cheese", "", "pkg"),
                                 ("8 oz. package cream cheese", "package", "package"), ("8 ozs. pack cream cheese", "", "pack")):
            with self.subTest(text, note=note):
                n = int(text.split("o")[0].strip(" -"))
                d = self.go(text, result(n, pack, self.OREO if "Oreo" in text else self.CHEESE, note=note), pack)
                self.assertEqual((d.status, d.line["quantity"], d.line["unit"]["id"], set(d.line["note"].split(", ")), d.line["originalText"]), (ACCEPTED, n, OUNCE["id"], set(want.split(", ")), text))

    def test_the_real_parser_says_one_package(self):
        pack = unit("pack")
        for text, note, n, want in (("16 oz. package cream cheese", "", 16, "package"), ("16 oz. package cream cheese", "16 oz.", 16, "package"), ("16 oz. package cream cheese", "(16 oz)", 16, "package"),
                                    ("16 oz. package cream cheese", "16 ounce", 16, "package"), ("16 oz. package cream cheese", "16 ounces", 16, "package"), ("16 oz. package cream cheese", "16 oz. package", 16, "package"),
                                    ("8 oz package cream cheese, softened", "8 oz, softened", 8, "package, softened"), ("1 lb. package cream cheese", "", 1, "package"), ("1.5 lb pkg cream cheese", "1.5 lb", 1.5, "pkg")):
            with self.subTest(text, note=note):
                d = self.go(text, result(1, pack, self.CHEESE, note=note), pack)
                self.assertEqual((d.status, d.line and d.line["quantity"], d.line and d.line["unit"]["id"], d.line and d.line["note"]), (ACCEPTED, n, (POUND if "lb" in text else OUNCE)["id"], want), d.reason)

    def test_the_size_stays_in_the_note(self):
        pack, text = unit("pack"), "1 (8 oz.) package cream cheese"
        self.assertEqual(self.go(text, result(1, pack, self.CHEESE, note="8 oz."), pack).line["note"], "8 oz.")
        self.assertEqual(self.go("2 8 oz. packages cream cheese", result(2, pack, self.CHEESE, note="8 oz."), pack).line["quantity"], 2)
        self.assertEqual(self.go(text, result(1, pack, self.CHEESE), pack).status, REJECTED)

    def test_never_a_made_up_amount(self):
        pack = unit("pack")
        for text, res in [("16 oz. package cream cheese", result(1, pack, self.CHEESE, note="8 oz.")), ("16 oz. package cream cheese", result(1, pack, self.CHEESE, note="16 oz. or 2")), ("16 oz. package cream cheese", result(1, pack, self.CHEESE, note="16 cups")),
                          ("16 oz. packages cream cheese", result(1, pack, self.CHEESE)), ("2 16 oz. package cream cheese", result(1, pack, self.CHEESE)), ("16 oz. package cream cheese", result(2, pack, self.CHEESE)),
                          ("16 pack cream cheese", result(1, pack, self.CHEESE)), ("16 oz. cream cheese, 1 package", result(1, pack, self.CHEESE, note="16 oz.")), ("16 oz. package cream cheese", result(16, pack, self.CHEESE, note="16 oz.")), ("16 oz. packages cream cheese", result(16, pack, self.CHEESE)),
                          ("2 8 oz. packages cream cheese", result(8, pack, self.CHEESE)), ("2 8 oz. packages cream cheese", result(2, pack, self.CHEESE)),
                          ("16 oz. cream cheese, 1 package", result(16, pack, self.CHEESE, note="1")), ("16 oz. package cream cheese", result(16, CUP, self.CHEESE)),
                          ("16 oz. package cream cheese", result(16, pack, self.CHEESE, avg=0.84))]:
            with self.subTest(text, res=res["ingredient"]["quantity"]):
                self.assertEqual(self.go(text, res, pack).status, REJECTED)


class SecondProofTests(unittest.TestCase):
    """A line just under the limit, and the parser's answer for the same line without its bracket."""

    def look(self, text, first, again=None, rules=Rules()):
        old = text_line(text)
        d = decide_line(Pick(0, text), old, first, SECOND, rules)
        found = without_bracket(d, first, SECOND, rules)
        if not found:
            return d
        self.assertIsNotNone(again, "it would be parsed once more")
        return second_proof(d, first, *found, again, old, SECOND, rules)

    LINE = "2 Tbsp sour cream (or Greek yogurt)"

    def test_the_real_case(self):
        said = [dict(note="or Greek yogurt"), dict(note=""), dict(subs=[{"substituteFood": {"name": "Greek yogurt"}, "note": None}]),
                dict(subs=[{"substituteFoodId": YOGURT["id"], "note": None}])]
        for first in said:
            with self.subTest(first):
                d = self.look(self.LINE, result(2, TBSP, CREAM, avg=0.83, **first), result(2, TBSP, CREAM))
                self.assertEqual((d.status, d.text, d.line["note"], d.line["originalText"]), (ACCEPTED, self.LINE, "or Greek yogurt", self.LINE))
                self.assertEqual((d.line["quantity"], d.line["unit"]["id"], d.line["food"]["id"], d.line["substitutions"]),
                                 (2, TBSP["id"], CREAM["id"], [{"substituteFoodId": YOGURT["id"], "note": None}]))
                self.assertFalse(d.review)

    def test_words_outside_and_inside_both_stay(self):
        d = self.look("2 cups sour cream, chilled (Or Greek   yogurt!).", result(2, CUP, CREAM, note="chilled", avg=0.84), result(2, CUP, CREAM, note="chilled"))
        self.assertEqual(d.line["note"], "chilled, Or Greek   yogurt!")

    def test_the_two_answers_must_agree_and_the_second_be_sure(self):
        first = result(2, TBSP, CREAM, note="or Greek yogurt", avg=0.83)
        for again in (result(2, TBSP, CREAM, avg=0.84), result(2, TBSP, YOGURT), result(2, TSP, CREAM), result(1, TBSP, CREAM), result(2, None, CREAM),
                      result(2, TBSP, None, note="sour cream"), result(2, TBSP, {"name": "sour cream x"}), {}, None or {"ingredient": 3}):
            with self.subTest(again):
                self.assertEqual(self.look(self.LINE, first, again).status, REJECTED)
        for wrong in (result(2, TBSP, YOGURT, avg=0.83), result(1, TBSP, CREAM, avg=0.83), result(2, TSP, CREAM, avg=0.83)):
            with self.subTest(wrong):
                d = self.look(self.LINE, wrong, result(2, TBSP, CREAM))
                self.assertEqual((d.status, d.reason), (REJECTED, "confidence 0.83 is below 0.85"))

    def test_not_even_tried(self):
        """No ``again`` here, so a second look would fail the test."""
        for text, first in [
                ("2 Tbsp sour cream or Greek yogurt", result(2, TBSP, CREAM, avg=0.79)),
                ("2 Tbsp sour cream or 1 Tbsp Greek yogurt", result(2, TBSP, CREAM, avg=0.84)),
                ("2 Tbsp sour cream or a cup yogurt", result(2, TBSP, CREAM, avg=0.84)),
                ("2 Tbsp sour cream or more", result(2, TBSP, CREAM, avg=0.84)),
                ("2 Tbsp sour cream or to taste", result(2, TBSP, CREAM, avg=0.84)),
                ("2 Tbsp sour cream or yogurt or butter", result(2, TBSP, CREAM, avg=0.84)),
                ("2 Tbsp sour cream and salt or butter", result(2, TBSP, CREAM, avg=0.84)),
                ("2 Tbsp sour cream, cold or warm", result(2, TBSP, CREAM, avg=0.84)),
                ("2 Tbsp sour cream or butter, soft", result(2, TBSP, CREAM, avg=0.84)),
                ("1 or 2 cups sour cream", result(1, CUP, CREAM, avg=0.84)),
                ("2 Tbsp sour cream or butter — melted", result(2, TBSP, CREAM, avg=0.84)),
                (self.LINE, result(2, TBSP, CREAM, avg=0.79)),  # really unclear
                (self.LINE, result(2, TBSP, CREAM, avg=None)),
                ("1/2 cup flour (plus 2 Tbsp)", result(0.5, CUP, FLOUR, note="plus 2 Tbsp", avg=0.84)),
                ("1/2 cup flour (plus two spoons)", result(0.5, CUP, FLOUR, avg=0.84)),
                ("1/2 cup flour (plus a tablespoon)", result(0.5, CUP, FLOUR, avg=0.84)),
                ("1/2 cup flour (plus tablespoon for the pan)", result(0.5, CUP, FLOUR, avg=0.84)),
                ("1/2 cup flour (plus ½)", result(0.5, CUP, FLOUR, avg=0.84)),
                ("1 can sour cream (14 oz)", result(1, CAN, CREAM, avg=0.84)),
                ("1 (large) egg", result(1, None, EGG, avg=0.84)),
                ("1 cup sour cream (cold) (or yogurt)", result(1, CUP, CREAM, avg=0.84)),
                ("1 cup sour cream ((or yogurt))", result(1, CUP, CREAM, avg=0.84)),
                ("1 cup sour cream (or yogurt", result(1, CUP, CREAM, avg=0.84)),
                ("(or yogurt)", result(0, None, YOGURT, avg=0.84))]:
            with self.subTest(text):
                self.assertEqual(self.look(text, first).status, REJECTED)

    def test_an_alternative_without_brackets(self):
        """Issue #180."""
        d = self.look("2 Tbsp sour cream or Greek yogurt.", result(2, TBSP, CREAM, avg=0.83), result(2, TBSP, CREAM))
        self.assertEqual((d.status, d.line["note"], d.instead, d.line["substitutions"]), (ACCEPTED, "or Greek yogurt", ("Greek yogurt",), [{"substituteFoodId": YOGURT["id"], "note": None}]))
        text, oil = "1/3 cup neutral oil or melted butter", {"id": None, "name": "neutral oil"}
        for note in ("", "or melted butter"):
            d = self.look(text, result(0.333, CUP, oil, note=note, avg=0.83), result(0.333, CUP, oil), Rules(create_foods=True))
            self.assertEqual((d.status, d.text, d.create_food, d.line["quantity"], d.line["note"], d.fallback_line["note"], d.instead, d.line["originalText"]),
                             (ACCEPTED, text, "neutral oil", 0.333, "or melted butter", "neutral oil, or melted butter", ("butter",), text))
        self.assertEqual(self.look(text, result(0.333, CUP, oil, avg=0.83), result(0.333, CUP, oil)).status, REJECTED)  # no new foods wanted
        for again in (result(0.333, CUP, oil, avg=0.84), result(0.333, CUP, oil, food_conf=0.8), result(0.333, CUP, BUTTER), result(0.333, CUP, {"name": "oil"}), result(1, CUP, oil)):
            self.assertEqual(self.look(text, result(0.333, CUP, oil, avg=0.83), again, Rules(create_foods=True)).status, REJECTED)

    def test_the_new_food_in_front_of_a_bracket(self):
        text, paste = "1 teaspoon vanilla bean paste (or vanilla extract)", {"id": None, "name": "vanilla bean paste"}
        d = self.look(text, result(1, TSP, paste, note="or vanilla extract", avg=0.83), result(1, TSP, paste), Rules(create_foods=True))
        self.assertEqual((d.status, d.create_food, d.line["note"], d.fallback_line["note"]), (ACCEPTED, "vanilla bean paste", "or vanilla extract", "vanilla bean paste, or vanilla extract"))
        other = {"id": None, "name": "vanilla extract"}
        self.assertEqual(self.look(text, result(1, TSP, other, avg=0.83), result(1, TSP, paste), Rules(create_foods=True)).status, REJECTED)

    def test_the_first_may_be_only_a_part_of_a_name(self):
        for front, other in (("almond", "peanut butter"), ("milk", "dark chocolate"), ("milk", "dark chocolate chips"), ("red", "white"), ("whole", "skim milk"), ("dark brown", "light brown sugar"),
                             ("chicken", "beef stock"), ("water", "beef stock"), ("red", "white wine"), ("whole wheat", "rye flour"), ("olive", "canola oil"), ("ground almond", "peanut butter")):
            for name in ({"id": None, "name": front}, food(front)):
                with self.subTest(front, other=other, known=bool(name["id"])):
                    text = f"1 cup {front} or {other}"
                    catalog = Catalog([*SECOND.foods.values(), *([name] if name["id"] else [])], [CUP])
                    first, rules = result(1, CUP, name, avg=0.83), Rules(create_foods=True)
                    d = decide_line(Pick(0, text), text_line(text), first, catalog, rules)
                    if found := without_bracket(d, first, catalog, rules):
                        d = second_proof(d, first, *found, result(1, CUP, name), text_line(text), catalog, rules)
                    self.assertEqual(d.status, REJECTED)

    def test_chicken_or_beef_stock_under_the_limit(self):
        """The real parser says 0.83 for the whole line: "3 cups chicken stock" has to be sure by itself."""
        chicken, beef, veg, plain = food("chicken stock"), food("beef stock"), food("vegetable stock"), food("chicken")
        catalog = Catalog([chicken, beef, veg, plain], [CUP, TBSP])

        def look(text, first, again, foods=catalog):
            d = decide_line(Pick(0, text), text_line(text), first, foods, Rules(create_foods=True))
            found = without_bracket(d, first, foods, Rules(create_foods=True))
            asked.append(found and found[0].text)
            return second_proof(d, first, *found, again, text_line(text), foods, Rules(create_foods=True)) if found else d
        asked = []
        for text, alone, note, instead in (
                ("3 cups chicken or beef stock", "3 cups chicken stock", "or beef stock", [beef]), ("3 cups chicken (or beef) stock", "3 cups chicken stock", "or beef stock", [beef]),
                ("3 cups chicken or beef or vegetable stock", "3 cups chicken stock", "or beef or vegetable stock", [beef, veg])):
            for name in (plain, {"id": None, "name": "chicken or beef stock"}, beef):
                with self.subTest(text, parser=name["name"]):
                    d = look(text, result(3, CUP, name, avg=0.83), result(3, CUP, chicken))
                    self.assertEqual((asked[-1], d.status, d.line["quantity"], d.line["food"]["id"], d.line["note"], d.line["originalText"], d.text), (alone, ACCEPTED, 3, chicken["id"], note, text, text))
                    self.assertEqual([x["substituteFoodId"] for x in d.line["substitutions"]], [f["id"] for f in instead])
        d = look("3 cups low sodium chicken or beef stock, hot", result(3, CUP, plain, avg=0.83, note="low sodium, hot"), result(3, CUP, chicken, note="low sodium, hot"))
        self.assertEqual((asked[-1], d.status, d.line["note"]), ("3 cups low sodium chicken stock, hot", ACCEPTED, "low sodium, or beef stock, hot"))
        text, first = "3 cups chicken or beef stock", result(3, CUP, plain, avg=0.83)
        for again in (result(3, CUP, chicken, avg=0.84), result(3, CUP, plain), result(3, TBSP, chicken), result(2, CUP, chicken), result(3, None, chicken), {}):
            self.assertEqual(look(text, first, again).status, REJECTED)
        self.assertEqual(look(text, result(2, CUP, plain, avg=0.83), result(3, CUP, chicken)).status, REJECTED)
        self.assertEqual(look(text, result(3, CUP, plain, avg=0.79), result(3, CUP, chicken)).status, REJECTED)
        # Without chicken stock in Mealie, chicken is not it, and no new food is made.
        self.assertEqual(look(text, first, result(3, CUP, plain), Catalog([plain, beef], [CUP])).status, REJECTED)

    def test_homemade_is_not_in_the_name(self):
        curd, text = food("lemon curd"), "1/2 cup (140g) homemade lemon curd or store-bought"
        for note in ("140g or store-bought", "or store-bought, 140g", "140g, or store-bought"):
            res = result(0.5, CUP, {"id": None, "name": "homemade lemon curd"}, note=note)
            d = decide_line(Pick(0, text), text_line(text), res, SECOND, Rules(create_foods=True))
            self.assertEqual((d.status, d.create_food, d.line["note"], d.line["originalText"]), (ACCEPTED, "lemon curd", "140g, homemade, or store-bought", text))
            d = decide_line(Pick(0, text), text_line(text), res, Catalog([curd], [CUP]), Rules(create_foods=True))
            self.assertEqual((d.status, d.create_food, d.line["food"]["id"], d.line["note"]), (ACCEPTED, None, curd["id"], "140g, homemade, or store-bought"))
        for word in ("homemade", "Home-made", "store-bought", "store bought", "shop-bought"):
            for name, new in (("lemon curd", "lemon curd"), ("frozen yogurt", "frozen yogurt"), ("fresh pasta", "pasta")):
                text = f"1 cup {word} {name}"
                d = decide_line(Pick(0, text), text_line(text), result(1, CUP, {"id": None, "name": f"{word} {name}"}), SECOND, Rules(create_foods=True))
                self.assertEqual((d.status, d.create_food), (ACCEPTED, new), text)
                self.assertTrue(d.line["note"].lower().startswith(word.lower()))
            text = f"1 cup {word} lemon curd"  # Mealie found the food itself
            self.assertEqual(decide_line(Pick(0, text), text_line(text), result(1, CUP, curd), Catalog([curd], [CUP]), Rules()).status, ACCEPTED, text)
        text = "1 cup store lemon curd"
        self.assertEqual(decide_line(Pick(0, text), text_line(text), result(1, CUP, curd), Catalog([curd], [CUP]), Rules()).status, REJECTED)

    def test_the_note_has_the_order_of_the_line(self):
        for text, note, want in [
                ("8 oz. chocolate (candy coat, OR almond bark (melted))", "melted, candy coat, OR almond bark", "candy coat, OR almond bark, melted"),
                ("2 cups flour, sifted, cold", "cold, sifted", "sifted, cold"),
                ("2 cups cold flour, cold, sifted", "sifted, cold", "sifted, cold"),  # twice in the line
                ("2 cups flour, sifted", "sifted, x", "sifted, x"),
                ("2 cups flour (14 oz, cold), sifted", "sifted, (14 oz, cold)", "(14 oz, cold), sifted"),
                ("2 cups flour", "", ""), ("2 cups flour, a b c", "b c, a b", "b c, a b")]:
            with self.subTest(text):
                self.assertEqual(_in_line_order(note, text), want)

    def test_every_other_check_stays(self):
        for text, first, again in [
                ("3 Tbsp salted butter (melted*)", result(3, TBSP, UNSALTED, note="melted", avg=0.84), result(3, TBSP, UNSALTED)),
                ("3 Tbsp salted butter (melted*)", result(3, TBSP, BUTTER, note="melted", avg=0.84), result(3, TBSP, BUTTER)),  # "salted" lost
                ("3 Tbsp salted butter (not unsalted butter)", result(3, TBSP, UNSALTED, avg=0.84), result(3, TBSP, UNSALTED)),
                ("2-3 cups flour (sifted)", result(2, CUP, FLOUR, note="sifted", avg=0.84), result(2, CUP, FLOUR)),
                ("2 cups flour (sifted)", result(0, CUP, FLOUR, note="sifted", avg=0.84), result(0, CUP, FLOUR)),
                ("2 cups flour (sifted)", result(2, None, FLOUR, note="sifted", avg=0.84), result(2, None, FLOUR)),
                ("flour (sifted)", result(0, None, FLOUR, note="sifted", avg=0.84), result(0, None, FLOUR))]:
            for mode in ("text", "low"):
                with self.subTest(text, mode=mode):
                    self.assertEqual(self.look(text, first, again, Rules(ranges=mode, create_foods=True)).status, REJECTED)

if __name__ == "__main__":
    unittest.main()
