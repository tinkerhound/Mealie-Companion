import unittest

from companion.lines import ACCEPTED, REJECTED, Decision
from companion.parse_feature import ParseOutcome
from companion.report import message_reason, outcome_lines


def tag_line(decisions):
    outcome = ParseOutcome("Test", "done", decisions, review=True)
    return [l for l in outcome_lines(outcome, dry_run=True) if "Review tag" in l][0]


class ReviewReasonTest(unittest.TestCase):
    def test_range_only(self):
        line = tag_line([Decision(0, ACCEPTED, "range", "4-5 cups water", line={}, review=True)])
        self.assertIn("an amount was chosen from a range", line)
        self.assertNotIn("stay as text", line)

    def test_text_only(self):
        line = tag_line([Decision(0, REJECTED, "low confidence", "a pinch of love")])
        self.assertIn("some lines stay as text", line)
        self.assertNotIn("range", line)

    def test_both(self):
        line = tag_line([Decision(0, REJECTED, "low confidence", "a pinch of love"),
                         Decision(1, ACCEPTED, "range", "4-5 cups water", line={}, review=True)])
        self.assertIn("some lines stay as text; an amount was chosen from a range", line)


class MessageTest(unittest.TestCase):
    UNSURE = "confidence 0.83 is below 0.85"

    def said(self, *left, fine=0, dry_run=False):
        decisions = [Decision(n, REJECTED, why, text) for n, (text, why) in enumerate(left)]
        decisions += [Decision(9, ACCEPTED, "ok", "2 cups flour", line={})] * fine
        return message_reason(ParseOutcome("Test", "done", decisions, review=True), dry_run=dry_run)

    def test_one_line(self):
        line = ("2 Tbsp sour cream (or Greek yogurt)", self.UNSURE)
        self.assertEqual(self.said(line, fine=8), "1 of 9 ingredient lines stays as written: “2 Tbsp sour cream (or Greek yogurt)” (Mealie was not sure "
                         "enough). You can link it by hand in Mealie.")
        self.assertEqual(self.said(line, fine=8, dry_run=True), "1 of 9 ingredient lines would stay as written: “2 Tbsp sour cream (or Greek yogurt)” "
                         "(Mealie was not sure enough). Dry run: nothing was changed.")

    def test_at_most_two_are_named(self):
        text = self.said(*[(f"line {n}", self.UNSURE) for n in "abcd"], fine=1)
        self.assertEqual(text, "4 of 5 ingredient lines stay as written: “line a” (Mealie was not sure enough), “line b” (Mealie was not sure enough) and 2 more. "
                         "You can link them by hand in Mealie.")
        self.assertIn("“a” (Mealie was not sure enough) and “b” (", self.said(("a", self.UNSURE), ("b", self.UNSURE)))

    def test_odd_text(self):
        text = self.said(("salt\n\x07\u202e @everyone   " + "x" * 200, "odd"))
        self.assertIn("“salt @ everyone xxx", text), self.assertIn("x…” (it was not clear)", text)
        self.assertLess(len(text), 180), self.assertNotIn("\n", text)

    def test_nobody_is_called(self):
        self.assertIn("“< !channel> salt < @ here>”", self.said(("<!channel> salt <@here>", "odd")))

    def test_reasons_in_plain_words(self):
        for why, words in {"amount is a range; Mealie would keep only the low number": "the amount is a range",
                           "the line adds two amounts and Mealie would keep only the first": "it has two amounts",
                           "'the unit' in the line would be lost": "part of the line would get lost",
                           "the number '14' in the line would be lost": "part of the line would get lost",
                           "matched food 'unsalted butter' does not appear in the line": "the food did not fit",
                           "matched unit 'pack' does not appear in the line": "the unit did not fit",
                           "the amount in the line is in 'cup', the parser says 'gram'": "the unit did not fit",
                           "the parser's amount (1) is not the amount in the line": "the amount was not clear",
                           "'ube' was not added to Mealie: the limit is 3 new foods in one recipe": "too many new foods at once"}.items():
            with self.subTest(why):
                self.assertIn(f"“x” ({words}).", self.said(("x", why)))

    def test_only_a_range(self):
        outcome = ParseOutcome("Test", "done", [Decision(0, ACCEPTED, "range", "4-5 cups", line={}, review=True)], review=True)
        self.assertEqual(message_reason(outcome, dry_run=False), "an amount was chosen from a range.")


if __name__ == "__main__":
    unittest.main()
