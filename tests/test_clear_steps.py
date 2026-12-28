"""CLEANUP_KEEP_CLEAR: a step that is clear already keeps its words, and a choice stays word for word."""

import contextlib
import copy
import io
import json
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace

from companion import choices, clear_steps
from companion.cleanup_feature import (TASKS, CleanupRefused, NoChange, SuggestionRejected, SuggestionStore, _checked, apply_suggestion, chosen_steps,
                                       follow_recipe, make_suggestion, nothing_to_check)
from companion.__main__ import main
from companion.mealie import MealieClient
from companion.store import SnapshotStore
from companion.writer import undo
from tests.clear_steps import CLEAR, CLEAR_CHOICE, MESSY, MESSY_CHOICE
from tests.fake_ai import FakeAI
from tests.fake_mealie import TOKEN, FakeMealie


def answer(*steps, additions=()):
    return {"steps": [{"text": text, "from": list(sources)} for text, *sources in steps], "additions": list(additions)}


class IsClearTest(unittest.TestCase):
    def test_the_made_up_steps(self):
        for text in (*CLEAR, *CLEAR_CHOICE):
            self.assertTrue(clear_steps.is_clear(text), text)
        for text in (*MESSY, *(old for old, _, _ in MESSY_CHOICE)):
            self.assertFalse(clear_steps.is_clear(text), text)

    def test_not_a_step_or_not_english(self):
        for text in ("", "  ", None, "Sauce", "For the sauce:", "FOR THE DOUGH", "Die Butter in einer Pfanne schmelzen.", "Combine la harina y el azúcar.",
                     "Reduce el fuego a bajo.", "<p>Add the milk.</p>", "Add the milk.\nStir.", "Heat the oil in a pan. Add the onions. Add the garlic. Stir.",
                     "Drain the beans and rinse them add them to the pot.", "Toast the nuts first.", "Mix."):
            self.assertFalse(clear_steps.is_clear(text), text)

    def test_long_text_is_fast(self):
        start = time.monotonic()
        for text in ("Add the milk and " * 9000, "Add a or b, " * 5000, "In a, " * 9000, "a " * 140 + "."):
            self.assertFalse(clear_steps.is_clear(text))
        for text in ("milk, cream or " * 300, "a/b/" * 700, "2 hours or " * 400, "swap a for b instead of " * 100):
            choices.put_right([text], [text + "x"], [[1]])
        self.assertLess(time.monotonic() - start, 10)


class PutRightTest(unittest.TestCase):
    def one(self, old, new):
        [text], wrong = choices.put_right([old], [new], [[1]])
        return text, wrong.get(0)

    def test_the_old_words_in_their_place(self):
        for old, new, want in (
                ("so now add a egg white or yolk to the bowl", "Add the yolk or egg white to the bowl.", "Add the egg white or yolk to the bowl."),
                ("add the red or white wine ok", "Add the white or red wine.", "Add the red or white wine."),
                ("now add Dijon or yellow mustard", "Add yellow or Dijon mustard.", "Add Dijon or yellow mustard."),
                ("Milk or cream goes in now", "Add cream or milk now.", None),
                ("ok add milk, cream, or yogurt", "Add milk, cream or yogurt.", "Add milk, cream, or yogurt."),
                ("now add milk or cream and then butter or oil", "Add cream or milk, then oil or butter.", "Add milk or cream, then butter or oil."),
                ("so stir with a spoon or spatula", "Spatula or spoon: stir with either.", "Spoon or spatula: stir with either."),
                ("so now add the cream (or milk) and stir", "Add cream or milk and stir.", "Add cream (or milk) and stir."),
                ("ok now melt the butter, or margarine for a vegan version, and mix that in", "Melt the butter or margarine (for a vegan version) and mix it in.",
                 "Melt the butter, or margarine for a vegan version, and mix it in.")):
            text, wrong = self.one(old, new)
            self.assertEqual((text, wrong is None), (want or new, want is not None), (old, new))

    def test_not_when_the_sentence_could_break(self):
        for old, new in (("put it in a loaf pan or muffin tin", "Put it in an oiled muffin tin or loaf pan."),
                         ("put it in an iron pan or skillet", "Put it in a skillet or iron pan."),
                         ("wine or broth goes with it, add wine or broth", "Add both broth or wine."),
                         ("serve with chicken or beef", "Serve with beef or chicken broth."),
                         ("add milk or cream", "Add cream or milk. Later add cream or milk again."),
                         ("melt the butter, or margarine for a vegan version", "Melt the margarine for a vegan version, or butter."),
                         ("melt the butter, or margarine for a vegan version", "Melt the butter or margarine."),
                         ("chill for 2 hours or overnight", "Chill overnight or for 2 hours."),
                         ("so pour into one large dish or two small ones", "Pour into two small dishes or one large one."),
                         ("so cover with a lid or some foil", "Cover with some foil or a lid."),
                         ("use a spoon or your fingers", "Use your fingers or a spoon."),
                         ("swap the chicken for tofu", "Swap the tofu for chicken.")):
            text, wrong = self.one(old, new)
            self.assertEqual((text, wrong), (new, []), (old, new))

    def test_what_is_gone_is_named(self):
        self.assertEqual(self.one("chill for 2 hours or overnight", "Chill for 2 hours.")[1], ["overnight"])
        self.assertEqual(self.one("swap the chicken for tofu", "Use chicken.")[1], ["tofu"])
        self.assertEqual(self.one("chill for 2 hours or overnight", "Chill for 2 Hours  or overnight.")[1], None)


STEPS = ["Season with salt and pepper.", "So now you want to go ahead and add in the milk, cream or yogurt", "Stir in the remaining sugar.", "Bake at 350°F for 25 minutes."]
AI = answer(("Season the pasta with salt and black pepper.", 1), ("Add the yogurt, milk or cream.", 2), ("Add the remaining sugar and stir.", 3), ("Bake for 25 minutes at 350°F.", 4))
WANT = [STEPS[0], "Add the milk, cream or yogurt.", *STEPS[2:]]


class ClearStepsTest(unittest.TestCase):
    def setUp(self):
        self.fake = FakeMealie().start()
        self.addCleanup(self.fake.stop)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.store_dir = Path(tmp.name)
        self.client = MealieClient(self.fake.url, TOKEN)
        self.store, self.suggestions = SnapshotStore(Path(tmp.name)), SuggestionStore(Path(tmp.name))
        self.use(STEPS)

    def use(self, steps, ingredients=("1 cup sugar",)):
        self.slug = self.fake.add_recipe(f"Pudding {len(self.fake.recipes)}", list(ingredients), steps=list(steps))["slug"]

    def recipe(self):
        return self.client.get_recipe(self.slug)

    def save(self, reply, keep_clear=True, level="normal", put_back=True):
        r = self.recipe()
        self.suggestions.save(_checked(r, copy.deepcopy(reply), "m", level, "2026-01-01T00:00:00+00:00", [i["referenceId"] for i in r["recipeIngredient"]],
                                       put_back=put_back, keep_clear=keep_clear).data)
        return self.suggestions.get(r["id"])

    def texts(self, saved):
        return [s["text"] for s in saved["newSteps"]]

    def test_clear_steps_and_the_choice_stay(self):
        for level in TASKS:
            saved = self.save(AI, level=level)
            self.assertEqual(self.texts(saved), WANT)
            self.assertEqual((saved["kept"], saved["warnings"], saved["newWords"], nothing_to_check(saved)), ([], [], [], True))
            self.assertEqual([part["new"] for change in saved["changes"] for part in change], [[2]])

    def test_a_step_the_ai_only_says_it_joined(self):
        self.use(["Season with salt and pepper.", "Toss the pasta with the sauce.", "so now let it cool ok"])
        saved = self.save(answer(("Season the sauce with salt and pepper.", 1, 2), ("Toss the pasta with the sauce.", 2), ("Let it cool.", 3)))
        self.assertEqual(self.texts(saved), ["Season with salt and pepper.", "Toss the pasta with the sauce.", "Let it cool."])

    def test_nothing_goes_in_twice(self):
        old = ["So now you want to go ahead and add the milk or cream.", "So now you want to go ahead and add the oil or butter."]
        for new in (("Add the milk with the oil or butter.", "Add it."), ("Add it.", "Whisk in the cream or milk with the oil or butter.")):
            for foods in (("1 cup milk or cream", "2 tablespoons oil or butter"), ("1 egg",)):
                self.use(old, foods)
                with contextlib.suppress(NoChange, SuggestionRejected):
                    said = " ".join(self.texts(self.save(answer((new[0], 1), (new[1], 2)))))
                    for food in ("milk", "oil", "butter"):
                        self.assertLessEqual(said.count(food), 1, said)

    def test_a_clear_step_does_not_come_back_with_a_food_that_moved(self):
        for foods in ((), ("1 cup honey or syrup", "1 cup beans")):
            self.use(["Add the honey or syrup and stir in the parsley.", "So now you want to go ahead and add the beans and stir in the oil."], foods)
            saved = self.save(answer(("Stir in the parsley.", 1), ("Add the beans with the honey or syrup. Stir in the oil.", 2)))
            self.assertEqual(self.texts(saved), ["Stir in the parsley.", "Add the beans with the honey or syrup. Stir in the oil."])

    def test_off_is_as_it_was(self):
        saved = self.save(AI, keep_clear=False)
        self.assertEqual(self.texts(saved), [s["text"] for s in AI["steps"]])
        self.assertNotIn("keepClear", saved)

    def test_asking_the_ai(self):
        ai = SimpleNamespace(ask=lambda *a, **kw: SimpleNamespace(data=copy.deepcopy(AI), model="m"))
        self.assertEqual(self.texts(make_suggestion(ai, self.recipe(), keep_clear=True).data), WANT)
        self.assertEqual(self.texts(make_suggestion(ai, self.recipe()).data), [s["text"] for s in AI["steps"]])

    def test_the_made_up_choices(self):
        for old, new, want in MESSY_CHOICE:
            self.use([old, "so now let it cool ok"])
            saved = self.save(answer((new, 1), ("Let it cool.", 2)))
            self.assertEqual(self.texts(saved), [want or old, "Let it cool."])
        self.use(["you want to chill it for 2 hours or overnight", "so now let it cool ok"])
        saved = self.save(answer(("Chill it for 2 hours.", 1), ("Let it cool.", 2)))
        self.assertEqual((self.texts(saved)[0][:3], len(saved["kept"])), ("you", 1))
        self.assertIn("“overnight”", saved["kept"][0])

    def test_shown_is_written_dry_run_and_undo(self):
        saved = self.save(AI)
        apply_suggestion(self.client, self.store, self.suggestions, self.recipe(), dry_run=True)
        self.assertEqual(self.fake.count("PATCH"), 0)
        apply_suggestion(self.client, self.store, self.suggestions, self.recipe())
        self.assertEqual([s["text"] for s in self.recipe()["recipeInstructions"]], self.texts(saved))
        undo(self.client, self.store, self.slug)
        self.assertEqual([s["text"] for s in self.recipe()["recipeInstructions"]], STEPS)

    def test_every_step_is_clear(self):
        self.use(CLEAR[:5])
        with self.assertRaises(NoChange):
            self.save(answer(*((f"{t[:-1]} now.", n) for n, t in enumerate(CLEAR[:5], 1)), additions=["now"]))

    def test_a_clear_step_that_moved_keeps_its_words(self):
        self.use(["so add the flour ok", "Grease the pan."])
        self.assertEqual(self.texts(self.save(answer(("Grease the pan well.", 2), ("Add the flour.", 1)))), ["Grease the pan.", "Add the flour."])

    def test_a_step_that_points_at_one_that_moved_is_left_to_the_ai(self):
        self.use(["Stir in the remaining sugar.", "so whisk half of the sugar with the milk ok"])
        moved = answer(("Whisk half of the sugar with the milk.", 2), ("Stir in the remaining sugar until smooth.", 1))
        self.assertEqual(self.texts(self.save(moved)), [s["text"] for s in moved["steps"]])

    def test_something_that_went_to_another_step_is_not_said_twice(self):
        self.use(["Add the sugar and bake for 10 minutes.", "so now let it cool ok"])
        moved = answer(("Add the sugar.", 1), ("Bake for 10 minutes. Let it cool.", 2))
        self.assertEqual(self.texts(self.save(moved)), [s["text"] for s in moved["steps"]])

    def test_work_that_is_only_said_in_the_clear_step_now_stays_said(self):
        self.use(["Grease the pan.", "so add the walnuts, toasted"])
        moved = answer(("Grease the pan. Toast the walnuts.", 1), ("Add the walnuts.", 2))
        self.assertEqual(self.texts(self.save(moved)), [s["text"] for s in moved["steps"]])

    def test_the_setting(self):
        for setting, want in (("true", WANT), ("false", [s["text"] for s in AI["steps"]])):
            with FakeAI() as ai, contextlib.redirect_stdout(io.StringIO()) as out:
                ai.replies.append(json.dumps(AI))
                env = {"MEALIE_URL": self.fake.url, "MEALIE_TOKEN": TOKEN, "DRY_RUN": "false", "DATA_DIR": str(self.store_dir), "LOG_LEVEL": "WARNING",
                       "AI_MODEL": "m", "AI_BASE_URL": ai.url, "CLEANUP_KEEP_CLEAR": setting}
                self.assertEqual(main(["suggest", self.slug], env), 0, out.getvalue())
            self.assertEqual(self.texts(self.suggestions.get(self.recipe()["id"])), want)

    def test_joined_and_split_steps_are_as_before(self):
        self.use(["Add the sugar.", "Stir in the milk.", "so now let it cool ok"])
        joined = answer(("Add the sugar and stir in the milk.", 1, 2), ("Let it cool.", 3))
        self.assertEqual(self.texts(self.save(joined)), [s["text"] for s in joined["steps"]])
        self.use(["Add the sugar and stir in the milk.", "so now let it cool ok"])
        split = answer(("Add the sugar.", 1), ("Stir in the milk.", 1), ("Let it cool.", 2))
        self.assertEqual(self.texts(self.save(split)), [s["text"] for s in split["steps"]])

    def test_the_preheat_line_stays(self):
        reply = {**AI, "steps": [{"text": "Preheat the oven to 350°F.", "from": [4]}, *AI["steps"]], "additions": ["Added a preheat step"]}
        saved = self.save(reply)
        self.assertEqual(self.texts(saved), ["Preheat the oven to 350°F.", *WANT])
        self.assertEqual(saved["additions"], ["Added a preheat step"])

    def test_what_the_ai_added_only_to_a_clear_step_is_not_told(self):
        saved = self.save({**AI, "additions": ["Added “pasta” to step 1", "black", "Clarified the order"]})
        self.assertEqual((saved["additions"], saved["reply"]["additions"]), (["Clarified the order"],) * 2)

    def test_together_with_an_amount_that_goes_out(self):
        self.use(["Add the sugar.", "so now stir in the sugar syrup and let it cool ok"])
        saved = self.save(answer(("Add 1 cup sugar.", 1), ("Stir in the sugar syrup and let it cool.", 2)))
        self.assertEqual((self.texts(saved), saved["kept"]), (["Add the sugar.", "Stir in the sugar syrup and let it cool."], []))
        self.use(["so add the sugar ok", "Let it cool.", "now serve it with rice or bread"])
        saved = self.save(answer(("Add 1 cup sugar.", 1), ("Leave it to cool.", 2), ("Serve with bread or rice.", 3)))
        self.assertEqual((self.texts(saved), len(saved["kept"])), (["so add the sugar ok", "Let it cool.", "Serve with rice or bread."], 1))

    def test_what_is_refused_stays_refused(self):
        wrong = answer(*((s["text"].replace("25", "35"), *s["from"]) for s in AI["steps"]))
        with self.assertRaises(SuggestionRejected):
            self.save(wrong, put_back=False)
        self.assertEqual(self.texts(self.save(wrong)), WANT)  # only the step with the wrong time goes back, see test_good_steps

    def test_a_step_that_does_not_exist(self):
        with self.assertRaises(SuggestionRejected):
            self.save(answer(*((s["text"], 9) for s in AI["steps"])))

    def test_one_change_switched_off(self):
        self.use(["so add the flour ok", "Mix well.", "now add the milk or cream"])
        saved = self.save(answer(("Add the flour.", 1), ("Mix it well.", 2), ("Add the cream or milk.", 3)))
        self.assertEqual(len(saved["changes"]), 2)
        self.assertEqual([s["text"] for s in chosen_steps(saved, self.recipe(), ["1"])], ["so add the flour ok", "Mix well.", "Add the milk or cream."])
        with self.assertRaises(CleanupRefused):
            chosen_steps(saved, self.recipe(), [])

    def test_title_and_time_go_along(self):
        steps = self.fake.recipes[self.slug]["recipeInstructions"]
        steps[3].update(title="Oven", durationSeconds=1500)
        new = self.save(AI)["newSteps"][3]
        self.assertEqual((new["title"], new["durationSeconds"], new["text"]), ("Oven", 1500, STEPS[3]))

    def test_a_heading_an_empty_step_and_another_language(self):
        self.use(["For the sauce:", "", "Die Butter schmelzen", "Add the milk."])
        saved = self.save(answer(("For the sauce, do this.", 1, 2), ("Die Butter schmelzen.", 3), ("Pour the milk.", 4)))
        self.assertEqual(self.texts(saved), ["For the sauce, do this.", "Die Butter schmelzen.", "Add the milk."])

    def test_a_waiting_suggestion_is_not_changed(self):
        old = self.save(AI, keep_clear=False)
        self.fake.recipes[self.slug]["updatedAt"] = "2030-01-01T00:00:00+00:00"
        self.assertEqual(self.texts(follow_recipe(self.suggestions, self.recipe())), self.texts(old))
        new = self.save(AI)
        self.fake.recipes[self.slug]["updatedAt"] = "2031-01-01T00:00:00+00:00"
        self.assertEqual(self.texts(follow_recipe(self.suggestions, self.recipe())), self.texts(new))


if __name__ == "__main__":
    unittest.main()
