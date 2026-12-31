"""What the AI added to clearer steps without saying so: see companion/unsaid.py."""

import unittest

from companion.cleanup_feature import _checked, describe, nothing_to_check
from companion.unsaid import added
from tests.test_details import HOW_SAME, SAME

# (old step, new step): nothing that matters was added
QUIET = [
    ("Cook the onions in a skillet.", "Cook the onions in a pan."),
    ("Stir the flour and sugar.", "Mix the flour and sugar in a bowl."),
    ("Combine the flour, sugar and eggs.", "In a large bowl, mix the flour, sugar and eggs until combined."),
    ("Put the pan on the stove.", "Place the pan over medium heat."),
    ("Simmer the sauce.", "Heat the sauce until it simmers. Set aside."),
    ("Take out the bay leaf.", "Discard the bay leaf."),
    ("Remove the thyme stems.", "Throw away the thyme stems."),
    ("Pour off the fat.", "Discard the fat."),
    ("Put the lid on and simmer.", "Cover and simmer."),
    ("Seal the pan with foil.", "Cover the pan with foil."),
    ("Cook the potatoes in a pot of water.", "Cover the potatoes with water and cook them."),
    ("Spoon the sauce over the meat.", "Cover the meat with the sauce."),
    ("Butter the cake pan.", "Grease the cake pan."),
    ("Pour into a prepared pan.", "Pour the batter into the greased pan."),
    ("Leave the dough for 10 minutes.", "Let the dough rest for 10 minutes."),
    ("Set the steak aside for 5 minutes.", "Let the steak rest for 5 minutes."),
    ("Leave on the counter until at room temperature.", "Let the cake cool to room temperature."),
    ("Put in the fridge for an hour.", "Refrigerate for an hour."),
    ("Set the bowl aside until cold.", "Chill the bowl."),
    ("Clean the leeks.", "Wash the leeks."),
    ("Dry the chicken with a towel.", "Pat the chicken dry."),
    ("Take the skin off the potatoes.", "Peel the potatoes."),
    ("Fry for 3 minutes on each side.", "Fry for 3 minutes, flip and fry for 3 minutes more."),
    ("Cook, stirring, for 5 minutes.", "Cook for 5 minutes, stirring often."),
    ("Add salt and pepper.", "Season with salt and pepper."),
    ("Put parsley on top.", "Garnish with parsley."),
    ("Keep in a closed jar.", "Store in a closed jar."),
    ("Pour the pasta into a colander.", "Drain the pasta."),
    ("Put the soup through a sieve.", "Strain the soup."),
    ("Make holes in the potatoes with a fork.", "Prick the potatoes with a fork."),
    ("Divide the onion into wedges.", "Cut the onion into wedges."),
    ("Put paper cases in the muffin tin.", "Line the muffin tin with paper liners."),
    ("Put baking paper on the tray.", "Line the tray with parchment paper."),
    ("Beat with an electric beater.", "Beat with a mixer."),
    ("Puree the soup.", "Blend the soup with a blender."),
    ("Bake until a knife comes out clean.", "Bake until a toothpick comes out clean."),
    ("Boil the pasta.", "Boil the pasta in water."),
    ("Fry the onion.", "Fry the onion in oil."),
    ("Bake at 350°F.", "Preheat the oven to 350°F. Bake."),
    ("Brown the meat, get rid of the grease.", "Brown the meat. Drain the grease."),
    ("Put the chicken in a bag with the sauce overnight.", "Marinate the chicken in the sauce in a bag overnight."),
    ("Boil the eggs, take the shells off.", "Boil the eggs, then peel them."),
    ("Cook the onion in a bit of oil.", "Heat a little oil in a pan. Cook the onion."),
    ("Wrap the dough and leave in the fridge.", "Wrap the dough in plastic wrap. Chill it."),
    ("Mix it all and eat.", "Mix everything together. Serve and enjoy."),
]
# (old step, new step, what was added)
CAUGHT = [
    ("Strain the stock.", "Strain the stock and discard the solids.", "discard the solids"),
    ("Fill the muffin tin.", "Line the tin with paper liners. Fill the muffin tin.", "line the tin with paper liners"),
    ("Chop the chili.", "Chop the chili, wearing gloves.", "wearing gloves"),
    ("Bake for 20 minutes.", "Cover with foil and bake for 20 minutes.", "cover with foil"),
    ("Simmer the rice.", "Cover and simmer the rice.", "cover"),
    ("Pour the batter into the pan.", "Grease the pan and pour in the batter.", "grease the pan"),
    ("Bake the cookies on a tray.", "Bake the cookies on a tray lined with parchment paper.", "lined with parchment paper"),
    ("Roll out the dough.", "Roll out the dough on a lightly floured surface.", "lightly floured surface"),
    ("Grill the steak. Serve.", "Grill the steak. Let it rest for 5 minutes. Serve.", "let it rest"),
    ("Mix the dough and bake.", "Mix the dough, chill the dough and bake.", "chill the dough"),
    ("Add the beans.", "Rinse the beans and add them.", "rinse the beans"),
    ("Fry the chicken.", "Pat the chicken dry. Fry it.", "pat the chicken dry"),
    ("Add the carrots.", "Peel the carrots and add them.", "peel the carrots"),
    ("Fry the pancakes for 4 minutes.", "Fry the pancakes for 4 minutes, flipping halfway.", "flipping halfway"),
    ("Simmer for 20 minutes.", "Simmer for 20 minutes, stirring occasionally.", "stirring occasionally"),
    ("Mix the salad.", "Mix the salad and garnish with mint.", "garnish"),
    ("Eat the same day.", "Eat the same day. Store in an airtight container.", "store"),
    ("Mix the flour and cocoa.", "Sift the flour and cocoa.", "sift the flour"),
    ("Bake the potatoes.", "Prick the potatoes and bake them.", "prick the potatoes"),
    ("Bake the cake for 30 minutes.", "Bake the cake for 30 minutes, until a toothpick comes out clean.", "toothpick comes out clean"),
    ("Take out the cake.", "Take out the cake and put it on a wire rack.", "a wire rack"),
    ("Melt the chocolate.", "Melt the chocolate in a microwave-safe bowl.", "microwave-safe bowl"),
    ("Beat the butter and sugar.", "Beat the butter and sugar with an electric mixer.", "electric mixer"),
    ("Mix the flour and eggs.", "Mix the flour, eggs and salt.", "salt"),
    ("Bake the bread.", "Bake the bread. Slice the bread.", "slice the bread"),
    ("Simmer the broth.", "Simmer the broth and skim the foam.", "skim the foam"),
]


def recipe(*old, name="Dinner", lines=(), notes=()):
    return {"id": "r", "slug": "r", "name": name, "updatedAt": "x", "recipeIngredient": [{"note": x} for x in lines],
            "recipeInstructions": [{"text": t} for t in old], "notes": [{"title": "", "text": x} for x in notes]}


class UnsaidTests(unittest.TestCase):
    def test_nothing_that_matters(self):
        for old, new in QUIET + SAME + HOW_SAME:
            with self.subTest(old, new=new):
                self.assertEqual(added(recipe(old), [new], []), [])

    def test_something_that_the_ai_added(self):
        for old, new, want in CAUGHT:
            with self.subTest(new):
                [said] = added(recipe(old), [new], [])
                self.assertTrue(said.startswith(want), said)
                self.assertEqual(added(recipe(new), [new], []), [])

    def test_foods_that_the_ai_added(self):
        """Found by a tester: each could go on without asking."""
        for old, new, want in (
                ("Layer cake, berries and custard. Drizzle over the juice.", "Layer the cake, berries and custard. Drizzle with sherry, top with almonds.", ["sherry", "almonds"]),
                ("Cook the rice and onion.", "Cook the rice and onion. Deglaze with white wine.", ["deglaze with white wine"]),
                ("Mash the avocados with lime.", "Mash the avocados with lime. Add a chopped jalapeno.", ["jalapeno"]),
                ("Simmer the curry.", "Simmer the curry. Squeeze over lime.", ["lime"]), ("Mix the lemon juice and water.", "Mix the lemon juice and water. Serve with mint.", ["mint"]),
                ("Blend the bananas.", "Blend the bananas with a handful of ice.", ["handful of ice"]), ("Spoon into the muffin tin.", "Spoon into the muffin tin with paper cases.", ["paper cases"]),
                ("Fry the rice.", "Fry the rice. Put it on kitchen paper.", ["kitchen paper"]), ("Spread it in the dish.", "Spread it in the greased dish.", ["greased dish"]),
                ("Mash the potatoes.", "Mash the potatoes. Stir in butter and an egg.", ["butter", "egg"]), ("Fry the fish.", "Debone the fish. Fry the fish.", ["debone"])):
            with self.subTest(new):
                said = added(recipe(old), [new], [])
                self.assertEqual(len(said), len(want), said)
                self.assertTrue(all(got.startswith(w) for got, w in zip(said, want)), said)

    def test_a_food_under_another_name(self):
        for old, new in (("Fry the scallions.", "Fry the onions."), ("Add the prawns.", "Add the shrimp."), ("Stir in the coriander.", "Stir in the cilantro."), ("Add the Chianti.", "Add the wine."),
                         ("Chop the walnuts.", "Chop the nuts."), ("Whisk the yolks.", "Whisk the egg yolks."), ("Grease the tin.", "Butter the tin."), ("Beat the sugar and margarine.", "Cream the sugar and butter."),
                         ("Add the bouillon.", "Add the stock."), ("Stir in the passata.", "Stir in the tomatoes."), ("Add the jalapeño.", "Add the chili."), ("Put it in a baking dish.", "Put it in an ovenproof dish.")):
            with self.subTest(old, new=new):
                self.assertEqual(added(recipe(old), [new], []), [])

    def test_it_is_anywhere_in_the_recipe(self):
        old, new = "Chop the chili.", "Chop the chili, wearing gloves."
        for more in ({"lines": ["1 chili (use gloves)"]}, {"notes": ["Wear gloves for the chili."]}, {"name": "Gloves-on chili"}):
            self.assertEqual(added(recipe(old, **more), [new], []), [], more)
        self.assertEqual(added(recipe(old, "Take the gloves off."), [new, "Go on."], []), [])
        self.assertEqual(added(recipe(old), [new], ["gloves"]), [])  # the AI said so itself
        self.assertEqual(added(recipe(old), ["Chop the chili, wearing gloves. Rinse the knife.", "Take off the gloves."], []), ["wearing gloves", "rinse the knife"])

    def test_the_suggestion_waits_and_says_what(self):
        def made(new, old="now strain the stock good", additions=()):
            reply = {"steps": [{"text": new, "from": [1]}], "additions": list(additions)}
            return _checked(recipe(old), reply, "m", "normal", "now", [], put_back=True).data

        data = made("Strain the stock well and discard the solids.")
        self.assertEqual((data["problems"], data["warnings"], data["additions"], data["unsaid"], nothing_to_check(data)), ([], [], [], ["discard the solids"], False))
        self.assertIn("Added without saying so: discard the solids", describe(data))
        self.assertEqual(data["newSteps"][0]["text"], "Strain the stock well and discard the solids.")  # not refused, not changed
        data = made("Strain the stock well.")
        self.assertEqual((data["unsaid"], nothing_to_check(data)), ([], True))
        data = made("Strain the stock well and discard the solids.", additions=["discard the solids"])
        self.assertEqual((data["unsaid"], nothing_to_check(data)), ([], False))  # as before
        self.assertTrue(nothing_to_check({k: v for k, v in made("Strain the stock well.").items() if k != "unsaid"}))  # from before


if __name__ == "__main__":
    unittest.main()
