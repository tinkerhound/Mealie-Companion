"""Ingredients linked to steps with the clean-up, and amounts that may not be copied into a step. Recipes made up for the tests."""

import contextlib
import copy
import io
import json
import tempfile
import time
import unittest
from pathlib import Path

from companion import step_links
from companion.__main__ import main
from companion.cleanup_checks import check_suggestion
from companion.cleanup_feature import (NoChange, Outdated, SuggestionRejected, SuggestionStore, _checked, apply_suggestion,
                                       describe, follow_recipe, make_suggestion, nothing_to_check, request_data)
from companion.ai import AiClient
from companion.mealie import MealieClient
from companion.store import SnapshotStore
from companion.writer import _compare_steps, undo
from tests.fake_ai import FakeAI
from tests.fake_mealie import TOKEN, FakeMealie


def line(food, quantity=None, unit=None, note="", ref=None, plural=None, title=None):
    return {"referenceId": ref or f"r-{food}", "food": {"name": food, "pluralName": plural} if food else None, "quantity": quantity,
            "unit": {"name": unit} if unit else None, "note": note, "title": title, "display": "", "originalText": None}


def links(foods, *new, old=None, uses=None, has=()):
    """The foods that get a link, per step. ``foods``: names or ``line``s; ``uses``: all of them at step 1 unless given."""
    lines = [f if isinstance(f, dict) else line(f) for f in foods]
    uses = uses or [list(range(1, len(lines) + 1))] + [[]] * (len(new) - 1)
    steps = [{"text": t, "ingredientReferences": [{"referenceId": r} for r in has] if n == 0 else []}
             for n, t in enumerate(old or new)]
    found = step_links.find(steps, lines, [{"text": t, "from": [n], "uses": u} for n, (t, u) in enumerate(zip(new, uses), 1)],
                            [x["referenceId"] for x in lines])
    return [[r.removeprefix("r-") for r in part] for part in found]


class CertainTests(unittest.TestCase):
    def one(self, foods, text):
        return links(foods, text)[0]

    def test_named_and_said_by_the_ai(self):
        self.assertEqual(links(["butter", "sugar", "flour"], "Cream the butter and sugar.", "Fold in the flour.", uses=[[1, 2], [3]]),
                         [["butter", "sugar"], ["flour"]])
        self.assertEqual(self.one([line("egg", 2, plural="eggs"), "berry"], "Beat 2 large eggs with the berries."), ["egg", "berry"])

    def test_a_whole_recipe(self):
        old = ["cream butter, sugar and brown sugar", "beat in eggs one at a time and vanilla", "mix flour and salt, add gradually to butter mixture"]
        new = ["Cream the butter, sugar and brown sugar.", "Beat in the eggs, one at a time, then the vanilla.",
               "Mix the flour and salt. Gradually add it to the butter mixture."]
        foods = ["unsalted butter", "sugar", "brown sugar", "eggs", "vanilla extract", "all-purpose flour", "salt"]
        self.assertEqual(links(foods, *new, old=old, uses=[[1, 2, 3], [4, 5], [1, 6, 7]]), [foods[:3], foods[3:5], foods[5:]])

    def test_the_ai_alone_or_the_words_alone_are_not_enough(self):
        self.assertEqual(links(["butter"], "Add the mixture."), [[]])
        self.assertEqual(links(["butter"], "Add the butter.", uses=[[]]), [[]])
        self.assertEqual(links(["butter"], "Add the butter.", old=["Add the fat."]), [[]])  # the AI's own word for it

    def test_nonsense_from_the_ai_is_dropped(self):
        for uses in ([[0, 2, 99, -1]], [["1", 1.0, None, True, [1]]], ["butter"], [None], [{"1": 1}], [7]):
            self.assertEqual(links(["butter"], "Add the butter.", uses=uses), [[]], uses)
        self.assertEqual(links(["butter"], "Add the butter.", uses=[[1, 1, 9]]), [["butter"]])

    def test_names_in_other_names(self):
        for food, text in (("butter", "Add the peanut butter."), ("egg", "Slice the eggplant."), ("cream", "Serve with ice cream."),
                           ("cheese", "Beat the cream cheese."), ("tomato", "Add the tomato paste."), ("milk", "Add the coconut milk."),
                           ("chicken", "Add the chicken stock."), ("lemon", "Add the lemon juice."), ("rice", "Add the rice vinegar."),
                           ("egg", "Brush with egg wash."), ("sugar", "Use a sugar-free drink."), ("garlic", "Add the garlic powder."),
                           ("butter", "Stir in the butterscotch."), ("corn", "Add the popcorn and the corn syrup.")):
            self.assertEqual(self.one([food], text), [], text)
        self.assertEqual(self.one(["butter", "peanut butter"], "Melt the peanut butter."), ["peanut butter"])
        self.assertEqual(self.one(["butter", "peanut butter"], "Melt the butter and the peanut butter."), ["butter", "peanut butter"])

    def test_two_lines_that_could_be_meant(self):
        self.assertEqual(self.one([line("butter", ref="a"), line("butter", ref="b")], "Melt the butter."), [])
        self.assertEqual(self.one(["sugar", "brown sugar"], "Add the sugar."), [])
        self.assertEqual(self.one(["sugar", "brown sugar"], "Add the sugar and the brown sugar."), ["sugar", "brown sugar"])
        self.assertEqual(self.one(["dried basil", "fresh basil"], "Add the basil."), [])
        self.assertEqual(self.one(["sugar", "powdered sugar"], "Add the sugar."), [])
        self.assertEqual(links(["sugar", "powdered sugar"], "Add the sugar.", "Dust with the powdered sugar.", uses=[[1], [2]]),
                         [["sugar"], ["powdered sugar"]])
        self.assertEqual(self.one(["milk", "1% milk"], "Add the milk."), [])
        self.assertEqual(self.one(["milk"], "Add the 1% milk."), [])
        self.assertEqual(self.one(["black pepper", "red pepper"], "Add the pepper."), [])
        self.assertEqual(self.one(["butter", line("", note="2 tbsp butter for the pan", ref="t")], "Melt the butter."), [])

    def test_a_shorter_name_when_nothing_else_has_it(self):
        self.assertEqual(self.one(["all-purpose flour", "olive oil", "garlic clove"], "Mix the flour, oil and garlic."),
                         ["all-purpose flour", "olive oil", "garlic clove"])

    def test_only_when_all_of_it_goes_in(self):
        for text in ("Add half of the butter and sugar.", "Add the remaining sugar.", "Add some sugar.", "Add a pinch of sugar.",
                     "Add 1/4 cup sugar.", "Add a tablespoon of the sugar.", "Add the sugar (2 tbsp).", "Add the sugar, reserving 2 tablespoons.", "Add 2 T sugar.",
                     "Add a little sugar."):
            self.assertEqual(self.one([line("sugar", 1, "cup")], text), [], text)
        for text in ("Add 1 cup sugar.", "Add the 1 cup of sugar.", "Add a cup of sugar.", "Cook for a few minutes, then add the sugar."):
            self.assertEqual(self.one([line("sugar", 1, "cup")], text), ["sugar"], text)
        self.assertEqual(self.one([line("butter", note="divided")], "Add the butter."), [])
        self.assertEqual(self.one([line("flour", 2, "cup", "plus more for dusting")], "Add the flour."), [])
        self.assertEqual(links(["butter"], "Melt the butter.", "Add the remaining butter."), [[], []])
        self.assertEqual(links(["butter"], "Add the butter.", old=["Add half the butter."]), [[]])  # the AI lost the "half"

    def test_only_when_one_step_uses_it(self):
        self.assertEqual(links(["butter"], "Melt the butter.", "Add the butter.", uses=[[1], [1]]), [[], []])
        self.assertEqual(links(["butter"], "Melt the butter.", "Add the butter.", uses=[[], [1]]), [[], []])
        self.assertEqual(links(["butter"], "Melt the butter.", "Add the butter.", uses=[[1], []]), [[], []])
        self.assertEqual(links(["butter"], "Melt the butter.", "Add the butter mixture.", uses=[[1], [1]]), [["butter"], []])

    def test_two_steps_that_each_use_some(self):
        for food, first, second in (("butter", "Melt the butter in a pan and fry the onion.", "Mash the potatoes with the butter."),
                                    ("butter", "Grease the pan with butter.", "Cream the butter with the sugar."),
                                    ("butter", "Butter the pan.", "Melt the butter."), ("sugar", "Mix the sugar into the dough.", "Roll the balls in sugar."),
                                    ("sugar", "Add the sugar.", "Add the rest."), ("sugar", "Add the sugar.", "Top with the remaining half.")):
            for uses in ([[1], []], [[], [1]], [[1], [1]]):
                self.assertEqual(links([food], first, second, uses=uses), [[], []], (first, second))
        # only the old words have it a second time; and one that only does something with what is in already
        self.assertEqual(links(["butter"], "Melt the butter.", "Mash it.", old=["melt the butter", "mash with butter"]), [[], []])
        self.assertEqual(links(["chicken"], "Brown the chicken.", "Remove the chicken from the pan."), [["chicken"], []])

    def test_a_step_that_uses_some_without_naming_it(self):
        for first, second in (("Whisk the dry ingredients.", "Sprinkle with sugar."), ("Mix everything else.", "Sprinkle with sugar."),
                              ("Mix everything in a bowl.", "Sprinkle with sugar."), ("Mix all ingredients except the salt.", "Sprinkle with sugar.")):
            self.assertEqual(links(["sugar"], first, second, uses=[[], [1]]), [[], []], first)
        for second in ("Combine all other ingredients in a bowl.", "Mix all the remaining ingredients.", "Top with more.", "Repeat the layers."):
            self.assertEqual(links(["sugar"], "Sprinkle with sugar.", second), [[], []], second)
            self.assertEqual(links(["sugar"], "Sprinkle with sugar.", "Mix well.", old=["sprinkle with sugar", second]), [[], []], second)
        self.assertEqual(links(["salt"], "Add the salt.", "Season to taste."), [[], []])
        for second in """Sprinkle some on top. | Sprinkle half on top. | Top with another handful. | Add more if needed. | Scatter the rest of it over the top.
                Sprinkle a little on top to serve. | Scoop onto the tray and press a few extra into the tops. | Scatter what's left over the top.
                Dust with more before serving. | Finish with a little extra. | Do the same again with the second bowl. | Add a second layer.
                Sprinkle 2 tablespoons over the top. | Sprinkle with 1/4 cup. | Put a knob aside.""".replace("\n", "|").split("|"):
            self.assertEqual(links(["cheese"], "Stir in the cheese.", second.strip()), [[], []], second)
            self.assertEqual(links(["cheese"], "Stir in the cheese.", "Serve.", old=["stir in cheese", second.strip()]), [[], []], second)
        for second in """Cut the loaf in half. | Let it cool a little. | Line the tin with some foil. | Stir with a wooden spoon. | Heat the oven to 350.
                Pour half of the batter into the tin. | Cook until reduced by half. | Cut into 12 squares. | Add a little water if it is dry. | Bake for another 10 minutes.
                Fold it in half and cut into two.""".replace("\n", "|").split("|"):
            self.assertEqual(links(["cheese"], "Stir in the cheese.", second.strip()), [["cheese"], []], second)
        for second in ("Stir everything together.", "Cook for 5 minutes more.", "Cook 2 more minutes.", "Stir once more.", "Season to taste.",
                       "Repeat with the remaining batter."):
            self.assertEqual(links(["sugar"], "Add the sugar.", second), [["sugar"], []], second)

    PARTS = """Add two thirds of the sugar. | Add three quarters of the sugar. | Add enough of the sugar. | Add as much of the sugar as you like.
        Add several tablespoons of the sugar. | Add a couple tablespoons of the sugar. | Add a couple of tablespoons of the sugar.
        Add the sugar, all but 2 tablespoons. | Add the sugar, minus 2 tablespoons. | Add the sugar, less 2 tablespoons.
        Add the sugar, about 2 tablespoons. | Add the sugar and save a handful for the top. | Add the sugar, but save a spoonful for later.
        Add the sugar. Keep a few spoons back for the top. | Add the sugar. Use only 2 tablespoons here. | Add a glug of the sugar.
        Add the sugar. You will not need all of it. | Add the sugar. Freeze what is left. | Add the sugar in batches, saving one. | Add sugar to taste.
        Put the sugar aside. | Add the sugar, then add sugar on top. | Add 1 cup salt and sugar. | Before adding the sugar, sift the cocoa.
        Wait to add the sugar until the end. | If it is thin, add the sugar. | Add the sugar or honey. | Add sugar until sweet."""

    def test_any_word_that_is_not_known_to_be_harmless(self):
        for text in self.PARTS.replace("\n", "|").split("|"):
            self.assertEqual(self.one([line("sugar", 1, "cup"), "salt"], text.strip()), [], text)
        self.assertEqual(self.one([line("parsley", 0.5, "cup")], "Stir in 2 tbsp finely chopped fresh parsley."), [])
        self.assertEqual(self.one([line("parsley", 0.5, "cup")], "Stir in 1/2 cup finely chopped fresh parsley."), ["parsley"])
        eggs = line("egg", 3, plural="eggs")
        for text in ("Brush the pastry with an egg.", "Beat in an egg.", "Beat an egg in a bowl for the wash.", "Beat the egg.", "Beat 3 of the eggs."):
            self.assertEqual(self.one([eggs], text), [], text)
        self.assertEqual(self.one([line("egg", 1, plural="eggs")], "Beat in an egg."), ["egg"])
        self.assertEqual(self.one([eggs], "Beat in the eggs, one at a time."), ["egg"])

    def test_a_step_that_adds_something_we_do_not_know(self):
        """Turned round: what another step adds, sprinkles or tops with has to be known by name."""
        for second in """Garnish with a sprinkling. | Add a final sprinkle. | Sprinkle over what remains. | Scatter any you have left on top. | Use the last of it for the top.
                Sprinkle again. | Dust again. | Garnish. | Add the other portion. | Press a few chips on top. | Scatter a few leaves on top. | Garnish with the herbs. | Stir in the spices.
                Top with the nuts. | Brush with the yolk. | Sweeten the berries. | Make a second batch the same way. | Sauce: as above. | Dust with icing sugar. | Add the scallions.""".replace("\n", "|").split("|"):
            self.assertEqual(links(["cheese", "rice"], "Stir in the cheese and rice.", second.strip()), [[], []], second)
        for second in """Pour the mixture into the tin. | Drizzle the glaze over the cake. | Add to the slow cooker. | Pour over the pasta. | Drop spoonfuls onto a baking sheet. | Add a little water.
                Brush with the sauce. | Add the vegetables. | In another bowl, beat it well. | Press some foil on top. | Add 2 cups water. | Add the dough to the bowl.""".replace("\n", "|").split("|"):
            self.assertEqual(links(["cheese", "rice"], "Stir in the cheese and rice.", second.strip()), [["cheese", "rice"], []], second)

    def test_mix_can_be_a_verb(self):
        for text in ("Add the sugar and mix well.", "Add the sugar and mix until just combined.", "Add the sugar, then mix."):
            self.assertEqual(self.one(["sugar"], text), ["sugar"], text)
            self.assertEqual(links(["sugar"], text, "Sprinkle the sugar over the top.", uses=[[1], [1]]), [[], []], text)
        self.assertEqual(self.one(["butter", "sugar"], "Pour in the butter and sugar mix."), [])

    def test_two_words_for_one_food(self):
        self.assertEqual(self.one([line("green onion", 3, plural="green onions")], "Stir in the scallions."), ["green onion"])
        for food, first, second in (("green onion", "Fry the green onion.", "Top with the scallions."), ("powdered sugar", "Beat in the powdered sugar.", "Dust with icing sugar."),
                                    ("parmesan", "Stir in the parmesan.", "Top with parmigiano.")):
            self.assertEqual(links([food, "sugar"], first, second), [[], []], second)

    def test_wet_into_dry(self):
        foods = ["flour", "salt", "milk", "oil"]
        self.assertEqual(links(foods, "Whisk the flour and salt.", "In another bowl, whisk the milk and oil.", "Pour the wet ingredients into the dry and stir.",
                               uses=[[1, 2], [3, 4], []]), [foods[:2], foods[2:], []])

    def test_a_part_kept_back_or_another_thing_with_the_name(self):
        for text in ("Add the cheese. Put a knob aside.", "Add the cheese. Take out a scoop for later.", "Add the cheese water.", "Stir in the cheese soup.",
                     "Drain, then add the cheese water to the sauce."):
            self.assertEqual(self.one(["cheese"], text), [], text)
        for text in ("Add the cheese. Put it back in the pan.", "Add the cheese. Set the bowl aside.", "Add the cheese to the soup."):
            self.assertEqual(self.one(["cheese"], text), ["cheese"], text)

    def test_the_words_of_the_line_itself(self):
        for food, text in (("salt", "1 teaspoon salt"), ("sugar", "2 heaped tablespoons sugar"), ("extra-virgin olive oil", "1/4 cup extra-virgin olive oil"),
                           ("half-and-half", "1 cup half-and-half"), ("extra-firm tofu", "½ tablespoon extra-firm tofu")):
            self.assertEqual(self.one([{**line(food, 1, "cup"), "display": text}], f"Add the {food}."), [food], text)
        for text in ("1 cup sugar, 2 tablespoons reserved", "1 cup sugar plus 2 tablespoons", "2 tablespoons sugar, half for the top", "1 cup sugar and a few spoons for dusting"):
            self.assertEqual(self.one([{**line("sugar", 1, "cup"), "originalText": text}], "Add the sugar."), [], text)

    def test_harmless_words(self):
        for text in ("Mix together flour and salt.", "Sift in flour and salt.", "In a bowl combine flour, salt.", "Set the pan over low heat and add the flour and salt.",
                     "Whisk the flour with the salt until smooth.", "Add flour and salt. Cook for 5 minutes and set aside."):
            self.assertEqual(self.one(["flour", "salt"], text), ["flour", "salt"], text)

    def test_a_verb_that_is_also_a_food(self):
        foods = ["butter", "sugar", "cream"]
        self.assertEqual(self.one(foods, "Cream together the butter and sugar."), ["butter", "sugar"])
        self.assertEqual(self.one(foods, "Cream in the butter."), ["butter"])
        self.assertEqual(self.one(foods, "Cream together until pale."), [])
        self.assertEqual(self.one(["oil"], "Oil and line the tin."), [])
        self.assertEqual(self.one(["flour", "butter"], "Butter and flour the tin."), [])

    def test_a_note_that_splits_the_line(self):
        for note in ("and more for dusting", "half for the topping", "use 1/2 in the batter, rest for topping", "2 tbsp for the pan", "divided"):
            self.assertEqual(self.one([line("flour", 1, "cup", note)], "Add the flour."), [], note)
        self.assertEqual(self.one([line("flour", 1, "cup", "sifted (120 g)")], "Add the flour."), ["flour"])

    def test_a_short_name_for_two_lines(self):
        peppers = ["bell pepper", "black pepper"]
        self.assertEqual(self.one(peppers, "Add the pepper."), [])
        self.assertEqual(links(peppers, "Chop the bell pepper.", "Add the pepper and fry.", uses=[[1], [2]])[1], [])

    def split(self, text):
        return [x.strip() for x in text.replace("\n", "|").split("|") if x.strip()]

    def test_a_word_that_can_mean_two_lines_stops_only_these(self):
        for foods, first, later, stay in (
                (["egg noodles", "rice noodles", "butter"], "Mix the egg noodles, rice noodles and butter.", "Add the noodles.", ["butter"]),
                (["cheddar", "parmesan", "butter"], "Mix the cheddar, parmesan and butter.", "Scatter with cheese.", ["butter"]),
                (["cheddar", "butter"], "Mix the cheddar and butter.", "Then the cheese.", ["butter"]),
                (["cheddar", "butter"], "Mix the cheddar and butter.", "Top the potatoes with butter and cheese.", []),
                (["walnuts", "butter"], "Mix the walnuts and butter.", "Serve with the nuts.", ["butter"]),
                (["walnuts", "butter"], "Mix the walnuts and butter.", "Add the water and nuts.", ["butter"]),
                (["green beans", "kidney beans", "butter"], "Mix the green beans, kidney beans and butter.", "Add the beans.", ["butter"]),
                (["chocolate chips", "corn chips", "butter"], "Mix the chocolate chips, corn chips and butter.", "Press a few chips on top.", ["butter"]),
                (["brown sugar", "sugar", "butter"], "Mix the brown sugar, sugar and butter.", "Add both sugars.", ["butter"])):
            self.assertEqual(links(foods, first, later), [stay, []], later)
            self.assertEqual(links(foods, first, "Serve.", old=[first, later]), [stay, []], later)
            self.assertEqual(links(foods, later, first, uses=[[], list(range(1, len(foods) + 1))]), [[], stay], later)

    def test_a_word_in_no_line_can_be_anything(self):
        for later in ("Add the crisps.", "Add the noodles and crisps.", "Top with the crispy bits.", "Add the crunchy noodles.", "Top the noodles with croutons.", "Stir in the herbs and noodles."):
            self.assertEqual(links(["butter", "egg noodles", "rice noodles"], "Melt the butter.", later), [[], []], later)

    def test_the_last_word_alone_when_no_other_line_has_it(self):
        for food, text in (("egg noodles", "Add the noodles."), ("beef broth", "Pour in the broth."), ("kidney beans", "Stir in the beans."), ("Dijon mustard", "Stir in the mustard."),
                           ("mini marshmallows", "Top with marshmallows."), ("red wine vinegar", "Stir in vinegar.")):
            self.assertEqual(self.one([food, "salt"], text if text[:3] != "Top" else "Add the marshmallows."), [food], text)
        noodles = line("egg noodles")
        for other in ("rice noodles", "spaghetti", line("chicken", note="with noodles"), line("", note="1 pack noodles", ref="t"), {**line("soup"), "originalText": "1 can noodle soup"}):
            self.assertEqual(self.one([noodles, other], "Add the noodles."), [], other)
        for foods, text in ((["chicken broth", "vegetable stock"], "Add the broth."), (["cream cheese", "feta"], "Add the cheese."), (["mustard powder", "Dijon mustard"], "Add the mustard."),
                            (["egg yolks", "eggs"], "Whisk the yolks."), (["cream of mushroom"], "Add the mushrooms.")):
            self.assertEqual(self.one(foods, text), [], text)

    def test_the_last_word_alone_is_not_for_parts_or_what_is_made(self):
        for food, text in (("soy sauce", "Add the sauce."), ("lemon juice", "Add the juice."), ("peanut butter", "Melt the butter."), ("sesame oil", "Heat the oil."), ("bell pepper", "Add the pepper."),
                           ("oreo cookies", "Put the cookies on a tray."), ("bay leaves", "Add the leaves."), ("pie crust", "Bake the crust.")):
            self.assertEqual(self.one([food], text), [], text)

    def test_the_short_word_counts_as_a_second_use(self):
        for first, second in (("Add the egg noodles.", "Add the noodles."), ("Add half the noodles.", "Add the noodles."), ("Add the noodles.", "Top with noodles.")):
            self.assertEqual(links(["egg noodles"], first, second, uses=[[1], [1]]), [[], []], second)

    def test_a_part_of_another_ingredient(self):
        for text in ("Add the sugar and half the butter.", "Whisk the sugar with 2 tablespoons of the butter.", "Add the sugar, the salt and the rest of the butter.", "Add the sugar and remaining butter."):
            self.assertIn("sugar", self.one([line("sugar", 1, "cup"), "butter", "salt"], text), text)
            self.assertNotIn("butter", self.one([line("sugar", 1, "cup"), "butter", "salt"], text), text)
        for text in self.split("""Add half the butter and sugar. | Add half the butter and the sugar. | Add the rest of the butter, the sugar and the salt. | Add the sugar to half the butter.
                Sprinkle the sugar over half the butter. | Add the sugar, half in the butter. | Add the sugar and salt, half of each. | Add the salt and half the sugar. | Add the sugar and butter alternately."""):
            self.assertNotIn("sugar", self.one([line("sugar", 1, "cup"), "butter", "salt"], text), text)

    def test_the_verb_or_some_of_it(self):
        foods = ["cheese", "rice"]
        for second in self.split("""Bake and rest. | Let it rest. | Rest for 10 minutes. | Rest until cool. | Scoop into a bowl. | Mash and scoop into a bowl. | Fry spoonfuls in the pan. | Drop spoonfuls of the batter into the pan.
                Add water, a little at a time. | Mix in another big bowl. | Boil the rice, saving a little for later."""):
            self.assertIn("cheese", links(foods, "Stir in the cheese.", second)[0], second)
        for second in self.split("""Add rest. | Rest on top. | Sprinkle half, rest on the plate. | Then the rest. | A scoop into each bowl. | Add one scoop into the pan. | Drop a spoonful on top. | Add a little to each bowl. | A little to finish.
                Save some for the top. | Saving a little for the top. | Add a little at the end. | Finish with extras."""):
            self.assertEqual(links(foods, "Stir in the cheese and rice.", second), [[], []], second)

    def test_sprinkled_over_when_it_was_just_made(self):
        self.assertEqual(links(["sugar", "cinnamon", "cheese"], "Stir in the cheese.", "Mix the sugar and cinnamon and sprinkle over.", uses=[[3], [1, 2]]), [["cheese"], ["sugar", "cinnamon"]])
        self.assertEqual(links(["parsley", "cheese"], "Stir in the cheese.", "Chop the parsley and scatter over the soup.", uses=[[2], [1]]), [["cheese"], ["parsley"]])
        for second in ("Sprinkle over.", "Whisk well and drizzle over.", "Stir the rice and scatter over the top.", "Mix the rice and sprinkle over.", "Mix the rice and salt and sprinkle some over.",
                       "Mix the rice and salt and sprinkle over with more.", "Drain the rice. Sprinkle over."):
            self.assertEqual(links(["cheese", "rice", "salt"], "Stir in the cheese.", second), [[], []], second)

    def test_what_goes_over_something_that_is_in_already(self):
        for last in ("Scatter over the noodles.", "Stir through the noodles.", "Sprinkle the noodles.", "Top the noodles.", "Dust the noodles."):
            self.assertEqual(links(["cheese", "egg noodles"], "Boil the noodles.", "Stir in the cheese.", last, uses=[[2], [1], []]), [[], [], []], last)

    def test_served_with(self):
        for text in ("Serve with the rice.", "Garnish with rice.", "Finish with rice and beans.", "Fill the bowl with the rice."):
            self.assertIn("rice", self.one(["rice", "beans"], text), text)
        for text in self.split("""Serve the rice. | Serve with extra rice. | Serve with rice to taste. | Serve with rice, if you like. | Serve with rice or beans. | Garnish with a few of the rice. | Fill half the peppers with rice.
                Fill the first peppers with rice. | Garnish each with rice. | Fill the peppers with half of the rice. | Finish with enough rice."""):
            self.assertNotIn("rice", self.one(["rice", "beans"], text), text)

    def test_other_harmless_words(self):
        for text in self.split("""Add the sugar last. | Add the sugar just before serving. | Mash the sugar with a fork. | Work in the sugar. | Lay the sugar in a shallow dish. | Add the sugar, a little at a time. | Mash the sugar to a smooth paste."""):
            self.assertEqual(self.one(["sugar"], text), ["sugar"], text)
        for text in self.split("""Add the last sugar. | Add the last of the sugar. | Add the sugar a little at a time, to taste. | Add a little sugar at a time. | Work in enough sugar. | Work in sugar until it holds together. | Lay the sugar aside.
                Set the sugar aside. | Discard the sugar. | Halve the sugar and add one half. | Add both sugars. | Work in the sugar, saving some."""):
            self.assertEqual(self.one(["sugar"], text), [], text)

    def test_the_end_of_a_name_that_two_lines_share(self):
        self.assertEqual(self.one(["onion", "garlic powder", "onion powder"], "Add the onion and garlic powder."), ["garlic powder"])
        self.assertEqual(self.one(["onion", "garlic powder"], "Add the onion and garlic powder."), ["onion", "garlic powder"])

    def test_words_in_other_names_that_say_only_a_part(self):
        for other, text in (("half-and-half", "Add the sugar and half."), ("egg substitute", "Add the sugar, substitute honey."), ("extra firm tofu", "Add extra sugar.")):
            self.assertNotIn("sugar", self.one(["sugar", other], text), text)

    def test_the_last_word_alone_is_a_second_use(self):
        for food, first, later in (("barbecue sauce", "Brush the dough with the barbecue sauce.", "Serve with extra sauce."), ("pizza sauce", "Spread the pizza sauce over the dough.", "Warm the sauce for dipping."),
                                   ("breadcrumbs", "Add the breadcrumbs.", "Roll the balls in the crumbs."), ("curry paste", "Fry the curry paste.", "Stir in paste if you like it hotter."),
                                   ("mango chutney", "Add the mango chutney.", "Serve with chutney on the side."), ("sriracha", "Add the sriracha.", "Drizzle more hot sauce over."),
                                   ("strawberry jam", "Add the strawberry jam.", "Spread the top with preserves."), ("lemon", "Add the lemon.", "Squeeze over the citrus.")):
            self.assertEqual(links([food], first, later), [[], []], later)
            self.assertEqual(links([food], later, first, uses=[[], [1]]), [[], []], later)
            self.assertEqual(links([food], first, "Serve."), [[food], []], food)
        self.assertEqual(links(["soy sauce"], "Add the soy sauce.", "Simmer until the sauce is thick.", "Reduce the sauce."), [["soy sauce"], [], []])

    def test_a_kind_can_be_a_food_on_no_list(self):
        for food, later in (("tomme", "Top with cheese."), ("red leicester", "Serve with extra cheese."), ("brazil nuts", "Press a few nuts on top."), ("lovage", "Garnish with the herbs."), ("ras el hanout", "Add the spices.")):
            self.assertEqual(links([food, "cheddar", "walnuts", "basil", "cumin", "butter"], f"Add the {food} and butter.", later), [["butter"], []], later)
            self.assertEqual(links([food, "butter"], f"Add the {food} and butter.", "Serve."), [[food, "butter"], []], food)

    def test_salted_water(self):
        self.assertEqual(links(["salt", "onion"], "Boil the pasta in salted water.", "Add the onion and salt.", uses=[[], [1, 2]]), [[], ["onion"]])

    def test_put_on_one_of_them(self):
        for text in ("Scatter the cheese over one tortilla.", "Add the cheese to the first pizza.", "Sprinkle the cheese on half the buns.", "Add the cheese to each cup."):
            self.assertEqual(self.one(["cheese"], text), [], text)

    def test_only_for_a_wish(self):
        for text in ("For a kick, add the chili flakes.", "For extra heat, add the chili flakes."):
            self.assertEqual(self.one(["chili flakes"], text), [], text)

    def test_times_and_halves_that_are_no_ingredient(self):
        for later in ("Add the rice for the last minute.", "Bake 20 more.", "Simmer half an hour.", "Cook ladlefuls in a pan.", "Add half the rice, stir, then the other half.", "Spread half the batter in the tin, then the rest."):
            self.assertEqual(links(["cheese", "rice"], "Stir in the cheese.", later, uses=[[1], []])[0], ["cheese"], later)
        for later in ("Add the last.", "Add 20 more.", "Add the other half.", "Bake, then add the rest.", "Add a splash.", "Finish with a dollop."):
            self.assertEqual(links(["cheese", "rice"], "Stir in the cheese and rice.", later), [[], []], later)

    def test_until_it_looks_like_this(self):
        for text in ("Rub the butter into the flour until sandy.", "Fry the flour in the butter until browned."):
            self.assertEqual(self.one(["butter", "flour"], text), ["butter", "flour"], text)
        for text in ("Whisk the sugar until sweet.", "Whisk the sugar until needed.", "Add the sugar until sandy."):
            self.assertEqual(self.one(["sugar"], text), [], text)

    def test_neighbours_in_a_list(self):
        self.assertIn("avocado", self.one(["avocado", "lime"], "Mash the avocado with lime juice."))
        self.assertNotIn("lime", self.one(["avocado", "lime"], "Mash the avocado with lime juice."))
        self.assertEqual(self.one(["butter", "onion"], "Melt butter, fry onion, add paste."), ["butter", "onion"])
        self.assertEqual(self.one(["butter", "sugar"], "Add the butter and brown sugar mix."), [])

    def test_long_texts_are_fast(self):
        for words in ("a few ", "sugar, ", "chips and ", "sprinkle over ", "save some ", "and half the ", "mix the sugar and ", "to a smooth ", "and scoop "):
            start = time.monotonic()
            links(["sugar", "egg noodles", "cheddar"], (words * 5000)[:5000])
            self.assertLess(time.monotonic() - start, 3, words)

    def test_not_used(self):
        for text in ("Mix without the sugar.", "Do not add the sugar yet.", "Do not add the salt, milk or sugar.", "Leave out the sugar.",
                     "Mix everything except the sugar.", "Use honey instead of sugar.", "Never boil the sugar."):
            self.assertEqual(self.one(["sugar"], text), [], text)

    def test_a_name_as_something_to_do_or_in_a_mixture(self):
        for food, text in (("butter", "Butter the pan."), ("flour", "Lightly flour the counter."), ("butter", "Add the butter and sugar mixture."),
                           ("salt", "Salt the water and salt the rim.")):
            self.assertEqual(self.one([food], text), [], text)

    def test_what_is_there_is_not_doubled(self):
        self.assertEqual(links(["butter", "sugar"], "Mix the butter and sugar.", has=["r-butter"]), [["sugar"]])
        self.assertEqual(links(["butter"], "Heat the oven.", "Melt the butter.", uses=[[], [1]], has=["r-butter"]), [[], []])

    def test_headings_and_text_lines_get_none(self):
        self.assertEqual(self.one([line("", title="Butter", ref="h"), line("", note="1 cup butter", ref="t")], "Add the butter."), [])

    def test_an_amount_of_the_batter_is_no_ingredient(self):
        foods = [line("flour", 2, "cup"), line("sugar", 2, "tablespoon"), line("baking powder", 1, "tablespoon"), line("milk", 1.75, "cup"), line("butter", 0.5, "cup"), line("egg", 1)]
        names = ["flour", "sugar", "baking powder", "milk", "butter", "egg"]
        mix = "Whisk together the flour, sugar, and baking powder. Then add the milk, melted butter, and egg, and stir until just combined."
        for last in ("Cook the waffles.", "Pour 1/3 cup (80 ml) of batter onto the waffle iron and cook for 5 minutes per waffle.", "Pour 1/3 cup batter per waffle.",
                     "Pour about 1/4 cup of the pancake batter into the pan for each pancake.", "Drop 2 tablespoons of dough per cookie onto the tray.",
                     "Add a large scoop of the mixture for each waffle."):
            with self.subTest(last):
                self.assertEqual(links(foods, mix, last), [names, []])
        self.assertEqual(links(foods, mix + " Pour 1/3 cup of batter per waffle."), [names])
        for last in ("Pour 1/3 cup (80 ml) in.", "Add 1/3 cup per waffle.", "Add 2 tablespoons for each waffle."):  # of what?
            with self.subTest(last):
                self.assertEqual(links(foods, mix, last), [[], []])
        self.assertNotIn("milk", links(foods, mix, "Pour 1/3 cup of batter per waffle and thin it with 2 tbsp more milk.")[0])
        for food in ("dough", "pizza dough"):  # here it is one
            self.assertEqual(links([line(food, 2, "cup"), "cheddar"], f"Roll the {food}.", "Press 1 cup dough into the tin. Top with the cheddar.", uses=[[1], [2]]), [[], ["cheddar"]])
            self.assertEqual(links([line(food, 2, "cup")], f"Add 1 cup {food} to the tin."), [[]])


class GroupTests(unittest.TestCase):
    """"The dry ingredients": what is certain still gets its link."""

    def check(self, cases):
        for case in cases.strip().splitlines():
            foods, steps, right = ([x.strip() for x in part.split(sign)] for part, sign in zip(case.split(" => "), (",", " / ", ",")))
            got = links(foods, *steps, uses=[list(range(1, len(foods) + 1))] * len(steps))
            self.assertEqual({x for part in got for x in part}, set(right), case)

    def test_what_an_earlier_step_named(self):
        self.assertEqual(links(["flour", "baking powder", "salt", "butter", "sugar", "eggs"], "Whisk the flour, baking powder and salt in a bowl.", "Cream the butter and sugar.",
                               "Beat in the eggs.", "Add the dry ingredients and mix.", uses=[[1, 2, 3], [4, 5], [6], [1, 2, 3]]), [["flour", "baking powder", "salt"], ["butter", "sugar"], ["eggs"], []])
        self.check("""
            flour, salt, butter, sugar, chocolate chips => Whisk the flour and salt, then set aside. / Beat the butter and sugar. / Add the dry ingredients. / Fold in the chocolate chips. => flour, salt, butter, sugar, chocolate chips
            flour, salt, butter, eggs => Beat the butter and eggs. / In another bowl, whisk the flour and salt. Gradually add the dry ingredients to the butter mixture. => flour, salt, butter, eggs
            flour, sugar, egg, oil => Whisk the flour and sugar. / Beat the egg and oil in a jug. / Make a well in the dry ingredients and pour in the egg mixture. => flour, sugar, egg, oil
            rolled oats, flour, desiccated coconut, butter, bicarbonate of soda, water => Combine oats, flour and coconut. / Melt the butter. / Mix soda with water. / Pour into dry ingredients. => rolled oats, flour, butter, water
            flour, salt, eggs, milk => Sift the flour and salt. / Beat the eggs. / Add half the dry ingredients, then the milk. / Add the remaining dry ingredients. => flour, salt, eggs
            flour, milk, eggs, oil => Whisk the milk, eggs and oil. / Stir the wet ingredients into the flour. => flour, milk, eggs, oil
            flour, salt, milk, eggs, butter => Whisk the flour and salt. / Whisk the eggs and milk. / Combine the wet and dry ingredients. / Stir in the melted butter. => flour, salt, milk, eggs, butter
            flour, salt, milk, eggs, butter => Whisk the flour and salt. / Whisk the eggs and milk. / Add the liquid ingredients to the dry ingredients. / Stir in the melted butter. => flour, salt, milk, eggs, butter
            flour, salt, milk, walnuts => Whisk the flour and salt. Add the milk. Stir until the dry ingredients are moistened. / Fold in the walnuts. => flour, salt, milk, walnuts""")

    def test_named_right_there(self):
        self.check("""
            flour, sugar, salt, milk => Whisk the dry ingredients (flour, sugar and salt) in a bowl. / Add the milk. => flour, sugar, salt, milk
            flour, sugar, salt, milk, eggs => Combine the dry ingredients: flour, sugar and salt. / Whisk the milk and eggs. / Pour the wet ingredients into the dry ingredients. => flour, sugar, salt, milk, eggs
            flour, sugar, salt, milk => Whisk the dry ingredients (flour, sugar, etc.). / Add the milk. / Sprinkle with the salt. => milk
            flour, sugar, salt, milk => Whisk the dry ingredients (flour, sugar and half the salt). / Add the milk. / Sprinkle with the salt. => milk
            flour, sugar, milk, oil => Combine the wet ingredients (milk and oil). / Whisk the dry ingredients. / Fry in the oil. => milk""")

    def test_from_the_first_to_the_last_is_not_a_list(self):
        for which in ("(flour through salt)", "(flour to salt)", "(flour - salt)", "(flour – salt)", "(flour until salt)", "(from flour to salt)", ": flour through salt", "(flour, sugar, through salt)", "(flour/salt)"):
            for later in ("Dust with cinnamon.", "Stir in the cinnamon."):
                self.assertEqual(links(["flour", "sugar", "cinnamon", "salt", "eggs"], f"Whisk the dry ingredients {which}.", "Beat in the eggs.", later, uses=[[1, 2, 4], [5], [3]]), [[], ["eggs"], []], which)
        self.assertEqual(links(["flour", "cinnamon", "salt", "eggs"], "Whisk the flour through salt together.", "Beat the eggs.", "Add the dry ingredients.", "Stir in the cinnamon.", uses=[[1, 3], [4], [], [2]]),
                         [[], ["eggs"], [], []])

    def test_until_they_are_moistened_needs_all_of_them_too(self):
        self.assertEqual(links(["flour", "sugar", "cinnamon", "milk", "eggs", "yeast"], "Mix the cinnamon and sugar in a small bowl.", "Add the eggs and milk, stirring until the dry ingredients are moistened.",
                               "Stir in the flour.", uses=[[2, 3], [4, 5], [1]]), [[], [], []])

    def test_on_top_can_be_what_the_list_forgot(self):
        """"Dust with cocoa powder": it can be in the dry ingredients too. What is folded or stirred in later is not."""
        foods = ["flour", "cocoa powder", "salt", "butter", "eggs"]
        for words in ("Add the dry ingredients.", "Add the dry mixture.", "Pour the wet into the dry.", "Combine the wet and dry ingredients.", "Mix until the dry ingredients are moistened."):
            for last in ("Dust with cocoa powder.", "Sprinkle with cocoa powder.", "Sprinkle the pan with cocoa powder.", "Sift the cocoa powder over the top.", "Scatter the cocoa powder over.", "Add the cocoa powder to serve.",
                         "Bake and dust with cocoa powder.", "Whisk the cocoa powder and sprinkle over.", "Stir the cocoa powder. Roll the balls in the mixture."):
                self.assertEqual(links(foods, "Whisk the flour and salt.", "Beat the butter and eggs.", words, last, uses=[[1, 3], [4, 5], [], [2]]), [["flour", "salt"], ["butter", "eggs"], [], []], (words, last))
            for last in ("Fold in the cocoa powder.", "Stir in the cocoa powder.", "Stir in the cocoa powder over low heat."):
                self.assertEqual(links(foods, "Whisk the flour and salt.", "Beat the butter and eggs.", words, last, uses=[[1, 3], [4, 5], [], [2]])[3][:1], ["cocoa powder"], (words, last))
        self.assertEqual(links(foods, "Whisk the dry ingredients (flour and salt).", "Beat the butter and eggs.", "Dust with cocoa powder.", uses=[[1, 3], [4, 5], [2]]), [["flour", "salt"], ["butter", "eggs"], []])
        self.assertEqual(links(foods, "Whisk the flour and salt.", "Beat the butter and eggs.", "Dust with cocoa powder.", uses=[[1, 3], [4, 5], [2]])[2], ["cocoa powder"])  # no such words
        self.check("""
            flour, salt, milk, eggs, butter => Whisk the flour and salt. / Whisk the milk and eggs. / Pour the wet into the dry. / Brush with the butter. => flour, salt, milk, eggs
            flour, brown sugar, sugar, milk, eggs => Whisk the flour and brown sugar. / Whisk the milk and eggs. / Pour the wet into the dry. / Top with the sugar. => flour, milk, eggs
            flour, salt, milk, eggs, maple syrup => Whisk the flour and salt. / Whisk the milk and eggs. / Pour the wet into the dry. / Serve with the maple syrup. => flour, salt, milk, eggs, maple syrup""")

    def test_not_named_stops_only_what_can_be_meant(self):
        self.check("""
            flour, sugar, salt, milk, eggs, butter => Combine all the dry ingredients. / Add the milk, eggs and melted butter. => milk, eggs, butter
            flour, sugar, butter => Whisk the dry ingredients. / Cream the butter and sugar. => butter
            flour, salt, butter, eggs => Combine the dry ingredients, butter and eggs. => butter, eggs
            flour, sugar, eggs => Add the sugar to the dry ingredients. / Beat in the eggs. => eggs
            flour, milk, butter => Whisk the wet ingredients. / Stir in the flour. / Brush with the butter. => flour
            flour, sugar, milk => Whisk the wet ingredients. / Stir in the flour. / Add the sugar. => flour""")
        for food in ("sugar", "salt", "flour", "cocoa powder", "oats", "walnuts", "chocolate chips", "cinnamon", "coconut", "milk powder", "dry milk", "cream of tartar", "powdered eggs", "raisins", "vanilla sugar", "tomme"):
            self.assertEqual(links([food, "eggs"], "Combine the dry ingredients.", "Beat in the eggs.", f"Sprinkle the {food} over the top.", uses=[[], [2], [1]]), [[], ["eggs"], []], food)
        self.assertEqual(links(["flour", line("milk", note="or milk powder")], "Combine the dry ingredients.", "Add the milk.", uses=[[], [2]]), [[], []])

    def test_named_but_not_certain_that_it_is_all(self):
        self.check("""
            flour, sugar, salt, baking powder, milk => Whisk the flour, sugar and salt. / Add the dry ingredients to the milk. => milk
            almond flour, plain flour, salt, eggs => Whisk the almond flour and salt. / Beat the eggs. / Add the dry ingredients. / Dust with the plain flour. => eggs
            flour, sugar, salt, eggs => Whisk the flour and sugar. / Beat in the eggs. / Stir in the remaining dry ingredients. / Sprinkle with the salt. => eggs
            flour, sugar, salt, eggs => Whisk the flour, salt and half the sugar. / Beat the eggs. / Add the dry ingredients. / Sprinkle with the sugar. => eggs
            flour, salt, sugar, eggs => Whisk the flour and salt. / Beat the eggs. / Add the dry ingredients, except the salt. / Dust with the sugar. => eggs
            flour, salt, sugar, eggs => Whisk the flour and salt. / Beat the eggs. / Mix the dry ingredients with a fork. / Dust with the sugar. => eggs
            flour, salt, sugar, eggs => Whisk the flour and salt. / Beat the eggs. / Add dry ingredients to a separate small bowl. / Dust with the sugar. => eggs
            flour, salt, sugar, eggs => Whisk the flour and salt. / Beat the eggs. / Add the topping dry ingredients. / Dust with the sugar. => eggs
            flour, sugar, eggs => Beat the eggs. Mix until all the dry ingredients are added. / Dust with the sugar. => eggs""")

    def test_what_was_put_together_is_gone_or_for_something_else(self):
        self.check("""
            flour, salt, butter, eggs, sugar, cinnamon => Mix the flour and salt. Rub in the butter. / Beat the eggs, then add the dry ingredients. / Sprinkle with the sugar and cinnamon. => butter, eggs
            flour, salt, sugar, eggs, cocoa powder => Mix the flour and salt. / Bake. / Beat the eggs, then fold in the dry ingredients. / Dust with the sugar and cocoa powder. => eggs
            flour, salt, eggs, sugar, cinnamon => Whisk the flour and salt. / Beat the eggs. / For the topping: add the dry ingredients to the bowl. / Sprinkle with the sugar and cinnamon. => eggs
            flour, salt, eggs, sugar, cinnamon => Whisk the flour and salt. / Beat the eggs. / Filling: add the dry ingredients to the bowl. / Sprinkle with the sugar and cinnamon. => eggs""")

    def test_wet_and_dry_when_nothing_was_named_before(self):
        for first in ("In separate bowls, mix the wet and dry ingredients.", "Mix the dry ingredients in one bowl and the wet ingredients in another.", "Combine the wet and dry ingredients.",
                      "Mix the wet ingredients into the dry ingredients.", "Whisk the dry ingredients. Pour in the wet mixture.", "Combine the dry ingredients, then the wet."):
            self.assertEqual(links(["flour", "sugar", "butter"], first, "Sprinkle with the sugar.", "Brush with the butter.", uses=[[], [2], [3]]), [[], [], []], first)

    def test_all_or_the_remaining_ingredients_stop_everything(self):
        for words in ("all the ingredients", "the remaining ingredients", "everything else", "the dry topping ingredients"):
            self.assertEqual(links(["beef", "butter"], "Brown the beef.", f"Add {words}.", "Top with the butter.", uses=[[1], [], [2]]), [[], [], []], words)

    def test_the_words_before_the_clean_up_count_too(self):
        for old, new in (("mix dry ingredients", "Mix the flour and sugar."), ("mix flour and sugar", "Mix the dry ingredients.")):
            self.assertEqual(links(["flour", "sugar", "milk"], new, "Add the milk.", old=[old, "add milk"], uses=[[1, 2], [3]]), [[], ["milk"]], new)

    def test_long_texts_are_fast(self):
        for words in ("dry ingredients ", "add the dry ingredients: flour, ", "wet and dry ", "whisk the flour and sugar, ", "the dry ingredients (", "until the dry "):
            start = time.monotonic()
            links(["sugar", "flour", "milk"], "dry ingredients " + (words * 5000)[:5000])
            self.assertLess(time.monotonic() - start, 3, words)


class AmountTests(unittest.TestCase):
    LINES = [line("water", 0.5, "cup"), line("sugar", 1, "cup"), line("egg", 2, plural="eggs"), line("milk", 1, "cup")]

    def check(self, old, new, froms=None):
        reply = {"steps": [{"text": t, "from": f} for t, f in zip(new, froms or [[n] for n in range(1, len(new) + 1)])], "additions": []}
        return check_suggestion([{"text": t} for t in old], self.LINES, reply, amounts_stay=True)

    def test_copied_from_the_list(self):
        for old, new in (("Add the water.", "Add 1/2 cup water."), ("Add the water.", "Add ½ cup of water."), ("Add the water.", "Add half a cup of water."),
                         ("Add the sugar.", "Add a cup of sugar."), ("Beat the eggs.", "Beat 2 eggs."), ("Beat the eggs.", "Beat two large eggs."),
                         ("Add the rosemary.", "Add 2 sprigs rosemary."), ("Add the thyme.", "Add 2 thymes."),  # no line we know it by
                         ("Add 1 cup sugar and the milk.", "Add 1 cup sugar and 1 cup milk."), ("Add the water.", "Add 1/2-cup water."),
                         ("Add the milk.", "Add a cup milk."), ("Add the milk.", "Add a full cup of milk."), ("Add the sugar.", "Add sugar, a tablespoon."),
                         ("Add the sugar.", "Add a handful of sugar."), ("Add the sugar.", "Add half the sugar."),
                         ("Beat the eggs.", "Beat a couple of eggs."), ("Beat the eggs.", "Beat 2x eggs."), ("Beat the eggs.", "Beat eggs (2)."),
                         ("Beat the eggs.", "Beat an egg."), ("Beat the eggs.", "Beat eggs, all 2."),
                         ("Cook for 2 minutes. Add the eggs.", "Cook for 2 minutes. Add 2 eggs."), ("Divide into 2 balls. Add the eggs.", "Divide into 2 balls. Add 2 eggs."),
                         ("Heat oven to 400. Beat the eggs.", "Heat oven to 400. Beat 400 eggs."), ("Mix 1 cup rum. Add the milk.", "Mix 1 cup rum. Add 1 cup milk.")):
            r = self.check([old], [new])
            self.assertEqual(list(r.added_amounts), [1], new)
            self.assertFalse(r.ok)

    def test_good_clean_ups_are_not_refused(self):
        for old, new in (("add a cup of sugar", "Add 1 cup of sugar."), ("add half a cup water", "Add 1/2 cup water."),
                         ("add 1 cup (200 g) sugar", "Add 1 cup (200 g) of sugar."), ("add sugar. bake 180°C 20 minutes", "Add the sugar. Bake at 180 C for 20 minutes."),
                         ("beat eggs 2 minutes", "Beat the eggs for 2 minutes."), ("add 2 Tbsp. sugar", "Add 2 tablespoons sugar."),
                         ("beat an egg", "Beat 1 egg."), ("bake in a single layer", "Bake in one layer."), ("add 1-2 cups milk", "Add 1 to 2 cups milk."), ("use a 1-cup measure", "Use a 1 cup measure."),
                         ("add eggs one at a time", "Add the eggs, one egg at a time."), ("beat egg", "Beat an egg."), ("beat eggs x2", "Beat 2 eggs."),
                         ("beat 2 hen eggs", "Beat 2 eggs."), ("beat 3 big ones", "Beat 3 eggs."), ("beat a couple eggs", "Beat a couple of eggs."),
                         ("add 1 cup (240 ml) milk", "Add 1 cup of milk (240 ml)."), ("add 1 cup very finely ground white sugar", "Add 1 cup sugar."),
                         ("cut the dough in half", "Cut the dough into 2 pieces."), ("mix sugar, water", "Make a mixture of sugar and water."), ("pour in cup", "Pour into a cup."),
                         ("add 1 c. sugar", "Add 1 cup sugar."), ("add 3 cloves sugar", "Add 3 cloves of sugar.")):
            r = self.check([old], [new])
            self.assertEqual(r.added_amounts, {}, new)

    def test_numbers_and_units_written_in_other_ways(self):
        for old, new in (("Add the sugar.", "Add one-third cup sugar."), ("Add the sugar.", "Add two-thirds cup sugar."), ("Add the sugar.", "Add three quarters cup sugar."),
                         ("Add the sugar.", "Add a third of a cup of sugar."), ("Add the sugar.", "Add one and two-thirds cups sugar."),
                         ("Add the sugar.", "Add a quarter of the sugar."), ("Add the sugar.", "Add a third of the sugar."), ("Add the sugar.", "Add cups of sugar."), ("Add the sugar.", "Add one-cup sugar."),
                         ("Add the water.", "Add .5 cup water."), ("Add the sugar.", "Add 2tbsps sugar."), ("Add the sugar.", "Add half a tbsps. sugar."),
                         ("Beat the eggs.", "Beat thirteen eggs."), ("Beat the eggs.", "Beat twenty-four eggs."), ("Beat the eggs.", "Beat ninety eggs."),
                         ("Beat the eggs.", "Beat eggs ×2."), ("Beat the eggs.", "Beat 2× eggs."), ("Add 2/3 cup sugar.", "Add one-third cup sugar.")):
            self.assertEqual(list(self.check([old], [new]).added_amounts), [1], new)
        for old, new in (("add both eggs", "Add the 2 eggs."), ("add both of the eggs", "Add 2 eggs."), ("beat the eggs", "Beat both eggs."), ("beat 2 eggs", "Beat both eggs."),
                         ("add 2 tbsps sugar", "Add 2 tablespoons sugar."), ("add 2 tbsp sugar", "Add 2 tbsps sugar."), ("add 2 tsps. sugar", "Add 2 teaspoons sugar."),
                         ("add 1/3 cup sugar", "Add one-third cup sugar."), ("add one third cup sugar", "Add ⅓ cup sugar."), ("add a third of a cup sugar", "Add 1/3 cup of sugar."),
                         ("add .5 cup water", "Add 1/2 cup water."), ("beat 24 eggs", "Beat twenty-four eggs."), ("beat eggs ×2", "Beat 2 eggs."),
                         ("fold a third time", "Fold it a third time."), ("fill 2/3 full", "Fill it two-thirds full."), ("fill two thirds full", "Fill it 2/3 full."),
                         ("cut into four quarters", "Cut into 4 quarters."), ("rest a quarter of an hour", "Rest for a quarter of an hour."),
                         ("add sugar (1 cup)", "Add 1 cup sugar."), ("add 6tbsp. sugar", "Add 6 tbsp sugar."),
                         ("add a few cups sugar", "Add a few cups of sugar."), ("add 2 cups sugar", "Add the cups of sugar.")):
            self.assertEqual(self.check([old], [new]).added_amounts, {}, new)
        r = self.check(["mix both sugar and milk"], ["Mix 2 sugar and milk."])  # "both" is no number of one food here
        self.assertEqual(r.added_amounts, {1: ["2 sugar"]})

    def test_food_names_that_begin_or_end_with_a_sign(self):
        for name in ("'nduja", "half & half (10%)", "(vegan) butter", "Piment®"):
            def check(old, new):
                return check_suggestion([{"text": old}], [line(name, 1, "cup")], {"steps": [{"text": new, "from": [1]}]}, amounts_stay=True)
            for new in (f"Add a {name}.", f"Add 1 cup {name}.", f"Add half the {name}.", f"Add {name} (2)."):
                self.assertEqual(list(check("Add it.", new).added_amounts), [1], new)
            self.assertEqual(check(f"add 1 cup {name}", f"Add 1 cup of {name}.").added_amounts, {})
            self.assertIn(f"ingredient no longer mentioned: {name}", check(f"Add the {name}.", "Add it.").problems)

    def test_joined_split_and_moved(self):
        old = ["Add 1 cup sugar. Add 1/2 cup water.", "Beat 2 eggs."]
        self.assertTrue(self.check(old, ["Add 1 cup sugar and 1/2 cup water. Beat 2 eggs."], [[1, 2]]).ok)
        self.assertTrue(self.check(old, ["Add 1 cup sugar.", "Add 1/2 cup water.", "Beat 2 eggs."], [[1], [1], [2]]).ok)
        r = self.check(old, ["Add 1 cup sugar.", "Beat 2 eggs. Add 1/2 cup water."])  # it said so already, in another step
        self.assertEqual((r.ok, r.warnings), (True, ["step 2: the amount 1/2 cup water comes from another step"]))
        r = self.check(["Cut into 8 pieces.", "Serve."], ["Cut it up.", "Serve 8 pieces."])  # no food, but some step had the number
        self.assertEqual((r.added_amounts, r.warnings), ({}, ["step 2: the amount 8 pieces comes from another step"]))
        r = self.check(["Add 1 cup sugar.", "Add the milk."], ["Add the sugar.", "Add 1 cup milk."])  # the same amount, of something else
        self.assertEqual(r.added_amounts, {2: ["1 cup milk"]})

    def test_easy_copies_and_old_suggestions_keep_the_warning(self):
        reply = {"steps": [{"text": "Add 1/2 cup water.", "from": [1]}], "additions": []}
        r = check_suggestion([{"text": "Add the water."}], self.LINES, reply)
        self.assertEqual((r.ok, r.added_amounts, len(r.warnings)), (True, {}, 1))


STEPS = ["melt butter with sugar", "stir in the flour", "beat the eggs then add them", "bake 12 minutes at 350°F"]


def answer(*steps, additions=()):
    return {"steps": [{"text": t, "from": f if isinstance(f, list) else [f], "uses": u} for t, f, u in steps], "additions": list(additions)}


GOOD = answer(("Melt the butter with the sugar.", 1, [2, 3]), ("stir in the flour", 2, [4]), ("Beat the eggs, then add them.", 3, [6]),
              ("Bake at 350°F for 12 minutes.", 4, []))


class RecipeTests(unittest.TestCase):
    """The whole way: the answer, what is saved and shown, what is written, undo."""

    def setUp(self):
        self.fake = FakeMealie().start()
        self.addCleanup(self.fake.stop)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.data = Path(tmp.name)
        self.client = MealieClient(self.fake.url, TOKEN)
        self.store, self.suggestions = SnapshotStore(self.data), SuggestionStore(self.data)
        # 1 is a heading, 5 another one
        self.slug = self.fake.add_recipe("Cake", ["", "1 cup butter", "1 cup sugar", "2 cups flour", "", "2 eggs"], steps=STEPS)["slug"]
        self.raw = self.fake.recipes[self.slug]
        self.parse()

    def parse(self):
        rows = self.raw["recipeIngredient"]
        rows[0].update(title="Batter", note=""), rows[4].update(title="Last", note="")
        for n, food, quantity, unit in ((1, "butter", 1, "cup"), (2, "sugar", 1, "cup"), (3, "flour", 2, "cup"), (5, "egg", 2, None)):
            rows[n].update(food=self.fake.add_food(food), quantity=quantity, note="", unit=self.fake.add_unit(unit, unit + "s") if unit else None)

    def recipe(self):
        return self.client.get_recipe(self.slug)

    def save(self, reply=GOOD, lines=True, level="normal"):
        r = self.recipe()
        s = _checked(r, copy.deepcopy(reply), "m", level, "2026-01-01T00:00:00+00:00",
                     [i["referenceId"] for i in r["recipeIngredient"]] if lines else None)
        self.suggestions.save(s.data)
        return self.suggestions.get(r["id"])

    def apply(self, only=None, **kw):
        return apply_suggestion(self.client, self.store, self.suggestions, self.recipe(), only=only, **kw)

    def linked(self):
        """The places in the ingredient list that each step has a link to."""
        r = self.recipe()
        at = {i["referenceId"]: n for n, i in enumerate(r["recipeIngredient"], 1)}
        return [[at.get(x["referenceId"], x["referenceId"]) for x in s["ingredientReferences"]] for s in r["recipeInstructions"]]

    def steps(self):
        return [{k: v for k, v in s.items() if k != "id"} for s in self.recipe()["recipeInstructions"]]

    def test_the_ai_sees_numbers_and_headings(self):
        self.assertEqual([x.get("number", x.get("section")) for x in request_data(self.recipe())["ingredients"]],
                         ["Batter", 2, 3, 4, "Last", 6])

    def test_lines_that_are_only_text_say_why_there_are_no_links(self):
        for i in self.raw["recipeIngredient"]:
            i.update(food=None, unit=None, quantity=0)
        saved = self.save()
        self.assertFalse(any(saved["linked"]))
        self.assertIn("No linked ingredients: the ingredient lines are only text", "\n".join(describe(saved)))
        self.assertNotIn("textOnly", self.save(lines=False))  # not asked for

    def test_shown_is_written_and_undo_brings_the_old_links_back(self):
        self.raw["recipeInstructions"][3]["ingredientReferences"] = [{"referenceId": "a-line-that-is-gone"}]
        before = self.steps()
        saved = self.save()
        self.assertEqual([[x["id"] for x in part] for part in saved["linked"]],
                         [[r["referenceId"] for r in s["ingredientReferences"]] for s in saved["newSteps"][:3]] + [[]])
        self.assertIn("     Linked ingredients: 1 cup butter; 1 cup sugar", describe(saved))
        report = describe({**saved, "oldSteps": [{"title": "", "summary": "At 350F", "text": "Bake."}], "newSteps": [{"title": "", "summary": "At 350F", "text": "Bake it."}]})
        self.assertEqual(report.count("     Summary: At 350F"), 2)
        self.assertNotIn("Summary", "\n".join(describe(saved)))
        self.assertNotIn("No linked ingredients", "\n".join(describe(saved)))
        self.assertTrue(nothing_to_check(saved))
        self.apply()
        self.assertEqual(self.linked(), [[2, 3], [4], [6], ["a-line-that-is-gone"]])
        undo(self.client, self.store, self.slug)
        self.assertEqual(self.steps(), before)

    def test_a_dry_run_writes_nothing(self):
        self.save()
        sent = self.apply(dry_run=True).body["recipeInstructions"]
        self.assertEqual([len(s["ingredientReferences"]) for s in sent], [2, 1, 1, 0])
        self.assertEqual((self.fake.count("PATCH"), self.linked()), (0, [[], [], [], []]))

    def test_links_follow_the_changes_that_stay_on(self):
        saved = self.save()
        self.assertEqual([c[0].get("links", False) for c in saved["changes"]], [False, True, False, False])
        want = {"0": [[2, 3], [], [], []], "1": [[], [4], [], []], "2": [[], [], [6], []], "03": [[2, 3], [], [], []], "12": [[], [4], [6], []]}
        before = self.steps()
        for only, links_ in want.items():
            self.save()
            self.apply(list(only))
            self.assertEqual(self.linked(), links_, only)
            after = self.steps()
            for n in range(4):
                if str(n) not in only:
                    self.assertEqual(after[n], before[n])  # word for word, and link for link
            undo(self.client, self.store, self.slug)
            self.assertEqual(self.steps(), before)

    def test_links_that_are_there_stay_when_steps_are_joined(self):
        butter = self.raw["recipeIngredient"][1]["referenceId"]
        self.raw["recipeInstructions"][1]["ingredientReferences"] = [{"referenceId": butter}]  # a person's own idea
        self.save(answer(("Melt the butter with the sugar. Stir in the flour.", [1, 2], [2, 3, 4]), ("Beat the eggs, then add them.", 3, [6]),
                         ("Bake at 350°F for 12 minutes.", 4, [2])))
        self.apply()
        self.assertEqual(self.linked(), [[2, 3, 4], [6], []])

    def test_same_words_everywhere_is_no_suggestion(self):
        with self.assertRaises(NoChange):
            self.save(answer(*((t, n, [n + 1]) for n, t in enumerate(STEPS, 1))))

    def test_an_answer_from_before_works_as_it_did(self):
        old_reply = {"steps": [{"text": t, "from": [n]} for n, t in enumerate(
            ["Melt 1 cup butter with the sugar.", "Stir in the flour.", STEPS[2], STEPS[3]], 1)], "additions": []}
        saved = self.save(old_reply, lines=False)
        self.assertFalse({"linked", "lines", "kept"} & set(saved))
        self.assertIn("does not scale", saved["warnings"][0])
        self.raw["updatedAt"] = "2030-01-01T00:00:00+00:00"  # parsed after it was made: checked again, by the same rules
        again = follow_recipe(self.suggestions, self.recipe())
        self.assertEqual({**again, "basedOnUpdatedAt": 0}, {**saved, "basedOnUpdatedAt": 0})
        self.apply(["0"])
        self.assertEqual([s["text"] for s in self.steps()], ["Melt 1 cup butter with the sugar.", *STEPS[1:]])
        self.assertEqual(self.linked(), [[], [], [], []])

    def test_an_edit_since_then_is_refused(self):
        self.save()
        rows = self.raw["recipeIngredient"]
        gone = rows.pop(3)
        with self.assertRaises(Outdated):  # even if Mealie's time did not change
            self.apply()
        rows.insert(3, gone)
        self.raw["updatedAt"] = "2030-01-01T00:00:00+00:00"
        with self.assertRaises(Outdated):
            self.apply()
        self.assertEqual(self.fake.count("PATCH"), 0)

    def test_numbers_keep_their_line_when_the_list_changes(self):
        self.save()
        rows = self.raw["recipeIngredient"]
        rows[1], rows[3] = rows[3], rows[1]  # butter and flour changed places
        del rows[5]
        self.raw["updatedAt"] = "2030-01-01T00:00:00+00:00"
        follow_recipe(self.suggestions, self.recipe())
        self.apply()
        self.assertEqual(self.linked(), [[3, 4], [2], [], []])

    def test_links_come_when_the_ingredients_are_parsed_later(self):
        parsed = copy.deepcopy(self.raw["recipeIngredient"])
        for row, text in zip(self.raw["recipeIngredient"], ("", "1 cup butter", "1 cup sugar", "2 cups flour", "", "2 eggs")):
            row.update(food=None, unit=None, quantity=0, note=text)
        self.assertEqual(self.save()["linked"], [[], [], [], []])
        self.raw.update(recipeIngredient=parsed, updatedAt="2030-01-01T00:00:00+00:00")
        self.assertEqual([len(x) for x in follow_recipe(self.suggestions, self.recipe())["linked"]], [2, 1, 1, 0])

    def test_an_amount_that_was_copied(self):
        reply = copy.deepcopy(GOOD)
        reply["steps"][1]["text"] = "Stir in 2 cups flour."
        reply["steps"][2]["text"] = "Beat 2 eggs, then add them."
        saved = self.save(reply)
        self.assertEqual([s["text"] for s in saved["newSteps"]], ["Melt the butter with the sugar.", STEPS[1], STEPS[2], "Bake at 350°F for 12 minutes."])
        self.assertEqual([len(x) for x in saved["linked"]], [2, 1, 1, 0])  # the link comes instead
        self.assertEqual(saved["kept"][0], "Step 2 under “Now” keeps the old words: the AI had put in “2 cups flour”, and an amount in a "
                                           "step does not change with the servings.")
        self.assertEqual((saved["warnings"], nothing_to_check(saved)), ([], False))
        self.apply()
        self.assertEqual(self.linked(), [[2, 3], [4], [6], []])

    def test_an_amount_in_steps_that_were_joined_or_moved(self):
        saved = self.save(answer(("Melt the butter with the sugar. Stir in 2 cups flour.", [1, 2], [2, 3, 4]), ("Beat the eggs, then add them.", 3, [6]),
                                 ("Bake at 350°F for 12 minutes.", 4, [])))
        self.assertEqual([s["text"] for s in saved["newSteps"]], [*STEPS[:2], "Beat the eggs, then add them.", "Bake at 350°F for 12 minutes."])
        self.assertIn("Steps 1 and 2 under “Now” keep the old words", saved["kept"][0])
        saved = self.save(answer(("Beat 2 eggs, then add them.", 3, [6]), ("Melt the butter with the sugar.", 1, [2, 3]), (STEPS[1], 2, [4]), (STEPS[3], 4, [])))
        self.assertEqual([s["text"] for s in saved["newSteps"]], [STEPS[2], "Melt the butter with the sugar.", *STEPS[1::2]])  # still moved

    def test_nothing_left_or_something_else_wrong(self):
        only = answer((STEPS[0], 1, []), ("stir in 2 cups flour", 2, []), (STEPS[2], 3, []), (STEPS[3], 4, []))
        with self.assertRaises(SuggestionRejected) as caught:
            self.save(only)
        self.assertEqual(caught.exception.problems, ["step 2: amount added to the step text: 2 cups flour"])
        wrong = copy.deepcopy(GOOD)
        wrong["steps"][1]["text"], wrong["steps"][3]["text"] = "Stir in 2 cups flour.", "Bake at 350°F for 15 minutes."
        with self.assertRaises(SuggestionRejected):
            self.save(wrong)

    def test_the_ai_forgets_or_makes_up_what_it_uses(self):
        for uses in (None, "butter", [99, 0, -1, "2"], [1, 5]):  # 1 and 5 are headings
            reply = copy.deepcopy(GOOD)
            for s in reply["steps"]:
                s["uses"] = uses
                if uses is None:
                    del s["uses"]
            with FakeAI() as ai:
                ai.replies.append(json.dumps(reply))
                s = make_suggestion(AiClient(ai.url, "m"), self.recipe())
            self.assertEqual(s.data["linked"], [[], [], [], []], uses)

    def test_switched_off(self):
        env = {"MEALIE_URL": self.fake.url, "MEALIE_TOKEN": TOKEN, "DRY_RUN": "false", "DATA_DIR": str(self.data), "LOG_LEVEL": "WARNING",
               "AI_MODEL": "m"}
        for setting, want in (("false", [[], [], [], []]), ("true", [[2, 3], [4], [6], []])):
            with FakeAI() as ai, contextlib.redirect_stdout(io.StringIO()) as out:
                ai.replies.append(json.dumps(GOOD))
                for command in ("suggest", "apply"):
                    self.assertEqual(main([command, self.slug], {**env, "AI_BASE_URL": ai.url, "CLEANUP_LINKS": setting}), 0, out.getvalue())
            self.assertEqual(self.linked(), want)
            undo(self.client, self.store, self.slug)


class VerifyTests(unittest.TestCase):
    def test_the_order_of_links_says_nothing(self):
        sent = [{"text": "a", "ingredientReferences": [{"referenceId": "1"}, {"referenceId": "2"}]}]
        same = [{"text": "a", "ingredientReferences": [{"referenceId": "2"}, {"referenceId": "1"}]}]
        self.assertEqual(_compare_steps(sent, same), [])
        for wrong in (["1"], ["1", "3"], ["1", "2", "2"], []):
            got = [{"text": "a", "ingredientReferences": [{"referenceId": r} for r in wrong]}]
            self.assertTrue(_compare_steps(sent, got), wrong)


if __name__ == "__main__":
    unittest.main()
