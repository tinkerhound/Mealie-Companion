"""Where an easy copy says that you can sit down or stop: only where every word of the step is understood (easy_waits.py)."""

import unittest

from companion import easy_notes

SIT, STOP = "You can sit down for about ", "You can stop here and go on later"


def line(steps, at=0):
    return easy_notes.break_at([{"text": s, "from": n} for n, s in enumerate(steps, 1)], at, steps)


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


class LaterStepTest(unittest.TestCase):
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
