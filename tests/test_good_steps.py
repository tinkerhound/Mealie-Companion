"""One bad step does not throw away the whole suggestion: it gets the recipe's own words back, and every check runs again."""

import copy
import json
import os
import random
import re
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace

from companion import cleanup_feature
from companion.cleanup_checks import check_suggestion
from companion.cleanup_feature import (NoChange, SuggestionRejected, SuggestionStore, _checked, apply_suggestion, chosen_steps, describe, follow_recipe,
                                       make_suggestion, nothing_to_check)
from companion.mealie import MealieClient
from companion.store import SnapshotStore
from companion.writer import undo
from tests.fake_mealie import TOKEN, FakeMealie


def answer(*steps, additions=()):
    return {"steps": [{"text": text, "from": list(sources), "uses": []} for text, *sources in steps], "additions": list(additions)}


def recipe(steps, lines=()):
    return {"id": "r", "slug": "r", "name": "Test", "updatedAt": "u", "recipeInstructions": [s if isinstance(s, dict) else {"text": s} for s in steps],
            "recipeIngredient": [{"referenceId": f"i{n}", "note": line} if isinstance(line, str) else {"referenceId": f"i{n}", **line} for n, line in enumerate(lines)]}


def check(steps, reply, lines=(), *, put_back=True, keep_clear=False, level="normal"):
    r = recipe(steps, lines)
    return _checked(r, copy.deepcopy(reply), "m", level, "2026-01-01T00:00:00+00:00", [i["referenceId"] for i in r["recipeIngredient"]],
                    put_back=put_back, keep_clear=keep_clear)


def texts(made):
    return [s["text"] for s in made.data["newSteps"]]


FIRST, LAST = "So first you go and chop up the onion.", "Then you go and serve it with the rice."
FIRST_NEW, LAST_NEW = "Chop the onion.", "Serve with the rice."


class OneBadStepTest(unittest.TestCase):
    def test_each_kind(self):
        for old, new, why in (
                ("Now stir in the cheese, and you may add the parsley if desired.", "Stir in the cheese. Add the parsley.", "something is optional"),
                ("Now stir the batter, but do not beat it hard.", "Stir the batter and beat it hard.", "a “not”"),
                ("Now pour 1/4 cup of the batter per pancake in the pan.", "Pour 1/4 cup of the batter in the pan.", "“each” or “per”"),
                ("Now go and bake it at 350 F until it is golden.", "Bake until golden.", "a temperature"),
                ("Now go and fry the beans until they are brown.", "Fry the beans over high heat until brown.", "how high the heat is"),
                ("Now let it cook for about 10 minutes.", "Cook for 10 minutes.", "“about” exact"),
                ("Now let it cook for 10 minutes.", "Cook for 12 minutes.", "a time"),
                ("Now add a pinch of the pepper to it.", "Add the pepper.", "vague amount dropped")):
            for keep_clear in (False, True):
                steps, reply = [FIRST, old, LAST], answer((FIRST_NEW, 1), (new, 2), (LAST_NEW, 3))
                with self.assertRaises(SuggestionRejected):
                    check(steps, reply, put_back=False, keep_clear=keep_clear)
                made = check(steps, reply, keep_clear=keep_clear)
                self.assertEqual(texts(made), [FIRST_NEW, old, LAST_NEW], old)
                self.assertEqual(len(made.data["kept"]), 1)
                self.assertTrue(made.data["kept"][0].startswith("Step 2 under “Now” keeps the old words: "), made.data["kept"])
                self.assertIn(why, made.data["kept"][0])
                self.assertIn(made.data["kept"][0], "\n".join(describe(made.data)))
                self.assertFalse(nothing_to_check(made.data))  # CLEANUP_AUTO: waits for an OK

    def test_an_ingredient_that_is_gone(self):
        made = check([FIRST, "Now go and mix the flour and the salt.", LAST], answer((FIRST_NEW, 1), ("Mix the flour.", 2), (LAST_NEW, 3)),
                     [{"food": {"name": "flour"}}, {"food": {"name": "salt"}}])
        self.assertEqual(texts(made)[1], "Now go and mix the flour and the salt.")
        self.assertIn("left out “salt”", made.data["kept"][0])

    def test_two_bad_steps_and_an_amount(self):
        steps = [FIRST, "Now let it cook for 10 minutes.", "Now you go and cool it down.", "Now stir, but do not beat it.", LAST, "Now go and add the sugar."]
        good = [(FIRST_NEW, 1), ("Cook for 10 minutes.", 2), ("Let it cool.", 3), ("Stir, but do not beat it.", 4), (LAST_NEW, 5), ("Add the sugar.", 6)]
        reply = answer(*good[:1], ("Cook for 12 minutes.", 2), good[2], ("Stir and beat it.", 4), *good[4:])
        made = check(steps, reply, ["1 cup sugar"])
        self.assertEqual(texts(made), [FIRST_NEW, steps[1], "Let it cool.", steps[3], LAST_NEW, "Add the sugar."])
        self.assertEqual([k[:6] for k in made.data["kept"]], ["Step 2", "Step 4"])
        made = check(steps, answer(*good[:1], ("Cook for 12 minutes.", 2), *good[2:5], ("Add 1 cup sugar.", 6)), ["1 cup sugar"])
        self.assertEqual(texts(made)[1::4], [steps[1], steps[5]])
        self.assertIn("“1 cup sugar”, and an amount in a step does not change with the servings.", made.data["kept"][1])

    def test_a_join_and_a_split_go_back_whole(self):
        steps = [FIRST, "Now let it cook for 10 minutes.", "Now stir, but do not beat it.", LAST, "Now you go and cool it down."]
        made = check(steps, answer((FIRST_NEW, 1), ("Cook for 10 minutes, then beat it.", 2, 3), (LAST_NEW, 4), ("Let it cool.", 5)))
        self.assertEqual(texts(made), [FIRST_NEW, *steps[1:3], LAST_NEW, "Let it cool."])
        self.assertIn("Steps 2 and 3 under “Now” keep the old words", made.data["kept"][0])
        steps = [FIRST, "Now let it cook for 10 minutes and then stir it, but do not beat it.", LAST]
        made = check(steps, answer((FIRST_NEW, 1), ("Cook for 10 minutes.", 2), ("Stir and beat it.", 2), (LAST_NEW, 3)))
        self.assertEqual(texts(made), [FIRST_NEW, steps[1], LAST_NEW])

    def test_a_small_detail_lost_in_a_joined_step(self):
        """The old steps come back, in their place, and the rest stays: also when they are most of a short recipe."""
        butter, flour, salt = "Cream the room temperature butter and the sugar.", "Now sift the flour in.", "Now go and add the salt."
        lines = ["1 onion", "1 cup butter", "1 cup sugar", "2 cups flour", "1 tsp salt", "1 cup rice"]
        for joined, new in (([butter, salt], "Beat the butter and sugar, then add the salt."), ([flour, salt], "Mix in the flour and salt."),
                            ([butter, flour, salt], "Beat the butter and sugar. Sift in the flour and salt.")):
            for before, after in (([FIRST], [LAST]), ([FIRST], []), ([], [LAST])):
                for keep_clear in (False, True):
                    with self.subTest(new, before=before, after=after):
                        steps, k = [*before, *joined, *after], len(before)
                        reply = answer(*((FIRST_NEW, 1) for _ in before), (new, *range(k + 1, k + len(joined) + 1)), *((LAST_NEW, len(steps)) for _ in after))
                        made = check(steps, reply, lines, keep_clear=keep_clear)
                        self.assertEqual(texts(made), [*(FIRST_NEW for _ in before), *joined, *(LAST_NEW for _ in after)])
                        self.assertEqual([s["from"] for s in made.data["reply"]["steps"]], [[n] for n in range(1, len(steps) + 1)])
                        self.assertEqual(len(made.data["kept"]), 1)
                        self.assertIn("keep the old words: the AI had left out “", made.data["kept"][0])
                        self.assertFalse(nothing_to_check(made.data))
                        self.assertEqual(json.dumps(made.data["linked"]), json.dumps(check(steps, made.data["reply"], lines, put_back=False).data["linked"]))

    def test_a_joined_step_with_more_wrong_than_a_detail(self):
        steps = [FIRST, "Cream the room temperature butter.", "Now bake it for 10 minutes."]
        self.refused(steps, answer((FIRST_NEW, 1), ("Beat the butter, then bake for 12 minutes.", 2, 3)), lines=["1 cup butter"])
        self.refused(steps[1:], answer(("Beat the butter, then bake for 10 minutes.", 1, 2)), lines=["1 cup butter"])  # nothing else is left
        three = [FIRST, "Cream the room temperature butter.", "Now sift the flour."]
        made = check(three, answer((FIRST_NEW, 1), ("Beat the butter.", 2), ("Mix the flour.", 3)), ["1 cup butter", "1 cup flour"])
        self.assertEqual(texts(made), [FIRST_NEW, *three[1:]])  # only details: also when it is two of three

    def test_titles_links_and_timers_stay(self):
        steps = [{"text": FIRST, "title": "Start"}, {"text": "Now let it cook for 10 minutes and stir.", "title": "Pan", "durationSeconds": 900,
                                                     "ingredientReferences": [{"referenceId": "i0"}], "summary": "Cook"}, {"text": LAST}]
        made = check(steps, answer((FIRST_NEW, 1), ("Cook for 10 minutes.", 2), ("Stir.", 2), (LAST_NEW, 3)), ["1 cup beans"])
        self.assertEqual(made.data["newSteps"][1], {**steps[1], "noteReferences": []})
        self.assertEqual([s.get("title") or "" for s in made.data["newSteps"]], ["Start", "Pan", ""])

    def test_nothing_goes_in_twice_or_gets_lost(self):
        """The butter went from the bad step to a good one: with only the bad one back it would be there twice."""
        steps = ["Now go and melt the butter and cook it for 10 minutes.", "Now go and add the flour.", LAST, "Now you go and cool it down.", FIRST]
        reply = answer(("Cook for 12 minutes.", 1), ("Melt the butter and add the flour.", 2), (LAST_NEW, 3), ("Let it cool.", 4), (FIRST_NEW, 5))
        for lines in ((), ("1 cup butter", "2 cups flour")):
            made = check(steps, reply, lines)
            self.assertEqual(texts(made), [*steps[:2], LAST_NEW, "Let it cool.", FIRST_NEW])

    def test_an_instruction_that_moved_in_other_words(self):
        for two, new_two, three, new_three in (
                ("Cook the pasta for 8 minutes.", "Cook the pasta for 9 minutes, then tip it into a colander.", "So now you go and drain it and then you add the butter to it.", "Add the butter."),
                ("Whisk the eggs for 2 minutes.", "Whisk the eggs for 3 minutes, then refrigerate.", "So then you go and chill the eggs and after that you add in the sugar.", "Add the sugar."),
                ("Fry the beans for 5 minutes.", "Fry the beans for 6 minutes, then let them cool down.", "Now you set them aside until they are cold and only then go and add the eggs.", "Add the eggs."),
                ("Now add the milk and beat it for 2 minutes, do not overmix.", "Add the milk and beat for 3 minutes.", "Now melt the butter and stir it in.", "Melt the butter. Do not overmix. Stir it in.")):
            for keep_clear in (False, True):
                self.refused([FIRST, two, three, LAST], answer((FIRST_NEW, 1), (new_two, 2), (new_three, 3), (LAST_NEW, 4)), keep_clear=keep_clear)

    def test_a_step_from_nowhere_is_refused(self):
        self.refused([FIRST, LAST], answer((FIRST_NEW, 1), ("Heat the pan.",), (LAST_NEW, 2)))

    def test_a_moved_step(self):
        steps = [FIRST, "You go and cook the beans for 10 minutes.", "Now you go and heat the oven.", LAST]
        reply = answer(("Heat the oven.", 3), (FIRST_NEW, 1), ("Cook the beans for 12 minutes.", 2), (LAST_NEW, 4))
        self.assertEqual(texts(check(steps, reply)), ["Heat the oven.", FIRST_NEW, steps[1], LAST_NEW])
        self.refused([steps[0], "Now let it cook for 10 minutes.", *steps[2:]], reply)  # "it" could be the oven now

    def refused(self, steps, reply, **more):
        with self.assertRaises(SuggestionRejected) as now:
            check(steps, reply, **more)
        with self.assertRaises(SuggestionRejected) as before:
            check(steps, reply, put_back=False)
        self.assertEqual(now.exception.problems, before.exception.problems)
        self.assertEqual(now.exception.data["reply"], reply)

    def test_still_refused(self):
        bad = [(f"Now let it cook for {n} minutes.", f"Cook for {n + 1} minutes.") for n in (10, 20, 30, 40)]
        self.refused([b[0] for b in bad], answer(*((b[1], n) for n, b in enumerate(bad, 1))))  # everything
        self.refused([FIRST, *(b[0] for b in bad[:2])], answer((FIRST_NEW, 1), (bad[0][1], 2), (bad[1][1], 3)))  # more than half
        self.refused([FIRST, bad[0][0], LAST], answer((FIRST, 1), (bad[0][1], 2), (LAST.replace("go and", "go, and"), 3)))  # only a comma is left
        self.refused(["Season with salt and pepper.", bad[0][0]], answer(("Season it with salt and pepper.", 1), (bad[0][1], 2)), keep_clear=True)  # the rest was clear
        self.refused([FIRST, "Now you go and cool it down.", LAST], answer((FIRST_NEW, 1), (LAST_NEW, 3)))  # a step that no one used
        self.refused([FIRST, bad[0][0], LAST], answer((FIRST_NEW, 1), (bad[0][0], 9), (LAST_NEW, 3)))

    def test_a_failure_of_no_single_step(self):
        """The two times changed places: neither step alone can go back."""
        steps = [FIRST, "Now let the beans cook for 10 minutes.", "Now let the rice cook for 20 minutes.", LAST, "Now you go and cool it down."]
        made = check(steps, answer((FIRST_NEW, 1), ("Cook the beans for 20 minutes.", 2), ("Cook the rice for 15 minutes.", 3), (LAST_NEW, 4), ("Let it cool.", 5)))
        self.assertEqual(texts(made), [FIRST_NEW, *steps[1:3], LAST_NEW, "Let it cool."])

    def test_light_level(self):
        steps = [FIRST, "Now let it cook for 10 minutes.", "Now you go and cool it down.", LAST]
        made = check(steps, answer((FIRST_NEW, 1), ("Cook for 10 minutes, then cool.", 2, 3), (LAST_NEW, 4)), level="light")
        self.assertEqual(texts(made), [FIRST_NEW, *steps[1:3], LAST_NEW])


class SavedTest(unittest.TestCase):
    """What is shown is what is written, with the shared way to write."""

    def setUp(self):
        self.fake = FakeMealie().start()
        self.addCleanup(self.fake.stop)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.client = MealieClient(self.fake.url, TOKEN)
        self.store, self.suggestions = SnapshotStore(Path(tmp.name)), SuggestionStore(Path(tmp.name))
        self.steps = [FIRST, "Now let it cook for 10 minutes.", LAST]
        self.slug = self.fake.add_recipe("Beans", ["1 onion"], steps=list(self.steps))["slug"]
        reply = answer((FIRST_NEW, 1), ("Cook for 12 minutes.", 2), (LAST_NEW, 3))
        ai = SimpleNamespace(ask=lambda *a, **kw: SimpleNamespace(data=copy.deepcopy(reply), model="m"))
        self.suggestions.save(make_suggestion(ai, self.recipe()).data)

    def recipe(self):
        return self.client.get_recipe(self.slug)

    def now(self):
        return [s["text"] for s in self.recipe()["recipeInstructions"]]

    def test_dry_run_write_and_undo(self):
        apply_suggestion(self.client, self.store, self.suggestions, self.recipe(), dry_run=True)
        self.assertEqual((self.fake.count("PATCH"), self.now()), (0, self.steps))
        done = apply_suggestion(self.client, self.store, self.suggestions, self.recipe(), dry_run=False)
        self.assertEqual(self.now(), [FIRST_NEW, self.steps[1], LAST_NEW])
        undo(self.client, self.store, self.slug)
        self.assertEqual(self.now(), self.steps)

    def test_one_change_and_a_later_look(self):
        saved = self.suggestions.get(self.recipe()["id"])
        self.assertEqual([s["text"] for s in chosen_steps(saved, self.recipe(), ["1"])], [*self.steps[:2], LAST_NEW])
        self.fake.recipes[self.slug]["updatedAt"] = "2030-01-01T00:00:00+00:00"
        again = follow_recipe(self.suggestions, self.recipe())
        self.assertEqual((again["newSteps"], again["kept"]), (saved["newSteps"], saved["kept"]))


RUNS = int(os.environ.get("GOOD_STEPS_RUNS") or 100)  # a few thousand after a change here: it takes minutes
FOODS = "flour sugar butter milk onion garlic rice beans carrots cheese parsley honey".split()


def facts(steps):
    """Every amount, time and temperature, and each food, as often as it is said."""
    text = "\n".join(steps)
    return sorted(re.findall(r"\d+ (?:cups|minutes|°F)", text)) + sorted(re.findall(rf"\b(?:{'|'.join(FOODS)})\b", text))


def made_up(rng):
    """(old steps, the AI's reply with some damage)"""
    count = rng.randint(2, 9)
    foods, numbers = rng.sample(FOODS, count), rng.sample(range(11, 99), 3 * count)
    old, new = [], []
    for n in range(count):
        a, b, c = numbers[3 * n:3 * n + 3]
        old.append((f"So now you go and add {a} cups of the {foods[n]}", rng.choice((f"let it cook for about {b} minutes", f"you may bake it at {c + 300} °F", "do not stir it")), rng.random() < .4))
    said = [[n] for n in range(count)]
    if rng.random() < .4 and count > 2:
        at = rng.randrange(count - 1)
        said[at:at + 2] = [[at, at + 1]]
    if rng.random() < .3:
        x, y = rng.sample(range(len(said)), 2) if len(said) > 1 else (0, 0)
        said[x], said[y] = said[y], said[x]
    for some in said:
        parts = [p for n in some for p in (f"Add {old[n][0].split('add ')[1]}", old[n][1][0].upper() + old[n][1][1:])]
        for i, p in enumerate(parts):
            if rng.random() < .15:
                parts[i] = rng.choice((lambda p: re.sub(r"about |you may |do not ", "", p, flags=re.I).capitalize(), lambda p: re.sub(r"\d+", lambda m: str(int(m[0]) + 1), p),
                                       lambda p: re.sub(r" (?:at|for) .*", "", p), lambda p: p + " over high heat"))(p)
        if len(some) == 1 and old[some[0]][2]:
            new += [(parts[0] + ".", some), (parts[1] + ".", some)]
        else:
            new.append((". ".join(parts) + ".", some))
    if rng.random() < .15 and len(new) > 1:  # something moved to another step
        x, y = rng.sample(range(len(new)), 2)
        first, _, rest = new[x][0].partition(". ")
        if rest:
            new[x], new[y] = (rest, new[x][1]), (new[y][0] + " " + first + ".", new[y][1])
    lines = [{"food": {"name": f}} for f in foods] if rng.random() < .5 else [f"some {f}" for f in foods] if rng.random() < .5 else []
    return [f"{a} and then {b}." for a, b, _ in old], answer(*((text, *(n + 1 for n in some)) for text, some in new)), lines


class RandomTest(unittest.TestCase):
    def test_whatever_comes_out_passes_every_check(self):
        rng, mended, refused = random.Random(20261228), 0, 0
        for _ in range(RUNS):
            old, reply, lines = made_up(rng)
            try:
                check(old, reply, lines, put_back=False)
                continue
            except NoChange:
                continue
            except SuggestionRejected:
                pass
            keep_clear = rng.random() < .5
            try:
                made = check(old, reply, lines, keep_clear=keep_clear)
            except (SuggestionRejected, NoChange):
                refused += 1
                continue
            mended += 1
            r = recipe(old, lines)
            again = check_suggestion(r["recipeInstructions"], r["recipeIngredient"], made.data["reply"], amounts_stay=True)
            self.assertEqual((again.problems, again.unchanged), ([], False), (old, reply))
            self.assertEqual(facts(texts(made)), facts(old), (old, reply, texts(made)))
            self.assertLessEqual({s["text"] for s in made.data["reply"]["steps"]}, {*old, *(s["text"] for s in reply["steps"])})
            self.assertTrue(made.data["kept"])
            self.assertEqual(json.dumps(made.data["reply"]), json.dumps(check(old, reply, lines, keep_clear=keep_clear).data["reply"]))
        self.assertGreater(mended, RUNS // 6, refused)

    def test_a_long_recipe_has_a_limit(self):
        step = ("Now go and add the food{0} and whisk it for about {1} minutes on medium speed, then you may add a little more water if desired, but do not let it get "
                "too warm at {2}°F.")
        old = [step.format(n, n + 5, 200 + n) for n in range(30)]
        for bad in ([4], [4, 20], range(0, 30, 3), range(20)):
            reply = answer(*((t.replace("Now go and add", "Add") if n not in bad else t.replace("do not let", "let").replace("about ", ""), n + 1) for n, t in enumerate(old)))
            looks, real = [], cleanup_feature.check_suggestion
            cleanup_feature.check_suggestion = lambda steps, *a, **kw: looks.append(len(steps)) or real(steps, *a, **kw)
            try:
                start = time.monotonic()
                made = check(old, reply) if len(bad) <= 15 else self.assertRaises(SuggestionRejected, check, old, reply)
            finally:
                cleanup_feature.check_suggestion = real
            self.assertLess(looks.count(30), 25, bad)
            self.assertLess(time.monotonic() - start, 15)  # far less, but the Mac can be busy
            if made:
                self.assertEqual(len(made.data["kept"]), len(bad))


if __name__ == "__main__":
    unittest.main()
