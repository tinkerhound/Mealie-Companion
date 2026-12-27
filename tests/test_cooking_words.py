"""What a cooking word means, above the step that uses it first (cooking_words.py, easy_notes.py, EASY_WORDS)."""

import re
import unittest

from companion import cooking_words, easy, easy_notes, easy_sync, step_names
from companion.ai import AiClient
from companion.cleanup_feature import Outdated
from companion.store import SnapshotStore
from companion.writer import undo
from tests.test_easy import answer
from tests.test_easy_notes_sync import LinesTest, frozen_steps

USED = {
    "Fold in": ["Fold in the egg whites.", "Gently fold the chocolate chips into the dough.", "Stir until the flour is just folded in.", "Mix, folding in the walnuts."],
    "Simmer": ["Reduce the heat and simmer for 10 minutes.", "Bring to a gentle simmer.", "Heat, do not boil, but simmer for 5 minutes.", "Keep simmering, uncovered."],
    "Sauté": ["Sauté the onion.", "Saute onions in oil.", "Start sautéing the garlic."],
    "Reduce": ["Reduce the sauce by half.", "Let the sauce reduce.", "Lower the heat and cook until reduced by half."],
    "Cream": ["Cream the butter and sugar.", "Cream together the softened butter and sugar."],
    "Dice": ["Dice the onion.", "Peel and finely dice 2 carrots."], "Mince": ["Mince 2 cloves garlic.", "Mince the garlic."],
    "Broil": ["Broil for 2 minutes."], "Whisk": ["Whisk the eggs."], "Al dente": ["Cook until al dente."], "Poach": ["Poach the eggs."],
    "Knead": ["Knead for 10 minutes."], "Cut in": ["Cut in the cold butter.", "Cut the butter into the flour."], "Devein": ["Peel and devein the shrimp."],
    "Sear": ["Sear the steak on each side."], "Proof": ["Let the dough proof."], "Skim": ["Skim off the fat."], "Dredge": ["Dredge the chicken in the flour."],
}
NOTHING = """Fold the towel over the bowl.|Fold the dough over itself.|Fold the sides in over the rice and cheese.|Fold the omelet in half over the cheese.|Fold the foil over the edges
Reduce heat to low.|Reduce the oven temperature.|Cook until reduced to low.|Add the cream and butter.|Add milk, cream, butter.|Add cream cheese and mix.|Pour in the whipping cream.
Do not simmer the sauce.|Don’t let it boil or simmer.|Heat without simmering.|Cook the pasta in simmering water.|Never knead the dough.|Set the Instant Pot to sauté.|Press sauté and add oil.
Heat a sauté pan.|Add the dice to the pan.|Cut into small dice.|Fry the onion and mince for 5 minutes.|Add the zest and stir.|Top with poached eggs.|Beat with a whisk.
Take out: a bowl, a whisk, a sauté pan.|Whisk the eggs with an electric mixer.|Knead with the dough hook.|Turn the oven to broil and cook for 2 minutes.|Season the pan.|Season in winter.
Rest the meat.|Toast the bread.|Grill the corn.|Sear over medium-high heat.|Finish with a drizzle of oil.|Cut the butter into cubes.|Proof the yeast in warm water.|Serve with minced meat.
Simmer: small bubbles should rise.|Blanch in boiling water.|Dice the carrots into 1-inch cubes.|Score a win.|Hull the barley.|Skim milk is fine.|Poaching liquid goes in.
Sift through the lentils and remove any small stones.|Stir in the kale and braising greens until wilted.|If it tastes too sour, reduce the vinegar next time.
If it is sweet, reduce the syrup.|Beat until reduced-fat cream cheese is smooth.|Switch to whisk beaters for the next part.""".replace("\n", "|").split("|")
SIMMER, DICE, KNEAD = (cooking_words.LINES[w] for w in ("Simmer", "Dice", "Knead"))


class WordsTest(unittest.TestCase):
    def words(self, *steps):
        return cooking_words.first_uses(list(steps))

    def test_the_list(self):
        self.assertTrue(25 <= len(cooking_words.LINES) <= 40)
        for line in cooking_words.LINES.values():
            self.assertLessEqual(len(line.split(": ")[1].split()), 10, line)
            self.assertIsNone(re.search(r"\d|\b(?:minutes?|hours?|degrees|safe|done|cooked through|always|never|perfect\w*)\b|°", line), line)
            self.assertNotIn(easy_notes.BETWEEN, line)
            self.assertFalse(step_names.is_generic(line), line)  # STEP_NAMES=missing leaves it alone

    def test_the_word_as_an_instruction(self):
        for word, texts in USED.items():
            for text in texts:
                self.assertIn(word, self.words(text)[0], text)

    def test_other_meanings_get_nothing(self):
        for text in NOTHING:
            self.assertEqual(self.words(text), [[]], text)

    def test_only_the_first_use_and_two_for_a_step(self):
        self.assertEqual(self.words("Simmer for 5 minutes.", "Stir.", "Simmer again."), [["Simmer"], [], []])
        self.assertEqual(self.words("Dice the onion, mince the garlic and simmer the sauce.", "Dice the carrot.", "Simmer for an hour."), [["Dice", "Mince"], [], ["Simmer"]])
        self.assertEqual(self.words("Do not simmer it.", "Simmer it."), [[], ["Simmer"]])
        for steps in (("Attach the dough hook.", "Knead for 8 minutes."), ("Knead for 8 minutes.", "Bake it in the bread maker."), ("Set the bread maker to knead.",)):
            self.assertEqual(self.words(*steps), [[] for _ in steps], steps)  # not "with your hands"
        self.assertEqual(self.words("Simmer, that is, let it bubble a little.", "Simmer it."), [[], []])  # the recipe explained it


class FollowTest(unittest.TestCase):
    def follow(self, old, new, came, made=None):
        old, new = ([{"text": t, "summary": s} for t, s in x] for x in (old, new))
        easy_notes.follow(old, new, came, [None if m is None else m + 1 for m in came], {"recipeInstructions": new}, made or {"times": [], "total": 0, "words": True})
        return [s["summary"] for s in new]

    def test_steps_that_move_come_and_go(self):
        old = [("Dice the onion.", DICE), ("Simmer the sauce.", SIMMER), ("Simmer again.", "")]
        self.assertEqual(self.follow(old, old, [0, 1, 2]), [DICE, SIMMER, ""])
        self.assertEqual(self.follow(old, [old[1], old[0], old[2]], [1, 0, 2]), [SIMMER, DICE, ""])
        self.assertEqual(self.follow(old, [old[0], old[2]], [0, 2]), [DICE, SIMMER])
        self.assertEqual(self.follow(old, [("Simmer the stock.", ""), *old], [None, 0, 1, 2]), [SIMMER, DICE, "", ""])
        self.assertEqual(self.follow(old, [old[0], ("Boil the sauce.", SIMMER)], [0, 1]), [DICE, ""])
        self.assertEqual(self.follow(old, [*old, ("Knead for a while.", "")], [0, 1, 2, None]), [DICE, SIMMER, "", KNEAD])

    def test_what_a_person_did_stays(self):
        old = [("Dice the onion.", ""), ("Simmer the sauce.", SIMMER), ("Dice the carrot.", "")]
        self.assertEqual(self.follow(old, old, [0, 1, 2]), ["", SIMMER, ""])  # taken off
        self.assertEqual(self.follow(old, old[1:], [1, 2]), [SIMMER, ""])
        old[0] = ("Dice the onion.", "Dice: my way")
        self.assertEqual(self.follow(old, old, [0, 1, 2]), ["Dice: my way", SIMMER, ""])
        three = [("Dice the onion, mince the garlic and simmer it.", cooking_words.LINES["Mince"]), ("Simmer it.", SIMMER)]
        self.assertEqual(self.follow(three, three, [0, 1]), [s for _, s in three])  # the third does not move up when one was taken off

    def test_a_copy_that_never_had_them(self):
        old = [("Dice the onion.", easy_notes.STOP), ("Simmer the sauce.", SIMMER)]  # a person typed just that
        self.assertEqual(self.follow(old, [("Boil it.", ""), ("Boil the sauce.", SIMMER)], [0, 1], {"times": [], "total": 0}), ["", SIMMER])
        self.assertIsNone(easy_notes.made_for([{"text": "x"}], {}, {}))
        self.assertNotIn("words", easy_notes.made_for([{"note": easy_notes.STOP}], {}, {}))


STEPS = ["Dice the onion.", "Boil the sauce for 5 minutes.", "Simmer the sauce for 20 minutes.", "Simmer the beans for 30 minutes."]


class CopyWordsTest(LinesTest):
    def words_pair(self, notes=("words",), **changes):
        return self.pair_up(notes=notes, steps=STEPS, **changes)

    def test_the_card_the_copy_and_later_looks(self):
        comp = self.easy_only(easy_for="chosen", easy_words=True)
        self.assertEqual(comp.config.easy_notes, ("words", "check"))
        self.assertEqual(self.easy_only(easy_for="chosen", easy_check=False).config.easy_notes, ())
        comp = self.words_pair()
        self.assertEqual((self.line("Dice"), self.line("the sauce for 20"), self.line("the beans")), (DICE, SIMMER, ""))
        self.assertEqual({s.get("summary") or "" for s in self.original()["recipeInstructions"]}, {""})
        self.quiet(comp)
        self.summary("Dice", "")
        self.quiet(comp)
        self.summary("Dice", "Small cubes please")
        self.quiet(comp)

    def test_the_waiting_version_shows_them_and_a_dry_run_writes_nothing(self):
        comp = self.easy_only(easy_for="chosen")
        comp.cycle()
        r = self.fake.add_recipe("Plain Cake", ["1 cup butter"], steps=STEPS)
        self.ai.replies.append(answer({n: [s] for n, s in enumerate(STEPS, 1)}))
        saved = easy.suggest(AiClient(self.ai.url, "fake-model"), self.store, comp.client.get_recipe(r["id"]), notes=("words",), now=self.clock)
        self.assertEqual([s["summary"] for s in easy.card(saved)["new"] if s.get("summary")], [DICE, SIMMER])
        self.assertIn(f"  ({SIMMER})", easy.describe(saved))
        before = len(self.fake.recipes)
        self.apply(comp, r, now=self.clock, dry_run=True)
        self.assertEqual(len(self.fake.recipes), before)

    def test_a_synced_step_takes_the_line_along(self):
        comp = self.words_pair()
        self.set_step(self.original(), 2, "Simmer the sauce for 25 minutes.")  # another time: the line stays
        self.look(comp)
        self.yes(comp)
        self.assertEqual((self.line("for 25"), self.line("the beans")), (SIMMER, ""))
        del self.original()["recipeInstructions"][2]  # the step goes: the line is above the next one that uses the word
        self.saved(self.original())
        self.look(comp)
        [item] = self.queue.of(self.id)
        shown = [s.get("summary") or "" for s in easy_sync.card(item)["ways"][0]["new"]["steps"]]
        self.yes(comp, item)
        self.assertEqual(self.lines(), shown)
        self.assertNotIn("the sauce for 25", " ".join(self.texts(self.copied())))
        self.assertEqual((self.line("Dice"), self.line("the beans")), (DICE, SIMMER))
        self.quiet(comp)

    def test_a_word_put_in_an_earlier_step_of_the_copy(self):
        for keep in (False, True):
            with self.subTest(keep=keep):
                comp = self.words_pair()
                self.set_step(self.copied(), self.at("Boil"), "Simmer the sauce for 5 minutes.")
                self.look(comp)
                item = self.own()
                n, m = self.at("for 5") + 1, self.at("for 20") + 1
                self.assertEqual(item["changes"]["copy"], [f"Step {n}: “{SIMMER}” comes here", f"Step {m}: “{SIMMER}” goes, it does not fit any more"])
                before = frozen_steps(self.copied())
                self.yes(comp, item, dry_run=True)
                self.assertEqual(frozen_steps(self.copied()), before)
                if keep:
                    easy_sync.leave(self.store, self.queue, item["key"])
                    self.assertEqual((self.line("for 5"), self.line("for 20")), ("", SIMMER))
                    self.quiet(comp)
                    self.set_step(self.copied(), self.at("for 5"), "Simmer the sauce for 5 minutes, covered.")
                    self.look(comp)
                    self.assertEqual(len(self.own()["changes"]["copy"]), 2)  # asked again as a whole, so never one half of it
                else:
                    texts = self.texts(self.copied())
                    self.yes(comp, item)
                    self.assertEqual((self.line("for 5"), self.line("for 20"), self.texts(self.copied())), (SIMMER, "", texts))
                    undo(comp.client, SnapshotStore(self.data), self.copied()["id"], force=True)
                    self.assertEqual((self.line("for 5"), self.line("for 20")), ("", SIMMER))
                    self.later(comp, 2)
                if not keep:
                    self.quiet(comp)
                for r in list(self.fake.recipes):
                    del self.fake.recipes[r]
                self.setUp()

    def test_changed_after_the_card(self):
        comp = self.words_pair()
        self.set_step(self.copied(), self.at("Boil"), "Simmer the sauce for 5 minutes.")
        self.look(comp)
        item = self.own()
        self.set_step(self.copied(), self.at("Dice"), "Simmer the onion.")
        with self.assertRaises(Outdated):
            self.yes(comp, item)
        self.assertEqual(self.line("for 20"), SIMMER)

    def test_a_copy_made_without_the_setting_gets_none(self):
        for notes in ((), ("breaks",), ("times",)):
            with self.subTest(notes=notes):
                comp = self.words_pair(notes=notes, easy_words=True)
                self.assertNotIn("words", self.store.pair(self.id)["sync"].get("lines") or {})
                self.set_step(self.original(), 2, "Simmer the sauce for 25 minutes.")
                self.look(comp)
                self.yes(comp)
                self.assertNotIn("Simmer:", " ".join(self.lines()))
                for r in list(self.fake.recipes):
                    del self.fake.recipes[r]
                self.setUp()

    def test_where_a_line_comes_to_stand_is_part_of_the_yes(self):
        def offer(words):
            old, new = ([{"title": "", "text": t, "summary": s} for t, s in zip("ab", x)] for x in ((SIMMER, ""), words))
            return {"says": [], "ways": {"to-copy": {"changes": {}, "came": [0, 1], "old": {"lines": [], "steps": old}, "new": {"lines": [], "steps": new}}}}
        self.assertEqual(len({easy_sync._sign(offer(x)) for x in ((SIMMER, ""), ("", SIMMER), ("", ""))}), 3)


for name in [n for n in dir(LinesTest) if n.startswith("test")]:
    if name not in vars(CopyWordsTest):
        setattr(CopyWordsTest, name, None)  # they run in test_easy_notes_sync.py
del LinesTest, name

if __name__ == "__main__":
    unittest.main()
