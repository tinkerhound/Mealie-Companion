"""Amounts as people read them, and that what Mealie and the AI get stays a decimal."""

import unittest

from companion.amounts import amount
from companion.cleanup_feature import ingredient_line
from companion.lines import parsed_line_text
from companion.report import describe_line

CUP, KILO = {"name": "cup", "fraction": True}, {"name": "kilogram", "fraction": False}
FLOUR = {"name": "flour"}


class AmountTests(unittest.TestCase):
    def test_fractions(self):
        for number, words in ((0.25, "1/4"), (1.333, "1 1/3"), (1 / 3, "1/3"), (0.667, "2/3"), (0.5, "1/2"), (2.75, "2 3/4"),
                              (0.125, "1/8"), (0.375, "3/8"), (0.063, "1/16"), (0.062, "1/16"), (0.167, "1/6"), (0.2, "1/5"),
                              (12.5, "12 1/2"), (1, "1"), (2.0, "2"), (400, "400")):
            self.assertEqual(amount(number), words)

    def test_never_a_guess(self):
        for number, words in ((2.35, "2.35"), (0.34, "0.34"), (0.99, "0.99"), (1.999, "1.999"), (-0.5, "-0.5")):
            self.assertEqual(amount(number), words)

    def test_nothing(self):
        for nothing in (None, 0, 0.0):
            self.assertEqual(amount(nothing), "")

    def test_a_unit_with_fractions_off_keeps_decimals(self):
        self.assertEqual((amount(0.25, KILO), amount(0.25, CUP), amount(0.25, {"name": "old"})), ("0.25", "1/4", "1/4"))
        self.assertEqual(describe_line({"quantity": 0.25, "unit": KILO, "food": FLOUR}), "0.25 | kilogram | flour")

    def test_lines(self):
        line = {"quantity": 1.333, "unit": CUP, "food": FLOUR, "note": "sifted"}
        self.assertEqual(describe_line(line), "1 1/3 | cup | flour  (note: sifted)")
        self.assertEqual(parsed_line_text(line), "1 1/3 cup flour sifted")
        self.assertEqual(ingredient_line(line, fractions=True), "1 1/3 cup flour sifted")
        self.assertEqual(ingredient_line(line), "1.333 cup flour sifted")  # for the AI, as before


if __name__ == "__main__":
    unittest.main()
