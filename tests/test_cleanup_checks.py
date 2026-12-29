"""Mechanical checks for clean-up suggestions. Fixtures are written for these tests."""

import unittest
from fractions import Fraction

from companion import easy, timing
from companion.ai import AiReply, check_schema
from companion.cleanup_feature import TASKS, make_suggestion
from companion.options import CLEANUP_LEVELS
from companion.cleanup_checks import (ACCEPTED_SCHEMA, SUGGESTION_SCHEMA, check_suggestion, numbers, quantities, temperatures, times)


def step(text, title="", refs=(), duration=None, summary=""):
    return {"id": f"id-{abs(hash(text)) % 10000}", "title": title, "summary": summary, "text": text,
            "ingredientReferences": [{"referenceId": r} for r in refs], "noteReferences": [],
            "durationSeconds": duration}


def ing(food, qty=None, unit=None, note=""):
    return {"quantity": qty, "unit": {"name": unit} if unit else None, "food": {"name": food}, "note": note,
            "referenceId": f"ref-{food}"}


# A cookie-dough-like recipe written for the tests: grammar problems, toasting after use.
STEPS = [
    step("mix butter brown sugar and vanilla good until creamy", refs=["ref-butter", "ref-brown sugar"]),
    step("add milk then the flour 1 tablespoon at time", refs=["ref-milk", "ref-flour"]),
    step("Toast the flour at 350°F for 5 minutes first and let cool.", refs=["ref-flour"]),
    step("Stir in ½ cup chocolate chips."),
]
INGS = [ing("butter", 0.5, "cup", "softened"), ing("brown sugar", 0.75, "cup"), ing("vanilla", 1, "teaspoon"),
        ing("milk", 2, "tablespoon"), ing("flour", 1, "cup"), ing("chocolate chips", 0.5, "cup")]

GOOD = {
    "steps": [
        {"text": "Preheat the oven to 350°F. Spread the flour on a baking sheet and toast it for 5 minutes. "
                 "Let it cool.", "from": [3]},
        {"text": "Mix the butter, brown sugar and vanilla until creamy.", "from": [1]},
        {"text": "Mix in the milk. Add the cooled flour 1 tablespoon at a time.", "from": [2]},
        {"text": "Stir in 1/2 cup chocolate chips.", "from": [4]},
    ],
    "additions": ["Preheat the oven", "baking sheet"],
}


def variant(**changes):
    import copy
    reply = copy.deepcopy(GOOD)
    for i, text in changes.items():
        reply["steps"][int(i[1:])]["text"] = text
    return reply


class ParsingTests(unittest.TestCase):
    def test_numbers_by_value(self):
        self.assertEqual(numbers("½ cup"), {Fraction(1, 2)})
        self.assertEqual(numbers("1/2 cup"), {Fraction(1, 2)})
        self.assertEqual(numbers("0.5 cup"), {Fraction(1, 2)})
        self.assertEqual(numbers("1 1/2 cups"), {Fraction(3, 2)})
        self.assertEqual(numbers("bake ten minutes"), {Fraction(10)})

    def test_times_and_temperatures(self):
        self.assertEqual(times("bake 10-12 minutes, rest 1 hour"),
                         {((10, 12), "min"), ((1,), "h")})
        self.assertEqual(times("bake 10 to 12 mins"), {((10, 12), "min")})
        self.assertEqual(temperatures("Heat to 350°F"), {((350,), "f")})
        self.assertEqual(temperatures("Heat to 180 degrees C"), {((180,), "c")})
        self.assertEqual(temperatures("Heat to 350 F"), {((350,), "f")})
        self.assertEqual(temperatures("Add 2 eggs"), set())


class CheckTests(unittest.TestCase):
    def check(self, reply, steps=STEPS, ings=INGS):
        return check_suggestion(steps, ings, reply)

    def test_joined_steps_keep_every_note_link(self):
        old = [{**step("Mix it."), "noteReferences": [{"referenceId": "n1"}, {"referenceId": "n2"}]},
               {**step("Bake it."), "noteReferences": [{"referenceId": "n2"}, {"referenceId": "n3"}]}]
        r = check_suggestion(old, [], {"steps": [{"text": "Mix it. Bake it.", "from": [1, 2]}], "additions": []})
        self.assertEqual(r.steps[0]["noteReferences"], [{"referenceId": n} for n in ("n1", "n2", "n3")])

    def test_schema(self):
        self.assertEqual(check_schema(GOOD, ACCEPTED_SCHEMA), [])  # an answer without the ingredients is good enough
        self.assertEqual(len(check_schema(GOOD, SUGGESTION_SCHEMA)), 4)
        self.assertEqual(check_schema({**GOOD, "steps": [{**s, "uses": [1]} for s in GOOD["steps"]]}, SUGGESTION_SCHEMA), [])
        for odd in ("butter", [0, "x", 1.5, None], {"a": 1}, None):
            self.assertEqual(check_schema({**GOOD, "steps": [{**s, "uses": odd} for s in GOOD["steps"]]}, ACCEPTED_SCHEMA), [])

    def test_good_suggestion_passes(self):
        r = self.check(GOOD)
        self.assertEqual(r.problems, [])
        self.assertEqual(len(r.steps), 4)
        self.assertEqual(r.steps[0]["ingredientReferences"], [{"referenceId": "ref-flour"}])
        self.assertEqual(r.steps[1]["ingredientReferences"],
                         [{"referenceId": "ref-butter"}, {"referenceId": "ref-brown sugar"}])
        self.assertIn("preheat", r.new_words)
        self.assertEqual(r.additions, ["Preheat the oven", "baking sheet"])

    def test_invented_number(self):
        r = self.check(variant(s3="Stir in 1 cup chocolate chips."))
        self.assertIn("amount not in the recipe: 1 cup chocolate chips", r.problems)
        self.assertEqual(r.steps, [])

    def test_amount_given_to_another_ingredient(self):
        r = self.check(variant(s1="Mix 3/4 cup butter, the brown sugar and vanilla until creamy."))
        self.assertIn("amount not in the recipe: 3/4 cup butter", r.problems)

    def test_amount_with_food_words_between(self):
        r = self.check(variant(s1="Mix 1/2 cup softened butter, brown sugar and vanilla until creamy."))
        self.assertEqual(r.problems, [])

    def test_invented_plain_number(self):
        r = self.check(variant(s3="Stir in 1/2 cup chocolate chips, about 40 of them."))
        self.assertIn("numbers not in the recipe: 40", r.problems)

    def test_invented_number_word(self):
        r = self.check(variant(s3="Stir in the chocolate chips, then chill for twenty minutes."))
        self.assertTrue(any("20" in p for p in r.problems), r.problems)

    def test_ingredient_amount_moved_in_is_fine(self):
        r = self.check(variant(s1="Mix 1/2 cup butter, 3/4 cup brown sugar and the vanilla until creamy."))
        self.assertEqual(r.problems, [])

    def test_dropped_time(self):
        r = self.check(variant(s0="Preheat the oven to 350°F. Toast the flour on a baking sheet. Let it cool."))
        self.assertIn("time lost or changed: 5 min", r.problems)

    def test_changed_time(self):
        r = self.check(variant(s0="Toast the flour at 350°F for 8 minutes. Let it cool."))
        self.assertIn("time lost or changed: 5 min", r.problems)
        self.assertIn("time not in the recipe: 8 min", r.problems)

    def test_dropped_temperature(self):
        r = self.check(variant(s0="Toast the flour in the oven for 5 minutes. Let it cool."))
        self.assertIn("temperature lost or changed: 350 f", r.problems)

    def test_changed_scale(self):
        r = self.check(variant(s0="Toast the flour at 350°C for 5 minutes. Let it cool."))
        self.assertTrue(any(p.startswith("temperature") for p in r.problems), r.problems)

    def test_invented_temperature_without_number_in_recipe(self):
        steps = [step("Bake until golden."), *STEPS[1:]]
        reply = variant(s0="Bake at 375°F until golden.")
        reply["steps"][0]["from"] = [1]
        reply["steps"][1]["from"] = [3]
        r = self.check(reply, steps=steps)
        self.assertTrue(any("375" in p for p in r.problems), r.problems)

    def test_dropped_ingredient(self):
        r = self.check(variant(s1="Mix the butter and brown sugar until creamy."))
        self.assertIn("ingredient no longer mentioned: vanilla", r.problems)

    def test_plural_counts_as_mentioned(self):
        steps = [step("Slice the egg."), *STEPS[1:]]
        reply = variant(s0="Slice the eggs.")
        reply["steps"][0]["from"] = [1]
        reply["steps"][1]["from"] = [3]
        reply["steps"][1]["text"] = STEPS[2]["text"]
        r = self.check(reply, steps=steps, ings=[*INGS, ing("egg", 2)])
        self.assertNotIn("ingredient no longer mentioned: egg", r.problems)

    def test_food_safety_claim(self):
        r = self.check(variant(s0="Toast the flour at 350°F for 5 minutes to kill any bacteria. Let it cool."))
        self.assertTrue(any("food-safety" in p for p in r.problems), r.problems)
        r = self.check(variant(s0="Toast the flour at 350°F for 5 minutes so it is safe to eat."))
        self.assertTrue(any("food-safety" in p for p in r.problems), r.problems)

    def test_web_address(self):
        r = self.check(variant(s3="Stir in 1/2 cup chocolate chips. More at www.example.test"))
        self.assertIn("the suggestion contains a web address", r.problems)

    def test_step_not_used(self):
        reply = variant()
        reply["steps"].pop()
        r = self.check(reply)
        self.assertIn("original step 4 is not used by any new step", r.problems)

    def test_step_that_does_not_exist(self):
        reply = variant()
        reply["steps"][3]["from"] = [4, 9]
        self.assertIn("new step 4 names original step 9, which does not exist", self.check(reply).problems)

    def test_linked_step_split(self):
        reply = variant()
        reply["steps"][1]["from"] = [1]
        reply["steps"][2]["from"] = [1, 2]
        r = self.check(reply)
        self.assertTrue(any("original step 1" in p and "split" in p for p in r.problems), r.problems)

    def test_plain_step_may_be_split(self):
        reply = variant()
        reply["steps"][3]["text"] = "Stir in 1/2 cup chocolate chips."
        reply["steps"].append({"text": "Stir until the chocolate chips are mixed in.", "from": [4]})
        self.assertEqual(self.check(reply).problems, [])

    def test_merge_carries_links_and_title(self):
        steps = [step("Cream butter and brown sugar.", title="Dough", refs=["ref-butter"]),
                 step("Add vanilla.", refs=["ref-vanilla", "ref-butter"])]
        reply = {"steps": [{"text": "Cream the butter and brown sugar, then add the vanilla.", "from": [1, 2]}],
                 "additions": []}
        r = self.check(reply, steps=steps)
        self.assertEqual(r.problems, [])
        self.assertEqual(r.steps[0]["title"], "Dough")
        self.assertEqual([x["referenceId"] for x in r.steps[0]["ingredientReferences"]], ["ref-butter", "ref-vanilla"])

    def test_merge_two_titles_rejected(self):
        steps = [step("Cream butter.", title="Dough"), step("Add vanilla.", title="Flavour")]
        reply = {"steps": [{"text": "Cream the butter and add the vanilla.", "from": [1, 2]}], "additions": []}
        self.assertIn("new step 1 merges 2 steps that each have a title", self.check(reply, steps=steps).problems)

    def test_merge_two_durations_rejected(self):
        steps = [step("Chill.", duration=600), step("Rest.", duration=300)]
        reply = {"steps": [{"text": "Chill, then rest.", "from": [1, 2]}], "additions": []}
        self.assertIn("new step 1 merges 2 steps that each have a time", self.check(reply, steps=steps).problems)

    def test_empty_step(self):
        self.assertIn("new step 4 is empty", self.check(variant(s3="  ")).problems)



class LevelTest(unittest.TestCase):
    STEPS = [{"text": "mix the flour"}, {"text": "bake it 10 minutes"}]

    def check(self, steps, level):
        return check_suggestion(self.STEPS, [], {"steps": steps, "additions": []}, level=level).ok

    def test_light_keeps_every_step_in_its_place(self):
        a, b = {"text": "Mix the flour.", "from": [1]}, {"text": "Bake it for 10 minutes.", "from": [2]}
        joined = {"text": "Mix the flour. Bake it for 10 minutes.", "from": [1, 2]}
        split = [a, {"text": "Bake it.", "from": [2]}, {"text": "Wait 10 minutes.", "from": [2]}]
        self.assertTrue(self.check([a, b], "light"))
        for steps in ([b, a], [joined], split):
            self.assertFalse(self.check(steps, "light"))
            self.assertTrue(self.check(steps, "normal") and self.check(steps, "thorough"))

    def test_every_level_has_the_same_checks(self):
        for level in CLEANUP_LEVELS:
            bad = [{"text": "Mix the flour.", "from": [1]}, {"text": "Bake it for 12 minutes.", "from": [2]}]
            self.assertFalse(self.check(bad, level), level)
            self.assertIn("Never invent an amount", TASKS[level])



class TextIngredientTests(unittest.TestCase):
    """Recipes whose ingredient lines are still plain text (not parsed yet)."""

    INGS = [{"quantity": 0, "unit": None, "food": None, "note": t, "display": t}
            for t in ("1 cup lemon juice", "4-5 cups water", "1/2 cup sugar")]
    STEPS = [step("Mix the sugar with some water, then add lemon juice and the rest of the water.")]

    def test_amounts_from_text_lines_are_known(self):
        reply = {"steps": [{"text": "Mix 1/2 cup sugar with water. Add 1 cup lemon juice and 4-5 cups water.",
                            "from": [1]}], "additions": []}
        self.assertEqual(check_suggestion(self.STEPS, self.INGS, reply).problems, [])

    def test_invented_amount_still_caught(self):
        reply = {"steps": [{"text": "Mix 3 cups sugar with water. Add lemon juice and water.", "from": [1]}],
                 "additions": []}
        problems = check_suggestion(self.STEPS, self.INGS, reply).problems
        self.assertIn("amount not in the recipe: 3 cup", problems)

    def test_unchanged_and_filler_words(self):
        same = {"steps": [{"text": self.STEPS[0]["text"], "from": [1]}], "additions": []}
        self.assertTrue(check_suggestion(self.STEPS, self.INGS, same).unchanged)
        reply = {"steps": [{"text": "Mix the sugar into the water in a bowl; then they\u2019re added to the "
                                    "lemon juice and the rest of the water.", "from": [1]}], "additions": []}
        r = check_suggestion(self.STEPS, self.INGS, reply)
        self.assertEqual(r.new_words, ["added", "bowl"])


class WordingKeptTests(unittest.TestCase):
    """Slips seen in a real eval: vague amounts dropped, optional made required, about made exact."""

    def run_check(self, old, new):
        reply = {"steps": [{"text": new, "from": [1]}], "additions": []}
        return check_suggestion([step(old)], [], reply).problems

    def test_vague_amount_dropped(self):
        problems = self.run_check("Stir, then add a few handfuls of ice and serve.", "Stir. Add ice and serve.")
        self.assertIn("vague amount dropped: 'handful'", problems)
        self.assertIn("vague amount dropped: 'a few'", problems)
        self.assertEqual(self.run_check("Add a pinch of salt.", "Add a pinch of salt and stir."), [])

    def test_to_taste_kept(self):
        self.assertIn("vague amount dropped: 'to taste'", self.run_check("Season to taste.", "Season with salt."))

    def test_optional_made_required(self):
        problems = self.run_check("You may need a spatula to press the juice through.",
                                  "Use a spatula to press the juice through.")
        self.assertTrue(any(p.startswith("optional wording dropped") for p in problems), problems)
        self.assertEqual(self.run_check("You have the option to garnish with mint.", "Garnish with mint, if desired."),
                         [])

    def test_approximate_made_exact(self):
        problems = self.run_check("Heat about 2 minutes.", "Heat for 2 minutes.")
        self.assertIn('an approximate amount ("about ...") became exact', problems)
        self.assertEqual(self.run_check("Heat about 2 minutes.", "Heat for about 2 minutes."), [])

    def test_can_of_beans_is_not_optional_wording(self):
        self.assertEqual(self.run_check("Open 1 can of beans and drain.", "Drain the 1 can of beans."), [])


class AddedAmountWarningTests(unittest.TestCase):
    """Amounts copied from the ingredient list into a step pass, but are flagged: step text
    does not scale with the servings. Fixture modeled on a lemonade recipe, written for the test."""

    OLD = [step("In a pitcher place syrup, lemon juice, and water. Stir together."),
           step("Melt the butter about 1 1/2 - 2 minutes."),
           step("Add 2 cups flour.")]
    INGS = [ing("lemon juice", 1, "cup"), ing("water", 5, "cup", "4-5 cups"), ing("butter", 4, "tablespoon"),
            ing("flour", 2, "cup")]

    def check(self, *texts):
        reply = {"steps": [{"text": t, "from": [i]} for i, t in enumerate(texts, 1)], "additions": []}
        return check_suggestion(self.OLD, self.INGS, reply)

    def test_amounts_added_from_ingredients_pass_with_a_warning(self):
        r = self.check("In a pitcher, combine the syrup, 1 cup lemon juice, and 4-5 cups water. Stir.",
                       "Melt the butter for about 1 1/2 to 2 minutes.", "Add 2 cups flour.")
        self.assertEqual(r.problems, [])
        self.assertEqual(len(r.warnings), 2, r.warnings)
        self.assertTrue(r.warnings[0].startswith("step 1: amount added to the step text: 1 cup lemon juice"))
        self.assertIn("4-5 cups water", r.warnings[1])
        self.assertIn("does not scale", r.warnings[1])

    def test_amount_already_in_the_step_is_not_flagged(self):
        r = self.check("In a pitcher, combine the syrup, lemon juice and water. Stir.",
                       "Melt the butter for about 1 1/2 to 2 minutes.", "Add 2 cups of flour.")
        self.assertEqual(r.problems, [])
        self.assertEqual(r.warnings, [])

    def test_amount_moved_to_another_step_is_flagged(self):
        r = self.check("In a pitcher, combine the syrup, lemon juice and water. Stir.",
                       "Melt the butter for about 1 1/2 to 2 minutes. Have 2 cups flour ready.", "Add the flour.")
        self.assertEqual([w[:7] for w in r.warnings], ["step 2:"])


class GluedNumberTests(unittest.TestCase):
    """Numbers touching letters ("375F", "9x13") count like any other number."""

    def run_check(self, old, new):
        reply = {"steps": [{"text": new, "from": [1]}], "additions": []}
        return check_suggestion([step(old)], [], reply).problems

    def test_numbers_touching_letters(self):
        self.assertEqual(numbers("Preheat oven 375F"), {Fraction(375)})
        self.assertEqual(numbers("In a 9x13 dish"), {Fraction(9), Fraction(13)})

    def test_glued_temperature_rewritten_is_fine(self):
        self.assertEqual(self.run_check("Preheat oven 375F", "Preheat the oven to 375°F."), [])

    def test_changed_pan_size_is_caught(self):
        self.assertIn("numbers not in the recipe: 12", self.run_check("Use a 9x13 dish.", "Use a 9x12 dish."))


class AddedAmountTextLineTests(unittest.TestCase):
    def test_warning_names_the_next_words_for_unlinked_lines(self):
        ings = [{"quantity": None, "unit": None, "food": None, "note": "1/2 cup water", "originalText": "1/2 cup water"}]
        reply = {"steps": [{"text": "Combine the berries and 1/2 cup water.", "from": [1]}], "additions": []}
        r = check_suggestion([step("Combine the berries and water.")], ings, reply)
        self.assertEqual(r.problems, [])
        self.assertTrue(r.warnings[0].startswith("step 1: amount added to the step text: 1/2 cup water"), r.warnings)


class SameMeaningTests(unittest.TestCase):
    """Words and numbers can all be there and still say something else."""

    def check(self, old, new, ings=()):
        olds, news = ([x] if isinstance(x, str) else x for x in (old, new))
        reply = {"steps": [{"text": t, "from": [i]} for i, t in enumerate(news, 1)], "additions": []}
        return check_suggestion([step(t) for t in olds], [ing(f) for f in ings], reply)

    def test_a_dropped_not_is_caught(self):
        for old, new in (("Do not stir the caramel.", "Stir the caramel."), ("Never open the oven.", "Open the oven."),
                         ("Don\u2019t overmix.", "Overmix."), ("Cook without stirring.", "Cook, stirring."),
                         ("Beat eggs. Do not add salt. Do not boil.", "Beat eggs. Do not add salt. Boil.")):
            with self.subTest(old=old):
                self.assertTrue(any('"not" was dropped' in p for p in self.check(old, new).problems))

    def test_other_words_for_not_are_fine(self):
        for old, new in (("Do not overmix.", "Avoid overmixing."), ("Don't stir.", "Do not stir."),
                         ("Cook it without stirring.", "Cook it. Do not stir.")):
            r = self.check(old, new)
            self.assertEqual((r.problems, r.warnings), ([], []))

    def test_an_added_not_is_a_warning(self):
        r = self.check("Stir the caramel.", "Do not stir the caramel.")
        self.assertEqual(r.problems, [])
        self.assertIn("was added", r.warnings[0])

    def test_swapped_times_and_temperatures(self):
        old = "Bake at 350F for 10 minutes, then at 425F for 20 minutes."
        for new in ("Bake at 425F for 10 minutes, then at 350F for 20 minutes.",
                    "Bake at 350F for 20 minutes, then at 425F for 10 minutes."):
            self.assertTrue(any("changed places" in p for p in self.check(old, new).problems), new)
        for new in ("Bake for 10 minutes at 350F. Then bake for 20 minutes at 425F.", old):
            self.assertEqual(self.check(old, new).problems, [])

    def test_time_from_another_step_is_a_warning(self):
        r = self.check(["Boil for 5 minutes.", "Rest for 20 minutes."], ["Boil for 20 minutes.", "Rest for 5 minutes."])
        self.assertEqual(len(r.warnings), 2)
        self.assertIn("comes from another step", r.warnings[0])

    def test_swapped_foods_are_a_warning(self):
        old, new = "Add the salt to the water. Add the sugar to the eggs.", "Add the sugar to the water. Add the salt to the eggs."
        self.assertTrue(self.check(old, new, ["salt", "water", "sugar", "eggs"]).warnings)
        self.assertEqual(self.check(old, old, ["salt", "water", "sugar", "eggs"]).warnings, [])
        lines = [{"note": n} for n in ("1 tsp salt", "2 cups water", "1 cup sugar", "2 eggs, beaten")]
        reply = {"steps": [{"text": new, "from": [1]}], "additions": []}
        self.assertTrue(check_suggestion([step(old)], lines, reply).warnings)  # not parsed yet


class ReadingTests(unittest.TestCase):
    """Amounts and times written in other ways, and what belongs to them."""

    def problems(self, old, new, ingredients=(), **more):
        olds = old if isinstance(old, list) else [step(old)]
        news = new if isinstance(new, list) else [{"text": new, "from": [1]}]
        return check_suggestion(olds, list(ingredients), {"steps": news, "additions": []}, amounts_stay=True, **more).problems

    def same(self, old, *others, ingredients=()):
        for new in others:
            with self.subTest(old=old, new=new):
                self.assertEqual(self.problems(old, new, ingredients), [])

    def refused(self, old, *others, ingredients=()):
        for new in others:
            with self.subTest(old=old, new=new):
                self.assertTrue(self.problems(old, new, ingredients))

    def test_two_and_a_half_is_not_a_half(self):
        milk = [ing("milk", 0.5, "cup")]  # half a cup is in the list too: still not what the step says
        for old in ("Add 2 and 1/2 cups milk.", "Add 2 & 1/2 cups milk.", "Add 2 and ½ cups milk.", "Add 2 1\u20442 cups milk.", "Add 2 1\u22152 cups milk.",
                    "Add 2-1/2 cups milk.", "Add 2 and a half cups milk.", "Add two and one-half cups milk.", "Add 2½ cups milk."):
            self.refused(old, "Add 1/2 cup of the milk.", "Add half a cup of milk.", "Add 2 cups milk.", ingredients=milk)
            self.same(old, "Add 2 1/2 cups milk.", "Add 2½ cups of the milk.", ingredients=milk)
        self.refused("Add 1-1/2 to 2 cups milk.", "Add 1/2 to 2 cups milk.", "Add 1 to 2 cups milk.", ingredients=milk)
        self.same("Add 1-1/2 to 2 cups milk.", "Add 1½ to 2 cups milk.", ingredients=milk)
        self.refused("Add 2 cups and half of the milk.", "Add 2 cups of the milk.", ingredients=[ing("milk", 4, "cup")])

    def test_an_egg_and_half_a_cup(self):
        foods = [ing("egg", 1), ing("milk", 0.5, "cup")]
        self.same("Beat 1 egg and 1/2 cup milk.", "Beat 1 egg and ½ cup of milk.", ingredients=foods)
        self.refused("Beat 1 egg and 1/2 cup milk.", "Beat the egg and 1 1/2 cups milk.", ingredients=foods)
        self.assertEqual(quantities("1 cup and 1/2 teaspoon"), {(Fraction(1), "cup", ""), (Fraction(1, 2), "tsp", "")})

    def test_an_hour_and_a_half(self):
        for old in ("Simmer for 1 hour and a half.", "Simmer for an hour and a half.", "Simmer for one and a half hours.", "Simmer for 1 1/2 hours.", "Simmer for 1-1/2 hours."):
            self.refused(old, "Simmer for 1 hour.", "Simmer for an hour.", "Simmer for half an hour.", "Simmer for 1/2 hour.")
            self.same(old, "Simmer for 1½ hours.", "Simmer for an hour and a half.")
        self.refused("Simmer for half an hour.", "Simmer for an hour.", "Simmer.")
        self.same("Simmer for half an hour.", "Simmer for 1/2 hour.")
        self.refused("Simmer for 1h 30m.", "Simmer for 1h.", "Simmer for 1 hour.")
        self.same("Simmer for 1h 30m.", "Simmer for 1 hour and 30 minutes.", "Simmer for 1h30.")

    def test_a_hyphen_before_the_unit(self):
        for old, new in (("Roll rounds about 1-inch in diameter.", "Roll rounds about 1 inch in diameter."), ("Use an 8-inch pan.", "Use a pan of 8 inches."),
                         ("Cut 1/2-inch cubes.", "Cut cubes of ½ inch."), ("Cut 1½-inch cubes.", "Cut 1 1/2 inch cubes."),
                         ("Slice it 2-inch-thick.", "Slice it 2 inches thick."), ("Use an 8x8-inch pan.", "Use an 8 x 8 inch pan."), ("Rest it: a 30-minute rest.", "Rest it for 30 minutes.")):
            self.same(old, new)
            self.same(new, old)
        self.refused("Use an 8-inch pan. Bake for 9 minutes.", "Use a 9-inch pan. Bake for 9 minutes.", "Use a 9 inch pan. Bake for 9 minutes.")

    def test_a_summary_stays_with_its_step(self):
        hot = step("Bake until golden.", summary="Oven at 350F, about 10 minutes, do not open")
        self.assertEqual(self.problems([hot], "Bake it until it is golden."), [])
        r = check_suggestion([hot], [], {"steps": [{"text": "Bake it until it is golden.", "from": [1]}], "additions": []})
        self.assertEqual(r.steps[0]["summary"], hot["summary"])
        # what the text said must be in the new text, also when the summary says it too
        both = step("Bake at 350F for 10 minutes.", summary="350F, 10 minutes")
        self.assertIn("temperature lost or changed: 350 f", self.problems([both], "Bake it."))
        self.assertTrue(self.problems([hot], "Bake it at 400F until it is golden."))
        # of two joined steps only the first summary is kept
        found = self.problems([step("Mix it.", summary="In a bowl"), hot], [{"text": "Mix it and bake until golden.", "from": [1, 2]}])
        self.assertIn("temperature lost or changed: 350 f", found)

    def test_per_waffle_stays(self):
        old = "Cook 1/3 cup of batter per waffle for 5 minutes."
        self.refused(old, "Pour 1/3 cup of batter onto the waffle iron and cook for 5 minutes.",
                     "Pour 1/3 cup of batter onto the iron. Cook for 5 minutes on each side.")
        self.same(old, "For each waffle, pour 1/3 cup of batter onto the iron and cook for 5 minutes.", "For every waffle, pour in 1/3 cup of batter. Cook it for 5 minutes.",
                  "Pour 1/3 cup of batter onto the iron and cook for 5 minutes per waffle.")
        self.refused("Use 2 eggs per person.", "Use 2 eggs.")
        self.refused("Add 1/4 cup sugar per batch.", "Add 1/4 cup sugar.")
        self.refused("Fry for 5 minutes per side.", "Fry for 5 minutes.")
        self.same("Fry for 5 minutes per side.", "Fry for 5 minutes on each side.", "Fry for 5 minutes on both sides.", "Fry for 5 minutes, turn, and fry for 5 minutes more.")
        self.refused("Stir every 5 minutes.", "Stir for 5 minutes.")
        self.same("Bake for 1 hour, turning every 10 minutes.", "Bake for 1 hour. Turn it every 10 minutes.")
        self.same("Dip each piece in the eggs.", "Dip the pieces in the eggs.")
        self.same("Cook 10 minutes, as per the package.", "Cook 10 minutes, like the package says.")


class BesideAnAmountTests(unittest.TestCase):
    """What an amount means is also in the words beside it, and in what it is an amount of."""
    WRONG = [
        ("Stir in chopped carrots (3 tablespoons). Then stir in 1/2 cup of grated cheese.", "Pour in grated cheese (3 tablespoons). Add 1/2 cup of chopped carrots."),
        ("Add 1 and a 1/2 cups milk.", "Add 1/2 cup milk."),
        ("Add 1 **and 1/2 cups** milk.", "Add 1/2 cup milk."),
        ("Add 1and 1/2 cups milk.", "Add 1/2 cup milk."),
        ("Add 1 and a scant 1/2 cups milk.", "Add 1/2 cup milk."),
        ("Freeze at -18°C.", "Freeze at 18°C."),
        ("Bake at 180°C.", "Bake at -180°C."),
        ("Freeze at minus 18°C.", "Freeze at 18°C."),
        ("Freeze at −18°C.", "Freeze at 18°C."),
        ("Add 1 cup cheese, saving 1/2 cup for the top.", "Add 1/2 cup cheese, saving 1 cup for the top."),
        ("Mix 2 cups flour and 1 cup sugar.", "Mix 1 cup flour and 2 cups sugar."),
        ("Mix 2 cups chopped onions and 1 cup chopped carrots.", "Mix 1 cup chopped onions and 2 cups chopped carrots."),
        ("Add 2 eggs and 3 onions.", "Add 3 eggs and 2 onions."),
        ("Chill at least 2 hours.", "Chill at most 2 hours."),
        ("Chill at least 2 hours.", "Chill 2 hours."),
        ("Rest at least 5 minutes.", "Rest up to 5 minutes."),
        ("Chill up to 2 hours.", "Chill 2 hours."),
        ("Chill no more than 2 hours.", "Chill 2 hours."),
        ("Use 2 cups minus 2 tablespoons flour.", "Use 2 cups plus 2 tablespoons flour."),
        ("Use 2 cups plus 2 tablespoons flour.", "Use 2 cups minus 2 tablespoons flour."),
        ("Use 2 cups plus 2 tablespoons flour.", "Use 2 cups flour."),
        ("Use 2 cups minus 2 tablespoons flour.", "Use 2 cups flour."),
        ("Add half of the 2 cups stock.", "Add the 2 cups stock."),
        ("Add 1/2 cup to 1 cup milk.", "Add 1 cup milk."),
        ("Add 1/2 to 1 cup milk.", "Add 1 cup milk."),
        ("Add 3 up to 4 cups milk.", "Add 4 cups milk."),
        ("Fry 3 minutes a side.", "Fry 3 minutes."),
        ("Roast 20 minutes a pound.", "Roast 20 minutes."),
        ("Mix 2 cups flour. Then add 1 cup sugar.", "Mix 1 cup flour. Then add 2 cups sugar."),
    ]
    RIGHT = [
        ("Stir in chopped carrots (3 tablespoons) and 1/2 cup (120 ml) of grated cheese.", "Pour in 1/2 cup (120 ml) grated cheese. Add 3 tablespoons of chopped carrots."),
        ("Add 1 and a 1/2 cups milk.", "Pour in 1 1/2 cups milk."),
        ("Mix 2 cups flour and 1 cup sugar.", "Whisk 1 cup sugar and 2 cups flour together."),
        ("Mix 2 cups flour and 1 cup sugar.", "Whisk flour (2 cups) and sugar (1 cup)."),
        ("Mix 2 cups flour and 1 cup sugar.", "Put 2 cups of the flour in a bowl. Stir in 1 cup of sugar."),
        ("Add 1 cup cheese, saving 1/2 cup for the top.", "Add 1 cup cheese. Save 1/2 cup cheese for the top."),
        ("Add 1 cup cheese, saving 1/2 cup for the top.", "Set aside 1/2 cup for the top and add 1 cup cheese."),
        ("Chill at least 2 hours.", "Chill for 2 hours or longer."),
        ("Chill at least 2 hours.", "Chill for a minimum of 2 hours."),
        ("Chill at least 2 hours.", "Chill no less than 2 hours."),
        ("Chill for 2 hours or more.", "Chill for at least 2 hours."),
        ("Chill up to 2 hours.", "Chill for no more than 2 hours."),
        ("Chill up to 2 hours.", "Chill for 2 hours at most."),
        ("Rest for a maximum of 5 minutes.", "Rest at most 5 minutes."),
        ("Use 2 cups minus 2 tablespoons flour.", "Measure 2 cups minus 2 tablespoons of flour."),
        ("Use 2 cups plus 2 tablespoons flour.", "Measure 2 cups and 2 tablespoons of flour."),
        ("Use 2 cups less 2 tablespoons flour.", "Use 2 cups minus 2 tablespoons flour."),
        ("Add half of the 2 cups stock.", "Pour in half of the 2 cups of stock."),
        ("Add half of the 2 cups stock.", "Pour in half of the stock."),
        ("Add 1/2 cup to 1 cup milk.", "Add 1/2 to 1 cup milk."),
        ("Add 1/2-1 cup milk.", "Pour in 1/2 cup to 1 cup of milk."),
        ("Add 3 up to 4 cups milk.", "Add 3 to 4 cups milk."),
        ("Cook 1 hour to 2 hours.", "Cook for 1 to 2 hours."),
        ("Fry 3 minutes a side.", "Fry for 3 minutes per side."),
        ("Fry 3 minutes a side.", "Fry for 3 minutes on each side."),
        ("Fry 3 minutes per side.", "Fry 3 minutes a side."),
        ("Roast 20 minutes a pound.", "Roast for 20 minutes per pound."),
        ("Roast 20 minutes a pound.", "Roast for 20 minutes for each pound."),
        ("Freeze at -18°C.", "Freeze it at -18°C or colder."),
        ("Freeze at −18°C.", "Put in the freezer at -18°C."),
        ("Freeze at -18°C.", "Freeze at minus 18°C."),
        ("Preheat oven to 350°F-375°F.", "Heat the oven to 350-375°F."),
        ("Mix 2 cups flour. Then add 1 cup sugar.", "Mix 2 cups flour. Then add 1 cup sugar and stir."),
        ("Beat 2 eggs with 3 tablespoons milk, then fold in 1 cup flour.", "Whisk 3 tablespoons milk and 2 eggs. Fold in 1 cup flour."),
        ("Add 1 cup (240 ml) milk and 2 tablespoons (30 g) butter.", "Add 2 tablespoons (30 g) butter and 1 cup (240 ml) milk."),
        ("Bake at 180°C for 25 minutes, up to 30 minutes for a dark crust.", "Bake at 180°C for 25 minutes. For a dark crust, bake up to 30 minutes."),
        ("Combine 2 cups sifted flour, 1 cup white sugar and 1/2 cup brown sugar.", "Combine 1/2 cup brown sugar, 1 cup white sugar and 2 cups flour, sifted."),
        ("Add **2 cups** milk.", "Pour in 2 cups milk."),
        ("Cut the dough into 8 pieces, about 2 inches wide.", "Divide the dough into 8 pieces of about 2 inches wide."),
        ("Stir 1 cup sugar into 2 cups milk.", "To 2 cups milk, add 1 cup sugar and stir."),
        ("Spread 1/4 cup sauce per pizza and top with 1 cup cheese.", "For each pizza, spread 1/4 cup sauce and add 1 cup cheese."),
        ("Knead 5 minutes, rest at least 1 hour, bake 30 minutes.", "Knead 5 minutes. Rest for 1 hour or more. Bake 30 minutes."),
        ("Add the rest of the 3 cups flour.", "Mix in the rest of the 3 cups of flour."),
        ("Heat 1 tablespoon oil; fry 2 onions and 3 carrots.", "Heat 1 tablespoon oil. Fry 3 carrots and 2 onions."),
        ("Do not cook more than 5 minutes.", "Do not cook it for more than 5 minutes."),
        ("Bake 20 minutes, not over 25 minutes.", "Bake 20 minutes and no longer than 25 minutes."),
    ]

    def test_changed_and_only_said_in_another_way(self):
        for rows, right in ((self.WRONG, False), (self.RIGHT, True)):
            for was, now in rows:
                for foods in ((), ("flour", "sugar", "milk", "butter")):  # also when the foods are not in the ingredient list
                    for stay in (False, True):
                        with self.subTest(was=was, now=now, foods=foods, stay=stay):
                            out = check_suggestion([{"text": was}], [{"food": {"name": x}} for x in foods], {"steps": [{"text": now, "from": [1], "uses": []}], "additions": []}, amounts_stay=stay)
                            self.assertEqual(out.problems == [], right, out.problems)


class NoNumberTests(unittest.TestCase):
    """What changes the cooking without a number that is another one."""

    def answer(self, old, new):
        new = new if isinstance(new, list) else [new]
        foods = [{"food": {"name": n}} for n in ("sugar", "cream", "flour", "milk", "butter")]
        return check_suggestion([{"text": old}], foods, {"steps": [{"text": t, "from": [1]} for t in new], "additions": []})

    def test_refused(self):
        for old, new in (
                ("Add half the sugar.", "Add the sugar."), ("Add the sugar.", "Add half the sugar."), ("Fold in the remaining cream.", "Fold in the cream."), ("Add some of the flour.", "Add the flour."),
                ("Cook over low heat.", "Cook over high heat."), ("Cook over medium-low heat.", "Cook over medium-high heat."), ("Bake in a moderate oven.", "Bake in a hot oven."), ("Cook over low heat.", "Cook."),
                ("Add 1 cup milk.", "Add more than 1 cup milk."), ("Bake for 30 minutes.", "Bake for another 30 minutes."), ("Bake for 30 minutes.", "Bake for at least 30 minutes."), ("Add 1 cup milk.", "Add up to 1 cup milk."),
                ("Fry on high heat, then simmer on low heat.", "Fry on low heat, then simmer on high heat."), ("Beat on medium speed.", "Beat on high speed."), ("Turn the heat down to low.", "Turn the heat up to high."), ("Cook on low for 8 hours.", "Cook on high for 8 hours."),
                ("Simmer covered.", "Simmer uncovered."), ("Bake on the lower rack.", "Bake on the upper rack."), ("Add a scant cup of milk.", "Add a cup of milk."), ("Add 1 heaping teaspoon butter.", "Add 1 teaspoon butter.")):
            with self.subTest(old, new=new):
                self.assertFalse(self.answer(old, new).ok)

    def test_refused_too(self):
        for old, new in (
                ("Cook, covered, for 25 minutes.", "Cook 25 minutes."),
                ("Place on the top shelf.", "Place on the bottom shelf."),
                ("Broil on high for 2 minutes.", "Broil on low for 2 minutes."),
                ("Turn the burner down to low.", "Turn the burner up to high."),
                ("Add two thirds of the milk.", "Add the milk."),
                ("Add two thirds of the milk.", "Add one third of the milk."),
                ("Beat on low speed, then on high speed.", "Beat on high speed, then on low speed."),
                ("Bake in a slow oven.", "Bake in a hot oven."),
                ("Simmer without a lid.", "Simmer with the lid on."),
                ("Add most of the cream.", "Add the cream."),
                ("Fry for 3 minutes.", "Fry for 3 minutes on each side."),
                ("Simmer on low.", "Simmer."),
                ("Bake, uncovered, for 15 minutes.", "Cover and bake for 15 minutes."),
                ("Grill over indirect heat.", "Grill over direct heat."),
                ("Cook 5 minutes on medium-low.", "Cook 5 minutes on medium-high."),
        ):
            with self.subTest(old, new=new):
                self.assertFalse(self.answer(old, new).ok)

    def test_everyday_rewordings_pass(self):
        for old, new in (
                ("Place the lid on the pot and cook on low for 6 hours.", "Put the lid on. Cook on low for 6 hours."),
                ("Lower the heat to medium-low and cook, covered, for 25 minutes.", "Turn heat to medium-low. Cover. Cook 25 minutes."),
                ("Remove the foil and bake for 10 minutes.", "Take off the foil. Bake 10 minutes."),
                ("Bake for 30 minutes covered with foil, then remove the foil and bake 10 minutes.", "Cover with foil. Bake 30 minutes. Uncover. Bake 10 minutes."),
                ("Cover with plastic wrap and chill for 1 hour.", "Wrap in plastic. Chill 1 hour."),
                ("Cover the dough with a towel and let it rise for 1 hour.", "Put a towel over the dough. Let it rise 1 hour."),
                ("Pour the sauce over the noodles to cover.", "Pour sauce over noodles."),
                ("Add enough water to cover the potatoes.", "Add water until the potatoes are covered."),
                ("Stir in most of the cream.", "Add most of the cream."),
                ("Add half of an onion.", "Add half an onion."),
                ("Set aside one third of the flour.", "Keep 1/3 of the flour for later."),
                ("Bring to a boil over high heat, then turn down to medium.", "Boil on high. Then turn to medium."),
                ("Preheat a grill to medium-high.", "Heat grill to medium-high."),
                ("Grill for 4 minutes per side.", "Grill 4 minutes. Flip. Grill 4 minutes."),
                ("Fry 3 minutes, flip and fry 3 minutes.", "Fry 3 minutes on each side."),
                ("Beat on low speed until mixed, then on high speed for 2 minutes.", "Mix on low speed. Then beat on high speed for 2 minutes."),
                ("Fold in the rest of the flour.", "Add the remaining flour."),
                ("Spread the remaining butter on top.", "Top with the rest of the butter."),
                ("Bake on the center rack for 20 minutes.", "Bake 20 minutes on the middle rack."),
                ("Whip the cream to medium peaks.", "Whip cream to medium peaks."),
                ("Cook over a medium flame.", "Cook over medium heat."),
                ("Serve half of the cake warm.", "Serve half the cake warm."),
                ("Cook, stirring, over moderate heat.", "Stir over medium heat."),
                ("Heat the pan over medium-high heat.", "Heat pan on medium-high."),
                ("Reduce the heat to low.", "Turn down to low."),
                ("Add half of the cheese.", "Add half of cheese."),
                ("Heat the remaining 2 tablespoons oil.", "Heat the other 2 tablespoons oil."),
                ("Cook on low for 8 hours or on high for 4 hours.", "Cook 8 hours on low, or 4 hours on high."),
        ):
            with self.subTest(old, new=new):
                self.assertEqual(self.answer(old, new).problems, [])

    def test_the_same_in_other_words(self):
        for old, new in (
                ("Cook over medium heat.", "Heat the pan over medium heat."), ("Reduce the heat to low and simmer.", "Turn the heat down to low. Simmer."), ("Cook over medium-high heat.", "Use medium high heat."), ("Cook over medium to high heat.", "Cook over medium-high heat."),
                ("Cook another 5 minutes.", "Cook for 5 minutes more."), ("Add half of the sugar.", "Add half the sugar."), ("Add 1/2 of the sugar.", "Add half the sugar."), ("Add the rest of the cream.", "Add the remaining cream."),
                ("Bake 1 hour or more.", "Bake at least 1 hour."), ("Bake in a moderate oven at 350°F.", "Bake in a moderate oven at 350°F."), ("Cook on low heat until soft, then keep on low heat.", "Cook on low heat until soft. Keep on low heat."),
                ("Cut the butter in half.", "Cut the butter in half."), ("Whip the cream to high peaks.", "Whip the cream until it has high peaks."), ("Heat oil in a pan over medium heat. Add flour.",["Heat oil in a pan over medium heat.", "Add flour."]), ("Cook on low heat. Stir. Add milk.",["Cook on low heat.", "Stir on low heat. Add milk."]),
                ("Bake on the middle rack.", "Bake on the center rack."), ("Serve some of the cream with the butter.", "Serve cream with butter."), ("Remove the lid and simmer.", "Simmer uncovered."), ("Add a generous pinch of sugar.", "Add a generous pinch of sugar.")):
            with self.subTest(old, new=new):
                self.assertEqual(self.answer(old, new).problems, [])


class MoreMinutesTests(unittest.TestCase):
    """"5 more minutes" is a time too: here, in easy copies and in the hands-on time."""

    def test_read(self):
        for text, minutes in (("Cook 5 more minutes.", 5), ("Cook 1 more minute.", 1), ("Simmer 20 additional minutes.", 20), ("Rest for 1 1/2 more hours.", 90)):
            self.assertEqual((timing._step_times(text), easy._times(text)), ([minutes], [(minutes * 60, minutes * 60)]), text)
            self.assertEqual(len(times(text)), 1, text)
        for text in ("Add 5 more eggs.", "Fry 2 more. Minutes later, serve."):
            self.assertEqual((timing._step_times(text), easy._times(text), times(text)), ([], [], set()), text)

    def test_kept(self):
        def problems(old, new):
            return check_suggestion([{"text": old}], [], {"steps": [{"text": new, "from": [1]}], "additions": []}).problems
        self.assertEqual(problems("Fry 8 minutes. Add the garlic and cook another 5 minutes.", "Fry 8 minutes. Add the garlic and cook 5 more minutes."), [])
        self.assertEqual(problems("Fry 8 minutes. Add the garlic and cook 5 more minutes.", "Fry 8 minutes. Add the garlic and cook for 5 minutes more."), [])
        self.assertIn("time lost or changed: 5 min", problems("Fry 8 minutes. Cook 5 more minutes.", "Fry 8 minutes. Cook on."))
        self.assertTrue(problems("Fry 8 minutes. Cook 5 more minutes.", "Fry 8 minutes. Cook 5 more hours."))
        self.assertTrue(problems("Simmer 20 minutes.", "Simmer 20 more minutes."))


class OrUntilTests(unittest.TestCase):
    """The AI may not turn "25 minutes until golden" into "25 minutes, or until golden": then the time alone would be enough."""

    def ask(self, old, said):
        class Ai:
            def ask(self, *a, **k):
                return AiReply({"steps": [{"text": said, "from": [1]}], "additions": []}, "m", "")
        recipe = {"id": "r1", "updatedAt": "2026-12-27T00:00:00", "name": "Cornbread", "slug": "cornbread", "recipeInstructions": [step(old)], "recipeIngredient": []}
        return make_suggestion(Ai(), recipe).check.steps[0]["text"]

    def test_an_added_or_goes_away(self):
        self.assertEqual(self.ask("bake for 25 minutes until golden", "Bake for 25 minutes, or until golden."), "Bake for 25 minutes, until golden.")
        self.assertEqual(self.ask("bake for 25 minutes until golden", "Bake for 25 minutes (or until golden)."), "Bake for 25 minutes (until golden).")

    def test_the_recipes_own_or_stays(self):
        self.assertEqual(self.ask("bake for 25 minutes or until golden", "Bake for 25 minutes, or until golden."), "Bake for 25 minutes, or until golden.")

    def test_lumps_remaining_is_not_the_remaining_flour(self):
        self.assertEqual(self.ask("stir until only few lumps remaining.", "Stir until only a few lumps remain."), "Stir until only a few lumps remain.")
        r = check_suggestion([step("Stir in the remaining flour.")], [], {"steps": [{"text": "Stir in the flour.", "from": [1]}]})
        self.assertIn('"the remaining ..." lost', r.problems)


if __name__ == "__main__":
    unittest.main()
