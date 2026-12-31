"""Easy to follow: what the code does with the AI's answer, the copy, undo, the loop and the commands."""

import html
import io
import json
import re
import tempfile
import time
import unittest
from datetime import timedelta
from pathlib import Path
from unittest import mock

from companion import ai_pause, author, cleanup_checks as checks, commands, easy, titles
from companion.ai import AiClient, AiPaused
from companion.cleanup_feature import Outdated, SuggestionRejected
from companion.httpclient import HttpError
from companion.mealie import MealieClient
from companion.people import NO_ACCESS, PERMISSIONS, SEE, person_mark
from companion.state import stop_writes
from companion.store import SnapshotStore, damaged_copies, utc_now
from companion.web import easy_page
from companion.web.jobs import Job
from companion.titles import TitleStore
from companion.writer import LeftAlone, UndoRefused, apply_change, undo
from tests import test_loop_ai
from tests.fake_ai import FakeAI
from tests.test_loop_ai import STEPS
from tests.test_web import TOKEN, WebTest, load_saved

PIE = ["Rub the butter into the flour, add cold water and press into a dough. Chill for 30 minutes.",
       "Meanwhile, brown the beef in a large pot. Add the onions and cook until soft, about 8 minutes.",
       "Return the beef, pour in the stock and simmer for 2 hours until tender. Let the filling cool.",
       "Fill a pie dish, brush with egg and bake in an oven preheated to 400°F (200°C) for 35 minutes until golden. "
       "Careful, the filling is very hot."]
PIE_ACTIONS = [
    ["Rub the butter into the flour.", "Add cold water.", "Press the butter and flour into a dough.",
     "Chill the dough for 30 minutes."],
    ["At the same time: brown the beef in a large pot.", "Add the onions.", "Cook the onions until soft, about 8 minutes."],
    ["Return the beef to the pot.", "Pour in the stock.", "Simmer for 2 hours until tender.", "Let the filling cool."],
    ["Preheat the oven to 400°F (200°C).", "Fill a pie dish.", "Brush with egg.",
     "Bake for 35 minutes until golden.", "Careful, the filling is very hot."],
]


def recipe(texts, lines=(), name="Pie", **more):
    steps = [{"title": "", "summary": "", "text": t, "ingredientReferences": [], "noteReferences": [],
              "durationSeconds": None} for t in texts]
    ingredients = [{"quantity": 0, "unit": None, "food": None, "note": t, "display": t, "referenceId": f"r{n}"}
                   for n, t in enumerate(lines)]
    return {"id": "a" * 8, "slug": "pie", "name": name, "recipeInstructions": steps, "recipeIngredient": ingredients,
            "extras": {}, **more}


def answer(per_step: dict, tools=(), prepare=()):
    return json.dumps({"steps": [{"number": n, "actions": a} for n, a in per_step.items()], "tools": list(tools),
                       "prepare": list(prepare)})


class PureTest(unittest.TestCase):
    def pie(self, **more):
        found = easy.assemble(recipe(PIE, ["1 cup butter, cubed", "1 onion, chopped", "1 egg, beaten"]),
                              {n: easy.tidy_actions(PIE[n - 1], a, "en") for n, a in enumerate(PIE_ACTIONS, 1)},
                              ["large pot", "a pie dish", "blender", "oven"],
                              ["Chop the onion.", "Beat the egg.", "Cube the butter.", "Melt the chocolate."])
        return [i["text"] for i in found], found

    def test_a_pie_with_a_long_simmer_does_not_preheat_first(self):
        texts, items = self.pie()
        at = texts.index("Preheat the oven to 400°F (200°C).")
        self.assertEqual(texts.count("Preheat the oven to 400°F (200°C)."), 1)
        self.assertEqual(texts[at - 1], "Let the filling cool.")  # a wait without a time is a long one
        self.assertLess(at, texts.index("Bake for 35 minutes until golden. Careful, the filling is very hot."))

    def test_the_times_of_more_minutes_are_kept(self):
        self.assertEqual(easy.step_problems("Add the peas and cook 30 more minutes.", [],
                                            ["Add the peas.", "Cook for 30 minutes more."]), [])
        self.assertEqual(easy.tools_line(["a pan of simmering water"], ["Melt it over a pan of water."], [], "en"),
                         "Take out: a pan.")

    def test_prepare_cook_tools_and_prepare(self):
        texts, items = self.pie()
        self.assertEqual(texts[:4], ["Take out: a large pot, a pie dish.", "Chop the onion.", "Beat the egg.",
                                     "Cube the butter."])
        self.assertEqual([(i["text"], i["title"]) for i in items if i["title"]],
                         [(texts[0], "Prepare"), ("Rub the butter into the flour.", "Cook")])

    def test_the_oven_is_first_when_nothing_long_comes_before(self):
        r = recipe(["Heat the oven to 350°F. Mix the flour.", "Bake 20 minutes."])
        items = easy.assemble(r, {1: ["Heat the oven to 350°F.", "Mix the flour."], 2: ["Bake for 20 minutes."]}, [], [])
        self.assertEqual([(i["text"], i["title"]) for i in items],
                         [("Preheat the oven to 350°F.", "Prepare"), ("Mix the flour.", "Cook"),
                          ("Bake for 20 minutes.", "")])

    def test_fractions_of_an_hour_are_read_as_such(self):
        for text, minutes in (("Chill 1/2 hour.", 30), ("Simmer 1 1/2 hours.", 90), ("Simmer 1½ hours.", 90),
                              ("Rest ½ hour.", 30), ("Simmer for an hour and a half.", 90), ("Rest half an hour.", 30),
                              ("Simmer an hour.", 60), ("Cook 1 and a half hours.", 90), ("Rest 1/4 hour.", 15),
                              ("Rest a quarter of an hour.", 15), ("Eine halbe Stunde ruhen lassen.", 30),
                              ("Anderthalb Stunden köcheln.", 90), ("Simmer 2 hours.", 120)):
            self.assertEqual(easy.wait_minutes(text), minutes, text)
        r = recipe(["Make the dough and chill it 1/2 hour.", "Bake at 350°F for 20 minutes."])
        items = easy.assemble(r, {1: ["Make the dough.", "Chill it 1/2 hour."], 2: ["Bake at 350°F for 20 minutes."]},
                              [], [])
        texts = [i["text"] for i in items]
        self.assertEqual(texts.index("Preheat the oven to 350°F."), texts.index("Chill it 1/2 hour.") + 1)

    def test_a_fraction_sign_after_a_number_is_not_read_as_one_number(self):
        for text in ("1½ cups flour", "1 ½ cups flour"):
            self.assertEqual(checks.numbers(text), checks.numbers("1 1/2 cups flour"), text)

    def test_the_measurements_in_brackets_stay_with_their_facts(self):
        step = "Pour into a 9x13-inch (23x33 cm) pan. Bake at 350°F (175°C) for 30 minutes."
        kept = ["Pour into a 9x13-inch (23x33 cm) pan.", "Bake at 350°F (175°C) for 30 minutes."]
        self.assertEqual(easy.step_problems(step, [], kept), [])
        self.assertTrue(easy.step_problems(step, [], ["Pour into a 9x13-inch pan.", "Bake at 350°F for 30 minutes."]))

    def test_no_line_twice_because_of_another_tense(self):
        r = recipe(["Fry the garlic. Add the onion."], ["2 cloves garlic, minced", "1 onion, chopped"])
        actions = easy.tidy_actions("Mince the garlic. Chop the onion. Fry.",
                                    ["Minced the garlic.", "Chopped the onion.", "Fry the garlic."], "en")
        texts = [i["text"] for i in easy.assemble(r, {1: actions}, [], ["Mince the garlic."])]
        self.assertEqual(sorted(t.lower() for t in texts if t.lower().startswith(("minc", "chop"))),
                         ["chop the onion.", "mince the garlic."])
        # what is added is not a preparation
        made = [i["text"] for i in easy.assemble(r, {1: ["Add butter and chopped onion."]}, [], [])]
        self.assertIn("Chop the onion.", made)

    def test_no_oven_temperature_no_line(self):
        self.assertEqual(easy.oven_temperature(recipe(["Fry the chicken until it reaches 165°F inside."])
                                               ["recipeInstructions"]), ("", 0))
        self.assertEqual(easy.oven_temperature(recipe(["Bake until the middle reaches 200°F."])
                                               ["recipeInstructions"]), ("", 0))
        self.assertEqual(easy.oven_temperature(recipe(["Den Backofen auf 180 °C vorheizen."])["recipeInstructions"]),
                         ("180 °C", 1))

    def test_only_the_oven_part_of_a_line_moves_behind_the_wait(self):
        steps = ["Shape the rolls. Let them rise 1 hour. Preheat the oven to 350°F.", "Bake for 20 minutes."]
        found = [i["text"] for i in easy.assemble(recipe(steps), {1: ["Preheat the oven to 350°F and shape the rolls.", "Let them rise 1 hour."], 2: ["Bake for 20 minutes."]}, [], [])]
        self.assertEqual(found, ["Shape the rolls.", "Let them rise 1 hour.", "Preheat the oven to 350°F.", "Bake for 20 minutes."])

    def test_heating_the_oven_and_something_else_is_cut_only_where_it_is_certain(self):
        oven = "Preheat the oven to 350°F"
        for more, rest in ((" and mix the dough.", "Mix the dough."), (", then mix the dough.", "Mix the dough."), ("; line a tray.", "Line a tray.")):
            self.assertEqual(easy.oven_apart(oven + more), [f"{oven}.", rest])
        for more in (".", " and place a rack in the middle.", " with a stone inside.", " and put a tray in it.", " and the grill.", " and mix the dough while it heats."):
            self.assertEqual(easy.oven_apart(oven + more), [oven + more])

    def test_an_ai_line_that_does_more_than_preheating_stays(self):
        r = recipe(["Preheat the oven to 350°F and line a tin.", "Bake 20 minutes."])
        items = easy.assemble(r, {1: ["Preheat the oven to 350°F and line a tin."], 2: ["Bake for 20 minutes."]}, [], [])
        self.assertEqual(len([i for i in items if "Preheat" in i["text"]]), 1)

    def prep(self, lines, actions=()):
        r = recipe(["Mix."], lines)
        items = easy.assemble(r, {1: list(actions) or ["Mix."]}, [], [])
        return [i["text"] for i in items if i["kind"] == "prepare"]

    def test_preparation_lines_come_from_the_ingredients(self):
        self.assertEqual(self.prep(["1/2 cup unsalted butter, melted", "8 oz cream cheese, softened", "1 egg, beaten",
                                    "1 onion, finely chopped", "2 apples, peeled and sliced", "1 cup melted butter",
                                    "3 eggs, at room temperature"]),
                         ["Melt the unsalted butter.", "Let the cream cheese soften.", "Beat the egg.",
                          "Finely chop the onion.", "Peel and slice the apples.", "Melt the butter.",
                          "Let the eggs come to room temperature."])

    def test_bought_or_doubtful_things_get_no_line(self):
        self.assertEqual(self.prep(["1 can (14 oz) crushed tomatoes", "1 lb ground beef", "2 cups shredded cheese",
                                    "1/2 cup chopped walnuts", "1/4 cup sliced almonds", "1 can diced tomatoes",
                                    "1 lb chicken, cooked and shredded", "1 cup pecans, chopped (optional)",
                                    "1/2 cup grated parmesan", "toasted sesame oil"]), [])

    def test_no_line_when_a_step_does_it(self):
        self.assertEqual(self.prep(["1 onion, peeled and chopped", "2 tbsp butter, melted"],
                                   ["Chop the onion.", "Melt the butter in a pan.", "Brush with melted butter."]),
                         ["Peel the onion."])

    def test_a_parsed_ingredient_and_what_the_table_does_not_know(self):
        r = recipe(["Mix."], ["melted", "1 lemon, cut into wedges"])
        r["recipeIngredient"][0].update(food={"name": "butter"}, quantity=2, display="2 butter melted")
        items = easy.assemble(r, {1: ["Mix."]}, [], ["Cut the lemon into wedges.", "Soften the butter."])
        self.assertEqual([i["text"] for i in items if i["kind"] == "prepare"],
                         ["Melt the butter.", "Cut the lemon into wedges."])

    def test_a_tool_that_is_a_shorter_word_for_another_is_dropped(self):
        steps = ["Grease a springform pan. Put the pan in the oven. Use a large bowl and a bowl."]
        self.assertEqual(easy.tools_line(["a springform pan", "a pan", "a bowl", "a large bowl"], steps, [], "en"),
                         "Take out: a springform pan, a large bowl.")

    def test_clearly_reversed_order_is_a_problem(self):
        lines = [{"note": x, "food": {"name": x}, "quantity": 0} for x in ("flour", "milk", "eggs")]
        for step, actions in [("Add the flour. Then pour in the milk.", ["Pour in the milk.", "Add the flour."]),
                              ("Whisk the eggs, then add the flour.", ["Add the flour.", "Whisk the eggs."]),
                              ("Fry for 2 minutes. Simmer for 20 minutes.",
                               ["Simmer for 20 minutes.", "Fry for 2 minutes."])]:
            self.assertTrue(easy.step_problems(step, lines, actions), step)
        for step, actions in [("Add the flour after you whisk in the eggs.", ["Whisk in the eggs.", "Add the flour."]),
                              ("Bake at 350°F for 20 minutes.", ["Bake for 20 minutes at 350°F."]),
                              ("Brush with milk and bake in an oven preheated to 400°F.",
                               ["Preheat the oven to 400°F.", "Brush with milk.", "Bake."])]:
            self.assertEqual(easy.step_problems(step, lines, actions), [], step)
        self.assertEqual(easy.step_problems("Add the flour and milk.", lines, ["Add the milk.", "Add the flour."]), [])
        self.assertTrue(easy.order_warnings("Add the flour and milk.", lines, ["Add the milk.", "Add the flour."]))

    def test_swapped_steps_change_the_fingerprint(self):
        lines = ["1 cup flour", "1 egg"]
        a = recipe(["Beat the egg.", "Stir in the flour.", "Knead the dough."], lines)
        b = recipe(["Stir in the flour.", "Beat the egg.", "Knead the dough."], lines)
        self.assertNotEqual(easy.fingerprint(a), easy.fingerprint(b))
        c = recipe(["Beat up the egg well.", "Now stir the flour in.", "Knead the dough on a board."], lines)
        self.assertEqual(easy.fingerprint(a), easy.fingerprint(c))

    def test_time_and_sign_stay_together(self):
        step = "Simmer for 30 minutes until tender."
        self.assertTrue(easy.step_problems(step, [], ["Simmer for 30 minutes.", "Cook until tender."]))
        self.assertEqual(easy.step_problems(step, [], ["Simmer for 30 minutes, until tender."]), [])
        step = "Grill for 4 to 5 minutes per side until charred."
        self.assertTrue(easy.step_problems(step, [], ["Grill for 4 to 5 minutes per side.", "Grill until charred."]))

    def test_at_least_and_allergy_notes_must_stay(self):
        for step, actions in [("Cook the chicken to at least 165°F.", ["Cook the chicken to 165°F."]),
                              ("Chill for at least 4 hours.", ["Chill for 4 hours."]),
                              ("Stir in the sauce (contains peanuts).", ["Stir in the sauce."]),
                              ("Add the dressing, check it for allergens.", ["Add the dressing."])]:
            self.assertTrue(easy.step_problems(step, [], actions), step)

    def test_a_preheat_line_that_says_more_is_not_replaced(self):
        r = recipe(["Preheat the oven to 350°F with a rack in the middle.", "Bake 20 minutes."])
        items = easy.assemble(r, {1: ["Preheat the oven to 350°F with a rack in the middle."],
                                  2: ["Bake for 20 minutes."]}, [], [])
        self.assertIn("rack in the middle", " ".join(i["text"] for i in items))
        for line in ("Preheat your oven to 350 degrees F (175 degrees C).", "Heat the oven to 350°F."):
            r = recipe([line, "Bake 20 minutes."])
            items = easy.assemble(r, {1: [line], 2: ["Bake for 20 minutes."]}, [], [])
            self.assertEqual(sum("oven" in i["text"].lower() for i in items), 1, items)

    def test_tent_is_not_ten_teaspoons(self):
        step = "Bake for 40 minutes, tenting with foil after 20 minutes."
        self.assertEqual(easy.step_problems(step, [], ["Tent with foil after 20 minutes.", "Bake for 40 minutes."][::-1]), [])

    def test_a_noun_is_not_doing_it(self):
        self.assertEqual(self.prep(["1 lemon, zested and juiced"], ["Beat in the lemon zest and lemon juice."]),
                         ["Zest and juice the lemon."])

    def test_code_marks_what_happens_at_the_same_time(self):
        step = "While the rice cooks, whisk the soy sauce with the cornstarch. Heat the oil."
        found = easy.tidy_actions(step, ["Whisk the soy sauce with the cornstarch.", "Heat the oil."], "en")
        self.assertEqual(found, ["At the same time (while the rice cooks): whisk the soy sauce with the cornstarch.",
                                 "Heat the oil."])
        self.assertEqual(easy.tidy_actions("Meanwhile, rest.", ["Heat the oil."], "en"), ["Heat the oil."])

    def test_at_the_same_time_says_what_with(self):
        step = "Chop the onion while the rice cooks."
        [found] = easy.tidy_actions(step, ["At the same time: chop the onion."], "en")
        self.assertEqual(found, "At the same time (while the rice cooks): chop the onion.")
        self.assertEqual(easy.step_problems(step, [], [found]), [])
        self.assertEqual(easy._SAME_PREFIX.sub("", found), "chop the onion.")
        self.assertEqual(easy.tidy_actions(step, ["At the same time: chop the onion while the rice cooks."], "en"), [found])
        plain_one = "At the same time: chop the onion."
        self.assertEqual(easy.tidy_actions("Meanwhile, chop the onion.", [plain_one], "en"), [plain_one])
        self.assertEqual(easy.tidy_actions("While it bakes for 20 minutes, wash up.", ["At the same time: wash up."], "en"),
                         ["At the same time (while it bakes for 20 minutes): wash up."])  # the time may not get lost
        self.assertEqual(easy.tidy_actions("Während der Reis kocht, die Zwiebel hacken.",
                                           ["At the same time: die Zwiebel hacken."], "de"),
                         ["Gleichzeitig (während der Reis kocht): die Zwiebel hacken."])

    def test_the_card_says_which_pictures_stay(self):
        old = [{"text": "Mix. ![a](x.jpg)"}, {"text": "Rest."}, {"text": "See [this](http://x) ![b](y.jpg)"}]
        self.assertEqual(easy.kept_extras(old), "The pictures of steps 1 and 3 stay. The links of step 3 stay.")
        self.assertEqual(easy.kept_extras(old[1:2]), "")

    def test_an_old_note_about_an_unfinished_copy_stops_counting(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = easy.EasyStore(Path(tmp))
            for rid, days in (("a" * 8, 8), ("b" * 8, 6)):
                store.set_making(rid, {"name": f"Pie {days}", "after": "",
                                       "at": (utc_now() - timedelta(days=days)).isoformat()})
            with self.assertLogs("companion.easy", "INFO") as logged:
                self.assertEqual(list(store.making()), ["b" * 8])
            self.assertIn("Pie 8", logged.output[0])
            self.assertEqual(list(store.making()), ["b" * 8])

    def test_a_warning_stays_with_the_action_it_is_about(self):
        step = "Melt the chocolate in a bowl over water, then let it cool. Do not let the bowl touch the water."
        found = easy.tidy_actions(step, ["Melt the chocolate in a bowl over water.", "Let the chocolate cool.",
                                         "Do not let the bowl touch the water."], "en")
        self.assertEqual(found, ["Melt the chocolate in a bowl over water. Do not let the bowl touch the water.",
                                 "Let the chocolate cool."])

    def test_recipe_section_titles_stay(self):
        r = recipe(["Mix the flour.", "Stir the jam.", "Bake at 350°F."])
        r["recipeInstructions"][1]["title"] = "Filling"
        items = easy.assemble(r, {1: ["Mix the flour."], 2: ["Stir the jam."], 3: ["Bake at 350°F."]}, [], [])
        self.assertEqual([i["title"] for i in items], ["Prepare", "Cook", "Filling", ""])

    def test_more_minutes_warnings_and_at_the_same_time(self):
        self.assertEqual(easy.tidy_actions("Cook 10 more minutes. Careful, hot.", ["Cook 10 more minutes.", "Careful, hot."],
                                           "en"), ["Cook 10 minutes more. Careful, hot."])
        self.assertEqual(easy.tidy_actions("Stir.", ["At the same time: stir."], "en"), ["Stir."])
        self.assertEqual(easy.tidy_actions("Meanwhile, chop and stir.",
                                           ["At the same time: chop.", "At the same time: stir."], "en"),
                         ["At the same time: chop.", "Stir."])
        lost = easy.step_problems("While the chicken cooks, boil the rice.", [], ["Boil the rice."])
        self.assertTrue(any("same time" in p for p in lost), lost)
        self.assertEqual(easy.step_problems("While the chicken cooks, boil the rice.", [],
                                            ["At the same time: boil the rice while the chicken cooks."]), [])
        wrong = easy.step_problems("Meanwhile, do not open the tin. Cool the cake.", [],
                                   ["Do not open the tin.", "At the same time: cool the cake."])
        self.assertTrue(any("wrong action" in p for p in wrong), wrong)
        self.assertEqual(easy.step_problems("Pour in the milk while whisking.", [], ["Pour in the milk while whisking."]), [])

    def test_step_problems(self):
        good = [("Cook for 8 minutes, until soft.", ["Cook for 8 minutes, until soft."]),
                ("Bake 20 to 25 minutes. Cool 5 minutes.", ["Bake for 20 to 25 minutes.", "Cool for 5 minutes."]),
                ("Do not overmix the batter.", ["Do not overmix the batter."])]
        for step, actions in good:
            self.assertEqual(easy.step_problems(step, [], actions), [], step)
        bad = [("Cook for 8 minutes, until soft.", ["Cook until soft."]),
               ("Cook until soft.", ["Cook."]),
               ("Fold in the nuts if using.", ["Fold in the nuts."]),
               ("Simmer. Leave the lid on.", ["Simmer."]),
               ("Stir in the flour.", ["Stir in the flour over medium heat for 2 minutes."]),
               ("Den Teig nicht kneten.", ["Den Teig kneten."]),
               ("Mix.", [])]
        for step, actions in bad:
            self.assertTrue(easy.step_problems(step, [], actions), step)

    def test_german_lines(self):
        r = recipe(["Den Backofen auf 180 °C vorheizen und die Äpfel schälen.", "Den Kuchen 40 Minuten backen."],
                   ["2 Äpfel, gewürfelt"], name="Apfelkuchen mit Zimt")
        self.assertEqual(easy.language(r), "de")
        items = easy.assemble(r, {1: ["Die Äpfel schälen."], 2: ["Den Kuchen 40 Minuten backen."]}, [],
                              ["Die Äpfel würfeln."])
        self.assertEqual([(i["text"], i["title"]) for i in items],
                         [("Den Ofen auf 180 °C vorheizen.", "Vorbereiten"), ("Die Äpfel würfeln.", ""),
                          ("Die Äpfel schälen.", "Kochen"), ("Den Kuchen 40 Minuten backen.", "")])

    def test_another_language_gets_no_lines_of_its_own(self):
        r = recipe(["Préchauffez le four à 180 °C et mélangez la farine avec les oeufs."], name="Gâteau")
        items = easy.assemble(r, {1: ["Préchauffez le four à 180 °C."]}, ["un moule"], [])
        self.assertEqual([(i["text"], i["title"]) for i in items], [("Préchauffez le four à 180 °C.", "")])

    def test_links_times_and_notes_go_to_the_right_action(self):
        r = recipe(["Melt the butter, add the flour and cook 2 minutes."], ["1 cup butter", "2 cups flour", "salt"])
        step = r["recipeInstructions"][0]
        step["ingredientReferences"] = [{"referenceId": "r0"}, {"referenceId": "r1"}, {"referenceId": "r2"}]
        step["durationSeconds"] = 120
        step["noteReferences"] = [{"referenceId": "n1"}]
        for line, food in zip(r["recipeIngredient"], ("butter", "flour", "salt")):
            line["food"] = {"name": food}
        r["notes"] = [{"referenceId": "n1", "title": "", "text": "x"}]
        target = json.loads(json.dumps(r))
        for n, line in enumerate(target["recipeIngredient"]):
            line["referenceId"] = f"c{n}"
        target["notes"][0]["referenceId"] = "m1"
        items = [{"title": "", "text": t, "from": 1} for t in
                 ("Melt the butter.", "Add the flour.", "Cook the flour for 2 minutes.")]
        new = easy.build_steps(r, items, target)
        refs = [[x["referenceId"] for x in s["ingredientReferences"]] for s in new]
        self.assertEqual(refs, [["c0"], ["c1"], []])  # the flour where it goes in; salt is not named, and a wrong link is worse than none
        self.assertEqual([s["durationSeconds"] for s in new], [None, None, 120])
        self.assertEqual(new[2]["noteReferences"], [{"referenceId": "m1"}])

    def test_fingerprint_counts_facts_not_wording(self):
        a = recipe(["Bake at 350°F for 20 minutes."], ["1 cup flour"])
        b = recipe(["In the oven at 350°F, bake it for 20 minutes, please."], ["1 cup flour"])
        self.assertEqual(easy.fingerprint(a), easy.fingerprint(b))
        for other in (recipe(["Bake at 375°F for 20 minutes."], ["1 cup flour"]),
                      recipe(["Bake at 350°F for 25 minutes."], ["1 cup flour"]),
                      recipe(["Bake at 350°F for 20 minutes.", "Cool."], ["1 cup flour"]),
                      recipe(["Bake at 350°F for 20 minutes."], ["2 cups flour"]),
                      recipe(["Bake at 350°F for 20 minutes."], ["1 cup flour", "1 egg"])):
            self.assertNotEqual(easy.fingerprint(a), easy.fingerprint(other))

    def test_long_recipes_are_asked_in_parts(self):
        steps = recipe([f"Stir {n}." for n in range(12)])["recipeInstructions"]
        self.assertEqual([len(p) for p in easy.parts(steps)], [5, 5, 2])
        self.assertEqual(easy.parts(recipe(["x" * 1000, "y" * 1000])["recipeInstructions"]), [[1], [2]])


GOOD_EASY = {1: ["Mix butter and sugar good until creamy."],
             2: ["Add the flour.", "Bake for 12 minutes at 350°F."],
             3: ["Preheat nothing.", "Grease the pan first."]}


class ChoiceTests(unittest.TestCase):
    """A choice of the recipe stays whole: "milk, cream or yogurt"."""
    LOST = (
        ("Add the milk, cream or yogurt.", ["Add the milk or cream."], '"yogurt" got lost: keep the whole choice "milk, cream or yogurt"'),
        ("Stir in the butter/oil.", ["Stir in the butter."], '"oil" got lost: keep the whole choice "butter/oil"'),
        ("Add the milk, cream or yogurt.", ["Add the milk.", "Add the cream, or add the yogurt."], 'cut up: keep the whole choice "milk, cream or yogurt"'),
        ("Serve with rice, pasta or bread.", ["Serve with rice.", "Serve with pasta or bread."], 'cut up: keep the whole choice "rice, pasta or bread"'),
        ("Add the red, white or rose wine.", ["Add the red wine.", "Add the white or rose wine."], 'cut up: keep the whole choice "red, white or rose wine"'),
        ("Swap the butter for margarine and stir.", ["Stir in the butter."], '"margarine" got lost: keep the whole choice "Swap the butter for margarine"'),
        ("Add the milk, cream or yogurt and cook for 5 minutes or until thick.", ["Add the milk or cream.", "Cook for 5 minutes or until thick."], '"yogurt" got lost'),
        ("Chill the dough for 2 hours or overnight.", ["Chill the dough for 2 hours or so."], '"overnight" got lost: keep the whole choice "2 hours or overnight"'),
        ("Add the milk or cream.", ["Add the milk and cream."], '"milk and cream" is a choice in the step, not both'),
        ("Add one or two eggs. Mix with one fork.", ["Add two eggs.", "Mix with one fork."], 'keep the whole choice "Add one or two eggs"'),
        ("Top it with nuts, sprinkles or nothing at all.", ["Top it with nuts or sprinkles."], 'keep the whole choice "Top it with nuts, sprinkles or nothing at all"'),
        ("Whisk in the maple syrup (honey works as well).", ["Whisk in the maple syrup."], 'keep the whole choice "Whisk in the maple syrup (honey works as well)"'),
        ("Bake until a toothpick or knife comes out clean.", ["Bake until a toothpick comes out clean."], '"knife" got lost'),
        ("Season with salt and pepper.", ["Season with salt or pepper."], '"salt or pepper" is no choice in the step'))
    KEPT = (
        ("Add the milk, cream or yogurt.", ["Add the yogurt, milk or cream."]),
        ("Add the milk, cream or yogurt.", ["Add the milk/cream/yogurt."]),
        ("Stir in the butter/oil.", ["Stir in the butter or oil."]),
        ("Add the milk or cream.", ["Add the milk.", "Add the cream."]),  # joined again
        ("Grill the fish, or bake the fish.", ["Grill the fish.", "Or bake the fish."]),
        ("Grill the fish or bake it.", ["Grill the fish or bake it."]),
        ("Use fresh or frozen berries. Thaw the frozen berries first.", ["Use fresh or frozen berries.", "Thaw the frozen berries first."]),
        ("Grease a muffin tin or loaf pan. Fill the tin.", ["Grease a muffin tin or loaf pan.", "Fill the tin."]),
        ("Chill the dough for 2 hours or overnight.", ["Chill the dough for 2 hours or overnight."]),
        ("See www.a.com/milk/cream or https://b.org/x/y for more. Grill 5 minutes per side, about 10 minutes total.",
         ["See www.a.com/milk/cream or https://b.org/x/y for more.", "Grill 5 minutes per side, about 10 minutes total."]),
        ("Swap the butter for margarine and stir.", ["Swap the butter for margarine.", "Stir."]),
        ("Keep it in the fridge for 3 days or in the freezer for 2 months.", ["Keep it in the fridge for 3 days or in the freezer for 2 months."]))

    def test_a_lost_choice_is_a_problem_that_names_it(self):
        for text, said, why in self.LOST:
            for short in (False, True):
                with self.subTest(said=said, short=short):
                    self.assertIn(why, "; ".join(easy.step_problems(text, [], easy.tidy_actions(text, said, "en"), short)))

    def test_a_choice_in_other_words_is_fine(self):
        for text, said in self.KEPT:
            for short in (False, True):
                with self.subTest(said=said, short=short):
                    self.assertEqual(easy.step_problems(text, [], easy.tidy_actions(text, said, "en"), short), [])

    def test_a_slash_does_not_hide_another_or(self):
        self.assertIn('"or" was dropped', easy.step_problems("Add the butter/oil and cook for 5 minutes or until soft.", [], ["Add the butter/oil.", "Cook for 5 minutes until soft."]))

    def test_the_own_words_keep_the_choice(self):
        for text, *_ in (*self.LOST, *self.KEPT):
            for short in (False, True):
                actions, passed = easy.own_words(text, [], "en", short)
                self.assertTrue(passed, text)
                self.assertEqual(easy._choice_problems(text, actions), [])

    def test_only_english_is_read(self):
        text, said = "Mit etwas Butter/Margarine. Gut verrühren.", ["Mit etwas Butter.", "Gut verrühren."]
        self.assertFalse([p for p in easy.step_problems(text, [], said, lang="de") if "choice" in p])
        self.assertTrue([p for p in easy.step_problems(text, [], said) if "choice" in p])


class KeepAboutTests(unittest.TestCase):
    def test_it_comes_back(self):
        for text, action, want in (
                ("Simmer for about 8 minutes.", "Simmer for 8 minutes.", "Simmer for about 8 minutes."),
                ("Cook until soft, about 8 minutes.", "Cook until soft, 8 minutes.", "Cook until soft, about 8 minutes."),
                ("Bake for approximately 1 1/2 hours.", "Bake for 1 1/2 hours.", "Bake for approximately 1 1/2 hours."),
                ("Fry for around 5-7 minutes.", "Fry for 5-7 minutes.", "Fry for around 5-7 minutes."),
                ("Add about 2 cups water.", "Add 2 cups water.", "Add about 2 cups water.")):
            self.assertEqual(easy.easy_prep.keep_about(text, [action]), [want])

    def test_it_is_not_put_where_it_does_not_belong(self):
        for text, action in (
                ("Simmer for about 8 minutes.", "Simmer for about 8 minutes."),
                ("Simmer for about 8 minutes.", "Simmer for 18 minutes."),
                ("Simmer for about 8 minutes.", "Simmer for 5 to 8 minutes."),
                ("Simmer for about 8 minutes.", "Simmer for 80 minutes."),
                ("Fry for 8 minutes. Rest for about 8 minutes.", "Fry for 8 minutes."),
                ("Fry for exactly 8 minutes.", "Fry for 8 minutes."),
                ("Bake about 1 1/2 hours.", "Rest for 1/2 hours.")):
            self.assertEqual(easy.easy_prep.keep_about(text, [action]), [action])


class EasyTest(test_loop_ai.AiStageTest):
    def setUp(self):
        super().setUp()
        self.store = easy.EasyStore(self.data)

    def easy_only(self, **changes):
        return self.companion(**{"cleanup": False, "easy": True, "easy_for": "new", **changes})

    def made(self, **changes):
        """A new recipe with a version waiting."""
        comp = self.easy_only(**changes)
        r = self.new_recipe(comp)
        live = self.fake.recipes[r["slug"]]
        live["recipeInstructions"][1]["ingredientReferences"] = [
            {"referenceId": live["recipeIngredient"][2]["referenceId"]}]
        live["image"] = "abc"
        self.ai.replies.append(answer(GOOD_EASY))
        comp.cycle()
        return comp, comp.client.get_recipe(r["id"])

    def apply(self, comp, r, **more):
        return easy.apply(comp.client, SnapshotStore(self.data), self.store, comp.client.get_recipe(r["id"]), **more)

    def the_copy(self):
        [found] = [r for r in self.fake.recipes.values() if r["name"].endswith("(Easy to follow)")]
        return found

    def test_approve_makes_a_copy_and_leaves_the_original_alone(self):
        comp, r = self.made()
        [saved] = self.store.waiting()
        before = json.dumps(self.fake.recipes[r["slug"]], sort_keys=True)
        done = self.apply(comp, r, cookbook="Easy to follow", ai_tag="AI enhanced")
        self.assertEqual(json.dumps(self.fake.recipes[r["slug"]], sort_keys=True), before)
        made = self.the_copy()
        self.assertEqual((done.name, made["image"]), (f"{r['name']} (Easy to follow)", "abc"))
        self.assertEqual([s["text"] for s in made["recipeInstructions"]], [i["text"] for i in saved["items"]])
        self.assertIn("Easy to follow", [t["name"] for t in made["tags"]])
        self.assertEqual(made["extras"]["mealieCompanionEasyOf"], r["id"])
        flour = made["recipeIngredient"][2]["referenceId"]
        [linked] = [s for s in made["recipeInstructions"] if s["ingredientReferences"]]
        self.assertEqual((linked["text"], linked["ingredientReferences"]), ("Add the flour.", [{"referenceId": flour}]))
        [book] = self.fake.cookbooks
        self.assertIn(self.fake.tags[0]["id"], book["queryFilterString"])
        self.assertFalse(book["public"])
        pair = self.store.pair(r["id"])
        self.assertEqual(pair["copyId"], made["id"])
        self.assertEqual(pair["basedOn"]["copy"], made["updatedAt"])
        self.assertEqual(self.store.waiting(), [])

    def test_the_author_goes_along_with_a_new_copy_and_is_no_change_to_hand_on(self):
        comp, r = self.made()
        found = {"authors": [{"name": "Jane Doe"}], "source": "https://example.com/pie", "at": "2026-12-23T10:00:00Z"}
        author.apply(comp.client, SnapshotStore(self.data), comp.client.get_recipe(r["id"]), found)
        self.apply(comp, r)  # what waited still fits
        self.assertEqual(author.kept(self.the_copy()), found)
        author.apply(comp.client, SnapshotStore(self.data), comp.client.get_recipe(r["id"]), {**found, "authors": [{"name": "Bob"}]})
        for _ in range(3):
            self.clock.advance(120)
            comp.cycle()
        self.assertEqual(comp.sync.waiting(), [])
        self.assertEqual(author.kept(self.the_copy()), found)  # a copy is left as it is

    def test_companion_skips_its_copy_everywhere(self):
        comp, r = self.made()
        self.apply(comp, r)
        copy_id, before = self.the_copy()["id"], json.dumps(self.the_copy(), sort_keys=True)
        hand = self.fake.add_recipe("Copy by hand", ["1 cup butter"], steps=STEPS,
                                    extras={"mealieCompanionEasyOf": r["id"]})
        asked = len(self.ai.requests)
        everything = self.companion(cleanup=True, ai_tags=True, step_names="all", easy=True, easy_for="new",
                                    measure_steps=True, backfill=True)
        self.ai.down = True
        for _ in range(3):
            self.later(everything, 2)
        state = everything.state
        for rid in (copy_id, hand["id"]):
            for queue in (state.ai_waiting, state.to_name, state.to_ease, state.to_measure):
                self.assertNotIn(rid, queue)
        sent = json.dumps([x.get("body") for x in self.ai.requests[asked:]])
        self.assertNotIn("(Easy to follow)", sent)
        self.assertNotIn("Copy by hand", sent)
        self.assertEqual(json.dumps(self.the_copy(), sort_keys=True), before)
        with self.assertRaises(LeftAlone):  # also what a command tries to write
            apply_change(everything.client, SnapshotStore(self.data), everything.client.get_recipe(copy_id),
                         {"tags": []}, feature="tags")

    def test_off_makes_no_extra_request(self):
        comp = self.companion(cleanup=False)
        self.new_recipe(comp)
        comp.cycle()
        self.assertIsNone(comp.ai)
        self.assertEqual((self.chats(), self.fake.count("GET", "/api/households"),
                          [x for x in self.fake.requests if "duplicate" in x["path"]]), (0, 0, []))

    def test_chosen_only_asks_nothing_by_itself(self):
        comp = self.easy_only(easy_for="chosen")
        self.new_recipe(comp)
        comp.cycle()
        self.assertEqual((self.chats(), self.store.waiting()), (0, []))

    def test_the_newest_old_recipe_is_not_a_new_one(self):
        # Its date is the cutoff itself, which Mealie writes in another way in the recipe than in its list.
        old = self.fake.add_recipe("Butter Cake", ["1 cup butter", "1 cup sugar", "2 cups flour"], steps=STEPS)
        comp = self.easy_only(backfill=True)
        for _ in range(4):
            comp.cycle()
        self.assertIsNone(self.store.get(old["id"]))
        self.assertEqual(self.chats(), 0)

    def test_a_cutoff_without_a_time_zone(self):
        comp = self.easy_only()
        r = self.new_recipe(comp)
        comp.state.set_cutoff("2020-01-01", reason="set-cutoff command")
        self.ai.replies.append(answer(GOOD_EASY))
        comp.cycle()
        self.assertIsNotNone(self.store.get(r["id"]))

    def test_retry_only_for_the_failing_step_and_then_its_own_words(self):
        comp = self.easy_only()
        r = self.fake.add_recipe("Butter Cake", ["1 cup butter"], steps=STEPS)
        wrong = {**GOOD_EASY, 2: ["Add the flour.", "Bake."]}
        self.ai.replies += [answer(wrong), answer({2: GOOD_EASY[2]})]
        saved = easy.suggest(comp.ai, self.store, comp.client.get_recipe(r["id"]))
        second = json.loads(self.ai.requests[-1]["body"]["messages"][1]["content"])["data"]
        self.assertEqual([s["number"] for s in second["steps"]], [2])
        self.assertIn("time lost", second["fix"]["2"])
        self.assertIn("Bake for 12 minutes at 350°F.", [i["text"] for i in saved["items"]])
        self.store.remove(r["id"])
        self.ai.replies += [answer(wrong), answer({2: wrong[2]}), answer({2: wrong[2]})]
        saved = easy.suggest(comp.ai, self.store, comp.client.get_recipe(r["id"]))
        self.assertEqual((saved["ownWords"], self.chats()), ([2], 5))
        self.assertIn("Bake 12 minutes at 350°F.", " ".join(i["text"] for i in saved["items"]))

    def test_cool_completely_is_asked_again_and_then_in_its_own_words(self):
        comp = self.easy_only()
        r = self.fake.add_recipe("Butter Cake", ["1 cup butter"], steps=["Move the cake to a rack to cool completely."])
        lost, good = ["Move the cake to a rack to cool."], ["Move the cake to a rack.", "Cool the cake completely."]
        self.ai.replies += [answer({1: lost}), answer({1: good})]
        saved = easy.suggest(comp.ai, self.store, comp.client.get_recipe(r["id"]))
        self.assertIn("completely", json.loads(self.ai.requests[-1]["body"]["messages"][1]["content"])["data"]["fix"]["1"])
        self.assertIn("Cool the cake completely.", [i["text"] for i in saved["items"]])
        self.store.remove(r["id"])
        self.ai.replies += [answer({1: lost})] * 3
        try:
            saved = easy.suggest(comp.ai, self.store, comp.client.get_recipe(r["id"]))
        except easy.SuggestionRejected:  # nothing to cut in this one step, so there is no idea at all
            self.assertIsNone(self.store.get(r["id"]))
        else:
            self.assertIn("cool completely", " ".join(i["text"] for i in saved["items"]))

    def test_a_lost_choice_is_asked_again_and_then_in_its_own_words(self):
        comp = self.easy_only()
        for text, lost, good, whole in (
                ("Warm the pan. Add the milk, cream or yogurt.", ["Warm the pan.", "Add the milk or cream."], ["Warm the pan.", "Add the cream, milk or yogurt."], "milk, cream or yogurt"),
                ("Warm the pan. Stir in the butter/oil.", ["Warm the pan.", "Stir in the butter."], ["Warm the pan.", "Stir in the butter or oil."], "butter/oil"),
                ("Warm the plates. Serve with rice, pasta or bread.", ["Warm the plates.", "Serve with rice.", "Serve with pasta or bread."],
                 ["Warm the plates.", "Serve with rice, pasta or bread."], "rice, pasta or bread"),
                ("Swap the butter for margarine and stir. Warm the pan.", ["Stir in the butter.", "Warm the pan."], ["Swap the butter for margarine.", "Stir.", "Warm the pan."],
                 "Swap the butter for margarine")):
            with self.subTest(text):
                asked = self.chats()
                self.ai.replies += [answer({1: lost}), answer({1: good})]
                made = easy.make(comp.ai, recipe([text]))
                fix = json.loads(self.ai.requests[-1]["body"]["messages"][1]["content"])["data"]["fix"]["1"]
                self.assertIn(f'keep the whole choice "{whole}" in one action', fix)
                self.assertEqual((self.chats() - asked, [i["text"] for i in made["items"] if i["from"]], made["ownWords"]), (2, good, []))
                self.ai.replies += [answer({1: lost})] * 3
                made = easy.make(comp.ai, recipe([text]))
                self.assertEqual((self.chats() - asked, made["ownWords"]), (5, [1]))
                self.assertIn(whole, " ".join(i["text"] for i in made["items"]))

    def test_adhd_takes_its_own_line_when_the_ai_loses_a_choice(self):
        comp = self.easy_only()
        for text, said, kept in (
                ("Now slowly add the milk, cream or yogurt to the big bowl with the flour.", "Slowly add milk or cream.", "milk, cream or yogurt"),
                ("Now gently stir the butter/oil into the big bowl with the flour.", "Gently stir in butter.", "butter/oil"),
                ("Now go ahead and swap the butter for margarine in the big bowl.", "Use butter.", "swap butter for margarine")):
            with self.subTest(text):
                asked = self.chats()
                self.ai.replies.append(answer({1: [said]}))
                made = easy.make(comp.ai, recipe([text]), "adhd")
                self.assertEqual(self.chats() - asked, 1)
                self.assertIn(kept, " ".join(i["text"] for i in made["items"]).lower())

    def test_a_small_detail_that_is_gone_is_a_warning(self):
        comp = self.easy_only()
        text = "Warm the pan. Add the beaten eggs and stir gently."
        for style in ("standard", "adhd"):
            for said, lines, warned in ((["Warm the pan.", "Add the beaten eggs.", "Stir the eggs gently."], ["2 eggs"], []),
                                        (["Warm the pan.", "Add the eggs.", "Stir the eggs gently."], ["2 eggs"], ["The recipe says “beaten egg”, and this version does not"]),
                                        (["Warm the pan.", "Add the eggs.", "Stir the eggs gently."], ["2 eggs, beaten"], [])):
                with self.subTest(said, style=style, lines=lines):
                    asked = self.chats()
                    self.ai.replies.append(answer({1: said}))
                    made = easy.make(comp.ai, recipe([text], lines), style)
                    self.assertEqual(self.chats() - asked, 1)  # never a reason to ask again
                    self.assertEqual(made["ownWords"], [])
                    if style == "standard":
                        self.assertEqual([i["text"] for i in made["items"] if i["from"]], said)
                        self.assertEqual(made["warnings"], warned)

    def test_what_the_warning_about_a_detail_says(self):
        items = [{"text": "Get the butter to room temperature.", "from": 0}, {"text": "Beat the butter.", "from": 1}, {"text": "Mix the flour.", "from": 2}, {"text": "Bake until golden.", "from": 2}]
        steps = [{"text": "Beat the room temperature butter."}, {"text": "Sift the flour. Bake until just golden."}]
        self.assertEqual(easy._check_whole(steps, [], items, "en")[0], ["The recipe says “sift”, and this version does not", "The recipe says “just golden”, and this version says “golden”"])
        self.assertEqual(easy._check_whole(steps, [], items, "de")[0], [])

    def test_edited_recipe_is_refused_and_rejected_is_remembered(self):
        comp, r = self.made()
        self.fake.recipes[r["slug"]]["recipeInstructions"][0]["text"] = "Something else."
        with self.assertRaises(Outdated):
            self.apply(comp, r)
        easy.reject(self.store, r)
        self.assertTrue(self.store.was_rejected(r["id"], easy.basis(r)))
        self.assertEqual(self.store.waiting(), [])

    def test_other_capitals_in_a_food_are_no_edit(self):
        """The page Names of foods: Mealie shows the new name in the recipe, and nobody changed the recipe."""
        comp, r = self.made()
        [saved], live = self.store.waiting(), self.fake.recipes[r["slug"]]
        live["recipeIngredient"][0]["food"] = {"id": "f", "name": "Best Flour"}
        linked = easy.basis(live)
        self.assertFalse(easy.same_basis(saved["basis"], linked))  # another line than it was made from
        self.store.save({**saved, "basis": linked})
        live["recipeIngredient"][0]["food"]["name"] = "best flour"
        self.assertNotEqual(easy.basis(live), linked)
        comp.cycle()
        self.assertEqual(len(self.store.waiting()), 1)
        self.apply(comp, r)
        self.assertTrue(self.the_copy())

    def test_dry_run_makes_nothing(self):
        comp, r = self.made()
        done = self.apply(comp, r, dry_run=True)
        self.assertTrue(done.dry_run)
        self.assertEqual((len(self.fake.recipes), len(self.store.waiting()), self.fake.cookbooks, self.fake.tags), (1, 1, [], []))

    def test_a_failed_write_deletes_the_half_made_copy(self):
        comp, r = self.made()
        self.fake.fail_next("PATCH", "/api/recipes/", 500, times=5)
        with self.assertRaises(easy.CopyUnfinished) as caught:
            self.apply(comp, r)
        self.assertIn("deleted again", str(caught.exception))
        self.assertEqual((len(self.fake.recipes), self.store.pairs(), len(self.store.waiting())), (1, {}, 1))

    def test_a_copy_that_cannot_be_deleted_is_named(self):
        comp, r = self.made()
        self.fake.fail_next("PATCH", "/api/recipes/", 500, times=5)
        self.fake.fail_next("DELETE", "/api/recipes/", 500)
        with self.assertRaises(easy.CopyUnfinished) as caught:
            self.apply(comp, r)
        self.assertIn("unfinished copy", str(caught.exception))
        self.assertTrue(self.store.is_copy(self.the_copy()))

    def again(self, comp, r):
        self.ai.replies.append(answer(GOOD_EASY))
        return easy.suggest(comp.ai, self.store, comp.client.get_recipe(r["id"]))

    def test_a_second_approve_replaces_the_steps_and_never_makes_a_second_copy(self):
        comp, r = self.made()
        self.apply(comp, r)
        first = self.the_copy()["id"]
        self.assertTrue(self.again(comp, r)["replaces"])
        with self.assertRaises(easy.NeedsReplace):
            self.apply(comp, r)
        self.assertTrue(self.apply(comp, r, replace=True).replaced)
        self.assertEqual((len(self.fake.recipes), self.the_copy()["id"]), (2, first))
        undo(comp.client, SnapshotStore(self.data), first)  # the new steps go back
        self.assertEqual(self.the_copy()["extras"]["mealieCompanionEasyOf"], r["id"])
        self.assertTrue(undo(comp.client, SnapshotStore(self.data), first).removed)  # and then the copy goes
        self.assertEqual((len(self.fake.recipes), self.store.pairs()), (1, {}))

    def test_a_copy_deleted_in_mealie_is_forgotten(self):
        comp, r = self.made()
        self.apply(comp, r)
        del self.fake.recipes[self.the_copy()["slug"]]
        self.again(comp, r)
        self.assertFalse(self.apply(comp, r).replaced)

    def test_undo_removes_the_copy_only_if_nobody_edited_it(self):
        comp, r = self.made()
        self.apply(comp, r)
        live = self.the_copy()
        live["updatedAt"] = self.fake.now()
        for force in (False, True):
            with self.assertRaises(UndoRefused):
                undo(comp.client, SnapshotStore(self.data), live["id"], force=force)
        self.assertEqual(len(self.fake.recipes), 2)

    def test_undo_of_a_copy_that_was_never_confirmed_says_so(self):
        comp, r = self.made()
        self.apply(comp, r)
        copy_id = self.the_copy()["id"]
        store = SnapshotStore(self.data)
        path = store.history(copy_id)[-1][0]
        store.update(path, status="pending", updatedAtAfter=None)  # stopped before Mealie's answer came
        with self.assertRaisesRegex(UndoRefused, "could not finish noting"):
            undo(comp.client, store, copy_id)
        self.assertEqual(len(self.fake.recipes), 2)

    def test_a_locked_recipe_of_someone_else_is_left_as_it_is(self):
        self.fake.user["admin"] = False
        comp = self.easy_only()
        comp.cycle()
        r = self.fake.add_recipe("Locked Cake", ["1 cup butter"], steps=STEPS, owner="someone-else", locked=True)
        before = json.dumps(self.fake.recipes[r["slug"]], sort_keys=True)
        comp.cycle()
        self.later(comp, 2)
        self.assertEqual((self.store.waiting(), self.chats(), len(self.fake.recipes)), ([], 0, 1))
        self.assertEqual(json.dumps(self.fake.recipes[r["slug"]], sort_keys=True), before)

    def test_writing_stopped_makes_no_copy(self):
        comp, r = self.made()
        stop_writes(self.data, "odd answer", utc_now())
        out = io.StringIO()
        self.assertEqual(commands.easy_apply_cmd(comp.config, r["slug"], out, comp.client), commands.REFUSED)
        self.assertIn("writing is stopped", out.getvalue())
        self.assertEqual((len(self.fake.recipes), len(self.store.waiting())), (1, 1))

    def test_waits_while_new_steps_wait(self):
        comp = self.companion(easy=True, easy_for="new")
        r = self.new_recipe(comp)
        self.ai.replies.append(json.dumps(test_loop_ai.GOOD))
        comp.cycle()
        self.later(comp, 2)
        self.assertEqual((self.chats(), self.store.waiting()), (1, []))
        self.assertIn(r["id"], self.state()["easy"])

    def test_ai_down_keeps_it_waiting(self):
        comp = self.easy_only()
        r = self.new_recipe(comp)
        self.ai.down = True
        comp.cycle()
        self.ai.down = False
        self.ai.replies.append(answer(GOOD_EASY))
        self.later(comp, 11)
        self.assertEqual(len(self.store.waiting()), 1)
        self.assertEqual((self.state()["aiWaiting"], self.state()["easy"]), ({}, {}))

    def test_commands(self):
        comp = self.easy_only()
        r = self.fake.add_recipe("Butter Cake", steps=STEPS)
        config, out = comp.config, io.StringIO()
        self.ai.replies.append(answer(GOOD_EASY))
        self.assertEqual(commands.easy_suggest_cmd(config, r["slug"], out, comp.client, comp.ai), commands.OK)
        self.assertEqual(commands.easy_show_cmd(config, r["slug"], out, comp.client), commands.OK)
        commands.easy_list_cmd(config, out)
        self.assertEqual(commands.easy_apply_cmd(config, r["slug"], out, comp.client), commands.OK)
        self.assertIn("The original is unchanged", out.getvalue())
        made = self.the_copy()
        self.assertEqual(commands.undo_cmd(config, made["slug"], False, out, comp.client), commands.OK)
        self.assertIn("Removed the copy", out.getvalue())
        self.assertEqual(commands.easy_reject_cmd(config, r["slug"], out, comp.client), commands.REFUSED)


    def test_the_name_of_a_copy_is_never_cleaned(self):
        comp, r = self.made()
        self.apply(comp, r)
        copy_ = self.the_copy()
        self.companion(cleanup=False, easy=True, title_remove_words="Easy, follow, Cookies").cycle()
        self.assertEqual(self.the_copy()["name"], copy_["name"])
        self.assertNotIn(copy_["id"], [s["recipeId"] for s in TitleStore(self.data).waiting()])
        out = io.StringIO()
        config = self.companion(easy=True, title_remove_words="Easy").config
        self.assertEqual(commands.titles_apply_cmd(config, copy_["slug"], out, client=comp.client), commands.REFUSED)
        self.assertEqual(titles.clean_title("Pie (Easy to follow)", ["Easy", "follow"], "anywhere"),
                         "Pie (Easy to follow)")

    def test_a_renamed_original_keeps_its_pair_and_what_waits(self):
        comp, r = self.made()
        self.apply(comp, r)
        rid, original = r["id"], comp.client.get_recipe(r["id"])
        self.ai.replies.append(answer(GOOD_EASY))
        easy.suggest(comp.ai, self.store, original)
        titles.follow_rename(self.data, original, {**original, "slug": "new-name", "name": "New name"})
        self.assertEqual(self.store.get(rid)["slug"], "new-name")
        self.assertIsNotNone(self.store.pair(rid))

    def lose_the_answer(self):
        self.fake.fail_next("POST", "/api/recipes/", "lost", times=1)

    def test_a_duplicate_without_an_answer_is_recognised_and_finished(self):
        comp, r = self.made()
        self.lose_the_answer()
        with self.assertRaises(HttpError):
            self.apply(comp, r)
        made = self.the_copy()
        self.assertTrue(easy.EasyStore(self.data).is_copy(comp.client.get_recipe(made["id"])))
        count = len(self.fake.recipes)
        self.later(comp, 5)
        self.assertEqual(comp.state.ai_waiting, {})
        self.apply(comp, r)
        self.assertEqual(len(self.fake.recipes), count)
        self.assertEqual(self.store.pair(r["id"])["copyId"], made["id"])
        self.assertEqual(self.the_copy()["extras"]["mealieCompanionEasyOf"], r["id"])

    def test_an_edited_unfinished_copy_is_named_and_never_doubled(self):
        comp, r = self.made()
        self.lose_the_answer()
        with self.assertRaises(HttpError):
            self.apply(comp, r)
        self.the_copy()["recipeInstructions"][0]["text"] = "My own words."
        count = len(self.fake.recipes)
        with self.assertRaises(easy.CopyUnfinished) as caught:
            self.apply(comp, r)
        self.assertIn("(Easy to follow)", str(caught.exception))
        self.assertEqual(len(self.fake.recipes), count)

    def test_a_duplicate_that_never_happened_is_not_retried_at_once(self):
        comp, r = self.made()
        self.fake.fail_next("POST", "/api/recipes/", "drop", times=1)
        with self.assertRaises(HttpError):
            self.apply(comp, r)
        with self.assertRaises(easy.CopyUnfinished):
            self.apply(comp, r)
        with self.assertRaises(easy.CopyUnfinished):  # waiting for a dripping answer took 2 of these minutes
            self.apply(comp, r, now=lambda: utc_now() + timedelta(minutes=3))
        later = lambda: utc_now() + timedelta(minutes=5)
        self.apply(comp, r, now=later)
        self.the_copy()

    def test_adhd_uses_a_shorter_line_only_when_nothing_is_lost(self):
        r = recipe(["Add the flour a little at a time while you keep stirring the whole mixture gently."])
        rules = "Add flour a little at a time while you keep stirring whole mixture gently."
        comp = self.easy_only()
        for said, expected in ((["Add the flour slowly.", "Keep stirring gently."], rules),  # not one line for one
                               (["Add the flour slowly."], rules)):
            self.ai.replies.append(answer({1: said}))
            asked = len(self.ai.requests)
            made = easy.make(comp.ai, r, "adhd")
            self.assertEqual((len(self.ai.requests) - asked, [i["text"] for i in made["items"]]), (1, [expected]))

    def test_a_new_version_has_a_comma_before_the_sign_in_both_styles(self):
        r = recipe(["Bake the bread for 30 minutes until golden."], name="Bread")
        comp = self.easy_only()
        for style in ("standard", "adhd"):
            self.ai.replies.append(answer({1: ["Bake the bread for 30 minutes until golden."]}))
            made = easy.make(comp.ai, r, style)
            [line] = [i["text"] for i in made["items"] if i["from"]]
            self.assertIn("30 minutes, until golden.", line, style)
            self.assertEqual(made["ownWords"], [], style)

    def test_another_language_is_said_on_the_card(self):
        for steps, name, plain in (
                (["Die Butter mit dem Zucker und den Eiern verrühren."], "Kuchen mit Zimt", False),
                (["Mix the butter and the sugar until it is soft."], "Cake", True)):
            saved = {"items": [], "language": easy.language(recipe(steps, name=name))}
            self.assertEqual(easy.card(saved)["note"] == "", plain)

    def test_pictures_and_links_in_a_step_come_along(self):
        picture = '<img src="/api/media/recipes/1234/assets/a.png" width="300">'
        r = recipe([f"{picture} Stir the soup. ![how](https://x.example/2.png)",
                    "Make [the stock](https://x.example/stock) and add <b>2 cups</b> of it."])
        comp = self.easy_only()
        self.ai.replies.append(answer({1: ["Stir the soup."], 2: ["Make the stock.", "Add 2 cups of it."]}))
        items = easy.make(comp.ai, r)["items"]
        sent = self.ai.requests[-1]["body"]["messages"][-1]["content"]
        self.assertNotIn("<img", json.dumps(sent))
        self.assertNotIn("x.example", json.dumps(sent))
        steps = easy.build_steps(r, items, r)
        texts = [s["text"] for s in steps]
        for part in (picture, "![how](https://x.example/2.png)", "[the stock](https://x.example/stock)"):
            self.assertEqual(sum(part in x for x in texts), 1, (part, texts))
        for plain in [i["text"] for i in items]:
            self.assertNotIn("<", plain.replace(picture, ""))

    def test_a_step_that_is_only_a_picture_stays(self):
        r = recipe(["Stir the soup.", "![done](https://x.example/done.png)"])
        items = [{"title": "", "text": "Stir the soup.", "from": 1}]
        self.assertIn("done.png", easy.build_steps(r, items, r)[-1]["text"])

    def test_a_recipe_that_is_too_long_is_not_offered_again_and_again(self):
        comp = self.easy_only()
        r = recipe([f"Stir {n}." for n in range(41)])
        with self.assertRaises(easy.NothingToEase):
            easy.suggest(comp.ai, self.store, {**r, "updatedAt": "x"})
        self.assertIn(r["id"], self.store.turned_down())

    def test_a_write_without_an_answer_can_be_approved_again(self):
        comp, r = self.made()
        original = json.dumps(self.fake.recipes[r["slug"]], sort_keys=True)
        self.fake.fail_next("PATCH", "/api/recipes/", "lost", times=1)
        with self.assertRaises(Exception):
            self.apply(comp, r)
        count = len(self.fake.recipes)
        self.apply(comp, r)
        self.assertEqual(len(self.fake.recipes), count)
        self.assertEqual(self.store.waiting(), [])
        self.assertNotIn("unfinished", self.store.pair(r["id"]))
        self.assertEqual(json.dumps(self.fake.recipes[r["slug"]], sort_keys=True), original)

    def test_stopped_between_the_copy_and_the_write_is_finished_later(self):
        comp, r = self.made()

        class Stopped(BaseException):
            pass

        with mock.patch.object(easy, "apply_change", side_effect=Stopped):
            with self.assertRaises(Stopped):
                self.apply(comp, r)
        count = len(self.fake.recipes)
        self.apply(comp, r)
        self.assertEqual(len(self.fake.recipes), count)
        self.assertEqual(self.the_copy()["extras"]["mealieCompanionEasyOf"], r["id"])
        self.assertEqual([h["createdCopyOf"] for _, h in SnapshotStore(self.data).history(self.the_copy()["id"])
                          if h.get("createdCopyOf")][-1], r["id"])

    def test_original_edited_while_mealie_copies_it(self):
        comp, r = self.made()
        original = json.dumps(self.fake.recipes[r["slug"]], sort_keys=True)
        duplicate = comp.client.duplicate_recipe

        def edited(slug, name):
            made = duplicate(slug, name)
            self.fake.recipes[r["slug"]]["recipeInstructions"][0]["text"] = "Changed just now."
            return made

        with mock.patch.object(comp.client, "duplicate_recipe", edited):
            with self.assertRaises(Outdated):
                self.apply(comp, r)
        self.assertEqual(list(self.fake.recipes), [r["slug"]])
        self.assertIsNone(self.store.pair(r["id"]))

    def test_the_tag_of_the_copies_is_companions_own(self):
        self.assertIn("Easy to follow", self.easy_only().config.own_tags)

    def test_tag_and_cookbook_failures(self):
        comp, r = self.made()
        self.fake.fail_next("GET", "/api/organizers/tags", 500, times=10)
        with self.assertRaises(HttpError):
            self.apply(comp, r)
        self.assertEqual(len(self.fake.recipes), 1)
        self.fake.faults.clear()
        self.fake.fail_next("POST", "/api/households/cookbooks", 500)
        done = self.apply(comp, r, cookbook="Easy to follow")
        self.assertIn("could not be made", done.notes[0])

    def test_damaged_files_are_put_aside(self):
        comp, r = self.made()
        self.apply(comp, r)
        self.store.root.mkdir(exist_ok=True)
        (self.store.root / ("b" * 8 + ".json")).write_text("{half")
        self.assertEqual(self.store.waiting(), [])
        self.assertEqual(len(damaged_copies(self.store.root / ("b" * 8 + ".json"))), 1)
        self.store.pairs_file.write_text("[]")
        self.assertEqual(self.store.pairs(), {})
        self.assertEqual(len(damaged_copies(self.store.pairs_file)), 1)
        self.assertTrue(self.store.is_copy(self.the_copy()))  # by the marker


class EasyPageTest(WebTest):
    def setUp(self):
        super().setUp()
        self.ai = FakeAI().__enter__()
        self.addCleanup(self.ai.__exit__)

    def start(self, **env):
        self.connected(AI_BASE_URL=self.ai.url, AI_MODEL="fake-model", **{"EASY": "true", **env})
        return self.signed_in()

    def finished(self, b):
        for _ in range(200):
            if not self.page.jobs.busy():  # first: a page from before the end says less
                return b.get("/easy").text
            time.sleep(0.05)
        self.fail("the job did not end")

    def recipe(self, name="Butter Cake"):
        return self.fake.add_recipe(name, ["1 cup butter"], steps=STEPS)

    def test_off_has_no_page_and_no_menu_item(self):
        b = self.start(EASY="false")
        self.assertEqual(b.get("/easy").status_code, 404)
        self.assertNotIn('href="/easy"', b.get("/waiting").text)

    def test_find_make_approve_on_the_card_and_remove_on_history(self):
        b = self.start()
        r = self.recipe()
        self.assertIn('href="/easy"', b.get("/").text)
        self.assertIn("Make an easy version", b.get("/easy?find=butter").text)
        self.ai.replies.append(answer(GOOD_EASY))
        b.post("/easy", {"do": "make", "id": r["id"], "name": r["name"]})
        self.assertIn("waits for your OK", self.finished(b))
        page = b.get("/waiting").text
        for words in ("Easy to follow version of", "Grease the pan first.", "Approve makes a copy", "Suggest again"):
            self.assertIn(words, page)
        done = html.unescape(self.click(b, "approve"))
        self.assertIn("is in Mealie now. The original is unchanged.", done)
        self.assertEqual(len(self.fake.recipes), 2)

        self.ai.replies.append(answer(GOOD_EASY))  # a second one: the card asks before it replaces
        b.post("/easy", {"do": "make", "id": r["id"], "name": r["name"]})
        self.finished(b)
        self.assertIn("Replace the copy&#39;s steps", b.get("/waiting").text)
        self.assertIn("has the new steps", self.click(b, "approve", choose="yes", on="replace"))
        self.assertEqual(len(self.fake.recipes), 2)

        for words in ("Undo this change to", "Remove the copy"):  # back to the first steps, then away with it
            change = re.search(r'name="id" value="([^"]+)"><button[^>]*aria-label="Undo for', b.get("/history").text).group(1)
            self.assertIn(words, b.post("/history", {"do": "ask", "id": change}).text)
            b.post("/history", {"do": "undo", "id": change})
        self.assertEqual(list(self.fake.recipes), [r["slug"]])

    def test_older_recipes_are_counted_first_and_done(self):
        b = self.start()
        self.recipe("One"), self.recipe("Two")
        self.assertIn("Count them", b.get("/easy").text)
        self.assertEqual(self.ai.requests, [])
        self.assertIn("2 recipes have no easy version", b.get("/easy?count=1").text)
        self.ai.replies += [answer(GOOD_EASY), "not json"]
        b.post("/easy", {"do": "older"}, page="/easy?count=1")
        self.assertIn("1 version waits for your OK", self.finished(b))
        self.assertIn("Every recipe has an easy version", b.get("/easy?count=1").text)

    def test_what_waited_is_not_said_after_the_answer(self):
        b = self.start()
        for do in ("approve", "reject"):
            r = self.recipe(f"Cake to {do}")
            self.ai.replies.append(answer(GOOD_EASY))
            b.post("/easy", {"do": "make", "id": r["id"], "name": r["name"]})
            self.assertIn(f"A version of Cake to {do} waits for your OK.", self.finished(b))
            self.click(b, do)
            page = b.get("/easy").text
            self.assertNotIn(f"A version of Cake to {do}", page)
            self.assertNotIn("Open the Waiting page", page)

    def test_a_batch_counts_what_still_waits(self):
        b = self.start()
        for name in ("One", "Two", "Three"):
            self.recipe(name)
        self.ai.replies += [answer(GOOD_EASY), answer(GOOD_EASY), "not json"]
        b.post("/easy", {"do": "older"}, page="/easy?count=1")
        self.assertIn("2 versions wait for your OK.", self.finished(b))
        self.click(b, "reject")
        page = b.get("/easy").text
        self.assertIn("1 version waits for your OK.", page)
        self.assertIn("Open the Waiting page", page)
        self.click(b, "approve")
        page = b.get("/easy").text
        self.assertNotIn("version waits for your OK.", page.replace("each version waits", ""))
        self.assertNotIn("Open the Waiting page", page)
        self.assertIn("did not pass the checks", page)  # what went wrong stays to read

    def test_dry_run_says_what_would_happen(self):
        b = self.start(DRY_RUN="true")
        r = self.recipe()
        self.ai.replies.append(answer(GOOD_EASY))
        b.post("/easy", {"do": "make", "id": r["id"], "name": r["name"]})
        self.finished(b)
        self.assertIn("would be made", self.click(b, "approve"))
        self.assertEqual(len(self.fake.recipes), 1)

    def test_without_the_approve_permission_there_is_no_page(self):
        b = self.start()
        r = self.recipe()
        robin = self.signed_in("robin")
        uid = next(u for u, p in self.page.people.load()["people"].items() if p["username"] == "robin")
        self.page.people.save_person(uid, NO_ACCESS, {k: k == SEE for k in PERMISSIONS},
                                     person_mark(self.page.people.load(), uid))
        self.assertEqual(robin.get("/easy").status_code, 403)
        self.assertNotIn('href="/easy"', robin.get("/").text)
        robin.raw_post("/easy", {"do": "older"})
        robin.raw_post("/easy", {"do": "make", "id": r["id"], "name": r["name"]})
        self.assertFalse(self.page.jobs.busy())
        self.assertEqual(self.ai.requests, [])
        self.assertIn("Make an easy version", b.get("/easy?find=butter").text)

    def test_writing_stopped_is_refused_on_the_card(self):
        b = self.start()
        r = self.recipe()
        self.ai.replies.append(answer(GOOD_EASY))
        b.post("/easy", {"do": "make", "id": r["id"], "name": r["name"]})
        self.finished(b)
        stop_writes(self.data, "odd answer", utc_now())
        self.assertIn("has stopped changing recipes", self.click(b, "approve"))
        self.assertEqual(len(self.fake.recipes), 1)

    def batch(self, **about):
        job = Job("easy", about={"stop": False, **about})
        config = load_saved(self.data)
        client = MealieClient(self.fake.url, config.token)
        return job, easy_page.batch(config, AiClient.from_config(config), client, job)

    def test_older_recipes_stop_go_on_after_a_restart_and_wait_while_the_ai_is_paused(self):
        self.start()
        self.recipe("One"), self.recipe("Two")
        self.assertIn("Stopped, as you asked", self.batch(stop=True)[1]["text"])
        ai_pause.start(self.data, "", "", 30, utc_now())
        with self.assertRaises(AiPaused):  # the page then waits: tests/test_smooth_pause.py
            self.batch()
        self.assertEqual(self.ai.requests, [])
        ai_pause.end(self.data, utc_now())
        self.ai.replies.append(answer(GOOD_EASY))
        real = easy.suggest

        def once(*args, **kwargs):  # "Stop" pressed while the first recipe is being done
            found = real(*args, **kwargs)
            job.about["stop"] = True
            return found
        job = Job("easy", about={"stop": False})
        config = load_saved(self.data)
        with mock.patch.object(easy, "suggest", once):
            easy_page.batch(config, AiClient.from_config(config), MealieClient(self.fake.url, config.token), job)
        self.assertEqual(len(easy.EasyStore(self.data).waiting()), 1)
        self.ai.replies.append(answer(GOOD_EASY))  # a new start: only the one that is left
        job, result = self.batch()
        self.assertEqual((job.total, len(easy.EasyStore(self.data).waiting())), (1, 2))

    def click(self, b, do, **more):
        page = b.get("/waiting").text
        found = dict(re.findall(r'name="(id|seen)" value="([^"]+)"', page))
        b.post("/waiting", {"do": do, **found, **more})
        return b.get("/waiting").text


# the tests of the clean-up loop are not run a second time from here
for _name in [n for n in dir(test_loop_ai.AiStageTest) if n.startswith("test_")]:
    if _name not in EasyTest.__dict__:
        setattr(EasyTest, _name, None)

if __name__ == "__main__":
    unittest.main()

    def test_one_recipe_that_mealie_cannot_give_does_not_stop_the_older_ones(self):
        b = self.start()
        bad = self.recipe("One")
        self.recipe("Two")
        self.fake.fail_next("GET", f"/api/recipes/{bad['id']}", 500, times=20)
        self.ai.replies.append(answer(GOOD_EASY))
        b.post("/easy", {"do": "older"})
        page = html.unescape(self.finished(b))
        self.assertIn("1 version waits", page)
        self.assertIn("One: Mealie could not give this recipe.", page)

    def test_no_token_no_permission_and_a_name_with_html(self):
        b = self.start()
        r = self.recipe("<script>alert(1)</script> Cake")
        self.assertNotIn("<script>alert(1)", b.get("/easy?find=Cake").text)
        self.assertGreaterEqual(b.raw_post("/easy", {"do": "make", "id": r["id"], "name": r["name"]}).status_code, 400)
        self.assertEqual(self.ai.requests, [])
        self.ai.replies.append(answer(GOOD_EASY))
        b.post("/easy", {"do": "make", "id": r["id"], "name": r["name"]})
        self.finished(b)
        self.assertNotIn("<script>alert(1)", b.get("/waiting").text)
