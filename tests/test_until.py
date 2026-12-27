"""The comma between a time and its sign, and the line that says to check both (until.py, easy_notes.py, EASY_CHECK)."""

import unittest

from companion import cooking_words, easy_notes, step_names, until
from tests.test_cooking_words import SIMMER, STEPS
from tests.test_easy_notes_sync import LinesTest

CHECK = cooking_words.ALL[cooking_words.CHECK]


class UntilTest(unittest.TestCase):
    def test_only_a_comma_is_added(self):
        for text, want in (
                ("Bake at 375°F for 18-20 minutes until golden.", "Bake at 375°F for 18-20 minutes, until golden."),
                ("Cook 2 minutes per side until browned.", "Cook 2 minutes per side, until browned."),
                ("Fry 3 minutes on each side until crisp.", "Fry 3 minutes on each side, until crisp."),
                ("Simmer 10 minutes more until thick.", "Simmer 10 minutes more, until thick."),
                ("Simmer the beans for 1 hour until tender.", "Simmer the beans for 1 hour, until tender."),
                ("Boil for a full 10 minutes until soft.", "Boil for a full 10 minutes, until soft."),
                ("Bake for at least 1 hour 30 minutes until set.", "Bake for at least 1 hour 30 minutes, until set."),
                ("Roast the chicken 40 minutes until 165°F inside.", "Roast the chicken 40 minutes, until 165°F inside."),
                ("Let rise an hour until doubled.", "Let rise an hour, until doubled."),
                ("Fry 5 min. until soft, then bake 20 minutes until golden.", "Fry 5 min., until soft, then bake 20 minutes, until golden.")):
            self.assertEqual(until.comma(text), want)
            self.assertEqual(until.comma(want), want)
            self.assertEqual(want.replace(",", ""), text.replace(",", ""))
            self.assertTrue(until.has(text) and until.has(want), text)

    def test_the_recipes_own_or_stays_and_is_checked_too(self):
        for text in ("Bake 25 minutes or until golden.", "Bake 25 minutes, or until golden.", "Bake 25 minutes (or until golden)."):
            self.assertEqual((until.comma(text), until.has(text)), (text, True))

    def test_no_sign_that_it_is_done(self):
        for text in ("Stir every 30 minutes until icy.", "Turn every 10-15 minutes until dry.", "Stir for the last 5 minutes until golden.",
                     "With 10 minutes until dinner, add the peas.", "When there are 5 minutes until the end, stir.", "Chill 2 hours until needed.",
                     "Chill 2 hours until ready to serve.", "Chill 2 hours until the next day.", "Bake until golden, 25 minutes.",
                     "Bake 25 minutes.", "Cook until soft.", "Bake 25 minutes. Leave until cold."):
            self.assertEqual((until.comma(text), until.has(text)), (text, False), text)


class CheckLineTest(unittest.TestCase):
    def test_the_line(self):
        self.assertFalse(step_names.is_generic(CHECK))
        self.assertNotIn(easy_notes.BETWEEN, CHECK)
        self.assertNotRegex(CHECK, r"\d|\bsafe\b|\bor\b")

    def notes(self, wanted, *steps):
        items = [{"text": s, "from": n} for n, s in enumerate(steps, 1)]
        easy_notes.add(items, {"recipeInstructions": [{"text": s} for s in steps]}, wanted, None)
        return [i.get("note", "") for i in items], easy_notes.made_for(items, {}, {"recipeInstructions": []})

    def test_once_above_the_first_and_apart_from_the_words(self):
        steps = ("Simmer the stock.", "Dice the onion, mince the garlic and fry 5 minutes, until soft.", "Bake 20 minutes, until golden.")
        lines, made = self.notes(("check",), *steps)
        self.assertEqual((lines, made.get("check"), made.get("words")), (["", CHECK, ""], True, None))
        lines, made = self.notes(("words", "check"), *steps)
        words = [cooking_words.LINES[w] for w in ("Dice", "Mince")]
        self.assertEqual(lines, [SIMMER, easy_notes.BETWEEN.join([CHECK, *words]), ""])
        self.assertEqual((made["check"], made["words"]), (True, True))
        self.assertEqual(easy_notes.ours(lines[1]), ("", lines[1]))
        self.assertIsNone(easy_notes.ours(easy_notes.BETWEEN.join([words[0], CHECK])))
        lines, made = self.notes(("words",), *steps)
        self.assertEqual((lines[1], made.get("check")), (easy_notes.BETWEEN.join(words), None))
        self.assertEqual(self.notes(("check",), "Stir.", "Bake 20 minutes."), (["", ""], None))

    def follow(self, old, new, came, **made):
        old, new = ([{"text": t, "summary": s} for t, s in x] for x in (old, new))
        easy_notes.follow(old, new, came, [None if m is None else m + 1 for m in came], {"recipeInstructions": new}, {"times": [], "total": 0, **made})
        return [s["summary"] for s in new]

    def test_it_goes_along_with_the_step(self):
        old = [("Fry 5 minutes, until soft.", CHECK), ("Simmer it.", ""), ("Bake 20 minutes, until golden.", "")]
        self.assertEqual(self.follow(old, old, [0, 1, 2], check=True), [CHECK, "", ""])
        self.assertEqual(self.follow(old, [("Fry it.", CHECK), *old[1:]], [0, 1, 2], check=True), ["", "", CHECK])
        self.assertEqual(self.follow(old, [("Dice the onion.", ""), *old], [None, 0, 1, 2], check=True), ["", CHECK, "", ""])  # and no words by themselves
        off = [(old[0][0], ""), ("Simmer it.", SIMMER), old[2]]  # a person took it off
        self.assertEqual(self.follow(off, off, [0, 1, 2], check=True, words=True), ["", SIMMER, ""])
        typed = [("Fry it.", CHECK), ("Simmer it.", SIMMER)]  # a person's own, in a copy that never had it
        self.assertEqual(self.follow(typed, typed, [0, 1], words=True), [CHECK, SIMMER])


class CopyCheckTest(LinesTest):
    def test_the_setting(self):
        self.assertEqual(self.easy_only(easy_for="chosen").config.easy_notes, ("check",))
        self.assertEqual(self.easy_only(easy_for="chosen", easy_check=False).config.easy_notes, ())

    def test_the_copy_and_later_looks(self):
        steps = [STEPS[0], "Bake it for 20 minutes until golden.", "Fry it for 5 minutes until soft."]
        comp = self.pair_up(notes=("check",), steps=steps)
        self.assertEqual((self.line("Bake"), self.line("Fry")), (CHECK, ""))
        self.assertIn("Bake it for 20 minutes, until golden.", self.texts(self.copied()))
        self.assertEqual({s.get("summary") or "" for s in self.original()["recipeInstructions"]}, {""})
        self.quiet(comp)
        self.set_step(self.original(), 1, "Bake it for 25 minutes until golden.")
        self.look(comp)
        self.yes(comp)
        self.assertEqual(self.line("25 minutes, until golden"), CHECK)
        self.later(comp, 2)
        self.quiet(comp)
        self.summary("Bake", "")
        self.quiet(comp)
        self.assertEqual((self.line("Bake"), self.line("Fry")), ("", ""))


for name in [n for n in dir(LinesTest) if n.startswith("test")]:
    if name not in vars(CopyCheckTest):
        setattr(CopyCheckTest, name, None)  # they run in test_easy_notes_sync.py
del LinesTest, name

if __name__ == "__main__":
    unittest.main()
