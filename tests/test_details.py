"""Small details that clearer steps may not lose: see companion/details.py."""

import unittest
import unittest.mock

from companion import details, easy
from companion.cleanup_checks import check_suggestion
from companion.cleanup_feature import _checked, _was_wrong
from tests.clear_steps import CLEAR

# (old step, new step) that say the same, as far as this check goes
SAME = [
    ("Cream the room temperature butter and the sugar.", "Beat the softened butter with the sugar."),
    ("Beat the butter, softened, with the sugar.", "Beat the softened butter with the sugar."),
    ("Make sure the butter is at room temperature. Beat the butter and sugar.", "Bring the butter to room temperature. Beat it with the sugar."),
    ("Add the room temperature butter and eggs.", "Add the eggs and butter, both at room temperature."),
    ("Add the melted butter to the milk.", "Melt the butter and add it to the milk."),
    ("Stir until the butter is melted.", "Stir until the butter melts."),
    ("Stir until the butter is melted.", "Stir until melted."),
    ("Heat the milk until the milk is warm.", "Warm the milk."),
    ("Pour the hot milk over the chocolate.", "Heat the milk. Pour it over the chocolate."),
    ("Cut the cold butter into cubes.", "Cut the chilled butter into cubes."),
    ("Roll out the chilled dough.", "Take the dough out of the fridge and roll it out."),
    ("Add the ice-cold water.", "Add iced water."),
    ("Sift the flour and cocoa.", "Sieve the flour and cocoa."),
    ("Sift the flour. Sift the cocoa.", "Sift the flour and cocoa."),
    ("Pass the flour through a sieve.", "Sift the flour."),
    ("Gently fold in the berries.", "Fold in the berries."),
    ("Fold the berries into the batter.", "Gently stir the berries into the batter."),
    ("Fold the omelette in half.", "Flip one half of the omelette over the other."),
    ("Drain the pasta.", "Pour the pasta into a colander."),
    ("Drain the pasta and rinse.", "Tip off the water and rinse the pasta."),
    ("Bake until golden brown.", "Bake until golden."),
    ("Bake until lightly golden.", "Bake until light golden brown."),
    ("Bake until just golden.", "Bake until it begins to turn golden."),
    ("Bake until the edges are just beginning to brown.", "Bake until the edges start to brown."),
    ("Bake until deep golden brown.", "Bake until dark golden."),
    ("Bake until the center is barely set.", "Bake until the center is just set."),
    ("Mix until just combined.", "Mix just until combined."),
    ("Mix until just combined.", "Mix until combined. Do not overmix."),
    ("Mix until just combined.", "Stir only until combined, don't over-mix."),
    ("Mix until well combined.", "Mix until combined."),
    ("Mix until combined.", "Mix until just combined."),
    ("Just brown the beef in the pan.", "Brown the beef in the pan."),
    ("Then just melt the butter.", "Melt the butter."),
    ("Add the light brown sugar and set aside.", "Add the brown sugar. Set aside."),
    ("Add the dark brown sugar.", "Add the sugar."),
    ("Place cookies on a cold baking sheet.", "Place cookies on a cold tray."),
    ("Preheat a hot oven.", "Preheat the oven."),
    ("Add the hot sauce and butter.", "Add the sauce and butter."),
    ("Bake until crisp-tender.", "Cook until tender-crisp."),
    ("Cook until the onions are softened.", "Cook until the onions are soft."),
    ("Bring to a boil.", "Heat until it starts to boil."),
    ("Let the water just come to a simmer.", "Bring the water to a simmer."),
    ("Serve warm.", "Serve while still warm."),
    ("Dissolve the yeast in the warm water.", "Put the yeast in the water, which should be warm."),
    ("Dissolve the yeast in warm water with the sugar.", "Dissolve the yeast and sugar in lukewarm water."),
    ("Set the oven to 350°F. Bake until set.", "Heat the oven to 350°F. Bake until set."),
    ("Gently stir in the milk.", "Stir in the milk gently."),
    ("Carefully stir in the milk.", "Slowly stir in the milk."),
    ("Gently stir in the berries.", "Fold in the berries."),
    ("Gently stir in the berries.", "Add the berries."),  # the action itself is gone: not for this check
    ("Bring to a gentle simmer.", "Simmer over low heat."),
    ("Simmer gently for 10 minutes.", "Keep at a bare simmer for 10 minutes."),
    ("Gently press the dough into the pan.", "Press the dough lightly into the pan."),
    ("Carefully remove the pan from the oven.", "Remove the pan from the oven."),
    ("Let the cake cool completely.", "Let the cake cool fully."),
    ("Let the cake cool completely.", "Cool the cake to room temperature."),
    ("Let the cake cool completely.", "Wait until the cake is cold."),
    ("Let the cake cool until the pan is completely empty.", "Let the cake cool until the pan is empty."),
    ("Cool on a rack, then cover completely.", "Cool on a rack, then cover."),
    ("Add the beaten eggs.", "Whisk the eggs and add them."),
    ("Add the flour to the beaten egg mixture.", "Add the flour to the egg mixture."),
    ("Top with whipped cream.", "Whip the cream and put it on top."),
    ("Add the finely chopped onion.", "Dice the onion and add it."),
    ("Add the onion, finely chopped.", "Add the chopped onion."),
    ("Add the onions, sliced kohlrabi and salt.", "Add the onions, kohlrabi and salt."),
    ("Add the grated cheese.", "Shred the cheese and add it."),
    ("Add the crushed red pepper.", "Add the red pepper."),
    ("Add the sliced carrots.", "Cut the carrots into pieces and add them."),
    ("Slice the carrots. Add the sliced carrots.", "Slice the carrots and add them."),
]

WRONG = [
    ("Cream the room temperature unsalted butter and sugar.", "Beat the butter and sugar."),
    ("Rub the cold butter into the flour.", "Rub the butter into the flour."),
    ("Add the cold butter and milk.", "Add the butter and cold milk."),
    ("Add ice-cold water a little at a time.", "Add water a little at a time."),
    ("Add the melted butter.", "Add the butter."),
    ("Dissolve the yeast in the warm water.", "Dissolve the yeast in the water."),
    ("Dissolve the yeast in the warm water.", "Dissolve the yeast in the hot water."),
    ("Sift the all-purpose flour.", "Mix the flour."),
    ("Fold the whipped cream into the chocolate.", "Mix the whipped cream into the chocolate."),
    ("Knead the dough for 5 minutes.", "Mix the dough for 5 minutes."),
    ("Drain the beans and add them.", "Add the beans."),
    ("Bake until the cookies just begin to turn golden.", "Bake until golden."),
    ("Bake until the cookies just begin to turn golden.", "Bake until lightly golden."),
    ("Bake until golden.", "Bake until deep golden."),
    ("Bake until golden.", "Bake until lightly golden."),
    ("Bake until barely set.", "Bake until set."),
    ("Bake until almost set.", "Bake until set."),
    ("Mix until just combined.", "Mix until combined."),
    ("Cook until slightly thickened.", "Cook until thick."),
    ("Cook until crisp-tender.", "Cook until tender."),
    ("Eggs should be at room temperature. Beat the eggs.", "Beat the eggs."),
    ("Gently stir in the milk.", "Stir in the milk."),
    ("Stir the milk in carefully.", "Mix in the milk."),
    ("Gently fold in the berries.", "Stir in the berries."),
    ("Bring to a gentle simmer.", "Bring to a simmer."),
    ("Simmer gently for 5 minutes.", "Simmer for 5 minutes."),
    ("Gently press the dough into the pan.", "Press the dough into the pan."),
    ("Flatten each ball gently with a fork.", "Flatten each ball with a fork."),
    ("Let the cake cool completely.", "Let the cake cool."),
    ("Place the cake on a wire rack to cool completely.", "Let the cake cool on a wire rack."),
    ("Frost the cookies once completely cooled.", "Frost the cookies once cooled."),
    ("Fold in the whipped cream.", "Fold in the cream."),
    ("Add the beaten eggs.", "Add the eggs."),
    ("Top with the grated cheese.", "Top with the cheese."),
    ("Add the finely chopped onion.", "Add the onion."),
    ("Add the onion, finely chopped.", "Add the onion."),
    ("Sprinkle with toasted almonds.", "Sprinkle with almonds."),
]


V = "Add the milk, and vanilla if using."
# Good rewrites with something you may leave out.
MAY_SKIP = [
    (V, "Add the milk and the vanilla, if using."),
    (V, "Pour in the milk. Add the vanilla, if using."),
    (V, "Pour in the milk. If using vanilla, add it."),
    (V, "Add the milk and vanilla (optional)."),
    (V, "Add the vanilla, if using, and the milk."),
    (V, "Add the milk. You can add vanilla."),
    ("Add the milk and vanilla extract, if using.", "Add the milk, and the vanilla if you use it."),
    ("Add the salt and pepper, if using.", "Add the pepper and salt, if using."),
    ("Stir in the walnuts (if using).", "Stir the walnuts into the batter, if using."),
    ("If using, add the raisins to the dough.", "Add the raisins to the dough, if using."),
    ("If using raisins, knead them in.", "Knead in the raisins, if using."),
    ("If using frozen corn, cook 5 minutes.", "For frozen corn, cook 5 minutes."),
    ("If using a stand mixer, mix the dough on low.", "With a stand mixer, mix the dough on low."),
    ("Insert the skewers, if using.", "If using skewers, put them in."),
    ("Top with nuts, if you like, and cream.", "Top with the cream, and with nuts if you like."),
    ("Top with nuts and cream, if you like.", "If you like, top with nuts and cream."),
    ("Sprinkle with parmesan cheese, if desired.", "Sprinkle with the parmesan, if desired."),
    ("Sprinkle with cheddar cheese, if desired.", "If desired, sprinkle with the cheddar."),
    ("Parmesan cheese may be added, if desired.", "Add the parmesan, if desired."),
    ("Add the vanilla extract, if using.", "Add the extract, if using."),
    ("Beat the butter and sugar, using a mixer if you like.", "Beat the butter and sugar; use a mixer if you like."),
    ("Beat the butter and sugar, using a mixer if you like.", "Beat the butter and sugar. Use a mixer, if you like."),
    ("Mix the flour and eggs, using your hands if you like.", "Mix the flour and eggs; use your hands if you like."),
    ("If you like, use a mixer to beat the butter and sugar.", "Beat the butter and sugar, using a mixer if you like."),
    ("Top with nuts and cream, if you like.", "Top with cream and nuts, if desired."),
    ("If you like, add the nuts. Stir into the batter.", "Stir the nuts into the batter, if you like."),
    ("If desired, sprinkle the cake with sugar.", "Sprinkle with sugar, if desired."),
    ("Garnish with mint, if desired.", "You may garnish with mint."),
    ("Garnish with mint, if desired.", "Optional: garnish with mint."),
    ("Serve with cream or yogurt if you like.", "If you like, serve with yogurt or cream."),
    ("Add more chili if you like it hot.", "If you like it hot, add more chili."),
    ("Drizzle the honey over the yogurt, if you like.", "If you like, drizzle honey over the yogurt."),
    ("Add the nuts if using, and the raisins if using.", "Add the raisins, if using. Add the nuts, if using."),
    ("Add the milk, then the vanilla if using, and stir until smooth.", "Add the milk. Add the vanilla if using. Stir until smooth."),
]
MAY_SKIP_WRONG = [
    ("Sprinkle with parmesan cheese, if desired.", "Sprinkle with the parmesan. Add milk, if desired."),
    ("Add the vanilla extract, if using, and milk.", "Add vanilla. Add the almond extract, if using, and milk."),
    ("Add the nuts, if you like.", "Add the nuts. Use a mixer if you like."),
    ("Add the butter, using the nuts if you like.", "Add the butter, using the nuts."),
    (V, "Add the milk."),
    (V, "Add the milk and vanilla."),
    (V, "Add the vanilla, and milk if using."),
    ("Add the milk and the vanilla extract (if using).", "Add the milk, if using, and the vanilla extract."),
    ("If using raisins, knead them in.", "Knead in the raisins."),
    ("Top with nuts, if you like, and cream.", "Top with nuts and cream, if you like."),
    ("Add the nuts if you like. Add the sugar.", "Add the nuts. Add the sugar if you like."),
    ("Add the sugar. If you like, add nuts.", "If you like, add the sugar. Add nuts."),
    ("Serve with cream, if desired. Add mint.", "Serve with cream. Add mint, if desired."),
    ("Add the nuts if using, and the raisins if using.", "Add the nuts and the raisins if using."),
]
SKIP_FOODS = ("milk", "vanilla extract", "walnuts", "nuts", "raisins", "corn", "cream", "mint", "sugar", "chili", "honey", "salt", "black pepper", "yogurt")


def lost(old, new, sources=None, foods=("flour", "beans", "onions", "carrots", "almonds", "red pepper"), lines=()):
    return details.lost(old, new, sources or [[n] for n in range(len(new))], list(foods), list(lines))


class DetailTests(unittest.TestCase):
    def test_the_same_in_other_words(self):
        for old, new in SAME:
            with self.subTest(old, new=new):
                self.assertEqual(lost([old], [new]), [])

    def test_a_lost_detail(self):
        for old, new in WRONG:
            with self.subTest(old, new=new):
                self.assertTrue(lost([old], [new]))

    def test_what_you_may_leave_out(self):
        for old, new in MAY_SKIP:
            with self.subTest(old, new=new):
                self.assertEqual(lost([old], [new], foods=SKIP_FOODS), [])
        for old, new in MAY_SKIP_WRONG:
            with self.subTest(old, new=new):
                self.assertTrue(lost([old], [new], foods=SKIP_FOODS))
        self.assertEqual(lost([V], ["Add the milk."], foods=SKIP_FOODS), ["detail lost: vanilla if using"])
        self.assertEqual(lost(["Add nuts if you like. Add sugar."], ["Add nuts if desired. Add sugar if you like."], foods=SKIP_FOODS), ["optional wording moved: “if you like” is about “sugar” now"])
        self.assertEqual(lost(["Stir the eggs, and sprinkles if using, into the bowl."], ["Stir the eggs into the bowl."]), ["detail lost: sprinkle if using"])  # in no ingredient line
        # moved to another step, and said twice but kept once
        self.assertEqual(lost(["Add milk, and nuts if using.", "Stir."], ["Add milk.", "Add the nuts if using. Stir."], foods=SKIP_FOODS), [])
        self.assertTrue(lost(["Add nuts if using.", "Top with nuts if using."], ["Add nuts if using.", "Top with nuts."], foods=SKIP_FOODS))

    def test_what_the_pages_say_about_it(self):
        steps, foods = [{"text": "Add the nuts, if you like. Add the sugar."}], [{"food": {"name": n}} for n in ("nuts", "sugar")]
        moved = check_suggestion(steps, foods, {"steps": [{"text": "Add the nuts. Add the sugar, if you like.", "from": [1]}], "additions": []}, amounts_stay=True).problems
        self.assertIn("the AI had put “if you like” with another food (“sugar”)", _was_wrong(moved))
        copy = easy._lost_details(steps, foods, [{"text": "Add the nuts. Add the sugar, if you like.", "from": 1}])
        self.assertIn("In this version “if you like” is about “sugar”, and in the recipe it is not", copy)

    def test_gently_joined_with_a_step_that_folds(self):
        old = ["Gently stir the milk into the eggs.", "Fold in the cream."]
        for new in ("Stir the milk into the eggs and fold in the cream.", "Stir the milk into the eggs. Fold in the cream.", "Stir the milk into the eggs, then gently fold in the cream."):
            with self.subTest(new):
                self.assertEqual(lost(old, [new], [[0, 1]]), ["detail lost: gently stir"])
        for new in ("Gently stir the milk into the eggs and fold in the cream.", "Stir the milk gently into the eggs, then fold in the cream.", "Fold the milk into the eggs. Fold in the cream.",
                    "Fold the milk into the eggs, then stir and fold in the cream.", "Carefully mix the milk and eggs. Fold in the cream."):
            with self.subTest(new):
                self.assertEqual(lost(old, [new], [[0, 1]]), [])

    def test_unchanged_and_upper_case(self):
        for step in [*CLEAR, *(x for pair in SAME + WRONG for x in pair)]:
            with self.subTest(step):
                self.assertEqual(lost([step], [step + " "]), [])
                self.assertEqual(lost([step], [step.upper()]), [])

    def test_another_step_says_it_for_the_same_food(self):
        for old, new in [(["Melt the butter.", "Add the melted butter."], ["Melt the butter.", "Add the butter."]),
                         (["Chill the dough.", "Roll the cold dough."], ["Chill the dough.", "Roll the dough."]),
                         (["Sift the flour.", "Add the sifted flour."], ["Sift the flour.", "Add the flour."])]:
            with self.subTest(old):
                self.assertEqual(lost(old, new), [])
        self.assertEqual(lost(["Melt the chocolate.", "Add the melted butter."], ["Melt the chocolate.", "Add the butter."]), ["detail lost: melted butter"])
        self.assertEqual(lost(["Sift the cocoa.", "Sift the flour."], ["Sift the cocoa.", "Mix the flour."]), ["detail lost: sift"])

    def test_split_and_joined_steps(self):
        self.assertEqual(lost(["Sift the flour. Bake until just golden."], ["Sift the flour.", "Bake until just golden."], [[0], [0]]), [])
        self.assertEqual(lost(["Sift the flour.", "Add the cold butter."], ["Sift the flour and add the cold butter."], [[0, 1]]), [])
        self.assertEqual(lost(["Sift the flour.", "Add the cold butter."], ["Sift the flour and add the butter."], [[0, 1]]), ["detail lost: cold butter"])

    def test_a_food_that_is_called_that(self):
        self.assertEqual(lost(["Add the frozen peas."], ["Add the peas."], foods=["frozen peas"]), [])
        self.assertEqual(lost(["Add the frozen berries."], ["Add the berries."], foods=["berries"]), ["detail lost: frozen berry"])

    def test_what_the_ingredient_line_says_is_not_lost(self):
        for old, new, line in (("Add the beaten eggs.", "Add the eggs.", "2 eggs, beaten"), ("Add the chopped onion.", "Add the onion.", "1 onion, finely diced"),
                               ("Top with the grated cheese.", "Top with the cheese.", "1 cup shredded cheddar cheese")):
            with self.subTest(old):
                self.assertEqual(lost([old], [new], lines=[line]), [])
                self.assertEqual(len(lost([old], [new], lines=["2 eggs", "1 onion", "1 cup cheese", "1 beaten steak"])), 1)

    def test_how_it_is_done_as_the_recipe_wrote_it(self):
        self.assertEqual(lost(["Let the cake cool completely."], ["Let the cake cool."]), ["detail lost: cool completely"])
        self.assertEqual(lost(["Gently stir in the milk."], ["Stir in the milk."]), ["detail lost: gently stir"])
        self.assertEqual(lost(["Add the finely chopped onion."], ["Add the onion."]), ["detail lost: finely chopped onion"])


class SuggestionTests(unittest.TestCase):
    OLD = ["Preheat your oven to 350°F and go ahead and line a sheet with paper.", "Cream together the room temperature unsalted butter and the sugar until light.",
           "In a separate bowl, sift the flour. Then add the salt and go ahead and mix.", "Mix the flour into the butter, and keep on mixing until it is a smooth dough.",
           "Bake for 8 minutes, or until the cookies just begin to turn golden at the base."]
    NEW = ["Preheat the oven to 350°F. Line a sheet with paper.", "Beat the butter and sugar until light.", "In a separate bowl, mix the flour and salt.",
           "Mix the flour into the butter until smooth.", "Bake for 8 minutes, until lightly golden at the base."]
    FOODS = [{"note": x} for x in ("1 cup unsalted butter", "1 cup sugar", "2 cups flour", "1 tsp salt")]

    def made(self, new):
        recipe = {"id": "r", "slug": "r", "name": "Cookies", "updatedAt": "x", "recipeIngredient": self.FOODS, "recipeInstructions": [{"text": t} for t in self.OLD]}
        reply = {"steps": [{"text": t, "from": [n]} for n, t in enumerate(new, 1)], "additions": []}
        return _checked(recipe, reply, "m", "normal", "now", [], put_back=True).data

    def test_only_that_step_gets_its_words_back(self):
        for n, why in ((1, "the AI had left out “room temperature butter”."), (2, "the AI had left out “sift”."),
                       (4, "the AI had made “just begin to turn golden” into “lightly golden”.")):
            with self.subTest(n):
                new = [t if k in (n, 0, 3) else self.OLD[k] for k, t in enumerate(self.NEW)]
                data = self.made(new)
                self.assertEqual([s["text"] for s in data["newSteps"]], [self.OLD[k] if k == n else t for k, t in enumerate(new)])
                self.assertEqual(data["kept"], [f"Step {n + 1} under “Now” keeps the old words: {why}"])

    def test_the_note_of_a_line_counts(self):
        """In Mealie the food is "egg", and "beaten" is in the note."""
        for note, many in (("beaten", 0), ("", 1)):
            line = {"quantity": 2, "food": {"name": "egg"}, "note": note}
            reply = {"steps": [{"text": "Add the egg.", "from": [1]}], "additions": []}
            self.assertEqual(len(check_suggestion([{"text": "Now add the beaten egg."}], [line], reply, amounts_stay=True).problems), many)

    def test_words_that_are_nothing_to_do_do_not_stand_in_the_way(self):
        """The step beside it says more to do ("shape"), and this one had "preheated" and "turn golden"."""
        old = [*self.OLD[:3], "Flatten each ball gently using a fork, pressing in a crisscross pattern to create the classic design.",
               "Bake in the preheated oven for 8 minutes, or until the cookies just begin to turn golden at the base."]
        new = [*self.OLD[:3], "Gently press each ball with a fork in a crisscross pattern to flatten and shape it.", self.NEW[4]]
        with unittest.mock.patch.object(self, "OLD", old):
            self.assertEqual([s["text"] for s in self.made(new)["newSteps"]], [*new[:4], old[4]])

    def test_other_ways_to_say_it(self):
        for old, new in (("Bake until just set in the middle.", "Bake until set in the middle."), ("Add the butter once it has softened.", "Add the butter."),
                         ("Add the milk that is lukewarm.", "Add the milk.")):
            with self.subTest(old):
                self.assertEqual(len(details.lost([old], [new], [[0]], ["butter", "milk"])), 1)
        for old, new in (("Set in the fridge.", "Put it in the fridge."), ("Add the butter once it has softened.", "Let the butter soften, then add it."),
                         ("Stir the chocolate until it has melted.", "Stir until the chocolate melts.")):
            with self.subTest(old):
                self.assertEqual(details.lost([old], [new], [[0]], ["butter", "milk", "chocolate"]), [])

    def test_no_fault_in_easy_copies(self):
        reply = {"steps": [{"text": t, "from": [n]} for n, t in enumerate(self.NEW, 1)], "additions": []}
        old = [{"text": t} for t in self.OLD]
        self.assertEqual(check_suggestion(old, self.FOODS, reply).problems, [])
        self.assertEqual(len(check_suggestion(old, self.FOODS, reply, amounts_stay=True).problems), 3)


if __name__ == "__main__":
    unittest.main()
