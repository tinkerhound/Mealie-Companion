import unittest

from companion.lines import ACCEPTED, REJECTED, Decision
from companion.parse_feature import ParseOutcome
from companion.report import outcome_lines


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


if __name__ == "__main__":
    unittest.main()
