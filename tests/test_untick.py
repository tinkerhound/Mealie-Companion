"""Approve only some of the changes: clearer steps, step names, and ingredient lines that stay text."""

import copy
import tempfile
import unittest
from pathlib import Path

from companion import step_names
from companion.catalog import Catalog
from companion.cleanup_checks import single_changes
from companion.cleanup_feature import (CleanupRefused, SuggestionStore, _checked, apply_suggestion, change_words,
                                       chosen_steps, is_cleaned)
from companion.lines import Rules
from companion.mealie import MealieClient
from companion.parse_feature import ParseSettings, is_marked, process_recipe
from companion.store import SnapshotStore
from companion.writer import undo
from tests.fake_mealie import TOKEN, FakeMealie

OLD = ["mix butter and sugar good", "  add the flour, then stir ", "bake 12 minutes at 350°F", "let cool, then serve"]


def reply(*steps):
    return {"steps": [{"text": t, "from": list(f)} for t, *f in steps], "additions": []}


GOOD = reply(("Mix the butter and sugar well.", 1), ("add the flour, then stir", 2), ("Bake for 12 minutes at 350°F.", 3),
             ("Let cool.", 4), ("Serve.", 4))


class ChangeTests(unittest.TestCase):
    def changes(self, old, *steps, foods=()):
        lines = [{"food": {"name": f}, "note": ""} for f in foods]
        found = single_changes([{"text": t} for t in old], lines, reply(*steps)["steps"])
        return [[(p["old"], p["new"]) for p in change] for change in found]

    def test_wording_and_split_and_joined(self):
        self.assertEqual(self.changes(OLD, *[(s["text"], *s["from"]) for s in GOOD["steps"]]),
                         [[([1], [1])], [([3], [3])], [([4], [4, 5])]])
        self.assertEqual(self.changes(["a", "b", "c"], ("a and b", 1, 2), ("C", 3)), [[([1, 2], [1])], [([3], [2])]])

    def test_moved_steps_are_one_change(self):
        self.assertEqual(self.changes(["a", "b", "c", "d"], ("b", 2), ("c", 3), ("a", 1), ("D", 4)),
                         [[([1, 2, 3], [1, 2, 3])], [([4], [4])]])

    def test_unchanged_is_no_change(self):
        self.assertEqual(self.changes([" a ", "b"], ("a", 1), ("b", 2)), [])

    def test_an_added_preheat_line_is_its_own(self):
        old = ["mix it", "bake it at 350°F"]
        self.assertEqual(self.changes(old, ("Preheat the oven to 350°F.", 2), ("Mix it.", 1), ("Bake it at 350°F.", 2)),
                         [[([], [1])], [([1], [2])], [([2], [3])]])
        # the temperature went there, so they are one
        self.assertEqual(self.changes(old, ("Preheat the oven to 350°F.", 2), ("Mix it.", 1), ("Bake it.", 2)),
                         [[([], [1]), ([2], [3])], [([1], [2])]])
        # it says more, or the recipe said it already: that is a split
        for first, last in (("Preheat the oven to 350°F and grease the pan.", "bake it at 350°F"),
                            ("Preheat the oven to 350°F.", "heat the oven, bake it at 350°F")):
            self.assertEqual(self.changes([old[0], last], (first, 2), ("Mix it.", 1), ("Bake it at 350°F.", 2)),
                             [[([1, 2], [1, 2, 3])]])

    def test_what_moved_to_another_step_belongs_together(self):
        old = ["mix the flour", "stir", "add 1 cup sugar and salt"]
        new = (("Mix the flour and 1 cup sugar.", 1), ("Stir well.", 2), ("Add the salt.", 3))
        self.assertEqual(self.changes(old, *new), [[([1], [1]), ([3], [3])], [([2], [2])]])
        self.assertEqual(self.changes(["mix the flour", "stir", "add sugar and salt"], ("Mix the flour and sugar.", 1), new[1], new[2],
                                      foods=("flour", "sugar", "salt")), [[([1], [1]), ([3], [3])], [([2], [2])]])

    def test_what_moved_without_the_ai_saying_so(self):
        for old, new in ((["Add 1 cup butter and 1 cup milk.", "Warm the milk."], ("Add 1 cup butter.", "Warm the milk, then add 1 cup milk.")),
                         (["Bake 10 minutes, turn, bake 10 minutes.", "Rest 10 minutes."], ("Bake 10 minutes, turn.", "Bake 10 minutes, rest 10 minutes.")),
                         (["Add the oats and stir well.", "Stir and serve."], ("Add the oats.", "Stir well, stir and serve."))):
            self.assertEqual(self.changes(old, (new[0], 1), (new[1], 2), foods=("butter", "milk")), [[([1], [1]), ([2], [2])]], old)

    def test_words(self):
        def words(*parts):
            return change_words([{"old": o, "new": n} for o, n in parts])
        self.assertEqual(words(([1], [1])), ("Step 1", ""))
        self.assertEqual(words(([4], [4, 5])), ("Steps 4 and 5", "split"))
        self.assertEqual(words(([1, 2], [1])), ("Step 1", "joined"))
        self.assertEqual(words(([], [1])), ("Step 1", "added"))
        self.assertEqual(words(([1], [1]), ([3], [3])), ("Steps 1 and 3", "belong together"))


class ApplyTests(unittest.TestCase):
    def setUp(self):
        self.fake = FakeMealie().start()
        self.addCleanup(self.fake.stop)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.data = Path(tmp.name)
        self.client = MealieClient(self.fake.url, TOKEN)
        self.store, self.suggestions = SnapshotStore(self.data), SuggestionStore(self.data)

    def recipe(self, steps=OLD, lines=("1 cup butter", "1 cup sugar", "2 cups flour")):
        slug = self.fake.add_recipe("Cake", list(lines), steps=list(steps))["slug"]
        raw = self.fake.recipes[slug]
        ref = {"referenceId": raw["recipeIngredient"][0]["referenceId"]}
        raw["recipeInstructions"][0].update(title="Start", summary="Mixing", ingredientReferences=[ref])
        raw["recipeInstructions"][2].update(durationSeconds=720)
        return self.client.get_recipe(slug)

    def save(self, recipe, answer=GOOD, level="normal"):
        s = _checked(recipe, answer, "m", level, "2026-01-01T00:00:00+00:00")
        self.suggestions.save(s.data)
        return self.suggestions.get(recipe["id"])

    def apply(self, recipe, only, **kw):
        return apply_suggestion(self.client, self.store, self.suggestions, recipe, only=only, **kw)

    def steps(self, recipe):
        return [{k: v for k, v in s.items() if k != "id"} for s in self.client.get_recipe(recipe["slug"])["recipeInstructions"]]

    def test_the_rest_stays_word_for_word(self):
        r = self.recipe()
        before = self.steps(r)
        self.save(r)
        self.apply(r, ["2"])
        after = self.steps(r)
        self.assertEqual(after[:3], before[:3])  # title, name, links, time and even the spaces
        self.assertEqual([s["text"] for s in after[3:]], ["Let cool.", "Serve."])
        self.assertTrue(is_cleaned(self.client.get_recipe(r["slug"])))  # so it is not asked again
        self.assertIsNone(self.suggestions.get(r["id"]))
        undo(self.client, self.store, r["slug"])
        self.assertEqual(self.steps(r), before)

    def test_every_combination_is_old_or_new(self):
        r = self.recipe()
        saved = self.save(r)
        old = [{k: v for k, v in s.items() if k != "id"} for s in r["recipeInstructions"]]
        new = saved["newSteps"]
        for on in ("0", "1", "2", "01", "02", "12"):
            want = [new[0] if "0" in on else old[0], old[1], new[2] if "1" in on else old[2],
                    *(new[3:] if "2" in on else old[3:])]
            self.assertEqual(chosen_steps(saved, r, list(on)), want, on)

    def test_everything_on_is_as_before(self):
        bodies = []
        for only in (None, ["0", "1", "2"]):
            r = self.recipe()
            self.save(r)
            bodies.append(self.apply(r, only, dry_run=True).body["recipeInstructions"])
            for s in bodies[-1]:
                for ref in s["ingredientReferences"]:
                    ref["referenceId"] = "x"
        self.assertEqual(bodies[0], bodies[1])
        self.assertEqual(bodies[0][1]["text"], "add the flour, then stir")

    def test_moved_steps_stay_where_they_were(self):
        r = self.recipe(["mix it", "grease the pan", "bake it"])
        self.save(r, reply(("Grease the pan.", 2), ("Mix it.", 1), ("Bake it well.", 3)))
        self.apply(r, ["1"])
        self.assertEqual([s["text"] for s in self.steps(r)], ["mix it", "grease the pan", "Bake it well."])

    def test_added_line_alone(self):
        r = self.recipe(["mix it", "bake it at 350°F"] + ["serve"])
        self.fake.recipes[r["slug"]]["recipeInstructions"][2]["durationSeconds"] = None
        r = self.client.get_recipe(r["slug"])
        saved = self.save(r, reply(("Preheat the oven to 350°F.", 2), ("Mix it.", 1), ("Bake it at 350°F.", 2), ("serve", 3)))
        texts = lambda *on: [s["text"] for s in chosen_steps(saved, r, list(on))]
        self.assertEqual(texts("0"), ["Preheat the oven to 350°F.", "mix it", "bake it at 350°F", "serve"])
        self.assertEqual(texts("1", "2"), ["Mix it.", "Bake it at 350°F.", "serve"])

    def test_refusals_write_nothing(self):
        r = self.recipe()
        self.save(r)
        for only, words in (([], "every change was switched off"), (["7"], "don't fit together"), (["0", "x"], "don't fit together")):
            with self.assertRaisesRegex(CleanupRefused, words):
                self.apply(r, only)
        saved = self.suggestions.get(r["id"])
        self.suggestions.save({k: v for k, v in saved.items() if k != "changes"})  # made by an older version
        with self.assertRaisesRegex(CleanupRefused, "don't fit together"):
            self.apply(r, ["0"])
        self.assertEqual(self.fake.count("PATCH"), 0)
        self.apply(r, None)  # as a whole it still works
        self.assertEqual(len(self.steps(r)), 5)

    def test_what_the_checks_refuse_names_the_other_change(self):
        r = self.recipe(["mix it, if desired", "stir it", "bake it"])
        saved = self.save(r, reply(("Mix it.", 1), ("Stir it, if desired.", 2), ("Bake it well.", 3)))
        self.assertEqual(len(saved["changes"]), 3)
        with self.assertRaisesRegex(CleanupRefused, "optional wording dropped.*“Step 2” belongs with it, so switch that on too"):
            self.apply(r, ["0", "2"])
        self.assertEqual(self.fake.count("PATCH"), 0)
        self.apply(r, ["0", "1"])
        self.assertEqual([s["text"] for s in self.steps(r)], ["Mix it.", "Stir it, if desired.", "bake it"])

    def test_only_the_wording_level(self):
        r = self.recipe(["mix it", "stir it", "bake it"])
        self.save(r, reply(("Mix it.", 1), ("Stir it.", 2), ("Bake it.", 3)), level="light")
        self.apply(r, ["1"])
        self.assertEqual([s["text"] for s in self.steps(r)], ["mix it", "Stir it.", "bake it"])

    def test_dry_run(self):
        r = self.recipe()
        self.save(r)
        self.assertEqual(len(self.apply(r, ["0"], dry_run=True).body["recipeInstructions"]), 4)
        self.assertEqual(self.fake.count("PATCH"), 0)
        self.assertIsNotNone(self.suggestions.get(r["id"]))

    # --- step names ---

    def names(self, r, sections=None):
        store = step_names.NameSuggestionStore(self.data)
        store.save({"recipeId": r["id"], "slug": r["slug"], "name": r["name"], "basedOnUpdatedAt": r["updatedAt"], "mode": "all",
                    "oldSteps": step_names._state(r["recipeInstructions"]), "names": {"2": "Stir", "3": "Bake"},
                    "sections": sections or {}, "dropped": []})
        return store

    def test_names(self):
        r = self.recipe()
        before = self.steps(r)
        store = self.names(r)
        for only, words in (([], "every name was switched off"), (["1"], "different"), (["sections"], "different")):
            with self.assertRaisesRegex(CleanupRefused, words):
                step_names.apply(self.client, self.store, store, r, only=only)
        self.assertEqual(self.fake.count("PATCH"), 0)
        step_names.apply(self.client, self.store, store, r, only=["3"])
        after = self.steps(r)
        self.assertEqual([s["summary"] for s in after], ["Mixing", before[1]["summary"], "Bake", before[3]["summary"]])
        self.assertTrue(step_names.is_named(self.client.get_recipe(r["slug"])))

    def test_names_without_the_sections(self):
        for only, titles in ((["2"], ["Start", "", "", ""]), (["sections"], ["One", "", "Two", ""])):
            r = self.recipe()
            store = self.names(r, {"1": "One", "3": "Two"})
            step_names.apply(self.client, self.store, store, r, only=only)
            self.assertEqual([s["title"] for s in self.steps(r)], titles)

    # --- ingredient lines ---

    def test_a_line_stays_text(self):
        self.fake.add_unit("cup", "cups")
        self.fake.add_food("butter")
        r = self.recipe(lines=("1 cup butter", "1 cup sugar", "2 cups flour"))
        before = copy.deepcopy(r["recipeIngredient"])
        settings = ParseSettings(rules=Rules(create_foods=True))
        catalog = Catalog(self.client.list_foods(), self.client.list_units())
        out = process_recipe(self.client, self.store, r, catalog, settings, leave=frozenset({1}))
        after = self.client.get_recipe(r["slug"])
        self.assertEqual(after["recipeIngredient"][1], before[1])
        self.assertEqual([x["quantity"] for x in after["recipeIngredient"]], [1, 0, 2])
        self.assertNotIn("sugar", [f["name"] for f in self.client.list_foods()])  # no food made for it
        self.assertFalse(out.review)
        self.assertTrue(is_marked(after))
        self.assertIn("2/3", str(after["extras"]))
        undo(self.client, self.store, r["slug"])
        self.assertEqual(self.client.get_recipe(r["slug"])["recipeIngredient"], before)
