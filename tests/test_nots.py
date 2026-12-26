"""What a step says not to do stays the same, in clearer steps and in easy copies; and links under the right line of a copy."""

import unittest
from unittest import mock

from companion import easy, nots
from companion.cleanup_checks import check_suggestion
from companion.cleanup_feature import nothing_to_check
from tests.test_easy import answer
from tests.test_easy_sync_safety import SafetyTest as _Safety
from tests.test_step_links import line

TURNED = [
    ("Add the sugar and the flour.", "Do not add the sugar and the flour."), ("Bake for 15 minutes.", "Never bake for 15 minutes."),
    ("Add the sugar.", "Omit the sugar."), ("Do not stir. Add the milk.", "Stir. Do not add the milk."),
    ("Stir the sauce, but do not boil.", "Do not stir the sauce, but boil."), ("Do not cover or stir the rice.", "Do not cover the rice. Stir the rice."),
    ("Do not stir, shake or lift the pan.", "Do not stir. Shake or lift the pan."), ("Cook until no longer pink.", "Cook until pink."),
    ("No need to peel the potatoes.", "Do not peel the potatoes."), ("It should be not too hot.", "It should be not hot."),
    ("Use oil instead of butter.", "Use butter instead of oil."), ("Do not add the salt yet. Add the sugar.", "Do not add the sugar yet. Add the salt."),
    ("Don’t forget to add the sugar.", "Don’t add the sugar."), ("Do not add salt before the beans are soft.", "Do not add salt after the beans are soft."),
    ("Whether or not you peel them, wash the apples.", "Do not peel the apples. Wash the apples."), ("Do not stir.", "Do not stir. Stir."),
    ("Do not add the salt. Add the salted butter.", "Add the salt. Do not add the salted butter."), ("Add the cream, not the cream cheese.", "Add the cream cheese, not the cream."),
    ("Do not add the rice vinegar, add the rice.", "Do not add the rice, add the rice vinegar."),
    ("Do not add salt yet. Add the salted butter first.", "Add the salt first. Do not add the salted butter yet."),
    ("Avoid opening the oven. Turn the pan.", "Open the oven. Avoid turning the pan."), ("Die Milch rühren.", "Die Milch nicht rühren."),
]
SAME = [
    ("Do not stir the sauce.", "Don’t stir the sauce."), ("Don't overmix.", "Avoid overmixing."), ("Cook it without stirring.", "Cook it. Do not stir."),
    ("Do not let the milk boil.", "The milk must not boil."), ("Do not cover or stir the rice.", "Do not cover the rice. Do not stir the rice."),
    ("Do not stir it.", "Never stir the caramel."), ("Without stirring, cook the rice and add milk.", "Cook the rice without stirring. Add the milk."),
    ("You don't need to peel the potatoes.", "No need to peel the potatoes."), ("Peeling is not necessary.", "It is not necessary to peel."),
    ("Let it cook so it does not burn and serve warm.", "Let it cook so it does not burn. Serve it warm."),
    ("Stir gently (do not mash the beans).", "Stir gently. Do not mash the beans."), ("Do not open the oven while baking.", "While baking, do not open the oven."),
    ("Cook the rice, covered, without lifting the lid for 15 minutes.", "Cover the rice. Cook for 15 minutes. Do not lift the lid."),
    ("Do not salt the salted butter.", "Never salt the salted butter."),
    ("Bake 20 minutes, not over 25 minutes.", "Bake 20 minutes and no longer than 25 minutes."),
]


def cleaned(old, new):
    olds, news = ([x] if isinstance(x, str) else x for x in (old, new))
    return check_suggestion([{"text": t, "ingredientReferences": [], "title": ""} for t in olds], [],
                            {"steps": [{"text": t, "from": [n]} for n, t in enumerate(news, 1)], "additions": []})


class NotsTest(unittest.TestCase):
    def test_what_may_not_be_done_stays_the_same(self):
        for old, new in TURNED:
            self.assertTrue(any(nots.compare(old, new)), (old, new))
        for old, new in SAME:
            self.assertEqual(nots.compare(old, new), ([], []), (old, new))

    def test_the_words_of_the_recipe_itself_always_pass(self):
        for text in {x for pair in TURNED + SAME for x in pair}:
            self.assertEqual(nots.compare(text, text), ([], []), text)

    def test_an_easy_step_with_an_added_or_moved_not_is_refused(self):
        for old, new in TURNED[:-1]:
            self.assertTrue(easy.step_problems(old, [], easy.easy_words.sentences(new)), (old, new))
        for old, new in (("Do not stir. Add the milk.", ["Do not stir.", "Add the milk."]), ("Cook without stirring for 5 minutes.", ["Cook without stirring for 5 minutes."])):
            self.assertEqual(easy.step_problems(old, [], new), [])

    def test_an_easy_step_with_another_warning_is_refused(self):
        self.assertTrue(any("warning was added" in p for p in easy.step_problems("Pour in the oil.", [], ["Pour in the oil.", "Careful, it can burn."])))
        self.assertTrue(any("warning was lost" in p for p in easy.step_problems("Pour in the hot oil, it can burn.", [], ["Pour in the hot oil."])))

    def test_clearer_steps(self):
        """Lost or moved is refused, added is a warning: then CLEANUP_AUTO asks."""
        r = cleaned("Do not stir. Add the milk.", "Stir. Do not add the milk.")
        self.assertTrue(any("is about something else now" in p for p in r.problems), r.problems)
        self.assertTrue(cleaned(["Do not stir the rice.", "Stir the beans."], ["Stir the rice.", "Do not stir the beans."]).problems)
        for old, new in (("Add the sugar.", "Do not add the sugar."), ("Pour in the oil.", "Pour in the oil, but take care.")):
            r = cleaned(old, new)
            self.assertEqual(r.problems, [])
            self.assertFalse(nothing_to_check({"problems": r.problems, "warnings": r.warnings}), new)
        r = cleaned("Do not let the milk boil.", "The milk must not boil.")
        self.assertEqual((r.problems, r.warnings), ([], []))

    def test_butter_is_lost_when_only_the_peanut_butter_is_left(self):
        foods = [line("butter"), line("peanut butter")]
        old = "Melt the butter, then stir in the peanut butter."
        self.assertIn("ingredient no longer mentioned: butter", easy.step_problems(old, foods, ["Stir in the peanut butter."]))
        self.assertEqual(easy.step_problems(old, foods, ["Melt the butter.", "Stir in the peanut butter."]), [])


def places(foods, linked, *lines):
    """The linked foods under each line of a copy, made of one step."""
    ours = [line(f) if isinstance(f, str) else f for f in foods]
    original = {"recipeIngredient": ours, "recipeInstructions": [{"text": " ".join(lines), "ingredientReferences": [{"referenceId": f"r-{f}"} for f in linked]}]}
    made = easy.build_steps(original, [{"text": t, "title": "", "from": 1} for t in lines], original)
    return [[r["referenceId"].removeprefix("r-") for r in s["ingredientReferences"]] for s in made]


class PlacesTest(unittest.TestCase):
    def test_a_name_inside_a_longer_name(self):
        for short, long, other in (("butter", "peanut butter", "Stir in the peanut butter."), ("sugar", "brown sugar", "Add the brown sugar."),
                                   ("milk", "coconut milk", "Add the coconut milk."), ("flour", "rice flour", "Add the rice flour."), ("salt", "salted butter", "Melt the salted butter.")):
            use = f"Put the {short} in a bowl."
            self.assertEqual(places([short, long], [short], use, other), [[short], []])
            self.assertEqual(places([short, long], [short], other, use), [[], [short]])
            self.assertEqual(places([short, long], [short, long], use, other), [[short], [long]])
        self.assertEqual(places([line("egg", 2, plural="eggs"), "eggplant"], ["egg", "eggplant"], "Slice the eggplant.", "Beat the eggs."), [["eggplant"], ["egg"]])

    def test_a_longer_name_that_is_in_no_line(self):
        self.assertEqual(places(["butter"], ["butter"], "Stir in the peanut butter.", "Melt the butter."), [[], ["butter"]])

    def test_lines_that_are_still_text(self):
        foods = [{**line(None, ref=f"r-{n}"), "note": n} for n in ("2 cups brown sugar, packed", "1 cup sugar")]
        self.assertEqual(places(foods, ["1 cup sugar", "2 cups brown sugar, packed"], "Add the brown sugar.", "Add the sugar."), [["2 cups brown sugar, packed"], ["1 cup sugar"]])

    def test_once_where_it_is_used_first(self):
        self.assertEqual(places(["butter"], ["butter"], "Do not let the butter brown.", "Melt the butter.", "Set the butter aside."), [[], ["butter"], []])
        self.assertEqual(places(["butter"], ["butter"], "Melt half the butter.", "Fry the onion.", "Add the rest of the butter."), [["butter"], [], ["butter"]])

    def test_no_line_names_it(self):
        self.assertEqual(places(["butter", "salt"], ["butter", "salt"], "Preheat the pan.", "Mix all the ingredients.", "Bake."), [[], ["butter", "salt"], []])
        self.assertEqual(places(["butter"], ["butter"], "Preheat the pan.", "Shape the dough."), [[], []])
        self.assertEqual(places(["butter"], ["butter"], "Shape the dough."), [["butter"]])

    def test_a_shorter_name_that_can_only_be_this_line(self):
        self.assertEqual(places(["extra-virgin olive oil", "chicken broth", "chicken thighs"], ["extra-virgin olive oil", "chicken broth", "chicken thighs"],
                                "Brown the chicken in the oil.", "Pour in the broth."), [["extra-virgin olive oil", "chicken thighs"], ["chicken broth"]])


class AutoTest(_Safety):
    """EASY_SYNC=auto with a bad answer of the AI."""

    def remade(self, text, *actions):
        comp = self.auto()
        self.ai.replies[:] = [answer({2: list(actions)})] * 4
        self.set_step(self.original(), 1, text)
        return comp

    def test_a_not_that_the_ai_added_is_not_written(self):
        for actions in (["Do not add the sugar, the flour or 1 cup milk.", "Bake for 15 minutes at 400°F."],
                        ["Add the sugar and the flour and 1 cup milk.", "Never bake for 15 minutes at 400°F."]):
            comp = self.remade("Add the sugar and the flour and 1 cup milk then bake 15 minutes at 400°F.", *actions)
            self.asked_why(comp)
            self.assertFalse([t for t in self.texts(self.copied()) if "Do not add" in t or "Never" in t])
            self.doCleanups()
            self.setUp()

    def test_a_step_with_a_warning_made_by_the_ai_waits(self):
        real, base = easy.step_actions, "Add the sugar and the flour and 1 cup milk then bake 15 minutes at 400°F."
        comp = self.remade(base, "Add the sugar and the flour and 1 cup milk.", "Bake for 15 minutes at 400°F.")
        warned = lambda *a: (lambda r: ({n: [*x, "Avoid the steam."] for n, x in r[0].items()}, *r[1:]))(real(*a))
        with mock.patch.object(easy, "step_actions", warned):  # as if the checks had missed it
            self.asked_why(comp, "has a warning, and the AI wrote that step again")


for name in [n for n in dir(_Safety) if n.startswith("test_")]:  # they run in their own file
    setattr(AutoTest, name, None)
del _Safety


if __name__ == "__main__":
    unittest.main()
