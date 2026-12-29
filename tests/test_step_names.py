"""Step names (STEP_NAMES): the checks, apply and undo, and the loop."""

import io
import json
import unittest

from companion import commands, easy, step_names
from companion.cleanup_feature import (CleanupRefused, Outdated, SuggestionStore, apply_suggestion, make_suggestion,
                                       reject_suggestion, suggest)
from companion.step_names import NameSuggestionStore, NothingToName, check_names, check_sections, is_generic, says_nothing
from companion.store import SnapshotStore
from companion.tagging import Picks, TagSuggestionStore, save_suggestion
from companion.waiting import count_waiting, list_waiting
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

    def test_a_name_that_only_repeats_the_step_says_nothing(self):
        text = "Melt the butter in a large pot. Cook the onion until soft."
        for name in (text, text.rstrip("."), text.upper(), "Melt the butter in a large pot", " Melt the  butter in a large pot. "):
            self.assertTrue(says_nothing({"summary": name, "text": text}), name)
        for name, of in (("Melt the butter", text), ("Melt the butter in a", text), ("Melt the butter in a large", text), ("Cook the onion until soft in butter", text), ("Bake", "Bake."),
                         ("Let the dough rest", "Let the dough rest."), ("Melt the butter in a large pot", ""), ("Simmer it on low for 1", "Simmer it on low for 1.5 hours.")):
            self.assertFalse(says_nothing({"summary": name, "text": of}), name)
        self.assertEqual([says_nothing(x) for x in ({"summary": None, "text": None}, {}, {"summary": "Step 1", "text": "Mix."})], [True, True, True])
        found, dropped = check_names([{"summary": text, "text": text}], [{"step": 1, "name": "Cook the onion"}], "missing")
        self.assertEqual((found, dropped), ({"1": "Cook the onion"}, []))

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

    def test_mealies_stand_in_and_an_ingredient_line_are_no_steps(self):
        line = {"originalText": "1 cup sugar", "display": "1 cup sugar", "note": ""}
        recipe = {"id": "a" * 8, "name": "Cake", "recipeIngredient": [line],
                  "recipeInstructions": steps("Could not detect instructions", "1 cup  Sugar.")}
        for mode in ("missing", "all"):
            self.assertEqual(step_names.targets(recipe, mode), [])
            self.assertFalse(step_names.something_to_name(recipe, mode, True))
        reply = [{"step": 1, "name": "Detect instructions"}, {"step": 2, "name": "Sugar"}]
        self.assertEqual(check_names(recipe["recipeInstructions"], reply, "all", "Cake", {1, 2})[0], {})
        recipe["recipeInstructions"] = steps("Could not detect instructions.", "Add the sugar.")
        self.assertEqual(step_names.targets(recipe, "missing"), [2])

    def test_the_other_step_features_have_nothing_to_do_with_the_stand_in(self):
        recipe = {"id": "a" * 8, "slug": "cake", "name": "Cake", "recipeInstructions": steps("Could not detect instructions")}
        with self.assertRaisesRegex(CleanupRefused, "has no steps"):  # before the AI (None) is asked
            make_suggestion(None, recipe)
        with self.assertRaisesRegex(easy.NothingToEase, "has no steps"):
            easy.suggest(None, None, recipe)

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

    def test_names_that_repeat_the_steps_are_replaced_and_undone(self):
        comp = self.names_only()
        recipe = self.new_recipe(comp)
        for s in self.fake.recipes[recipe["slug"]]["recipeInstructions"]:
            s["summary"] = s["text"]
        self.ai.replies.append(json.dumps(NAMES))
        comp.cycle()
        recipe = comp.client.get_recipe(recipe["id"])
        long = [len(t.split()) > step_names.REPEATED_WORDS for t in STEPS]
        self.assertIn(True, long)
        new = [s["summary"] for s in self.apply(comp, recipe).recipe["recipeInstructions"]]
        self.assertEqual(new, [name if more else text for name, more, text in zip(("Mix", "Baking", "Grease the pan"), long, STEPS)])
        undone = undo(comp.client, SnapshotStore(self.data), recipe["slug"])
        self.assertEqual([s["summary"] for s in undone.recipe["recipeInstructions"]], STEPS)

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

    def settle(self, comp, cycles=4):
        for _ in range(cycles):
            self.later(comp, 11)

    def asked(self):
        return [r["body"]["response_format"]["json_schema"]["name"] for r in self.ai.requests
                if r["path"] == "/v1/chat/completions"]

    def test_names_that_waited_do_not_ask_for_tags_again(self):
        for reply in ('{"categories": [], "tags": [], "newNames": []}', "not json"):
            with self.subTest(reply=reply):
                self.ai.requests.clear()
                comp = self.names_only(ai_tags=True, measure_steps=True)
                recipe = self.new_recipe(comp, name=f"Cake {len(reply)}")
                self.ai.replies += [reply, json.dumps(NAMES)]
                self.settle(comp)
                self.assertEqual(self.asked(), ["recipe_tags", "step_names"])
                self.store.remove(recipe["id"])

    def test_switched_off_while_the_names_wait_for_the_ai_asks_nothing_again(self):
        comp = self.companion(step_names="missing")
        self.new_recipe(comp)
        self.ai.replies += ["not json", (503, {"error": {"message": "loading"}})]
        self.settle(comp, 1)
        self.assertEqual(len(comp.state.to_name), 1)
        off = self.companion()
        self.settle(off)
        self.assertEqual((self.chats(), off.state.to_name, off.state.ai_waiting), (2, {}, {}))

    def test_damaged_files_do_not_stop_the_rest(self):
        comp, recipe = self.made()
        other = self.fake.add_recipe("Other", steps=STEPS)
        self.ai.replies.append(json.dumps(NAMES))
        step_names.suggest(comp.ai, self.store, comp.client.get_recipe(other["id"]))
        good = self.store.get(recipe["id"])
        for damaged in ("{broken", "[]", '{"name": "x"}', json.dumps({**good, "names": {"9": "Bake"}}),
                        json.dumps({k: v for k, v in good.items() if k != "sections"})):
            with self.subTest(damaged=damaged[:30]):
                self.store.path(recipe["id"]).write_text(damaged)
                self.assertEqual([i.kind for i in list_waiting(self.data)], ["names"])
                self.assertEqual(count_waiting(self.data), 1)
                self.assertIsNone(self.store.get(recipe["id"]))
                self.assertEqual(commands.names_show_cmd(comp.config, None, io.StringIO()), commands.OK)
                self.assertTrue(self.later(comp, 2)["good"])

    def test_a_damaged_log_file_does_not_stop_the_service(self):
        comp, recipe = self.made()
        step_names.reject(self.store, recipe)
        for path in (self.store.root / "log").glob("*-rejected.json"):
            path.write_text("{broken")
        comp.state.name_later(recipe["id"], "Butter Cake")
        self.ai.replies.append(json.dumps(NAMES))
        self.assertTrue(self.later(comp, 2)["good"])
        self.assertEqual((len(self.waiting()), comp.state.to_name), (1, {}))

    def test_an_edit_during_the_apply_command_is_refused_in_words(self):
        comp, recipe = self.made()
        real, written = comp.client.get_recipe, self.fake.count("PATCH")

        def edited_right_after(slug):
            out = real(slug)
            comp.client.get_recipe = real
            self.fake.recipes[out["slug"]]["updatedAt"] = "2030-01-01T00:00:00+00:00"
            return out

        comp.client.get_recipe = edited_right_after
        out = io.StringIO()
        self.assertEqual(commands.names_apply_cmd(comp.config, recipe["slug"], out, comp.client), commands.REFUSED)
        self.assertIn("Refused", out.getvalue())
        self.assertEqual(len(self.waiting()), 1)
        self.assertEqual(self.fake.count("PATCH"), written)

    def test_scripts_without_spaces_between_words(self):
        for text, name in (("将黄油和糖搅拌均匀。", "搅拌黄油"), ("オーブンで十分間焼きます。", "オーブンで焼く"),
                           ("ผัดหัวหอมในกระทะ", "ผัดหัวหอม")):
            self.assertEqual(check_names(steps(text), [{"step": 1, "name": name}], "missing")[0], {"1": name})
        names, dropped = check_names(steps("将黄油和糖搅拌均匀。"), [{"step": 1, "name": "油炸鸡腿肉"}], "missing")
        self.assertEqual((names, len(dropped)), ({}, 1))

    def test_apply_keeps_everything_else_on_a_step_and_writes_once(self):
        comp = self.names_only()
        texts = [f"Stir pot {chr(97 + n % 26)}." for n in range(59)] + ["Bake 🎂 <b>the</b> [cake](x). " * 170]
        recipe = self.fake.add_recipe("Big", steps=texts)
        extra = {"ingredientReferences": [{"referenceId": "a"}], "noteReferences": [{"referenceId": "b"}],
                 "durationSeconds": 60}
        for step in self.fake.recipes[recipe["slug"]]["recipeInstructions"]:
            step.update(summary=None, title=None, **extra)
        self.ai.replies.append(json.dumps({"names": [{"step": 1, "name": "Stir"}, {"step": 60, "name": "Bake"}],
                                           "sections": []}))
        step_names.suggest(comp.ai, self.store, comp.client.get_recipe(recipe["id"]), sections=True)
        self.assertEqual(self.fake.count("PATCH"), 0)
        after = self.apply(comp, comp.client.get_recipe(recipe["id"])).recipe["recipeInstructions"]
        self.assertEqual([s["text"] for s in after], texts)
        self.assertEqual((after[59]["summary"], {k: after[59][k] for k in extra}), ("Bake", extra))
        self.assertEqual(self.fake.count("PATCH"), 1)

    def test_a_restart_at_each_stage_asks_nothing_twice(self):
        def restarted():
            comp = self.companion(step_names="missing")
            self.settle(comp)
            return comp, self.chats(), len(self.waiting()), len(comp.state.to_name)

        comp = self.companion(step_names="missing")
        recipe = self.new_recipe(comp)
        self.ai.replies.append(json.dumps(GOOD))
        comp.cycle()
        written = self.fake.count("PATCH")
        self.assertEqual(restarted()[1:], (1, 0, 1))  # new steps wait for an OK
        reject_suggestion(SuggestionStore(self.data), comp.client.get_recipe(recipe["id"]))
        self.ai.replies.append(json.dumps(NAMES))
        self.assertEqual(restarted()[1:], (2, 1, 0))  # the names wait
        step_names.reject(self.store, recipe)
        self.assertEqual(restarted()[1:], (2, 0, 0))
        self.assertEqual(self.fake.count("PATCH"), written)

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
