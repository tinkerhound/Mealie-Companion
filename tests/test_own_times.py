"""Prep and cook time from a recipe's own words."""

import unittest

from companion.own_times import COOK, PREP, missing, stated, to_fill


def recipe(text="", **more):
    return {"name": "Soup", "description": text, **more}


def step(text, **more):
    return {"title": "", "summary": "", "text": text, **more}


def both(r):
    return tuple((stated(r, f) or (None,))[0] for f in (PREP, COOK))


class StatedTests(unittest.TestCase):
    def test_it_says_them(self):
        for text, want in {
            "Prep time: 15 minutes": ("15 minutes", None), "Cook: 1 hour 10 minutes": (None, "1 hour 10 minutes"),
            "Prep: 10 min | Cook: 1 hr 5 min | Serves 4": ("10 minutes", "1 hour 5 minutes"),
            "Prep Time 15 mins Cook Time 90 mins Total Time 1 hour 45 mins": ("15 minutes", "1 hour 30 minutes"),
            "A warm soup. Prep time: 5 minutes. Cook time: 1 hr. 10 min.": ("5 minutes", "1 hour 10 minutes"),
            "**Prep Time:** 20 minutes<br>**Cooking time:** 1½ hours": ("20 minutes", "1 hour 30 minutes"),
            "<ul><li>Preparation time: 1h10m</li><li>Cook time: 1 1/2 hours</li></ul>": ("1 hour 10 minutes", "1 hour 30 minutes"),
            "- prep time: 15 minutes\n- cook time: 1 hour, 10 minutes\n- yield: 4": ("15 minutes", "1 hour 10 minutes"),
            "Details:\nPrep time - 15 minutes, Cook time - 1.25 hours": ("15 minutes", "1 hour 15 minutes"),
            "Prep time: 15 minutes\nWe love it.\n\nPrep time: 15 min": ("15 minutes", None), "Cook time: 24 hours": (None, "24 hours"),
        }.items():
            self.assertEqual(both(recipe(text)), want, text)
        self.assertEqual(stated(recipe("Nice soup, this. Prep time: 15 min | Cook time: 1 hour"), PREP), ("15 minutes", "Prep time: 15 min"))

    def test_not_a_statement_or_not_one_time(self):
        for text in ("", None, "Bake for 25 minutes.", "Cook 25 minutes", "Cook for 1 hour", "Prep the pan: 10 minutes", "Prep time: 10-15 minutes", "Cook time: 10 to 15 minutes",
                     "Cook time: 1 - 2 hours", "Prep time: overnight", "Prep time: 15 minutes plus overnight", "Prep time: 15 minutes (plus chilling)", "Prep time: about 15 minutes",
                     "Prep time: 15 minutes. Plus 2 hours of chilling.", "Prep time: 15 minutes\nplus overnight", "Cook time: 1 hour\n10 minutes", "Cook time: 1 hour; 10 minutes", "Cook time: 10 minutes\n½ hour more",
                     "Cook time: 10 minutes per side", "Cook time: 11/2 hours", "Cook time: 1:30 hours", "Cook time: 1,5 hours", "Cook time: 1.5 hours 10 minutes", "Cook time: 2 days",
                     "Cook time: 1 day 2 hours", "Cook time: 0 minutes", "Prep time: 25 hours", "Prep time: 15", "Cook time: up to 20 minutes", "Cook time: <30 minutes",
                     "Cook time varies", "Prep time:\n15 minutes", "Cook time: 1 hour 75 minutes", "Cook time: 20 minutes or until done", "Cook time: 20 minutes\nor until done"):
            self.assertEqual(both(recipe(text)), (None, None), text)

    def test_about_something_else(self):
        for text in ("Total time: 30 minutes", "Total cook time: 30 minutes", "Air fryer cook time: 12 minutes", "For the sauce, cook time: 10 minutes", "Sauce:\nCook time: 10 minutes",
                     "## Sauce\nCook time: 10 minutes", "Air fryer\nCook time: 12 minutes", "To make it in the air fryer, heat it to 400. Cook time: 12 minutes",
                     "Double batch. Prep time: 30 minutes", "Prep/cook time: 20 minutes", "Prep & cook time: 20 minutes", "Prep and cook time: 20 minutes",
                     "Prep time / cook time: 20 minutes", "Reduce the cook time 10 minutes", "Cook time: 10 minutes\nfor the sauce", "Cook time: 10 minutes. Baking time: 25 minutes"):
            self.assertEqual(both(recipe(text)), (None, None), text)
        self.assertEqual(both(recipe("Slow cooker soup. Cook time: 6 hours", name="Slow Cooker Soup")), (None, "6 hours"))

    def test_the_time_of_a_part(self):
        for text in ("**Frosting**\n\nPrep time: 10 minutes", "Frosting\nPrep time: 10 minutes", "FROSTING\nPrep time: 10 minutes", "Frosting\n- Prep time: 10 minutes",
                     "<h3>Frosting</h3><p>Prep time: 10 minutes</p>", "<p><strong>Buttercream</strong></p><p>Prep time: 10 minutes</p>", "Lovely cake.<h3>Frosting.</h3>Prep time: 10 minutes",
                     "**Frosting**\nPrep time: 10 minutes\nCook time: 5 minutes", "Starter\nPrep time: 5 minutes\n\nMain\nCook time: 40 minutes", "Oven\nCook time: 40 minutes",
                     "Stovetop\nCook time: 20 minutes", "Day 1\nPrep time: 30 minutes", "__The frosting we like.__\nPrep time: 10 minutes", "Frosting. Prep time: 10 minutes",
                     "Prep time: 10 minutes\nFor the frosting only.", "Prep time: 10 minutes\nThat is just the frosting.", "Prep time: 10 minutes. We mean the frosting only.",
                     "Cook time: 1 hour\nUpdate: I now do 45 minutes.", "Cook time: 20 minutes\nThe original says that, but give it 40."):
            self.assertEqual(both(recipe(text, name="Chocolate Cake")), (None, None), text)
        for text in ("# Chocolate cake\nPrep time: 10 minutes", "**Chocolate Cake**\nPrep time: 10 minutes", "<h3>Details</h3><p>Prep time: 10 minutes</p>", "**Prep time: 10 minutes**",
                     "The best cake there is.\nPrep time: 10 minutes\nServe with cream."):
            self.assertEqual(both(recipe(text, name="Chocolate Cake")), ("10 minutes", None), text)
        for steps in ([step("Beat the butter.", title="For the frosting"), step("Prep time: 10 minutes")],
                      [step("Mix.", title="Cake"), step("Beat.", title="Frosting"), step("Prep time: 10 minutes.")]):
            self.assertEqual(both(recipe(recipeInstructions=steps)), (None, None), steps)

    def test_two_statements_have_to_agree(self):
        for more in ("Cook time: 20 minutes", "Cook time: 30-40 minutes", "Air fryer cook time: 12 minutes", "The cook time is 45 minutes", "Cook: 20 minutes"):
            self.assertEqual(both(recipe("Prep time: 5 minutes\nCook time: 30 minutes", notes=[{"title": "", "text": more}])), ("5 minutes", None), more)
        self.assertEqual(both(recipe("Cook time: 60 minutes", notes=[{"title": "Notes", "text": "Cook time: 1 hour"}])), (None, "1 hour"))

    def test_notes(self):
        for title, text, want in (("", "Prep time: 5 minutes", "5 minutes"), ("Times", "Prep time: 5 minutes", "5 minutes"), ("Prep time", "5 minutes", "5 minutes"),
                                  ("Air fryer", "Prep time: 5 minutes", None), ("Sauce", "Prep time: 5 minutes", None), ("Prep time", "5 minutes per person", None)):
            self.assertEqual(both(recipe(notes=[{"title": title, "text": text}]))[0], want, (title, text))
        self.assertEqual(both(recipe(None, notes=[None, {"title": None, "text": None}], recipeInstructions=None)), (None, None))

    def test_a_step_has_its_own_time(self):
        for s, want in ((step("Prep time: 5 minutes\nCook time: 20 minutes"), ("5 minutes", "20 minutes")), (step("Simmer the sauce.\nCook time: 20 minutes"), (None, None)),
                        (step("Cook time: 20 minutes", title="Sauce"), (None, None)), (step("Cook time: 20 minutes", summary="Fry"), (None, None)), (step("Cook: 20 minutes"), (None, None))):
            self.assertEqual(both(recipe(recipeInstructions=[step("Mix."), s])), want, s)
        self.assertEqual(both(recipe("Cook time: 30 minutes", recipeInstructions=[step("Bake for 25 minutes.")])), (None, "30 minutes"))
        self.assertEqual(both(recipe("Cook time: 30 minutes", recipeInstructions=[step("Fry. Cook time: 5 minutes")])), (None, None))

    def test_not_longer_than_the_total(self):
        self.assertEqual(both(recipe("Cook time: 2 hours", totalTime="1 hour 30 minutes")), (None, None))
        self.assertEqual(both(recipe("Cook time: 1 hour 30 minutes", totalTime="1 hour 30 minutes")), (None, "1 hour 30 minutes"))

    def test_only_empty_fields(self):
        text = "Prep time: 5 minutes\nCook time: 20 minutes"
        self.assertEqual(to_fill(recipe(text, prepTime="", performTime=None)), {PREP: ["5 minutes", "Prep time: 5 minutes"], COOK: ["20 minutes", "Cook time: 20 minutes"]})
        self.assertEqual(list(to_fill(recipe(text, prepTime="1 hour"))), [COOK])
        self.assertFalse(missing(recipe(cookTime="20 minutes"), COOK))


if __name__ == "__main__":
    unittest.main()
