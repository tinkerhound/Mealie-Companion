"""Step names (STEP_NAMES): the checks, apply and undo, and the loop."""

import io
import json
import unittest

from companion import commands, step_names
from companion.cleanup_feature import Outdated, SuggestionStore, apply_suggestion, suggest
from companion.step_names import NameSuggestionStore, NothingToName, check_names, check_sections, is_generic
from companion.store import SnapshotStore
from companion.tagging import Picks, TagSuggestionStore, save_suggestion
from companion.writer import _compare_steps, undo
from tests import test_loop_ai
from tests.test_loop_ai import GOOD, STEPS

NAMES = {"names": [{"step": 1, "name": "Mix"}, {"step": 2, "name": "Baking"}, {"step": 3, "name": "Grease the pan"}]}
AFTER_CLEANUP = {"names": [{"step": 1, "name": "Grease"}, {"step": 2, "name": "Mix"}, {"step": 3, "name": "Bake"}]}


def steps(*texts, name="", title=""):
    return [{"text": t, "summary": name, "title": title} for t in texts]


class CheckTest(unittest.TestCase):
    def test_generic_names_in_several_languages(self):
        for name in ("", "  ", "3", "Step 1", "Step 1:", "step one", "Directions", "Method", "Instructions",
                     "Preparation", "Procedure", "How to make it", "Schritt 1", "Zubereitung", "Étape 1", "Préparation",
                     "Paso 1", "Preparación", "Passo 1", "Preparazione", "Stap 1", "Bereiding"):
            self.assertTrue(is_generic(name), name)
        for name in ("Bake", "Preparation of the dough", "Step aside", "Make the sauce"):
            self.assertFalse(is_generic(name), name)

    def test_good_names_stay_and_bad_ones_are_dropped_with_a_reason(self):
        s = steps("Bake in the preheated oven for 8 minutes.", "Mix the flour in.", "Stir.", "Chop the nuts.",
                  "Whisk the eggs.", "Cool.", "Serve.", "Rest.")
        names, dropped = check_names(s, [
            {"step": 1, "name": "Baking"}, {"step": 2, "name": "Mixture"}, {"step": 3, "name": "Simmer"},
            {"step": 4, "name": "Chop 2 nuts"}, {"step": 5, "name": "**Whisk**"}, {"step": 6, "name": "Step 6"},
            {"step": 7, "name": "a " * 30}, {"step": 9, "name": "Eat"}, {"step": 1, "name": "Bake"},
            {"step": 8, "name": "see www.example.com"}], "missing")
        self.assertEqual(names, {"1": "Baking", "2": "Mixture"})
        self.assertEqual(len(dropped), 8, dropped)
        self.assertIn("does not say “simmer”", dropped[0])

    def test_other_languages_and_accents(self):
        s = steps("Den Teig im Ofen backen.", "Émincer les oignons.")
        names, dropped = check_names(s, [{"step": 1, "name": "Backen"}, {"step": 2, "name": "ÉMINCER"}], "missing")
        self.assertEqual((names, dropped), ({"1": "Backen", "2": "ÉMINCER"}, []))

    def test_missing_keeps_names_and_all_replaces_them(self):
        s = steps("Bake the cake.", name="Oven time")
        reply = [{"step": 1, "name": "Bake"}]
        self.assertEqual(check_names(s, reply, "missing")[0], {})
        self.assertEqual(check_names(s, reply, "all")[0], {"1": "Bake"})
        self.assertEqual(check_names(steps("Bake.", name="Bake"), reply, "all"), ({}, []))

    def test_a_name_may_use_words_of_the_recipe_but_must_be_about_its_step(self):
        s = steps("Rub the butter into the flour.", "Brown the beef.", "Simmer for hours.", "Roll it out over the filling.")
        names, dropped = check_names(s, [{"step": 1, "name": "Make the dough"}, {"step": 2, "name": "Rub the butter"},
                                         {"step": 3, "name": "Simmer the filling"}, {"step": 4, "name": "Assemble the pie"}],
                                     "missing", "Beef Pie with Flaky Dough")
        self.assertEqual(names, {"1": "Make the dough", "3": "Simmer the filling", "4": "Assemble the pie"})
        self.assertEqual(dropped, ["Step 2, “Rub the butter”: it is not about this step"])

    def test_sections_are_all_or_nothing(self):
        s = steps(*"abcdef")
        rows = [{"step": 1, "title": "Dough"}, {"step": 4, "title": "Filling"}]
        self.assertEqual(check_sections(s, rows), ({"1": "Dough", "4": "Filling"}, ""))
        for bad in (rows[:1], [{"step": 2, "title": "Dough"}, rows[1]], [rows[0], {"step": 6, "title": "Top"}],
                    [rows[0], {"step": 4, "title": "Filling 2"}]):
            parts, why = check_sections(s, bad)
            self.assertEqual(parts, {}, bad)
            self.assertTrue(why)
        self.assertEqual(check_sections(steps(*"abcdef", title="Old"), rows)[0], {})

    def test_the_write_check_notices_a_name_or_title_that_did_not_stick(self):
        a = steps("Bake.")
        for key in ("summary", "title"):
            self.assertEqual(_compare_steps([{**a[0], key: "Bake"}], a), [f"step 1: {key} differs"])


class NameLoopTest(test_loop_ai.AiStageTest):
    def setUp(self):
        super().setUp()
        self.store = NameSuggestionStore(self.data)

    def names_only(self, **changes):
        return self.companion(**{"cleanup": False, "step_names": "missing", **changes})

    def waiting(self):
        return self.store.waiting()

    def made(self, **changes):
        """A recipe with a names suggestion waiting."""
        comp = self.names_only(**changes)
        recipe = self.new_recipe(comp)
        self.ai.replies.append(json.dumps(NAMES))
        comp.cycle()
        return comp, comp.client.get_recipe(recipe["id"])

    def apply(self, comp, recipe, **more):
        return step_names.apply(comp.client, SnapshotStore(self.data), self.store, recipe, **more)

    def test_names_without_clean_up_then_apply_and_undo(self):
        comp, recipe = self.made()
        [saved] = self.waiting()
        self.assertEqual(saved["names"], {"1": "Mix", "2": "Baking", "3": "Grease the pan"})
        self.assertEqual(comp.totals["nameSuggestions"], 1)
        save_suggestion(TagSuggestionStore(self.data), recipe, Picks([], ["Easy"]), "m")
        result = self.apply(comp, recipe)
        self.assertEqual([s["summary"] for s in result.recipe["recipeInstructions"]], ["Mix", "Baking", "Grease the pan"])
        self.assertEqual([s["text"] for s in result.recipe["recipeInstructions"]], STEPS)
        self.assertIn("mealieCompanionNames", result.recipe["extras"])
        self.assertEqual(TagSuggestionStore(self.data).get(recipe["id"])["basedOnUpdatedAt"], result.recipe["updatedAt"])
        self.assertEqual(self.waiting(), [])
        for _ in range(3):  # our own write is no reason to ask again
            self.later(comp, 2)
        self.assertEqual(self.chats(), 1)
        undone = undo(comp.client, SnapshotStore(self.data), recipe["slug"])
        self.assertEqual([s["summary"] for s in undone.recipe["recipeInstructions"]], ["", "", ""])

    def test_edited_steps_refuse_apply_and_rejected_names_are_not_asked_again(self):
        comp, recipe = self.made()
        changed = [{**s, "text": s["text"] + " Now."} for s in recipe["recipeInstructions"]]
        self.fake.recipes[recipe["slug"]]["recipeInstructions"] = changed
        with self.assertRaises(Outdated):
            self.apply(comp, comp.client.get_recipe(recipe["id"]))
        self.fake.recipes[recipe["slug"]]["recipeInstructions"] = recipe["recipeInstructions"]
        step_names.reject(self.store, recipe)
        self.assertTrue(self.store.was_rejected(recipe["id"], STEPS))
        self.assertFalse(self.store.was_rejected(recipe["id"], STEPS[:2]))
        comp.state.name_later(recipe["id"], "Butter Cake")
        self.later(comp, 2)
        self.assertEqual((self.chats(), self.waiting(), comp.state.to_name), (1, [], {}))

    def test_waits_while_new_steps_wait_and_comes_after_the_approval(self):
        comp = self.companion(step_names="missing")
        recipe = self.new_recipe(comp)
        self.ai.replies.append(json.dumps(GOOD))
        comp.cycle()
        self.later(comp, 2)
        self.assertEqual((self.chats(), self.waiting()), (1, []))
        self.assertIn(recipe["id"], self.state()["names"])
        apply_suggestion(comp.client, SnapshotStore(self.data), SuggestionStore(self.data),
                         comp.client.get_recipe(recipe["id"]))
        self.ai.replies.append(json.dumps(AFTER_CLEANUP))
        self.later(comp, 2)
        [saved] = self.waiting()
        self.assertEqual(saved["names"], {"1": "Grease", "2": "Mix", "3": "Bake"})
        self.assertEqual((self.chats(), self.state()["names"]), (2, {}))

    def test_names_come_after_the_other_measurements(self):
        comp = self.names_only(measure_steps=True)
        self.new_recipe(comp)
        comp.cycle()
        self.assertEqual(self.chats(), 0)
        self.ai.replies.append(json.dumps(NAMES))
        self.later(comp, 2)
        [saved] = self.waiting()
        self.assertIn("°C", saved["oldSteps"][1]["text"])

    def test_ai_down_keeps_it_waiting_until_the_ai_is_back(self):
        comp = self.names_only()
        recipe = self.new_recipe(comp)
        self.ai.down = True
        comp.cycle()
        self.assertIn(recipe["id"], self.state()["aiWaiting"])
        self.ai.down = False
        self.ai.replies.append(json.dumps(NAMES))
        self.later(comp, 11)
        self.assertEqual(len(self.waiting()), 1)
        self.assertEqual(self.state()["aiWaiting"], {})

    def test_dry_run_saves_a_suggestion_and_writes_nothing(self):
        comp = self.names_only(dry_run=True, backfill=True)
        recipe = self.fake.add_recipe("Butter Cake", ["1 cup butter"], steps=STEPS)
        before = json.dumps(self.fake.recipes, sort_keys=True)
        self.ai.replies.append(json.dumps(NAMES))
        comp.cycle()
        comp.cycle()
        self.assertEqual(len(self.waiting()), 1)
        self.apply(comp, comp.client.get_recipe(recipe["id"]), dry_run=True)
        self.assertEqual(json.dumps(self.fake.recipes, sort_keys=True), before)
        self.assertEqual(len(self.waiting()), 1)

    def test_off_asks_nothing_and_leave_alone_is_respected(self):
        comp = self.companion(cleanup=False)
        self.new_recipe(comp)
        comp.cycle()
        self.assertIsNone(comp.ai)
        self.assertEqual(self.ai.requests, [])
        comp = self.names_only(leave_alone_tag="Hands off")
        recipe = self.fake.add_recipe("Kept Cake", ["1 cup butter"], steps=STEPS)
        self.fake.recipes[recipe["slug"]]["tags"] = [self.fake.add_tag(comp.config.leave_alone_tag)]
        comp.cycle()
        comp.cycle()
        self.assertEqual((self.chats(), self.waiting()), (0, []))

    def test_no_usable_name_saves_nothing(self):
        comp = self.names_only()
        recipe = self.fake.add_recipe("Cake", steps=STEPS)
        self.ai.replies.append(json.dumps({"names": [{"step": 1, "name": "Simmer"}]}))
        with self.assertRaises(NothingToName):
            step_names.suggest(comp.ai, self.store, comp.client.get_recipe(recipe["id"]))
        self.assertEqual(self.waiting(), [])

    def test_commands(self):
        comp = self.names_only()
        recipe = self.fake.add_recipe("Butter Cake", steps=STEPS)
        config, out = comp.config, io.StringIO()
        self.ai.replies.append(json.dumps(NAMES))
        self.assertEqual(commands.names_suggest_cmd(config, recipe["slug"], out, comp.client, comp.ai), commands.OK)
        commands.names_show_cmd(config, None, out)
        self.assertEqual(commands.names_show_cmd(config, recipe["slug"], out, comp.client), commands.OK)
        self.assertIn("(no name) -> Mix", out.getvalue())
        self.assertEqual(commands.names_apply_cmd(config, recipe["slug"], out, comp.client), commands.OK)
        self.assertEqual(comp.client.get_recipe(recipe["id"])["recipeInstructions"][0]["summary"], "Mix")
        self.assertEqual(commands.names_reject_cmd(config, recipe["slug"], out, comp.client), commands.REFUSED)

    def test_sections_are_asked_for_long_recipes_only(self):
        comp = self.names_only()
        texts = [f"Stir the {w}." for w in ("dough", "butter", "sugar", "filling", "jam", "cream")]
        recipe = self.fake.add_recipe("Tart", steps=texts)
        self.ai.replies.append(json.dumps({"names": [], "sections": [{"step": 1, "title": "Dough"},
                                                                    {"step": 4, "title": "Filling"}]}))
        step_names.suggest(comp.ai, self.store, comp.client.get_recipe(recipe["id"]), sections=True)
        result = self.apply(comp, comp.client.get_recipe(recipe["id"]))
        self.assertEqual([s["title"] for s in result.recipe["recipeInstructions"]], ["Dough", "", "", "Filling", "", ""])


# the tests of the clean-up loop are not run a second time from here
for _name in [n for n in dir(test_loop_ai.AiStageTest) if n.startswith("test_")]:
    if _name not in NameLoopTest.__dict__:
        setattr(NameLoopTest, _name, None)

if __name__ == "__main__":
    unittest.main()
