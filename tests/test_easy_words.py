"""Easy to follow: the oven line, whole warnings, pieces that stay together, ADHD Friendly, steps that keep their own
words, tools, and only English."""

import io
import unittest

from companion import commands, easy, easy_sync, easy_words, measures
from companion.ai import AiClient
from companion.cleanup_feature import SuggestionRejected
from companion.measures import What
from companion.store import SnapshotStore
from tests import test_easy, test_loop_ai
from tests.fake_ai import FakeAI
from tests.test_easy import answer, recipe
from tests.test_web import WebTest

BREAD = ["Shape into a ball, cover and let rise for 1 1/2 hours.",
         "About 30 minutes before the rise is over, put a lidded Dutch oven in the oven and heat it to 450°F (230°C).",
         "Lift the dough into the hot pot, cover and bake for 30 minutes."]
BREAD_ACTIONS = {1: ["Shape into a ball.", "Cover and let rise for 1 1/2 hours."],
                 2: ["About 30 minutes before the rise is over, put a lidded Dutch oven in the oven.",
                     "Heat it to 450°F (230°C)."],
                 3: ["Lift the dough into the hot pot.", "Cover and bake for 30 minutes."]}
STEW = ["Heat the olive oil in a large pot over medium-high heat, add the sausage and brown it for 6 to 8 minutes, then "
        "take it out and set it aside.",
        "Turn the heat down to medium, cook the onions for 5 minutes until soft, then add the garlic and smoked paprika "
        "and cook for 1 minute more.",
        "Meanwhile, rinse the rice, put it in a saucepan with 2 1/4 cups water and 1/2 teaspoon salt, bring to a boil, "
        "cover and cook on low for 18 minutes. Do not lift the lid.",
        "While the rice rests for 10 minutes, stir the spinach into the stew and cook uncovered for 3 to 4 minutes until "
        "wilted."]
OIL = ("Heat the oil in a deep pot to 350°F (175°C). Never leave hot oil unattended. Do not put water on an oil fire; "
       "cover it with a lid.")
ROAST = ("Roast for 25 minutes, swapping the trays halfway through, until the edges are browned and the eggplant is soft, "
         "after which you tip them into a large bowl.")
KEEPS = "Cover the leftovers and keep them in the fridge for up to 3 days or freeze them for up to 2 months."


def texts(steps, per_step, tools=(), prepare=(), lines=()):
    return [i["text"] for i in easy.assemble(recipe(steps, lines), per_step, list(tools), list(prepare))]


def in_order(test, where, *parts):
    at = [next((n for n, t in enumerate(where) if p in t), None) for p in parts]
    test.assertNotIn(None, at, where)
    test.assertEqual(at, sorted(at), where)


class OvenLineTest(unittest.TestCase):
    def test_no_line_when_the_recipe_heats_something_in_the_oven_itself(self):
        found = texts(BREAD, BREAD_ACTIONS)
        self.assertEqual([t for t in found if "heat" in t.lower()], ["Heat it to 450°F (230°C)."])

    def test_no_line_when_the_recipe_says_when_in_a_wait(self):
        for said in ("Halfway through the rise, preheat the oven to 450°F.",
                     "Preheat the oven to 450°F 30 minutes before the rise is over.",
                     "After 1 hour, turn on the oven to 450°F and let the dough rise for 30 minutes more."):
            found = texts(["Let the dough rise for 1 hour.", said, "Bake for 30 minutes."],
                          {1: ["Let the dough rise for 1 hour."], 2: [said], 3: ["Bake for 30 minutes."]})
            self.assertEqual(sum("oven" in t for t in found), 1, found)

    def test_never_later_than_the_recipe_says(self):
        steps = ["Preheat the oven to 350°F. Mix the flour.", "Chill the dough for 2 hours.", "Bake for 20 minutes."]
        found = texts(steps, {1: ["Preheat the oven to 350°F.", "Mix the flour."], 2: ["Chill the dough for 2 hours."],
                              3: ["Bake for 20 minutes."]})
        self.assertEqual(found[0], "Preheat the oven to 350°F.")
        self.assertEqual(sum("oven" in t for t in found), 1)

    def test_during_the_wait_stays_during_the_wait(self):
        steps = ["Chill the dough for 1 hour.", "Meanwhile, preheat the oven to 350°F.", "Bake for 20 minutes."]
        found = texts(steps, {1: ["Chill the dough for 1 hour."], 2: ["At the same time: preheat the oven to 350°F."],
                              3: ["Bake for 20 minutes."]})
        self.assertEqual(found[1], "At the same time: preheat the oven to 350°F.")
        self.assertEqual(sum("oven" in t for t in found), 1)

    def test_after_a_long_wait_where_the_recipe_says_it(self):
        steps = ["Chill the ribs for 2 hours.", "Take them out of the fridge 45 minutes before baking. Preheat the oven to 275°F.",
                 "Bake for 3 hours."]
        found = texts(steps, {1: ["Chill the ribs for 2 hours."], 3: ["Bake for 3 hours."],
                              2: ["Take them out of the fridge 45 minutes before baking.", "Preheat the oven to 275°F."]})
        in_order(self, found, "Chill", "Take them out", "Preheat the oven", "Bake")

    def test_a_long_wait_and_then_a_plain_bake(self):  # as before
        steps = ["Chill the dough for 2 hours.", "Bake at 350°F for 20 minutes."]
        found = texts(steps, {1: ["Chill the dough for 2 hours."], 2: ["Bake at 350°F for 20 minutes."]})
        in_order(self, found, "Chill", "Preheat the oven", "Bake")

    def oven(self, steps, *actions):
        """The lines of the copy; the oven is in one of them at most."""
        found = texts(steps, dict(enumerate(actions, 1)))
        self.assertLessEqual(sum(easy._is_preheat(t) for t in found), 1, found)
        return found

    def test_a_long_wait_and_then_the_recipe_heats_the_oven(self):
        steps = ["Rub the pork with the salt. Cover and chill for 4 to 12 hours.",
                 "Heat the oven to 300°F (150°C). Put the pork in a Dutch oven with the juice, cover and braise for 4 hours."]
        rub, braise = ["Rub the pork with the salt.", "Cover the pork.", "Chill the pork for 4 to 12 hours."], ["Put the pork in a Dutch oven.", "Braise the pork for 4 hours."]
        for said in ([], ["Preheat the oven to 300°F (150°C)."], ["Heat the oven to 300°F (150°C)."], ["At the same time: preheat the oven to 300°F (150°C)."]):
            found = self.oven(steps, rub, said + braise)
            self.assertEqual(found.index("Preheat the oven to 300°F (150°C)."), found.index("Chill the pork for 4 to 12 hours.") + 1, found)

    def test_a_wait_in_the_same_step(self):
        steps = ["Knead the dough. Let it rise until doubled. Heat the oven to 375°F. Shape the rolls.", "Bake for 20 minutes."]
        for actions in (["Knead the dough.", "Let the dough rise until doubled.", "Shape the rolls."],
                        ["Preheat the oven to 375°F.", "Knead the dough.", "Let the dough rise until doubled.", "Shape the rolls."],
                        ["Knead the dough.", "Let the dough rise until doubled.", "Heat the oven to 375°F.", "Shape the rolls."],
                        ["Preheat the oven to 375°F with a rack in the middle.", "Knead the dough.", "Let the dough rise until doubled.", "Shape the rolls."]):
            in_order(self, self.oven(steps, actions, ["Bake for 20 minutes."]), "Knead", "rise until doubled", "eat the oven to 375°F", "Shape", "Bake")

    def test_every_long_wait_comes_before_the_oven(self):
        for wait in ("Let the dough rise until doubled.", "Refrigerate the dough overnight.", "Soak the beans.", "Marinate the chicken.", "Chill the dough.",
                     "Cover and leave the dough at room temperature.", "Put the dough in the fridge.", "Let the dough rest, covered, for 1 hour.",
                     "Assemble the pasta bake ahead.", "Chill until firm and roll for 2 minutes.", "Chill the dough for 2 hours before baking.",
                     "Let the dough rise in the oven with the light on.", "Rub the roast with salt and refrigerate."):
            in_order(self, self.oven([wait, "Bake at 350°F for 20 minutes."], [wait], ["Bake at 350°F for 20 minutes."]), wait, "Preheat the oven", "Bake at")
        for wait in ("Season the pork roast.", "Brown it in an oven-safe pot."):  # these do not use the oven yet
            in_order(self, self.oven([wait, "Chill for 4 hours.", "Roast at 350°F for 1 hour."], [wait], ["Chill for 4 hours."], ["Roast at 350°F for 1 hour."]),
                     "Chill for", "Preheat the oven", "Roast at")

    def test_the_short_words_of_adhd_friendly(self):
        steps = ["Rub the roast with the salt. Put it in the fridge overnight.", "Let the roast stand at room temperature for 1 hour. Heat the oven to 325°F.", "Roast for 2 hours."]
        found = self.oven(steps, ["Rub roast with salt.", "Put roast in fridge overnight."], ["Let roast stand at room temperature 1 hour.", "Heat oven to 325°F."], ["Roast 2 hours."])
        self.assertEqual(found[3:], ["Preheat the oven to 325°F.", "Roast 2 hours."])
        in_order(self, self.oven(["Put the dough in the fridge.", "Bake at 350°F for 20 minutes."], ["Put dough in fridge."], ["Bake at 350°F for 20 minutes."]), "Put dough", "Preheat", "Bake")
        for line in ("Roast 1 hour.", "Cover and roast 1 hour.", "Season, then roast 1 hour."):
            self.assertTrue(easy._BAKES.search(easy._oven_words(line)), line)

    def test_the_next_day(self):
        found = self.oven(["Cover the bowl with a towel.", "The next day, shape the dough.", "Bake at 350°F for 20 minutes."],
                          ["Cover the bowl with a towel."], ["Shape the dough."], ["Bake at 350°F for 20 minutes."])
        in_order(self, found, "Cover", "Preheat the oven", "Bake at")

    def test_to_a_tray_and_bake_uses_the_oven(self):
        wait, last = "Chill the topping for 1 hour.", "Spread it on top and bake at 350°F for 5 minutes."
        for first in ("Transfer to a tray and bake for 10 minutes.", "Move to the tin and bake until set.", "Put in a dish to bake for 10 minutes.", "Leave until set and bake for 10 minutes.",
                      "Put in a tin to roast for 1 hour."):
            self.assertEqual(self.oven([first, wait, last], [first], [wait], [last])[0], "Preheat the oven to 350°F.", first)
        for first in ("Season the fish before baking.", "Cover until you are ready to bake.", "Get the fish ready to bake.", "Line a tin for baking.", "Set aside until baking."):
            in_order(self, self.oven([first, wait, last], [first], [wait], [last]), "Chill the topping", "Preheat the oven", "Spread")

    def test_a_wait_and_then_the_oven_in_one_action(self):
        for step, wait, bake in (("Chill the dough for 1 hour, then bake at 350°F for 20 minutes.", "Chill the dough for 1 hour.", "Bake at 350°F for 20 minutes."),
                                 ("Let the rolls rise for 1 hour and bake at 350°F for 20 minutes.", "Let the rolls rise for 1 hour.", "Bake at 350°F for 20 minutes.")):
            with FakeAI() as ai:
                ai.replies.append(answer({1: [step]}))
                found = easy.make(AiClient(ai.url, "m"), recipe([step]))
            self.assertEqual([i["text"] for i in found["items"]], [wait, "Preheat the oven to 350°F.", bake])
        for whole in ("Simmer the sauce for 1 hour, then stir in the cream.", "Rest for 5 minutes, then bake for 20 minutes.", "Chill for 1 hour, slice, then bake for 20 minutes."):
            self.assertEqual(easy._wait_and_bake(whole), [whole])

    def test_the_temperature_stays_when_the_line_can_not_be_cut(self):
        step = "Chill the dough for 1 hour, slice, then bake at 350°F for 20 minutes."
        self.assertEqual(self.oven([step], ["Preheat the oven to 350°F.", "Chill the dough for 1 hour, slice, then bake for 20 minutes."]),
                         ["Preheat the oven to 350°F only shortly before you need it.", "Chill the dough for 1 hour, slice, then bake for 20 minutes."])

    def test_a_line_that_waits_and_then_bakes_is_never_without_the_oven(self):
        soon = "Preheat the oven to 350°F only shortly before you need it."
        for step in ("Let the rolls rise for 45 minutes, then bake at 350°F for 20 minutes.", "After chilling overnight, bake at 350°F for 20 minutes.",
                     "After 1 hour in the fridge, bake at 350°F for 20 minutes.", "Chill for 1 hour, then slice, place on a sheet, and bake at 350°F for 10 minutes.",
                     "Let the dough rise for 1 hour, brush with egg, and bake at 350°F.", "Chill for 1 hour before baking at 350°F for 20 minutes.",
                     "Chill for 1 hour before placing it in the oven at 350°F for 20 minutes.", "Refrigerate them overnight before they go into the oven at 350°F.",
                     "Marinate the ribs overnight before cooking in the oven at 350°F for 3 hours.", "Let rise 1 hour before sliding into a 350°F oven.",
                     "Rest the dough for 30 minutes before you bake it at 350°F for 20 minutes.",
                     "Once the dough has doubled, bake at 350°F for 25 minutes.", "Let the roast stand for 1 hour, brush with oil, then roast at 350°F."):
            self.assertEqual(self.oven(["Mix.", step], ["Mix."], [step]), ["Mix.", soon, step])
        plain = "Preheat the oven to 350°F."
        for step in ("Give the rolls 20 minutes to bake at 350°F.", "Rest for 5 minutes, then bake at 350°F for 20 minutes.", "Rest 10 minutes before you bake it at 350°F.", "Place in the oven at 350°F for 1 hour before serving.", "Bake at 350°F for 1 hour, then chill overnight."):
            self.assertEqual(self.oven(["Mix.", step], ["Mix."], [step]), [plain, "Mix.", step])
        wait, step = "Let the dough rise until doubled.", "Once the dough has doubled, bake at 350°F for 25 minutes."  # the wait has its own line
        self.assertEqual(self.oven([wait, step], [wait], [step]), [wait, plain, step])

    def test_short_waits_and_other_words_keep_the_oven_first(self):
        for line in ("Rest the dough for 10 minutes.", "Let the dough rest, covered, for 10 minutes.", "Let the butter cool slightly.", "Sprinkle with the rest of the sugar.",
                     "Mix the flour."):
            self.assertEqual(self.oven([line, "Bake at 350°F for 20 minutes."], [line], ["Bake at 350°F for 20 minutes."])[0], "Preheat the oven to 350°F.", line)

    def test_the_recipe_itself_heats_first_and_then_waits(self):
        steps = ["Heat the oven to 350°F. Mix the dough.", "Chill the dough overnight.", "Bake for 20 minutes."]
        self.assertEqual(self.oven(steps, ["Mix the dough."], ["Chill the dough overnight."], ["Bake for 20 minutes."])[0], "Preheat the oven to 350°F.")

    def test_a_second_temperature_later_does_not_take_the_first_away(self):
        steps = ["Preheat the oven to 425°F. Slice the bread.", "Bake for 10 minutes.",
                 "Heat the oven to 450°F and bake for 5 minutes."]
        found = texts(steps, {1: ["Preheat the oven to 425°F.", "Slice the bread."], 2: ["Bake for 10 minutes."],
                              3: ["Heat the oven to 450°F.", "Bake for 5 minutes."]})
        self.assertEqual(found[0], "Preheat the oven to 425°F.")

    def test_a_dutch_oven_is_a_pot(self):
        self.assertEqual(easy.oven_temperature(recipe(["Heat the oil in a Dutch oven to 350°F."])["recipeInstructions"]),
                         ("", 0))



class TwiceTest(unittest.TestCase):
    def made(self, steps, *replies):
        with FakeAI() as ai:
            ai.replies += [answer(x) for x in replies]
            found = easy.make(AiClient(ai.url, "m"), recipe(steps))
        self.assertEqual(ai.replies, [])
        return [i["text"] for i in found["items"]], found["ownWords"]

    def make(self, steps, *replies):
        return self.made(steps, *replies)[0]

    def test_a_double_is_asked_again_and_then_the_recipe_says_it(self):
        step, good = "Whip the cream. Chop the nuts.", ["Whip the cream.", "Chop the nuts."]
        for wrong in (["Whip the cream.", *good], ["whip the CREAM", *good], [*good, "Whip the cream."]):
            self.assertEqual(self.made([step], {1: wrong}, {1: good}), (good, []))
            self.assertEqual(self.made([step], *[{1: wrong}] * 3), (good, [1]))

    def test_an_action_of_another_step_is_asked_again(self):
        steps = ["Whip the cream to stiff peaks.", "Chop the nuts and toast the coconut."]
        whip, own = "Whip the cream to stiff peaks.", ["Chop the nuts.", "Toast the coconut."]
        self.assertEqual(self.made(steps, {1: [whip], 2: [whip, *own]}, {2: own}), ([whip, *own], []))
        self.assertEqual(self.made(steps, {1: [whip], 2: [whip, *own]}, *[{2: [whip, *own]}] * 2), ([whip, *own], [2]))
        self.assertEqual(self.made(steps, {1: ["Stir."], 2: [whip, *own]}, {1: [whip]}, {2: own}), ([whip, *own], []))  # step 1 has it only later

    def test_an_action_of_another_step_beside_the_use_of_it(self):
        first, beat = ["Mix the crumbs and butter.", "Press the mixture into 6 cups."], ["Beat the cream cheese and sugar until smooth.", "Fold in the cream.", "Divide the mixture between the cups."]
        whip = "Whip the cream to stiff peaks."
        steps = ["Mix the crumbs and butter and press into 6 cups. Whip the cream to stiff peaks.", "Beat the cream cheese and sugar until smooth, fold in the cream, then divide between the cups."]
        for wrong in ([whip, *beat], [beat[0], whip, *beat[1:]]):
            self.assertEqual(self.made(steps, {1: [*first, whip], 2: wrong}, {2: beat}), ([*first, whip, *beat], []))
            found, own = self.made(steps, {1: [*first, whip], 2: wrong}, *[{2: wrong}] * 2)
            self.assertEqual((found.count(whip), own), (1, [2]))
            in_order(self, found, whip, "Beat the cream cheese and sugar until smooth", "old in the cream", "ivide between the cups")
        # one cream of the step is in no other line: the action may be meant for it
        alone = ["Whip the cream.", "Spoon the cream over the cake and dot cream on top."], [["Whip the cream."], ["Spoon the cream over the cake.", "Whip the cream.", "Dot on top."]]
        self.assertEqual(self.made(alone[0], dict(enumerate(alone[1], 1))), ([a for x in alone[1] for a in x], []))

    def test_nothing_is_taken_out_of_the_answer(self):
        salad = "Arrange the warm lentil salad on a large serving platter"
        for steps, actions in (
                (["Sear 2 minutes, then 2 minutes on the other side."], [["Sear for 2 minutes.", "Sear for 2 minutes."]]),
                (["Add 1 cup flour, mix, then the second cup of flour."], [["Add 1 cup flour.", "Add 1 cup flour."]]),
                (["Add 1 cup flour, mix, then another cup flour."], [["Add 1 cup flour.", "Mix.", "Add 1 cup flour."]]),
                (["Sear. Flip. Sear."], [["Sear the steak.", "Flip the steak.", "Sear the steak."]]),
                (["Microwave for 30 seconds, stir, then 30 seconds after that."], [["Microwave for 30 seconds.", "Stir.", "Microwave for 30 seconds."]]),
                (["Add the cheese.", f"{salad} topped with goat cheese."], [["Add the cheese."], [f"{salad}.", "Add the goat cheese."]]),
                (["Heat the oil.", "Toss the crisp green beans with garlic and ginger in a shimmering slick of sesame oil."],
                 [["Heat the oil."], ["Toss the crisp green beans with garlic and ginger.", "Heat the sesame oil."]]),
                (["Add the sugar.", "Scatter sugar over the fruit."], [["Add the sugar."], ["Add the sugar.", "Scatter over the fruit."]])):  # the step names it
            self.assertEqual(self.made(steps, dict(enumerate(actions, 1))), ([a for x in actions for a in x], []))

    def test_what_the_recipe_says_twice_stays(self):
        for steps, actions in (
                (["Knead for 5 minutes. Rest. Knead for 5 minutes."], [["Knead the dough for 5 minutes.", "Rest the dough.", "Knead the dough for 5 minutes."]]),
                (["Fold in half the cream. Add the lemon juice. Fold in the rest of the cream."], [["Fold in half the cream.", "Add the lemon juice.", "Fold in the rest of the cream."]]),
                (["Stir the soup.", "Add the peas. Stir the soup."], [["Stir the soup."], ["Add the peas.", "Stir the soup."]]),
                (["Fry the fish for 3 minutes. Turn and fry for 3 minutes."], [["Fry the fish for 3 minutes.", "Turn the fish.", "Fry the fish for 3 minutes."]]),
                (["Add the butter. Add the buttermilk."], [["Add the butter.", "Add the buttermilk."]]),
                (["Mix the flour and salt.", "Combine the flour with the eggs."], [["Mix the flour and salt."], ["Mix the flour with the eggs."]]),
                (["Season the soup.", "Serve the soup."], [["Season the soup."], ["Serve the soup."]])):
            self.assertEqual(self.make(steps, dict(enumerate(actions, 1))), [a for x in actions for a in x])
        dip = ["Dip the fish in the egg.", "Dip the fish in the crumbs."]
        self.assertEqual(easy.said_twice("Dip the fish in the egg, then in the crumbs. Repeat.", dip * 2), "")
        self.assertEqual(easy.said_twice("Dip the fish in the egg, then in the crumbs.", dip * 2), dip[0])


class PiecesTest(unittest.TestCase):
    def tidy(self, step, *actions):
        return easy.tidy_actions(step, list(actions), "en")

    def test_a_warning_in_two_parts_stays_whole(self):
        found = self.tidy(OIL, "Heat the oil in a deep pot to 350°F (175°C).", "Never leave hot oil unattended.",
                          "Do not put water on an oil fire.", "Cover the oil fire with a lid.")
        self.assertNotIn("Cover the oil fire with a lid.", found)
        self.assertIn("Do not put water on an oil fire; cover it with a lid.", " ".join(found))
        self.assertEqual(easy.step_problems(OIL, [], found), [])

    def test_other_warnings_in_two_parts(self):
        for step, actions in (
                ("Fry the fish. If the oil smokes, do not add water; turn off the heat.",
                 ["Fry the fish.", "If the oil smokes, do not add water.", "Turn off the heat."]),
                ("Bake the pie. The pan will be very hot; never touch it without a mitt.",
                 ["Bake the pie.", "The pan will be very hot.", "Never touch the pan without a mitt."]),
                ("Fill the jar. Warning: do not close the lid, only lay it on top.",
                 ["Fill the jar.", "Warning: do not close the lid.", "Lay the lid on top."])):
            found = self.tidy(step, *actions)
            self.assertIn(step.split(". ", 1)[1], " ".join(found))
            self.assertTrue(easy.step_problems(step, [], actions), step)

    def test_until_stays_with_its_time(self):
        found = self.tidy(ROAST, "Roast for 25 minutes, swapping the trays halfway through.",
                          "Until the edges are browned and the eggplant is soft.", "After which you tip them into a large bowl.")
        self.assertEqual(found, ["Roast for 25 minutes, swapping the trays halfway through, until the edges are browned "
                                 "and the eggplant is soft.", "Tip them into a large bowl."])
        self.assertEqual(easy.step_problems(ROAST, [], found), [])
        step = "Bake for about 45 minutes, until the top is golden."
        self.assertEqual(self.tidy(step, "Bake the cake for about 45 minutes.", "Bake the cake until the top is golden."),
                         ["Bake the cake for about 45 minutes, until the top is golden."])

    def test_a_sign_in_two_halves_stays_one_step(self):
        step = ("Bake for 8 to 9 minutes until the cookies just begin to turn golden at the base but remain soft in the center. "
                "Cool on the tray.")
        cut = ["Bake for 8 to 9 minutes until the cookies just begin to turn golden at the base.", "Remain soft in the center.",
               "Cool on the tray."]
        whole = [step.split(" Cool")[0], "Cool on the tray."]
        self.assertTrue(easy.step_problems(step, [], cut))
        self.assertEqual(self.tidy(step, *cut), whole)
        self.assertEqual(easy.step_problems(step, [], whole), [])
        step = "Fry until bubbles form and start to pop."
        self.assertEqual(self.tidy(step, "Fry until bubbles form.", "Start to pop."), [step])

    def test_something_to_do_after_a_sign_stays_a_step(self):
        for step, actions in (("Cook until thick and start to add the cheese. Stay near the pan.",
                               ["Cook until thick.", "Add the cheese.", "Stay near the pan."]),
                              ("Fry until golden and turn the fish.", ["Fry until golden.", "Turn the fish."])):
            self.assertEqual(self.tidy(step, *actions), actions)

    def test_a_piece_that_stands_alone_is_a_problem(self):
        for actions in (["Roast for 25 minutes, swapping the trays halfway through.",
                         "Roast the vegetables on both of the trays until the edges are browned and the eggplant is soft.",
                         "Tip them into a large bowl."],
                        ["Until the edges are browned, roast for 25 minutes, swapping the trays halfway through, until the "
                         "eggplant is soft.", "Tip them into a large bowl."]):
            self.assertTrue(easy.step_problems(ROAST, [], actions), actions)

    def test_an_amount_without_a_verb_goes_back_to_its_action(self):
        step = "Spread over one third of the ricotta, then one third of the vegetables and one quarter of the white sauce."
        cut = ["Spread over one third of the ricotta.", "One third of the vegetables.", "One quarter of the white sauce."]
        self.assertEqual(self.tidy(step, *cut), ["Spread over one third of the ricotta, one third of the vegetables, one "
                                                 "quarter of the white sauce."])
        self.assertTrue(easy.step_problems(step, [], cut))
        for alone in ("30 minutes before baking, take the ribs out.", "Half of the dough is for later.", "One at a time, add "
                      "the eggs."):
            self.assertEqual(self.tidy(alone, alone), [alone])
            self.assertEqual(easy.step_problems(alone, [], [alone]), [])

    def test_a_choice_stays_a_choice(self):
        cut = ["Cover the leftovers and keep them in the fridge for up to 3 days.", "Freeze them for up to 2 months."]
        [found] = self.tidy(KEEPS, *cut)
        self.assertIn("up to 3 days, or freeze them", found)
        self.assertEqual(easy.step_problems(KEEPS, [], [found]), [])
        self.assertTrue(easy.step_problems(KEEPS, [], cut))

    def test_internal_and_while_you_and_the_heat_must_stay(self):
        for step, actions in (("Fry until it reaches an internal temperature of 165°F.", ["Fry until it reaches 165°F."]),
                              ("Keep the pancakes warm while you cook the rest.", ["Keep the pancakes warm."]),
                              ("Crisp the potatoes over medium-high heat for 6 minutes.", ["Crisp the potatoes for 6 minutes."]),
                              ("Halfway through the rise, turn the dough.", ["Turn the dough."])):
            self.assertTrue(easy.step_problems(step, [], actions), step)

    def test_a_time_in_the_words_while_is_kept(self):
        found = self.tidy(STEW[3], "Stir the spinach into the stew.", "Cook uncovered for 3 to 4 minutes until wilted.")
        self.assertEqual(found, ["At the same time (while the rice rests for 10 minutes): stir the spinach into the stew.",
                                 "Cook uncovered for 3 to 4 minutes until wilted."])
        self.assertEqual(easy.step_problems(STEW[3], [], found), [])

    def test_meanwhile_goes_to_the_first_action(self):
        step = "Meanwhile, rinse the rice, put it in a saucepan with 2 cups water and bring to a boil."
        found = self.tidy(step, "Rinse the rice.", "Put the rice in a saucepan with 2 cups water.", "Bring to a boil.")
        self.assertEqual(found[0], "At the same time: rinse the rice.")
        self.assertFalse(found[1].startswith("At the same time"))

    def test_only_tools_that_the_steps_name(self):
        steps = ["Lay the lasagne sheets on top. Mix it in a bowl. Turn the dough onto a floured surface. "
                 "Put it on baking paper. Blend the soup."]
        self.assertEqual(easy.tools_line(["a baking sheet", "mixer", "a mixing bowl", "a floured surface", "baking paper",
                                          "a blender", "cutting board"], steps, [], "en"),
                         "Take out: a bowl, baking paper, a blender.")


class MeasuredTest(unittest.TestCase):
    """The other sizes behind an amount don't make a step longer: it is cut as without them."""
    ONE, THREE, OWN = What(), What(smaller=True, bigger=True), What(smaller=True, bigger=True, other=False)
    STEPS = ("Add 2 lb beef and stir well.", "Pour in 1.5 l water and stir.", "Add the beef, then add 4 cups flour and mix.",
             "Add 2 lb of beef and stir well.", "Melt 1 cup butter in a 9x13-inch pan and stir.",
             "Heat the oven to 350°F and grease a 9-inch pan.", "Drain 1 can (14 oz, drained) beans and rinse.",
             "Whisk 500 g flour and 1500 ml milk, then rest 30 minutes.",
             "Pour 2 cups stock over, cover and bake at 350°F for 1 hour until soft.")

    def test_a_measured_step_is_cut_like_the_same_step_without_sizes(self):
        for short in (True, False):
            for step in self.STEPS:
                plain = [measures.unmeasured(a) for a in easy_words.own_actions(step, short)]
                for what in (self.ONE, self.THREE, self.OWN):
                    text = measures.add_other(step, what)
                    with self.subTest(text=text, short=short):
                        self.assertEqual([measures.unmeasured(a) for a in easy_words.own_actions(text, short)], plain)

    def test_small_things_stay_one_step_and_the_sizes_stay_in_it(self):
        for step in ("Add 2 lb beef and stir well.", "Pour in 1.5 l water and stir."):
            for what in (self.ONE, self.THREE):
                text = measures.add_other(step, what)
                self.assertNotEqual(text, step)
                self.assertEqual(easy_words.own_actions(text, True), [text])

    def test_a_warning_stays_with_its_step_whatever_the_sizes(self):
        step = "Add about 2 lb of beef and 1.5 l water, stirring often. Do not add more than 1.5 l water!"
        for what in (None, self.ONE, self.THREE):
            text = measures.add_other(step, what) if what else step
            cut = easy_words.sentences(text)
            self.assertEqual((len(cut), easy.tidy_actions(text, cut, "en")), (2, [text]))

    def test_only_brackets_with_sizes_do_not_count(self):
        for text, words in (("Add 2 lb beef.", 4), ("Add 2 lb (905 g) beef.", 4), ("Add 2 lb (32 oz / 905 g) beef.", 4),
                            ("Bake at 350°F (175°C).", 3), ("Use a 9x13-inch (23x33 cm) pan.", 4),
                            ("Add 1 cup (packed) sugar.", 5), ("Add 2 lb (about half) beef.", 6),
                            ("Fry (5 minutes) and stir.", 5), ("Drain 1 can (14 oz, drained) beans.", 7),
                            ("Drain 1 can (14 oz / 395 g, drained) beans.", 7), ("Mix (salt / pepper) in.", 5)):
            self.assertEqual(easy_words.count(text), words, text)
        for bracket, steps in (("", 1), (" (32 oz / 905 g)", 1), (" (big pieces with a bone go in first)", 2)):
            self.assertEqual(len(easy_words.own_actions(f"Add 2 lb{bracket} beef and stir well.", True)), steps, bracket)


class WithAi(test_loop_ai.AiStageTest):
    locals().update({name: None for name in dir(test_loop_ai.AiStageTest) if name.startswith("test_")})  # not again

    def make(self, steps, per_step, style="standard", times=4, lines=(), **more):
        self.ai.replies[:] = [answer(per_step, **more)] * times
        return easy.make(AiClient(self.ai.url, "fake-model"), recipe(steps, lines), style)

    def new(self, *args, **more):
        return [i["text"] for i in self.make(*args, **more)["items"]]


class AdhdTest(WithAi):
    def test_small_things_are_one_step_and_the_wording_is_short(self):
        found = self.new(STEW, {1: ["x"], 2: ["x"], 3: ["x"], 4: ["x"]}, "adhd")
        self.assertEqual(found, [
            "Heat olive oil in large pot over medium-high heat.", "Add sausage and brown 6-8 minutes.",
            "Take out and set aside.",
            "Turn heat down to medium and cook onions 5 minutes, until soft.",
            "Add garlic and smoked paprika, then cook 1 minute more.",
            "Meanwhile: rinse rice.", "Put in saucepan with 2 1/4 cups water and 1/2 teaspoon salt.", "Bring to boil.",
            "Cover and cook on low 18 minutes. Do not lift the lid.",
            "While rice rests 10 minutes: stir spinach into stew.", "Cook uncovered 3-4 minutes, until wilted."])

    def test_it_is_much_shorter_than_the_original(self):
        found = self.new(STEW, {1: ["x"], 2: ["x"], 3: ["x"], 4: ["x"]}, "adhd")
        self.assertLess(sum(len(t.split()) for t in found), 0.8 * sum(len(t.split()) for t in STEW))

    def lines(self, steps, *said):
        return self.new(steps, {n: a for n, a in enumerate(said, 1)}, "adhd", times=1)

    def test_a_shorter_line_of_the_ai_is_used(self):
        step = "Scrape up all of the tasty brown bits that are stuck to the bottom of the pan."
        self.assertEqual(self.lines([step], ["Scrape up brown bits from bottom of pan."]),
                         ["Scrape up brown bits from bottom of pan."])

    def test_a_line_that_lost_something_is_not_used(self):
        for step, bad, kept in (
                ("Crisp the potatoes in the pan over medium-high heat for 6 minutes.", "Crisp potatoes 6 minutes.",
                 "medium-high"),
                ("Crisp the potatoes in the pan over medium-high heat for 6 minutes.", "Crisp potatoes medium-high 6 minutes.",
                 "over medium-high heat"),
                ("Mix in the baking soda and a pinch of salt.", "Mix baking soda and a pinch of salt.", "Mix in"),
                ("Open the foil very carefully at the top, because the steam is very hot.", "Open foil carefully at top.",
                 "steam"),
                ("Press the crumbs firmly into the base of the pan.", "Press crumbs into pan.", "firmly"),
                ("Fry the chicken until it reaches an internal temperature of 165°F (74°C).", "Fry chicken to 165°F (74°C).",
                 "internal"),
                ("Pour into a 9x13-inch (23x33 cm) pan with some baking paper.", "Pour into 9x13-inch pan.", "(23x33 cm)"),
                ("Cook the flour gently in the pan without letting it colour.", "Cook flour gently in pan.", "without"),
                ("Fry the onions slowly in the wide pan for about 10 minutes.", "Fry onions slowly 10 minutes.", "about")):
            self.assertIn(kept, " ".join(self.lines([step], [bad])), step)

    def test_how_soon_is_not_lost(self):
        for soon in ("right away", "at once", "straight away", "straightaway", "as soon as possible", "immediately", "promptly",
                     "without delay", "while still hot", "quickly", "just before serving"):
            step = f"Serve some of the pasta with all of the cheese on the big plates {soon}."
            with self.subTest(soon):
                self.assertIn(soon, " ".join(self.lines([step], ["Serve pasta with cheese on plates."])), soon)
        for step, bad, kept in (
                ("Take it off the heat as soon as the custard starts to get thick.", "Take off heat, custard thick.", "as soon as"),
                ("Tip the flour into the big pan of hot milk all at once.", "Tip flour into big pan hot milk at once.", "all at once"),
                ("Tip the flour into the big pan of hot milk at once.", "Tip flour into big pan hot milk all at once.", "milk at once")):
            self.assertIn(kept, " ".join(self.lines([step], [bad])), step)

    def test_how_soon_in_other_words_is_fine(self):
        for step, said in (
                ("Serve some of the pasta with all of the cheese on the big plates right away.", "Serve pasta with cheese on plates immediately."),
                ("Serve some of the pasta with all of the cheese on the big plates immediately.", "Serve pasta with cheese on plates right away."),
                ("Quickly tip all of the flour into the big pan of the hot milk.", "Tip flour into big pan hot milk fast."),
                ("Tip the flour into the big pan of the hot milk, all at once.", "Tip flour into hot milk pan all at once.")):
            self.assertEqual(self.lines([step], [said]), [said])

    def test_how_far_is_not_lost(self):
        for far in ("completely", "entirely", "fully", "thoroughly", "all the way"):
            step = f"Let the cake cool {far} on a wire rack."
            with self.subTest(far):
                self.assertIn("how far it goes got lost", " ".join(easy.step_problems(step, [], ["Let the cake cool on a wire rack."])))
                self.assertIn(far, " ".join(self.lines([step], ["Let cake cool on wire rack."])))
        for step, lost in (("Cover the pan completely with foil.", "Cover the pan with foil."), ("Cool completely. Melt the butter completely.", "Cool completely. Melt the butter."),
                           ("Den Kuchen vollständig abkühlen lassen.", "Den Kuchen abkühlen lassen.")):
            self.assertIn("how far it goes got lost", " ".join(easy.step_problems(step, [], [lost])), step)
        for step, *lost in (  # other words for it, but said of something else
                ("Thaw the chicken completely, then cook through.", "Thaw the chicken.", "Then cook through."),
                ("Cool completely, then grease the pan.", "Cool the cake.", "Grease the pan completely."),
                ("Thaw the turkey completely. Cook until heated through.", "Thaw the turkey.", "Cook until heated through."),
                ("Cook the chicken thoroughly and season well.", "Cook the chicken.", "Season well."),
                ("Cool completely, then chill the glaze.", "Cool.", "Chill the glaze until cold."),
                ("Den Teig vollständig auftauen lassen, dann den Kuchen auskühlen lassen.", "Lass den Teig auftauen.", "Lass den Kuchen auskühlen."),
                ("Das Fleisch vollständig auftauen und ganz fein schneiden.", "Lass das Fleisch auftauen.", "Schneide es ganz fein."),
                ("Melt the butter completely. Then cool the butter completely.", "Melt the butter completely.", "Then cool the butter."),
                ("Melt the chocolate completely. When the sugar is dissolved, add it.", "Melt the chocolate.", "When the sugar is dissolved, add it.")):
            self.assertIn("how far it goes got lost", " ".join(easy.step_problems(step, [], lost)), step)

    def test_how_far_in_other_words_is_fine(self):
        for step, said in (
                ("Let the cake cool completely.", "Let the cake cool all the way."), ("Let the cake cool completely.", "Let the cake cool to room temperature."),
                ("Let the cake cool completely.", "Let the cake cool until cold."), ("Cool the cake completely. Once completely cooled, frost the cake.", "Cool the cake completely. Then frost the cake."),
                ("Stir until the sugar is completely dissolved.", "Stir until the sugar is dissolved."), ("Mix the dough thoroughly.", "Mix the dough well."),
                ("Roll the dough all the way to the edge.", "Roll the dough to the edge."), ("Add the fully cooked ham.", "Add the ham."),
                ("Cool the butter completely.", "Let the butter cool until cold."), ("Cool the cream completely.", "Let the cream get cold."),
                ("Cool the cake completely, then serve it cold.", "Cool the cake until cold. Serve it cold."), ("Cool the cake completely.", "Put the cake on a rack and wait until cold."),
                ("Cool the cake completely.", "Cool the cake on a rack, until cold."), ("Thaw the chicken completely, then cook through.", "Thaw the chicken all the way. Then cook through."),
                ("Melt the butter completely.", "Heat the butter until melted."), ("Cook the pork all the way through.", "Cook the pork through."),
                ("Whisk until completely smooth.", "Whisk until no lumps are left."), ("Mix the dough thoroughly and season well.", "Mix the dough well. Season well."),
                ("Cook the chicken thoroughly and season well.", "Cook the chicken all the way. Season well."),
                ("Alles vollständig abkühlen lassen.", "Lass alles kalt werden."), ("Den Kuchen vollständig abkühlen lassen.", "Den Kuchen auskühlen lassen."),
                ("Den Kuchen vollständig abkühlen lassen.", "Den Kuchen ganz abkühlen lassen.")):
            self.assertNotIn("how far", " ".join(easy.step_problems(step, [], [said])), step)

    def test_small_talk_that_says_how_soon_stays(self):
        for talk in ("This is best right away!", "It's nicest eaten straight away!"):
            self.assertIn(talk, " ".join(easy.own_words(f"Toss the pasta with the sauce. {talk}", [], "en", True)[0]))
        self.assertEqual(easy.own_words("Toss the pasta with the sauce. This is so good!", [], "en", True)[0], ["Toss the pasta with the sauce."])

    def test_the_sign_that_it_is_done_stays_as_the_recipe_says_it(self):
        step = "Bake it in the middle of the hot oven for 25 to 30 minutes, until a toothpick comes out clean."
        [found] = self.lines([step], ["Bake 25-30 minutes, until toothpick clean."])
        self.assertTrue(found.startswith("Bake "), found)
        self.assertTrue(found.endswith("25-30 minutes, until toothpick comes out clean."), found)

    def test_the_ai_is_never_asked_twice(self):
        self.new(STEW, {1: ["Wrong."], 2: ["Wrong."], 3: ["Wrong."], 4: ["Wrong."]}, "adhd")
        self.assertEqual(len(self.ai.requests), 1)

    def test_warnings_are_not_sent_and_not_shortened(self):
        found = self.new([OIL], {1: ["Heat oil in deep pot to 350°F (175°C)."]}, "adhd", times=1)
        self.assertIn("Do not put water on an oil fire; cover it with a lid.", " ".join(found))
        self.assertNotIn("oil fire", self.ai.requests[-1]["body"]["messages"][1]["content"])

    def test_small_talk_goes_and_a_fact_in_it_stays(self):
        found = self.new(["Okay, now comes the fun part! Whisk the eggs in a bowl. It's best with 3 eggs!"], {1: ["x"]}, "adhd")
        self.assertNotIn("fun", " ".join(found))
        self.assertIn("3 eggs", " ".join(found))

    def test_prepare_has_one_line_for_each_thing_to_do(self):
        found = self.new(["Fry the zucchini, peppers and onion in a large pan."], {1: ["x"]}, "adhd", tools=["a large pan"],
                         prepare=["Minced garlic."],
                         lines=["2 zucchini, diced", "2 peppers, diced", "1 onion, chopped"])
        self.assertEqual(found[:3], ["Take out: large pan.", "Dice zucchini and peppers.", "Chop onion."])
        found = self.new(["Scatter over the feta and fry the shrimp."], {1: ["x"]}, "adhd", prepare=["Crumbled feta"],
                         lines=["100 g feta, crumbled", "1 pound shrimp, peeled and deveined"])
        self.assertEqual(found[:2], ["Crumble feta.", "Peel and devein shrimp."])

    def test_the_oven_line_is_short_too(self):
        found = self.new(["Bake at 350°F for 20 minutes."], {1: ["x"]}, "adhd")
        self.assertEqual(found, ["Preheat oven to 350°F.", "Bake at 350°F for 20 minutes."])


class OwnWordsTest(WithAi):
    STEPS = ["Mix the butter and the sugar.", "Add the flour, then bake for 12 minutes at 350°F.", "Cool the cake."]
    WRONG = {1: ["Mix the butter and the sugar."], 2: ["Add the flour.", "Bake."], 3: ["Cool the cake."]}

    def test_one_bad_step_does_not_throw_the_recipe_away(self):
        made = self.make(self.STEPS, self.WRONG)
        self.assertEqual([i["text"] for i in made["items"]][1:],
                         ["Mix the butter and the sugar.", "Add the flour.", "Bake for 12 minutes at 350°F.", "Cool the cake."])
        self.assertEqual(made["ownWords"], [2])
        self.assertEqual(len(self.ai.requests), 3)

    def test_the_card_says_it(self):
        saved = self.make(self.STEPS, self.WRONG)
        self.assertIn("Step 2 under Now keeps its own wording", easy.card(saved)["own"])
        self.assertIn("Step 2 under Now", "\n".join(easy.describe(saved)))
        self.assertEqual(easy.card({"items": []})["own"], "")  # one from before
        self.assertIn("Steps 1, 2 and 4 under Now keep their", easy.own_words_note([1, 2, 4]))

    def test_nothing_right_and_nothing_to_cut_is_no_version(self):
        with self.assertRaises(SuggestionRejected):
            self.make(["Bake for 12 minutes."], {1: ["Bake."]})

    def test_what_can_not_be_cut_safely_stays_as_it_is(self):
        step = "Stir, never whisk, for 2 minutes; the 3 eggs, if using, go in last."
        made = self.make([step, "Cool the cake."], {1: ["Whisk."], 2: ["Cool the cake."]})
        self.assertEqual(easy.step_problems(step, [], [i["text"] for i in made["items"] if i["from"] == 1]), [])


class EnglishOnlyTest(WithAi):
    GERMAN = ["Die Butter mit dem Zucker verrühren.", "Den Kuchen 40 Minuten backen."]

    def test_what_counts_as_english(self):
        for name, steps, english in (
                ("Schnitzel mit Crème fraîche", ["Pound the Schnitzel flat.", "Fry 4 minutes per side. Serve with crème "
                                                 "fraîche."], True),
                ("Tarte à la crème", ["Grill 4 minutes per side.", "Serve."], True),
                ("Cake", ["Mix flour, sugar, eggs. Bake 20 minutes."], True),
                ("Soup", ["Simmer."], True),
                ("Kuchen", ["Mehl, Zucker, Eier mischen. 20 Minuten backen."], False),
                ("Kuchen", self.GERMAN, False),
                ("Gâteau", ["Mélanger farine et sucre. Cuire 20 minutes au four."], False),
                ("Bizcocho", ["Mezclar la harina con el azúcar. Hornear 20 minutos."], False),
                ("Борщ", ["Нарезать свёклу и варить 20 минут."], False)):
            self.assertEqual(easy.language(recipe(steps, name=name)) == "en", english, (name, steps))

    def test_no_version_and_the_ai_is_not_asked(self):
        comp = self.companion(cleanup=False, easy=True)
        r = self.fake.add_recipe("Kuchen", ["1 cup butter"], steps=self.GERMAN)
        out = io.StringIO()
        self.assertEqual(commands.easy_suggest_cmd(comp.config, r["slug"], out, comp.client, comp.ai or
                                                   AiClient(self.ai.url, "fake-model")), commands.OK)
        self.assertIn("only for recipes in English for now", out.getvalue())
        self.assertEqual(self.chats(), 0)
        self.assertIn(r["id"], easy.EasyStore(self.data).turned_down())

    def test_a_new_recipe_in_another_language_is_skipped(self):
        comp = self.companion(cleanup=False, easy=True, easy_for="new")
        comp.cycle()
        self.fake.add_recipe("Kuchen", ["1 cup butter"], steps=self.GERMAN)
        for _ in range(3):
            self.later(comp, 2)
        self.assertEqual((self.chats(), self.state()["easy"], self.state()["aiWaiting"]), (0, {}, {}))


class SyncTest(WithAi):
    """A copy that is there already."""

    def pair(self, steps, copied, style="standard", lines=("1 cup butter",), title=""):
        comp = self.companion(cleanup=False, easy=True, easy_style=style, easy_for="new")
        comp.cycle()
        r = self.fake.add_recipe("Kuchen", list(lines), steps=steps)
        original = comp.client.get_recipe(r["id"])
        self.store = easy.EasyStore(self.data)
        items = [{"text": t, "from": n, "kind": k, "title": "" if at else title} for at, (t, n, k) in enumerate(copied)]
        self.store.save({"recipeId": r["id"], "slug": r["slug"], "name": r["name"], "createdAt": "", "model": "m",
                         "basedOnUpdatedAt": original["updatedAt"], "basis": easy.basis(original), "items": items,
                         "language": easy.language(original), "oldSteps": []})
        easy.apply(comp.client, SnapshotStore(self.data), self.store, original, now=self.clock)
        self.later(comp, 2)
        return comp, self.fake.recipes[r["slug"]]

    def test_a_german_copy_does_not_stop_the_syncing(self):
        comp, original = self.pair(EnglishOnlyTest.GERMAN, [("Die Butter mit dem Zucker verrühren.", 1, "action"),
                                                            ("Den Kuchen 40 Minuten backen.", 2, "action")])
        self.ai.replies += [answer({2: ["Den Kuchen backen."]})] * 3
        original["recipeInstructions"][1]["text"] = "Den Kuchen 50 Minuten backen."
        self.clock.advance(1)
        original["updatedAt"] = self.fake.now()
        self.later(comp, 2)
        [item] = easy_sync.SyncStore(self.data).waiting()
        self.assertTrue(easy_sync.describe(item))

    def test_a_line_for_several_foods_loses_only_the_one_that_went(self):
        comp, original = self.pair(["Fry the zucchini, the eggplant and the peppers."],
                                   [("Dice zucchini, eggplant and peppers.", 0, "prepare"),
                                    ("Fry zucchini, eggplant and peppers.", 1, "action")], "adhd",
                                   ("2 zucchini, diced", "1 eggplant, diced", "2 peppers, diced"))
        self.ai.replies += [answer({1: ["x"]})] * 3
        original["recipeInstructions"][0]["text"] = "Fry the zucchini and the peppers."
        del original["recipeIngredient"][1]
        self.clock.advance(1)
        original["updatedAt"] = self.fake.now()
        self.later(comp, 2)
        [item] = easy_sync.SyncStore(self.data).waiting()
        steps = [s["text"] for s in item["ways"]["to-copy"]["new"]["steps"]]
        self.assertEqual(steps, ["Dice zucchini and peppers.", "Fry zucchini and peppers."])

    def test_the_title_goes_to_the_next_line_when_the_first_one_goes(self):
        """"Get ready" is what copies from before have."""
        for title in ("Get ready", "Prepare"):
            self.setUp()
            comp, original = self.pair(["Fry the zucchini and the peppers."],
                                       [("Dice the zucchini.", 0, "prepare"), ("Slice the peppers.", 0, "prepare"),
                                        ("Fry the zucchini and the peppers.", 1, "action")],
                                       lines=("2 zucchini, diced", "2 peppers, sliced"), title=title)
            self.ai.replies += [answer({1: ["Fry the peppers."]})] * 3
            original["recipeInstructions"][0]["text"] = "Fry the peppers."
            del original["recipeIngredient"][0]
            self.clock.advance(1)
            original["updatedAt"] = self.fake.now()
            self.later(comp, 2)
            [item] = easy_sync.SyncStore(self.data).waiting()
            steps = [(s["title"], s["text"]) for s in item["ways"]["to-copy"]["new"]["steps"]]
            self.assertEqual(steps, [(title, "Slice the peppers."), ("", "Fry the peppers.")])
            self.doCleanups()


class PageTest(WebTest):
    def setUp(self):
        super().setUp()
        self.ai = FakeAI().__enter__()
        self.addCleanup(self.ai.__exit__)

    start = test_easy.EasyPageTest.start
    finished = test_easy.EasyPageTest.finished

    def add(self, name, steps):
        return self.fake.add_recipe(name, ["1 cup butter"], steps=steps)

    def test_a_german_recipe_is_refused_plainly_and_skipped_quietly(self):
        b = self.start()
        self.assertIn("Only for recipes in English for now", b.get("/easy").text)
        r = self.add("Kuchen", EnglishOnlyTest.GERMAN)
        b.post("/easy", {"do": "make", "id": r["id"], "name": r["name"]})
        self.assertIn("Kuchen is not in English", self.finished(b))
        self.add("Apfelkuchen", EnglishOnlyTest.GERMAN)
        self.add("Butter Cake", test_loop_ai.STEPS)
        self.ai.replies.append(answer(test_easy.GOOD_EASY))
        b.post("/easy", {"do": "older"}, page="/easy?count=1")
        page = self.finished(b)
        self.assertIn("1 version waits for your OK.", page)
        self.assertNotIn("Apfelkuchen", page)
        self.assertIn("Every recipe has an easy version", b.get("/easy?count=1").text)

    def test_the_waiting_page_says_which_step_was_kept(self):
        b = self.start()
        r = self.add("Butter Cake", test_loop_ai.STEPS)
        wrong = {**test_easy.GOOD_EASY, 2: ["Add the flour.", "Bake."]}
        self.ai.replies += [answer(wrong), answer({2: wrong[2]}), answer({2: wrong[2]})]
        b.post("/easy", {"do": "make", "id": r["id"], "name": r["name"]})
        self.finished(b)
        self.assertIn("Step 2 under Now keeps its own wording", b.get("/waiting").text)


if __name__ == "__main__":
    unittest.main()
