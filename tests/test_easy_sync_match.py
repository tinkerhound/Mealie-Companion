"""Easy to follow sync: which step is which. A step about something else is another step, and a card that is gone leaves no difference."""

import re
import unittest
from unittest import mock

from companion import easy_sync
from companion.easy_values import other_thing, things
from tests.test_easy_sync_places import PlacesTest, step

TURN = "Turn the pan around."


def cut(text):
    return re.split(r"(?<=\.)\s+", text)


def made(_, original, numbers, style):
    """The AI: each sentence of the step is one of the copy."""
    return {n: [{"text": t, "from": n, "kind": "action", "title": ""} for t in cut(original["recipeInstructions"][n - 1]["text"])] for n in numbers}, [], "m"


class MatchTest(PlacesTest):
    def setUp(self):
        super().setUp()
        patch = mock.patch.object(easy_sync, "_new_items", made)
        patch.start()
        self.addCleanup(patch.stop)

    def pair_from(self, ours, auto=False, theirs=None):
        return self.pair_of(ours, theirs or [(t, n) for n, text in enumerate(ours, 1) for t in cut(text)], auto)

    def put(self, recipe, texts):
        recipe["recipeInstructions"] = [step(t, n) for n, t in enumerate(texts)]
        self.saved(recipe)

    def answer(self, comp, auto=False):
        """Look, and in ask mode say yes to all that can be written."""
        self.look(comp)
        while not auto and (ready := [x for x in self.queue.waiting() if easy_sync.ready_ways(x)]):
            self.yes(comp, ready[0], way=easy_sync.ready_ways(ready[0])[0])
            self.look(comp)

    def each(self, *cases):
        for auto in (False, True):
            for case in cases:
                self.setUp()
                yield auto, case
                self.doCleanups()

    # --- a step that differs only in its numbers is not there already -------------------------------

    def test_a_new_step_with_other_numbers_arrives(self):
        fry = "Fry for 2 minutes on each side."
        for auto, (ours, more) in self.each((["Bake for 10 minutes.", TURN], "Bake for 25 minutes."), (["Bake for 10 minutes.", TURN], "Bake for 10 minutes."),
                                            ([f"{fry} {TURN}"], fry.replace("2", "5"))):
            comp = self.pair_from(ours, auto)
            self.put(self.original(), [*ours, more])
            self.answer(comp, auto)
            self.assertEqual(self.texts(self.copied()), [t for text in [*ours, more] for t in cut(text)])
            self.quiet(comp)

    def test_an_amount_changed_after_the_step_was_cut_in_two(self):
        roast, pour = "Roast the carrots at 400°F for 30 minutes.", "Pour 3 cups stock into the pan."
        for auto, _ in self.each(""):
            comp = self.pair_from([f"{roast} {pour}"], auto)
            self.put(self.original(), [roast, pour])
            self.look(comp)
            self.put(self.original(), [roast, pour.replace("3", "2")])
            self.answer(comp, auto)
            self.assertEqual(self.texts(self.copied()), [roast, pour.replace("3", "2")])
            self.quiet(comp)

    def test_the_copys_own_step_with_another_number_is_not_the_new_one(self):
        ours = ["Bake for 10 minutes.", TURN]
        for auto, _ in self.each(""):
            comp = self.pair_from(ours, auto)
            self.put(self.copied(), [*ours, "Bake for 30 minutes."])
            self.put(self.original(), [*ours, "Bake for 25 minutes."])
            self.look(comp)
            self.assertEqual(self.texts(self.copied()), [*ours, "Bake for 30 minutes."])
            self.assertTrue(self.queue.waiting())
            self.assertFalse(any(easy_sync.ready_ways(x) for x in self.queue.waiting()))

    # --- a step about something else is another step ------------------------------------------------

    def test_a_new_step_is_not_taken_for_the_one_that_got_a_sentence_more(self):
        whisk, crust, filling = "Whisk the eggs and cream in a bowl.", "Bake the crust at 350°F for 20 minutes.", "Bake the filling at 325°F for 10 minutes."
        now = [filling, whisk, crust + " Let it cool completely on a wire rack before filling."]
        for auto, side in self.each("original", "copy"):
            comp = self.pair_from([whisk, crust], auto)
            self.put(self.original() if side == "original" else self.copied(), now)
            if side == "copy":
                self.by_hand(comp)
                continue
            self.answer(comp, auto)
            self.assertEqual(self.texts(self.copied()), [filling, whisk, crust])

    def test_a_step_replaced_by_one_about_another_food(self):
        rice, lentils = "Boil the rice for 5 minutes.", "Pour 2 cups water over the lentils."
        for old, new in (("Roast the carrots at 425°F for 20 minutes.", "Roast the potatoes at 400°F for 20 minutes."),
                         ("Chill the dough for 30 minutes.", "Chill the sauce for 10 minutes."), ("Stir 2 cups stock into the pan.", "Stir 3 cups cream into the pan.")):
            for auto, (side, now) in self.each(*((side, now) for side in ("original", "copy") for now in ([rice, new, lentils], [new, rice, lentils], [rice, lentils, new]))):
                comp = self.pair_from([rice, old, lentils], auto)
                self.put(self.original() if side == "original" else self.copied(), now)
                if side == "copy":
                    self.by_hand(comp)
                    continue
                self.look(comp)
                self.assertEqual(self.texts(self.copied()), [rice, old, lentils])  # auto is not sure enough either
                self.answer(comp)
                self.assertEqual(self.texts(self.copied()), now)

    def test_another_food_in_one_sentence_of_a_step_is_a_change(self):
        for auto, (side, ours) in self.each(*((side, ours) for side in ("original", "copy") for ours in (
                "Stew the plums at 375°F for 10 minutes. Steam the beets for 5 minutes. Fry the turnip for 5 minutes.",
                "Proof the dough for 30 minutes, then rest it 20 minutes. Fry the turnip for 20 minutes."))):
            comp = self.pair_from([ours], auto, [(ours, 1)])
            self.set_step(self.original() if side == "original" else self.copied(), 0, ours.replace("turnip", "figs"))
            self.look(comp)
            self.assertEqual(len(self.queue.waiting()), 1)

    def test_two_steps_that_fit_as_well_are_by_hand(self):
        for auto, side in self.each("original", "copy"):
            comp = self.pair_from([TURN, "Bake for 20 minutes."], auto)
            self.put(self.original() if side == "original" else self.copied(), [TURN, "Bake for 10 minutes.", "Bake for 15 minutes."])
            self.by_hand(comp, "not certain" if side == "original" else "")

    def test_a_reworded_step_with_another_number_gets_its_normal_card(self):
        for old, new in (("Bake the crust at 350°F for 20 minutes.", "Roast the crust at 350°F for 25 minutes."),
                         ("Bake the cake at 350°F for 40 minutes.", "Put the cake in the middle of the oven and bake at 350°F for 45 minutes."),
                         ("Fry the chicken for 8 minutes on each side.", "Sear the chicken breasts for 6 minutes per side."),
                         ("Boil the potatoes for 15 minutes.", "Boil the potatoes for 18 minutes. Drain them well and set them aside in a bowl."),
                         ("Den Teig 30 Minuten ruhen lassen.", "Teig zugedeckt 45 Minuten ruhen lassen.")):
            for _, side in self.each("original", "copy"):
                comp = self.pair_from([TURN, old], False, [(TURN, 1), (old, 2)])
                self.set_step(self.original() if side == "original" else self.copied(), 1, new)
                self.answer(comp)
                self.assertEqual(self.queue.waiting(), [])
                self.assertEqual(*([easy_sync.step_facts(r["recipeInstructions"][1])["times"][0][0] for r in (self.original(), self.copied())]))

    def test_auto_asks_when_a_step_names_more_or_less_now(self):
        """The pie and its crust: the same step in other words, or another one? Only a person knows."""
        for auto, side in self.each("original", "copy"):
            comp = self.pair_from([TURN, "Bake the pie for 40 minutes."], auto)
            self.set_step(self.original() if side == "original" else self.copied(), 1, "Bake the pie crust for 10 minutes.")
            [item] = [self.look(comp)]
            self.assertEqual(self.texts(self.copied() if side == "original" else self.original())[1], "Bake the pie for 40 minutes.")
            self.assertIn("something else", easy_sync.card(item)["doubts"][0] if not auto else item["why"])

    def test_a_name_that_only_one_of_the_two_uses_stops_nothing(self):
        """The copy says granola or cookies, where the original only says "bake": its foods belong to the words before that."""
        for ours, theirs in (("Combine the oats, honey and nuts and bake for 20 minutes, stirring once.", ["Mix the oats, honey and nuts.", "Bake the granola for 20 minutes."]),
                             ("Roll the dough into balls, place on a sheet and bake for 20 minutes.", ["Roll the dough into balls.", "Bake the cookies for 20 minutes."])):
            for auto, side in self.each("original", "copy"):
                comp = self.pair_from([ours], auto, [(t, 1) for t in theirs])
                recipe, n = (self.original(), 0) if side == "original" else (self.copied(), 1)
                self.set_step(recipe, n, self.texts(recipe)[n].replace("20", "25"))
                self.answer(comp, auto)
                self.assertIn("25 minutes", self.texts(self.original())[0])
                self.assertIn("25 minutes", self.texts(self.copied())[1])
                self.quiet(comp)

    def test_a_step_that_another_one_says_now_is_not_changed(self):
        """The baking was joined with the resting, and a new step looks like it: its 30 minutes are not the baking's."""
        ours = ["Bake for 15 minutes, stirring often.", "Rest for 2 minutes on each side."]
        for auto, side in self.each("original", "copy"):
            comp = self.pair_from(ours, auto)
            here, there = (self.original(), self.copied) if side == "original" else (self.copied(), self.original)
            self.set_step(here, 0, " ".join(ours))
            self.set_step(here, 1, "Grill for 30 minutes, stirring often.")
            self.answer(comp, auto)
            self.assertIn("Bake for 15 minutes", " ".join(self.texts(there())))
            self.assertTrue(self.queue.waiting() or "Grill for 30 minutes" in " ".join(self.texts(there())))

    def test_moved_in_both_is_not_settled_by_a_yes_that_leaves_the_order(self):
        rest, bake, cook = "Rest for 15 minutes on each side.", "Bake for 2 minutes, stirring often.", "Cook for 30 minutes."
        for auto, now in self.each(cook, cook.replace("Cook", "Simmer")):
            comp = self.pair_from([rest, f"{bake} {cook}"], auto, [(rest, 1), (bake, 2), (cook, 2)])
            self.put(self.copied(), [cook, rest, bake])
            self.put(self.original(), [f"{bake} {now}", rest])
            self.answer(comp, auto)
            texts = self.texts(self.copied())
            self.assertTrue(self.queue.waiting() or [x for x in texts if x in (bake, cook, now)][0] == bake, texts)

    def test_what_a_step_is_about(self):
        for text, about in (("Bake the apple pie crust in a deep pan at 350°F.", [("apple", "pie", "crust")]), ("Now caramelize the onions until golden.", [("onion",)]),
                            ("Add salt, pepper and 2 cups flour.", [("salt",), ("pepper",), ("flour",)]), ("Bake for the first 10 minutes on the top rack.", []),
                            ("Die Zwiebeln 5 Minuten in der Pfanne anbraten.", [("zwiebeln",)])):
            self.assertEqual(things(text), about, text)
        for one, two, other in (("Bake the pie crust.", "Bake the pie filling.", True), ("Simmer the red sauce.", "Simmer the white sauce.", True),
                                ("Bake the first batch.", "Bake the second batch.", True), ("Pour water over the corn.", "Pour water over the peas.", True),
                                ("Fry the onion.", "Fry the red onions.", False), ("Bake it.", "Bake the crust.", False),
                                ("Fry the leek, onion and garlic.", "Fry the fennel, onion and garlic.", False)):
            self.assertEqual(other_thing(one, two), other, (one, two))

    # --- after a yes the two say the same -----------------------------------------------------------

    def test_joined_here_and_cut_there(self):
        pour, cook, sweat, shred = "Pour 2 cups water over the sauce.", "Cook the lentils at 350°F for 20 minutes.", "Sweat the mushrooms at 350°F for 20 minutes.", "Shred the cabbage at 350°F for 40 minutes."
        for last in (sweat, f"{sweat} {shred}"):
            with self.subTest(last):
                self.setUp()
                comp = self.pair_from([f"{pour} {cook}", last], False, [(f"{pour} {cook}", 1), (last, 2)])
                self.put(self.original(), [f"{pour.replace('2', '3')} {cook} {last}"])
                self.put(self.copied(), [pour, cook, last])
                self.answer(comp)
                self.assertEqual(" ".join(self.texts(self.copied())), self.texts(self.original())[0])  # the 3 cups, and each in its place
                self.quiet(comp)
                self.doCleanups()

    def test_a_difference_that_would_stay_is_by_hand(self):
        pour = "Pour 2 cups water over the sauce."
        comp = self.pair_from([pour, TURN])
        self.put(self.original(), [pour, TURN, "Bake the squash for 5 minutes."])
        plan = {"nothing": True, "link": {}, "touched": {"steps": {}, "lines": []}}
        with mock.patch.object(easy_sync, "plan_to_copy", return_value=plan):
            self.by_hand(comp, "Bake the squash for 5 minutes")

    def test_a_change_of_the_other_side_is_not_dropped(self):
        squash, sauce = "Bake the squash at 450°F for 20 minutes.", "Reduce the sauce at 350°F for 40 minutes."
        comp = self.pair_from([f"{squash} {sauce}"])
        self.set_step(self.original(), 0, f"{squash.replace('450', '350')} {sauce.replace('350', '450')}")
        self.set_step(self.copied(), 0, squash.replace("20", "40"))
        self.by_hand(comp)

    def test_a_yes_keeps_the_order_of_the_original(self):
        ours = ["Pour 2 cups water over the sauce. Cook the lentils for 20 minutes.", "Sweat the mushrooms for 15 minutes."]
        a, b, c = [t for text in ours for t in cut(text)]
        self.assertEqual(easy_sync._other_order(ours, [a, b, c], [a, b, c]), "")
        self.assertEqual(easy_sync._other_order(ours, [a, b, c], [a, c, b]), b)
        self.assertEqual(easy_sync._other_order(ours, [a, c, b], [a, c, b]), "")  # the copy had them like that

    def test_a_food_with_another_value_in_another_step_is_one_change(self):
        """Else the copy would have the figs twice after the first yes."""
        ours = "Grill the figs for 20 minutes. Char the corn for 10 minutes, then rest it 40 minutes."
        comp = self.pair_from([ours], False, [(ours, 1)])
        self.put(self.original(), ["Fry the figs for 2 minutes.", "Char the corn for 30 minutes, then rest it 40 minutes. Set it aside."])
        self.look(comp)
        self.assertEqual(len(self.queue.waiting()), 1)

    def test_the_old_value_does_not_stay_beside_the_new_one(self):
        """The copy's step became another one: the new value would come in a step of its own, before the old one."""
        ours = "Saute the kale for 10 minutes. Reduce the sauce for 20 minutes."
        comp = self.pair_from([ours, TURN], False, [(ours, 1), (TURN, 2)])
        self.set_step(self.copied(), 0, ours.replace("sauce", "cabbage"))
        self.set_step(self.original(), 0, ours.replace("Saute the kale for 10", "Simmer the kale for 2"))
        self.answer(comp)
        self.assertEqual(sum("kale" in t for t in self.texts(self.copied())), 1)
        self.assertTrue(self.queue.waiting())

    # --- a yes never takes away what the other side changed itself ---------------------------------

    SEAR, STOCK, SIMMER = "Sear 1 pound shrimp for 4 minutes.", "Add 2 cups stock.", "Simmer for 30 minutes."
    SCALLOPS = "Sear 1 pound scallops for 3 minutes."

    def yes_to_all(self, comp):
        self.look(comp)
        while ready := [x for x in self.queue.waiting() if easy_sync.ready_ways(x)]:
            self.yes(comp, ready[0], way=easy_sync.ready_ways(ready[0])[0])
            self.look(comp)

    def test_a_yes_keeps_the_edit_of_another_sentence_in_the_copy(self):
        for auto, (food, stock) in self.each((self.SCALLOPS, "Add 4 cups stock."), (self.SCALLOPS, "Add 1 cup stock."),
                                             (self.SEAR.replace("shrimp", "scallops"), "Add 4 cups stock.")):
            comp = self.pair_from([f"{self.SEAR} {self.STOCK}", self.SIMMER], auto)
            self.set_step(self.original(), 0, f"{food} {self.STOCK}")
            self.set_step(self.copied(), 1, stock)
            self.yes_to_all(comp)
            self.assertEqual(self.texts(self.copied()), [food, stock, self.SIMMER])
            self.assertEqual(self.texts(self.original()), [f"{food} {stock}", self.SIMMER])
            self.assertEqual(self.queue.waiting(), [])

    def test_the_same_the_other_way_round(self):
        for auto, stock in self.each("Add 4 cups stock.", "Add 2 cups broth."):
            comp = self.pair_from([f"{self.SEAR} {self.STOCK}", self.SIMMER], auto)
            self.set_step(self.copied(), 0, self.SCALLOPS)
            self.set_step(self.original(), 0, f"{self.SEAR} {stock}")
            self.yes_to_all(comp)
            self.assertIn(self.SCALLOPS, self.texts(self.copied()))
            self.assertIn(stock, self.texts(self.original())[0])
            self.assertTrue(self.queue.waiting())  # the scallops, by hand

    def test_a_yes_never_brings_back_a_food_that_was_replaced_in_the_copy(self):
        mash, butter = "Mash 3 ripe bananas in a bowl.", "Stir in 1/3 cup melted butter."
        for auto, theirs in self.each(butter.replace("butter", "margarine"), None):
            comp = self.pair_from([f"{mash} {butter}", self.SIMMER], auto)
            self.set_step(self.original(), 0, f"{mash.replace('bananas', 'plantains')} {butter}")
            left = [x for x in (mash, theirs, self.SIMMER) if x]
            if theirs:
                self.set_step(self.copied(), 1, theirs)
            else:
                self.copied()["recipeInstructions"].pop(1)
                self.saved(self.copied())
            self.yes_to_all(comp)
            self.assertEqual(self.texts(self.copied()), left)
            self.assertTrue(self.queue.waiting())

    def test_an_edit_is_kept_or_by_hand_when_the_ai_says_it_otherwise(self):
        def other(*args):
            out, tools, model = made(*args)
            return {n: [{**i, "text": i["text"].replace("Add 2 cups stock", "Pour in the vegetable stock (2 cups)")} for i in items] for n, items in out.items()}, tools, model

        for auto, _ in self.each(0):
            with mock.patch.object(easy_sync, "_new_items", other):
                comp = self.pair_from([f"{self.SEAR} {self.STOCK}", self.SIMMER], auto)
                self.set_step(self.original(), 0, f"{self.SCALLOPS} {self.STOCK}")
                self.set_step(self.copied(), 1, "Add 4 cups stock.")
                self.yes_to_all(comp)
            self.assertIn("Add 4 cups stock.", self.texts(self.copied()))
            self.assertNotIn("2 cups", " ".join(self.texts(self.copied())))

    def test_the_persons_own_words_stay_too(self):
        comp = self.pair_from([f"{self.SEAR} {self.STOCK}", self.SIMMER], False)
        self.set_step(self.copied(), 1, "Pour in 2 cups stock.")
        self.look(comp)
        self.set_step(self.original(), 0, f"{self.SCALLOPS} {self.STOCK}")
        self.yes_to_all(comp)
        self.assertEqual(self.texts(self.copied()), [self.SCALLOPS, "Pour in 2 cups stock.", self.SIMMER])

    def test_a_yes_does_not_undo_a_move(self):
        steps = ["Add 1 egg and 2 cups flour.", "Roll it into ropes.", "Boil for 2 minutes.", "Fry in 3 tablespoons butter for 4 minutes."]
        moved = [steps[n] for n in (0, 3, 1, 2)]
        for auto, new in self.each([*steps[:3], "Rest for 7 minutes.", steps[3]], [*steps, "Rest for 7 minutes."],
                                   [steps[0], steps[1], steps[2], steps[3].replace("butter", "oil")]):
            comp = self.pair_from(steps, auto)
            self.put(self.copied(), moved)
            self.put(self.original(), new)
            self.yes_to_all(comp)
            texts = self.texts(self.copied())
            self.assertLess(next(n for n, x in enumerate(texts) if x.startswith("Fry")), texts.index(steps[1]))
            self.assertTrue(self.queue.waiting())

    def test_the_old_sentence_does_not_stay_beside_the_new_one(self):
        """Each recipe has another food in another sentence of a step: a yes would say the potatoes and the turnips."""
        bake, rice = "Bake 2 pounds potatoes for 50 minutes.", "Rice the potatoes while hot."
        for auto, _ in self.each(0):
            comp = self.pair_from([f"{bake} {rice}", TURN], auto, [(f"{bake} {rice}", 1), (TURN, 2)])
            self.set_step(self.original(), 0, f"{bake} {rice.replace('potatoes', 'turnips')}")
            self.set_step(self.copied(), 0, f"{bake.replace('potatoes', 'turnips')} {rice}")
            self.yes_to_all(comp)
            self.assertEqual(sum("while hot" in x for x in self.texts(self.copied())), 1)
            self.assertTrue(self.queue.waiting())

    def test_the_same_edit_in_both_and_then_one_goes_back(self):
        """400°F stands in the step more than once: both edits are settled together, or the way back would be no change."""
        text = "Glaze the carrots at 450°F for 10 minutes, then at 400°F for 2 minutes. Reduce the sauce at 400°F for 5 minutes, then at 425°F for 30 minutes."
        old = text.replace("425", "400")
        for auto, side in self.each("original", "copy"):
            comp = self.pair_from([old], auto, [(old, 1)])
            for recipe in (self.original(), self.copied()):
                self.set_step(recipe, 0, text)
            self.look(comp)
            self.assertEqual(self.queue.waiting(), [])
            self.set_step(self.original() if side == "original" else self.copied(), 0, old)
            self.look(comp)
            self.assertTrue(self.queue.waiting() or self.texts(self.original()) == self.texts(self.copied()))

    def test_a_sentence_is_not_there_twice_after_a_yes(self):
        """A step of the copy with two sentences, edited there, and then a new sentence in between them in the original."""
        text = "Bake %s pounds potatoes at 425°F for 50 minutes. %sRice the potatoes while hot."
        for auto, _ in self.each(""):
            comp = self.pair_from([text % (2, "")], auto, [(text % (2, ""), 1)])
            self.set_step(self.copied(), 0, text % (4, ""))
            self.look(comp)
            self.yes_to_all(comp)
            self.set_step(self.original(), 0, text % (4, "Set aside 1/4 cup for later. "))
            self.look(comp)
            self.yes_to_all(comp)
            said = " ".join(self.texts(self.copied()))
            self.assertEqual(said.count("while hot"), 1, said)
            self.assertIn("4 pounds", said)

    def test_a_joined_step_in_other_words_is_not_there_twice(self):
        """The copy says three sentences in one step and in its own words; the original is split, the copy edited."""
        milk, eggs, stir = "Whisk 2 cups milk in the jug.", "Add the eggs to the bowl.", "Stir the sauce gently."
        for auto, _ in self.each(""):
            own = "In the jug, whisk 2 cups milk. To the bowl, add the eggs. Gently %s the sauce."
            comp = self.pair_from([f"{milk} {eggs} {stir}"], auto, [(own % "stir", 1)])
            self.put(self.original(), [milk, f"{eggs} {stir}"])
            self.set_step(self.copied(), 0, own % "fold")
            self.look(comp)
            for item in self.queue.waiting():
                if easy_sync.ready_ways(item):
                    self.assertIn("your words would be lost", item["ways"]["to-copy"]["unsure"])
            self.yes_to_all(comp)
            self.assertEqual(" ".join(self.texts(self.copied())).count("eggs"), 1)

    def test_a_sentence_in_another_order_is_not_added_again(self):
        """The copy starts its sentences the other way round; one food changes in the original."""
        stock, milk, rest = "Cook 6 teaspoons stock in the saucepan.", "Cook 6 teaspoons %s in the pot.", "Keep the vinegar in the bowl uncovered."
        for auto, _ in self.each(""):
            theirs = [("In the saucepan, cook 6 teaspoons stock.", 1), ("In the pot, cook 6 teaspoons milk.", 1),
                      ("In the bowl, keep the vinegar uncovered.", 1)]
            comp = self.pair_from([f"{stock} {milk % 'milk'} {rest}"], auto, theirs)
            self.set_step(self.original(), 0, f"{stock} {milk % 'parsley'} {rest}")
            self.yes_to_all(comp)
            self.assertEqual(" ".join(self.texts(self.copied())).count("vinegar"), 1)

    def test_a_number_goes_over_beside_a_move_in_the_copy(self):
        flour, boil, fry = "Add 2 cups flour.", "Boil for 2 minutes.", "Fry in 3 tablespoons butter."
        for auto, _ in self.each(""):
            comp = self.pair_from([flour, boil, fry], auto)
            self.put(self.original(), [flour, "Boil for 6 minutes.", fry])
            self.put(self.copied(), [fry, flour, boil])
            self.yes_to_all(comp)
            self.assertEqual(self.texts(self.copied()), [fry, flour, "Boil for 6 minutes."])

    def test_a_step_that_goes_later_is_not_missed(self):
        """Another verb in one step, two others joined, and then the first one removed: the copy's step still belongs to it."""
        cook, stir, grill = "Cook for 2 minutes.", "Cook for 5 minutes, stirring often.", "Grill at 375°F for 2 minutes."
        for auto, first in self.each("Fry for 2 minutes.", "Fry for 3 minutes."):
            comp = self.pair_from([cook, stir, grill], auto, [(cook, 1), (stir, 2), (grill, 3)])
            self.put(self.original(), [first, f"{stir} {grill}"])
            self.look(comp)
            self.put(self.original(), [f"{stir} {grill}"])
            self.look(comp)
            self.assertTrue(self.queue.waiting() or self.texts(self.copied()) == [stir, grill], self.texts(self.copied()))

    def test_split_is_only_said_when_a_step_was_split(self):
        for auto, (new, split) in self.each(([f"{self.SCALLOPS} {self.STOCK}"], False), ([self.SEAR, "Add 3 cups stock."], True)):
            comp = self.pair_from([f"{self.SEAR} {self.STOCK}", self.SIMMER], auto)
            self.put(self.original(), [*new, self.SIMMER])
            self.look(comp)
            [item] = self.queue.waiting()
            self.assertEqual("split" in item["ways"]["to-copy"]["unsure"], split)

    def test_a_card_never_shows_the_same_twice(self):
        """Both say "15 minutes, 30 minutes": then the words beside them are on the card."""
        ours, theirs = "Roast the leek for 15 minutes, then boil the rice for 30 minutes.", "Boil the rice for 15 minutes, then roast the leek for 30 minutes."
        comp = self.pair_from([ours], False, [(ours, 1)])
        self.set_step(self.copied(), 0, theirs)
        self.as_an_older_version_saved("copy")
        text = easy_sync.changes_text(self.by_hand(comp, "in other places"))
        self.assertIn(ours, text)
        self.assertIn(theirs, text)


for _name in [n for n in dir(PlacesTest) if n.startswith("test_")]:  # those run in their own file
    if _name not in MatchTest.__dict__:
        setattr(MatchTest, _name, None)
del PlacesTest

if __name__ == "__main__":
    unittest.main()
