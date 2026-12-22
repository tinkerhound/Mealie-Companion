"""No accepted line may lose a number or a word (review finding 1, issue #19)."""

import copy
import unittest

from companion import line_check
from companion.catalog import Catalog
from companion.lines import ACCEPTED, REJECTED, UNCHANGED, Pick, Rules, decide_line, parser_text

from .test_lines import food, result, text_line, unit

CUP, TBSP, TSP = unit("cup", "cups"), unit("tablespoon", "tablespoons", "tbsp"), unit("teaspoon", "teaspoons", "tsp")
GRAM, OUNCE, FL_OZ = unit("gram", "grams", "g"), unit("ounce", "ounces", "oz"), unit("fluid ounce", "fluid ounces", "fl oz")
CAN, CLOVE, PINCH, DOZEN = unit("can", "cans"), unit("clove", "cloves"), unit("pinch"), unit("dozen")
FLOUR, SUGAR, BEANS = food("all-purpose flour", aliases=["flour"]), food("sugar"), food("black beans")
VINEGAR, BUTTER, EGG = food("wine vinegar"), food("butter"), food("egg", "eggs")
GARLIC, CLOVES, SALT, HALF = food("garlic"), food("cloves"), food("salt"), food("half-and-half")
MILK, OREGANO, BEEF, LEMON = food("milk"), food("oregano"), food("beef"), food("lemon")
CATALOG = Catalog([FLOUR, SUGAR, BEANS, VINEGAR, BUTTER, EGG, GARLIC, CLOVES, SALT, HALF, MILK, OREGANO, BEEF, LEMON],
                  [CUP, TBSP, TSP, GRAM, OUNCE, FL_OZ, CAN, CLOVE, PINCH, DOZEN])


def decide(text, *args, rules=Rules(), **kw):
    return decide_line(Pick(0, text), text_line(text), result(*args, **kw), CATALOG, rules)


class LostTests(unittest.TestCase):
    def rejected(self, text, *args, why, **kw):
        for create in (False, True):
            with self.subTest(text=text, create=create):
                d = decide(text, *args, rules=Rules(create_foods=create), **kw)
                self.assertEqual(d.status, REJECTED, d.line)
                self.assertIn(why, d.reason)
                self.assertIsNone(d.line)
                self.assertIsNone(d.create_food)

    def test_wrong_amount(self):
        self.rejected("1 1/2 cups flour", 1, CUP, FLOUR, why="amount")
        self.rejected("1½ cups flour", 1, CUP, FLOUR, why="amount")
        self.rejected("1 and 1/2 cups flour", 1, CUP, FLOUR, why="amount")
        self.rejected("1/2 cup sugar", 2, CUP, SUGAR, why="amount")
        self.rejected("1,000 g flour", 1, GRAM, FLOUR, why="amount")
        self.rejected("2 (400 g) cans black beans", 400, GRAM, BEANS, note="2 cans", why="amount")
        self.rejected("one and a half cups flour", 1, CUP, FLOUR, why="half")

    def test_lost_number(self):
        self.rejected("1 (15 oz) can black beans", 1, CAN, BEANS, why="15")
        self.rejected("2 tablespoons butter, plus 1 tablespoon for the pan", 2, TBSP, BUTTER, why="1")

    def test_lost_word(self):
        self.rejected("1 cup red wine vinegar", 1, CUP, VINEGAR, why="red")
        self.rejected("2 eggs, not beaten", 2, None, EGG, note="beaten", why="not")
        self.rejected("1 cup milk or cream", 1, CUP, MILK, why="cream")
        self.rejected("1 lb minced beef", 1, None, BEEF, note="lb", why="minced")
        self.rejected("1 cup red vinegar", 1, CUP, {"name": "vinegar"}, why="red")

    def test_two_amounts(self):  # issue #19
        note = "2 Tablespoons (265g)"
        self.rejected("2 cups + 2 Tablespoons (265g) all-purpose flour", 2, CUP, FLOUR, note=note, why="two amounts")
        self.rejected("2 cups plus 2 tablespoons flour", 2, CUP, FLOUR, note="plus 2 tablespoons", why="two amounts")
        self.rejected("2 cups, plus 2 tablespoons, flour", 2, CUP, FLOUR, note="plus 2 tablespoons", why="two amounts")
        self.rejected("1 cup and 1 tbsp sugar", 1, CUP, SUGAR, note="1 tbsp", why="two amounts")
        self.rejected("2 cups + two tablespoons flour", 2, CUP, FLOUR, note="two tablespoons", why="two amounts")

    def test_lost_or_wrong_unit(self):
        self.rejected("2 tsp salt", 2, None, SALT, why="unit")
        self.rejected("2 tsp salt", 2, None, SALT, note="tsp", why="unit")
        self.rejected("8 oz can black beans", 8, CAN, BEANS, note="oz", why="in 'ounce'")
        self.rejected("1/2 cup (8 tbsp) butter", 0.5, TBSP, BUTTER, note="8 cup", why="in 'cup'")


class KeptTests(unittest.TestCase):
    def test_normal_lines(self):
        for text, args, note in (
                ("2 cups flour", (2, CUP, FLOUR), ""),
                ("2 cups of the flour", (2, CUP, FLOUR), ""),
                ("about 2 cups flour", (2, CUP, FLOUR), ""),
                ("1 1/2 cups flour, sifted", (1.5, CUP, FLOUR), "sifted"),
                ("1⁄3 cup sugar", (0.333, CUP, SUGAR), ""),
                ("2/3 cup sugar", (0.667, CUP, SUGAR), ""),
                (".5 cup sugar", (0.5, CUP, SUGAR), ""),
                ("1½cups milk", (1.5, CUP, MILK), ""),
                ("1,000 g flour", (1000, GRAM, FLOUR), ""),
                ("200g sugar", (200, GRAM, SUGAR), ""),
                ("1 (15 oz) can black beans", (1, CAN, BEANS), "15 oz"),
                ("1 (15-ounce) can black beans, drained", (1, CAN, BEANS), "15 ounce, drained"),
                ("1 can (15 oz) black beans", (1, CAN, BEANS), "(15 oz)"),
                ("a 15 oz can black beans", (1, CAN, BEANS), "15 oz"),
                ("8 fl oz milk", (8, FL_OZ, MILK), ""),
                ("2 tablespoons butter, plus 1 tablespoon for the pan", (2, TBSP, BUTTER), "plus 1 tablespoon for the pan"),
                ("3 cloves garlic, minced", (3, CLOVE, GARLIC), "minced"),
                ("3 cloves", (3, None, CLOVES), ""),
                ("an egg", (1, None, EGG), ""),
                ("two eggs", (2, None, EGG), ""),
                ("half a cup sugar", (0.5, CUP, SUGAR), ""),
                ("one and a half cups flour", (1.5, CUP, FLOUR), ""),
                ("half a dozen eggs", (6, None, EGG), ""),
                ("a dozen eggs", (12, None, EGG), ""),
                ("2 dozen eggs", (2, DOZEN, EGG), ""),
                ("1 cup half-and-half", (1, CUP, HALF), ""),
                ("juice of 1 lemon", (1, None, LEMON), "juice"),
                ("a pinch of salt", (1, PINCH, SALT), ""),
                ("salt to taste", (0, None, SALT), "to taste"),
                ("1 cup 2% milk", (1, CUP, MILK), "2%")):
            with self.subTest(text=text):
                d = decide(text, *args, note=note)
                self.assertEqual(d.status, ACCEPTED, d.reason)
                self.assertEqual(d.line["note"], note)
                self.assertFalse(d.review)

    def test_detail_words_go_to_the_note(self):
        d = decide("2 large eggs, beaten", 2, None, EGG, note="beaten")
        self.assertEqual((d.status, d.line["food"], d.line["note"]), (ACCEPTED, EGG, "large, beaten"))
        d = decide("1 tsp dried oregano", 1, TSP, OREGANO)
        self.assertEqual((d.status, d.line["note"]), (ACCEPTED, "dried"))

    def test_text_that_stays_text_needs_no_check(self):
        self.assertEqual(decide("salt to taste", 0, None, None, note="").status, UNCHANGED)

    def test_ranges_still_work(self):
        d = decide("4-5 cups (900 g) flour", 4, CUP, FLOUR, note="900 g", rules=Rules(ranges="low"))
        self.assertEqual((d.status, d.line["quantity"], d.review), (ACCEPTED, 4, True))
        d = decide("4-5 cups (900 g) flour", 4, CUP, FLOUR, rules=Rules(ranges="low"))
        self.assertEqual((d.status, d.review), (REJECTED, False))

    def test_any_script(self):
        lost = line_check.check("2 cups мука белая", qty=2, unit=CUP, food_names=["мука"], notes=[""], catalog=CATALOG)
        self.assertEqual(lost.lost_words, ("белая",))


class ShortFormTests(unittest.TestCase):  # issue #19
    def test_written_out_for_the_parser(self):
        for text, want in (("1 1/2 teas. peppermint extract", "1 1/2 teaspoon peppermint extract"),
                           ("1½ Teas vanilla", "1½ teaspoon vanilla"),
                           ("2 tbls. butter", "2 tablespoon butter"),
                           ("2 green teas", "2 green teas"), ("2 teas", "2 teas"), ("3 tsp salt", "3 tsp salt"),
                           ("2 teaspoons salt", "2 teaspoons salt"), ("steas. 1 cup", "steas. 1 cup")):
            with self.subTest(text=text):
                self.assertEqual(parser_text(text), want)

    def test_line_keeps_its_own_words(self):
        text = "1 1/2 teas. salt"
        d = decide(text, 1.5, TSP, SALT)
        self.assertEqual((d.status, d.text, d.line["originalText"]), (ACCEPTED, text, text))


if __name__ == "__main__":
    unittest.main()
