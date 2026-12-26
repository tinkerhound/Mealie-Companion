"""Where an easy copy says that you can sit down or stop: only where every word of the step is understood (easy_waits.py)."""

import unittest
from unittest import mock

from companion import easy_notes

SIT, STOP = "You can sit down for about ", "You can stop here and go on later"


def setUpModule():
    """The rules for "You can sit down" are kept and tested, although nobody is shown that line now (easy_notes.OFFER_SIT)."""
    patch = mock.patch.object(easy_notes, "OFFER_SIT", True)
    patch.start()
    unittest.addModuleCleanup(patch.stop)


def line(steps, at=0):
    return easy_notes.break_at([{"text": s, "from": n} for n, s in enumerate(steps, 1)], at, steps)


class AsItIsShownTest(unittest.TestCase):
    """Without the switch that the other tests turn on."""

    def setUp(self):
        patch = mock.patch.object(easy_notes, "OFFER_SIT", False)
        patch.start()
        self.addCleanup(patch.stop)

    def test_nobody_reads_that_they_can_sit_down(self):
        for steps in (["Bake for 45 minutes."], ["Chill for 30 minutes."], ["Roast for 5 hours."], ["Mix the dough.", "Let the dough rise for 1 hour."],
                      ["Bring the water to a boil.", "Add the potatoes to the water.", "Chill the dough for 1 hour."], ["Add the chicken to the hot coconut oil.", "Bake for 40 minutes."]):
            self.assertEqual([line(steps, n) for n in range(len(steps))], [""] * len(steps), steps)

    def test_stop_here_stays(self):
        for text in ("Refrigerate overnight.", "The dough can be made a day ahead.", "Cover and chill for 4 hours or overnight."):
            self.assertEqual(line([text]), STOP, text)

    def test_a_step_that_never_had_a_line_is_not_one_that_a_person_took_off(self):
        self.assertFalse(easy_notes._has_a_line("Bake for 45 minutes."))
        self.assertTrue(easy_notes._has_a_line("Refrigerate overnight."))


class OneStepTest(unittest.TestCase):
    def nothing(self, *texts):
        for text in texts:
            self.assertEqual(line([text]), "", text)

    def test_the_plain_ones_have_a_line(self):
        for text, time in (("Bake in the preheated oven for one hour.", "1 hour"), ("Allow to cool in the tin for 15 minutes before turning out.", "15 minutes"),
                           ("Pop the tray in the freezer for an hour.", "1 hour"), ("Bake at 180°C/160°C fan/gas 4 for 40 minutes.", "40 minutes"),
                           ("Cover the bowl with a damp tea towel and leave to prove for 1 hour.", "1 hour"), ("Bake until a skewer comes out clean, 55 to 65 minutes.", "55 minutes"),
                           ("Transfer the pan to the oven and bake for 18 to 20 minutes.", "18 minutes"), ("Set the dough aside for 25 minutes.", "25 minutes"),
                           ("Let it cool in the tin for 10 minutes, then turn out onto a rack.", "10 minutes"), ("Roast for 5 hours.", "5 hours"),
                           ("Bake for 1 hour, or until the custard is just set.", "1 hour"), ("Bake for 30 minutes. Do not open the oven door.", "30 minutes")):
            self.assertEqual(line([text]), SIT + time, text)
        for text in ("Let the flavours develop in the fridge overnight.", "Make ahead: cover and chill for up to 24 hours.", "Soak the chickpeas in plenty of cold water overnight.",
                     "Can be made up to 2 days ahead. Refrigerate until needed.", "This can be prepared the day before and kept in the fridge.",
                     "Let the dough rise in the fridge overnight.", "Mix the crumble topping. It can be prepared the day before."):
            self.assertEqual(line([text]), STOP, text)

    def test_a_word_that_is_left_over_is_work(self):
        self.nothing("Roast 1 hour, spooning the pan juices over the bird a few times.", "Bake for 1 hour. Spoon the juices over the meat a few times.",
                     "Roast for 2 hours, pouring over a splash of stock whenever the pan looks dry.", "Bake for 20 minutes. Lower the oven to 325°F and continue baking.",
                     "Bake for 30 minutes. Do not let the top burn.", "Bake for 30 minutes. Don't let it catch.", "Let rise for 2 hours. Punch it down as needed.",
                     "Leave to prove for 1 hour, knocking it back when it has doubled.", "Let the caramel stand for 10 minutes, swirling the pan gently.",
                     "Bake for 45 minutes, pricking any bubbles that appear.", "Soak for 1 hour, changing the water a few times.", "Bake for 40 minutes, swapping the shelves.",
                     "Bake for 25 minutes, one tray at a time.", "Bake for 30 minutes until golden and turn.", "Rest the dough between folds for 30 minutes.",
                     "Bake for 35 minutes. Tent with foil when dark.", "Bake at 350°F for 20 minutes, 400°F for 10.")

    def test_nothing_that_may_stand_on_the_stove(self):
        self.nothing("Leave on the hob for 30 minutes.", "Leave the pan on the burner for 15 minutes to reduce.", "Leave the stock on the hob overnight.",
                     "Leave the pot on the hob for 5 hours.", "Leave the pot on the burner overnight.", "Leave the pan on the flame for 4 hours.", "Leave the pork in the smoker overnight.",
                     "Leave the brisket on the barbecue overnight.", "Let the ribs sit on the grill overnight.", "Leave the beans on a low light for 6 hours.",
                     "Leave the sauce for 30 minutes.", "Leave the ham in a warm oven overnight.", "Let the stew cool overnight.", "Leave in the oven overnight.")

    def test_made_ahead_only_where_nothing_is_cooked(self):
        self.nothing("Bake the meringues for 1 hour. They can be made 2 days ahead.", "Bake for 40 minutes; the cake can be baked a day ahead.",
                     "Roast the beef for 2 hours; it can be cooked a day in advance.", "Fry the cutlets; the sauce can be made 2 days ahead.",
                     "Whisk the eggs into the pan over the heat. The sauce can be made ahead.", "Grill the chicken until done; the marinade can be made a day ahead.",
                     "Toast the nuts. This can be done a day ahead.", "The dough can't be made a day ahead.")
        meringues = ["Bake the meringues for 1 hour. They can be made 2 days ahead."]  # in one step of the recipe, and two of the copy
        self.assertEqual(easy_notes.break_at([{"text": "Bake the meringues for 1 hour.", "from": 1}, {"text": "The meringues can be made 2 days ahead.", "from": 1}], 1, meringues), "")


    def test_the_ordinary_ones(self):
        for text, time in (("Bake the sheet pan for 30 minutes.", "30 minutes"), ("Braise in the oven for 3 hours.", "3 hours"), ("Slow roast the tomatoes for 3 hours.", "3 hours"),
                           ("Brine the chicken for 2 hours.", "2 hours"), ("Press the tofu for 30 minutes.", "30 minutes"), ("Salt the cucumbers and leave for 30 minutes.", "30 minutes"),
                           ("Add the chicken, cover and marinate in the fridge for 2 hours.", "2 hours")):
            self.assertEqual(line([text]), SIT + time, text)
        self.assertEqual(line(["Cure the salmon in the fridge for 24 hours."]), STOP)
        self.nothing("Braise for 3 hours.", "Cure the salmon for 24 hours.", "Infuse the milk for 30 minutes.")

    def test_raw_food_only_where_the_recipe_says_the_fridge(self):
        self.nothing("Marinate the beef at room temperature for 4 hours.", "Marinate the chicken at room temperature for 5 hours.", "Soak the raw fish in the marinade at room temperature for 6 hours.",
                     "Marinate the eggs at room temperature overnight.", "Let the pork marinate at room temperature overnight.", "Marinate the chicken on the counter for 4 hours.",
                     "Marinate the beef for 5 hours.", "Marinate the tofu overnight.", "Soak the bread in the milk overnight.", "Brine the pork overnight.", "Leave the batter to stand overnight.",
                     "The burgers can be made a day ahead.", "The kebabs can be assembled a day ahead.", "Shape the meatballs. They can be prepared a day in advance.",
                     "Marinate the chicken for 3 hours.", "Marinate the pork on the counter for 3 hours.", "Let the chicken stand at room temperature for 3 hours.")  # nor a "sit down" for so long
        for text in ("Marinate the beef in the fridge for 5 hours.", "Marinate the chicken overnight in the fridge.", "Refrigerate the fish for 4 hours.", "The burgers can be made a day ahead and kept in the fridge.",
                     "Let the dough rise overnight.", "Soak the beans overnight."):
            self.assertEqual(line([text]), STOP, text)
        self.assertEqual(line(["Mix the flour and the eggs.", "Let the dough rise overnight."], 1), "")
        self.assertEqual(line(["Mix the flour and the eggs.", "Let the dough rise in the fridge overnight."], 1), STOP)
        copied = [{"text": "Marinate the beef in the fridge for 5 hours.", "from": 1}]
        self.assertEqual(easy_notes.break_at(copied, 0, ["Marinate the beef for 5 hours."]), "")  # only the copy says so


class LaterStepTest(unittest.TestCase):
    def test_not_over_because_something_else_begins(self):
        bake, roast, chill, rise = "Bake for 45 minutes.", "Roast the chicken for 1 hour.", "Chill for 1 hour.", "Let the dough rise for 1 hour."
        for steps in ([bake, "Make the icing.", "Turn the cake at 25 minutes."], [bake, "Make the icing.", "The cake wants turning at 25 minutes."], [bake, "Make the glaze.", "Brush it on at 25 minutes."],
                      [bake, "Make the glaze.", "Spoon it over the ham at the 30-minute mark."], [bake, "Make the icing.", "Cover loosely with foil at 25 minutes."], [bake, "Make a salad.", "Add the potatoes to the tin now."],
                      [bake, "Slice the onions.", "Add them to the tin."], [bake, "Remove foil, add the cheese, and carry on baking."], [bake, "Boil the kettle.", "Top up the water bath if it runs low."],
                      [bake, "Make a salad.", "Set the table.", "The crumbs go over at the 30-minute point."], [bake, "Halve the heat once it has risen."], [bake, "Turn the oven off 10 minutes early."],
                      [bake, "Dust with sugar at minute 20 and put straight back."], [bake, "Grate the cheese. Over it goes at 45."], [bake, "Cook the rice.", "Loosen the foil once the rice is done."],
                      [bake, "Slice the bread.", "Lay it on top to toast for the end of the bake."], [bake, "Serve the starter.", "Turn the tin round."], [bake, "Slice open the top."], [bake, "Transfer to the lower shelf."],
                      [roast, "Trim the beans.", "Zest the lemon.", "At 40 minutes scatter the olives over the chicken."], [roast, "Boil the potatoes.", "Tip the potatoes into the roasting tin."],
                      [chill, "Make the sauce.", "When the jelly is half set, add the fruit."], [chill, "Take it out and stir it."], [chill, "Whip the mousse."], [chill, "Rinse the bowl.", "Beat the mixture."], [chill, "Form a well and pour in the coulis."],
                      [rise, "Make the filling.", "At the 30 minute point, turn the dough out and fold it."], [rise, "Stretch the dough and fold it over."], [rise, "Punch it down."],
                      ["Freeze for 2 hours.", "Melt the chocolate.", "Before it is fully firm, push in the sticks."], ["Freeze for 3 hours.", "Blend it and freeze again."],
                      ["Marinate the pork for 2 hours.", "Mix the slaw.", "Then turn the pork so both sides soak."], [bake, "Remove from the oven.", "Tip: turn the tray halfway."]):
            self.assertEqual(line(steps), "", steps)
            items = [{"text": s, "from": min(n, 1)} for n, s in enumerate(steps, 1)]  # only the copy says it
            self.assertEqual(easy_notes.break_at(items, 0, steps[:1]), "", steps)

    def test_what_is_understood_until_it_is_over(self):
        for steps in (["Bake for 45 minutes.", "Make the icing.", "Set the table.", "Remove from the oven.", "Turn the oven off."], ["Bake for 45 minutes.", "Peel and slice the apples.", "Serve with cream."],
                      ["Bake for 45 minutes.", "Let stand for 10 minutes before slicing.", "Brush with syrup."], ["Bake for 45 minutes.", "Scatter with parsley and serve."],
                      ["Let the dough rise for 1 hour.", "Brush with egg and bake until golden."], ["Let the dough rise for 1 hour.", "Heat the oven to 400°F.", "Bake for 30 minutes."],
                      ["Chill for 1 hour.", "Roll out the pastry and line the tin."], ["Marinate the chicken for 2 hours.", "Light the barbecue.", "Grill the chicken for 6 minutes per side."]):
            self.assertTrue(line(steps).startswith(SIT), steps)

    def test_something_hot_from_before(self):
        dough = "Chill the dough for 30 minutes."
        for before in (["Leave the sauce to simmer for an hour."], ["Keep the stock bubbling gently."], ["Set the onions over a low flame to caramelise."], ["Put the jam on to boil."], ["Start the ragu and let it blip away."],
                       ["Get the beans going on the back burner."], ["Put the rice on."], ["Lower the chips into the hot oil."], ["Leave the pan on low."], ["Slide the peppers under the grill."], ["Set the syrup to reduce."],
                       ["Leave the soup to simmer for an hour.", "Make the dumpling mix."], ["Turn the gas down under the dal and let it be.", "Mix the raita."], ["Have the oil heating.", "Line a tray."],
                       ["Leave the milk warming.", "Zest the oranges."], ["Sear the meat.", "Leave it on a low simmer."], ["Leave the caramel cooking.", "Butter the tin."], ["Start the risotto."], ["Keep the soup hot."],
                       ["Simmer the sauce.", "Tip the flour into a bowl."], ["Boil the potatoes.", "Drain the tuna."], ["Simmer the chicken and the stock for an hour.", "Lift out the chicken."], ["Steam the greens.", "Mix the dressing and set aside."],
                       ["Soften the onions in the butter."], ["Temper the chocolate over the water."], ["Crisp the pancetta.", "Whisk the eggs."], ["Pop the corn."], ["Set the bacon sizzling."],  # no word of heat, but nothing that says it is cold
                       ["Stir the polenta constantly."], ["Add the onions and soften."]):
            self.assertEqual(line([*before, dough], len(before)), "", before)
            items = [{"text": s, "from": 1} for s in [*before, dough]]
            self.assertEqual(easy_notes.break_at(items, len(before), [dough]), "", before)  # only the copy says it
            self.assertEqual(easy_notes.break_at([{"text": dough, "from": len(before) + 1}], 0, [*before, dough]), "", before)  # only the original
        self.assertEqual(line(["Leave the sauce to simmer for an hour. Chill the dough for 30 minutes."]), "")

    def test_what_was_hot_counts_also_when_it_is_done(self):
        for before in (["Boil the eggs for 7 minutes, then drain and peel."], ["Fry the onions until soft and set aside."], ["Warm the cream, take off the heat and stir in the gelatine."], ["Take the pan off the heat."],
                       ["Brown the meat.", "Add the stock.", "Pour into a dish."], ["Cook the quinoa for 15 minutes and drain it.", "Chop the peppers."], ["Simmer the plums for 20 minutes."], ["Grill the peppers.", "Peel them.", "Slice the bread.", "Set the table."]):
            for wait in ("Bake the tart for 40 minutes.", "Let cool for 30 minutes.", "Chill in the fridge overnight.", "Mix the topping. It can be prepared the day before."):
                self.assertEqual(line([*before, wait], len(before)), "", before)

    def test_the_oven_and_cold_work_are_fine(self):
        for before in (["Heat the oven to 350°F."], ["Stir the melted butter into the crumbs."], ["Pour the batter into the pan."], ["Bake the crust for 15 minutes.", "Spread the filling over the crust."],
                       ["Melt the butter in the microwave."], ["Slide the tray into the hot oven."]):
            self.assertEqual(line([*before, "Bake the tart for 40 minutes."], len(before)), SIT + "40 minutes", before)

    def test_a_later_step_that_goes_back_into_the_wait(self):
        for steps in (["Roast for 1 hour.", "Baste every 20 minutes."], ["Roast for 1 hour.", "Halfway through, turn the chicken."],
                      ["Roast for 1 hour.", "After 30 minutes, add the potatoes."], ["Bake for 40 minutes.", "After 20 minutes, rotate the pan."],
                      ["Bake for 50 minutes.", "Rotate the tin after 25 minutes."], ["Bake for 30 minutes.", "During the last 10 minutes, brush with glaze."],
                      ["Bake for 30 minutes.", "For the last 10 minutes, remove the foil."], ["Chill the granita for 2 hours.", "Scrape with a fork every half hour."],
                      ["Let the dough rise for 2 hours.", "Fold it twice during this time."], ["Bake for 45 minutes.", "Halfway through the baking time, cover loosely with foil."],
                      ["Roast for 1 hour.", "Spoon the fat over the potatoes."], ["Freeze for 4 hours.", "Beat with a fork at hourly intervals."],
                      ["Bake for 45 minutes.", "20 minutes in, scatter over the cheese."], ["Bake for 45 minutes.", "Add the nuts when half done."],
                      ["Bake for 45 minutes.", "Mix the icing.", "Take the foil off with 10 minutes to go."], ["Marinate for 5 hours.", "Give the bag a turn when you pass."],
                      ["Roast for 1 hour.", "The potatoes will be pale.", "Mix the salad. Meanwhile, turn the potatoes."]):
            self.assertEqual(line(steps), "", steps)

    def test_something_new_is_no_reason(self):
        for steps in (["Bake for 45 minutes.", "Remove from the oven and brush with the syrup."], ["Marinate the beef for 1 hour.", "Heat a grill pan and cook the beef for 3 minutes per side, turning once."],
                      ["Chill for 1 hour.", "Once chilled, roll out the pastry."], ["Bake for 45 minutes.", "Turn out onto a rack.", "While the cake is still warm, brush with syrup."],
                      ["Let the dough rise for 1 hour.", "Punch down the dough and shape into rolls."]):
            self.assertTrue(line(steps).startswith(SIT), steps)

    def test_something_else_that_goes_on(self):
        self.assertEqual(line(["Put the rice on to simmer.", "Meanwhile, chop the herbs.", "Chill the salad for 20 minutes."], 2), "")


if __name__ == "__main__":
    unittest.main()
