"""The other measurements in a recipe: the three places, both directions, the loop, the dry run, undo and the command."""

import dataclasses
import io
import json
import tempfile
import unittest
from pathlib import Path

from companion import commands
from companion.ai import AiClient
from companion.catalog import Catalog
from companion.cleanup_feature import SuggestionStore, apply_suggestion, reject_suggestion
from companion.config import Config
from companion.history import describe_change, recipe_changes
from companion.loop import Companion, _parse_settings
from companion.mealie import MealieClient
from companion.measure_feature import MeasureSettings, plan
from companion.measures import METRIC, US
from companion.preview import Changed, PreviewStore, do_for_real, mark
from companion.store import SnapshotStore
from companion.web.history_page import before_after
from companion.web.preview_page import for_real
from companion.writer import MARKERS, undo
from tests.fake_ai import FakeAI
from tests.fake_mealie import TOKEN, FakeMealie
from tests.test_loop import Recorder
from tests.test_loop_ai import GOOD, STEPS, Ticking

MARK = MARKERS["measure"]
ALL = MeasureSettings(steps=True, lines="amount", note=True)


def line(quantity, unit, food, note="", **more):
    return {"quantity": quantity, "unit": {"id": unit, "name": unit, "pluralName": unit + "s"} if unit else None, "food": {"id": food, "name": food} if food else None,
            "note": note, "display": "", "title": None, "originalText": None, "referenceId": f"{food}-{note}"} | more


def recipe(lines=(), steps=(), notes=(), servings=4, extras=None):
    return {"id": "r", "slug": "r", "name": "R", "recipeIngredient": list(lines), "recipeInstructions": [{"id": str(n), "text": t} for n, t in enumerate(steps)],
            "notes": list(notes), "recipeServings": servings, "extras": extras or {}}


def notes_of(r, **settings):
    return [x["note"] for x in plan(r, MeasureSettings(**settings)).changes.get("recipeIngredient", r["recipeIngredient"])]


class PlanTests(unittest.TestCase):
    US_RECIPE = recipe([line(2, "pound", "ground beef"), line(1, "cup", "milk"), line(1, "teaspoon", "salt")],
                       ["Brown the 2 pounds beef.", "Bake at 350°F in a 9x13-inch pan."])
    METRIC_RECIPE = recipe([line(500, "gram", "flour"), line(100, "gram", "butter"), line(1.5, "kilogram", "potatoes"), line(250, "milliliter", "milk")],
                           ["Mix 500 g flour with 250 ml milk.", "Bake at 180°C in a 23x33 cm tin."])

    def test_us_to_metric_in_all_three(self):
        out = plan(self.US_RECIPE, ALL).changes
        self.assertEqual([x["note"] for x in out["recipeIngredient"]], ["(905 g)", "(240 ml)", ""])
        self.assertEqual([s["text"] for s in out["recipeInstructions"]],
                         ["Brown the 2 pounds (905 g) beef.", "Bake at 350°F (175°C) in a 9x13-inch (23x33 cm) pan."])
        self.assertEqual(out["notes"], [{"title": "Ingredients in the other measurements (for 4 servings)",
                                         "text": "2 pounds (905 g) ground beef\n\n1 cup (240 ml) milk"}])

    def test_metric_to_us_in_all_three(self):
        out = plan(self.METRIC_RECIPE, ALL).changes
        self.assertEqual([x["note"] for x in out["recipeIngredient"]], ["(1.1 lb)", "(3.5 oz)", "(3.3 lb)", "(1 cup)"])
        self.assertEqual([s["text"] for s in out["recipeInstructions"]],
                         ["Mix 500 g (1.1 lb) flour with 250 ml (1 cup) milk.", "Bake at 180°C (350°F) in a 23x33 cm (9x13 inches) tin."])
        self.assertIn("500 grams (1.1 lb) flour", out["notes"][0]["text"])

    def test_the_amounts_and_units_themselves_stay(self):
        for r in (self.US_RECIPE, self.METRIC_RECIPE):
            for old, new in zip(r["recipeIngredient"], plan(r, ALL).changes["recipeIngredient"]):
                self.assertEqual({**new, "note": ""}, {**old, "note": ""})

    def test_each_switch_only_touches_its_own_part(self):
        for settings, part in ((MeasureSettings(steps=True), "recipeInstructions"), (MeasureSettings(lines="rule"), "recipeIngredient"),
                               (MeasureSettings(note=True), "notes")):
            self.assertEqual(list(plan(self.US_RECIPE, settings).changes), [part])
        self.assertTrue(plan(self.US_RECIPE, MeasureSettings()).empty)

    def test_one_direction(self):
        self.assertTrue(plan(self.US_RECIPE, dataclasses.replace(ALL, add=US)).empty)
        self.assertTrue(plan(self.METRIC_RECIPE, dataclasses.replace(ALL, add=METRIC)).empty)
        self.assertEqual(plan(self.METRIC_RECIPE, MeasureSettings(note=True, add=US)).changes["notes"][0]["title"],
                         "Ingredients in US measures (for 4 servings)")

    def test_the_rule(self):
        self.assertEqual(notes_of(self.US_RECIPE, lines="rule"), ["(1 lb = 454 g)", "(1 cup = 240 ml)", ""])
        self.assertEqual(notes_of(self.METRIC_RECIPE, lines="rule"), ["(100 g = 3.5 oz)", "(100 g = 3.5 oz)", "(1 kg = 2.2 lb)", "(100 ml = 3.4 fl oz)"])

    def test_a_note_that_is_there_stays_in_front(self):
        self.assertEqual(notes_of(recipe([line(2, "pound", "beef", "lean")]), lines="amount"), ["lean (905 g)"])

    def test_the_writers_own_is_kept(self):
        r = recipe([line(8, "ounce", "cheese", "about 225 g"), line(8, "ounce", "ham", "(227 g)"), line(8, "ounce", "feta", "227 g, crumbled"),
                    line(None, None, None, "2 pounds beef"), line(0, "cup", "tea")])
        self.assertTrue(plan(r, MeasureSettings(lines="amount")).empty)
        own = {"title": "Ingredients in metric", "text": "mine"}
        self.assertEqual(plan(recipe([line(1, "cup", "milk")], notes=[own]), MeasureSettings(note=True)).changes["notes"][0], own)

    def test_what_the_import_left_in_the_name_or_the_note(self):
        everything = MeasureSettings(lines="amount", note=True)
        for x in (line(2, "pound", "ground beef", "lean, about 900 g"), line(2, "pound", "(900g) ground beef"), line(2, "pound", "/ 900g ground beef"),
                  line(1, "cup", "flour", "sifted (120g)"), line(1, "cup", "(120g) flour"), line(500, "gram", "flour", "about 4 cups"),
                  line(2, "pound", "beef", "1.8-2 lb / 0.9 kg")):
            self.assertTrue(plan(recipe([x]), everything).empty, x)
        # another amount, or a size: not the conversion
        self.assertEqual(notes_of(recipe([line(8, "ounce", "cheese", "plus 50 g for the top"), line(2, "pound", "beef", "in 1-inch cubes")]), lines="amount"),
                         ["plus 50 g for the top (225 g)", "in 1-inch cubes (905 g)"])

    def test_comma_before_the_words_about_the_food(self):
        r = recipe([line(0.5, "cup", "unsalted butter", "room temperature"), line(1, "cup", "lemon curd", "or store-bought"),
                    line(1, "cup", "milk", "(or almond milk)")])
        self.assertEqual(plan(r, MeasureSettings(note=True)).changes["notes"][0]["text"].split("\n\n"),
                         ["1/2 cup (120 ml) unsalted butter, room temperature", "1 cup (240 ml) lemon curd or store-bought",
                          "1 cup (240 ml) milk (or almond milk)"])

    def test_spoons_with_grams_in_the_note(self):
        r = recipe([line(1, "tablespoon", "cornstarch", "(8g)"), line(14, "tablespoon", "unsalted butter", "(200g) softened to room temperature, see Note"),
                    line(2, "tablespoon", "lemon juice", "fresh, (30ml)"), line(1, "teaspoon", "salt")])
        for lines in ("amount", "rule"):
            self.assertTrue(plan(r, MeasureSettings(lines=lines, note=True)).empty)

    def test_only_the_ones_without_it_get_it(self):
        r = recipe([line(2, "pound", "beef", "900 g"), line(1, "cup", "milk")], ["Bake at 350°F (175°C) in a 9-inch pan."])
        out = plan(r, ALL).changes
        self.assertEqual([x["note"] for x in out["recipeIngredient"]], ["900 g", "(240 ml)"])
        self.assertEqual(out["recipeInstructions"][0]["text"], "Bake at 350°F (175°C) in a 9-inch (23 cm) pan.")
        self.assertEqual(out["notes"][0]["text"], "1 cup (240 ml) milk")

    def test_the_size_of_a_can(self):
        self.assertEqual(notes_of(recipe([line(2, "can", "tomatoes", "14 oz")]), lines="amount"), ["14 oz (395 g)"])

    def test_again_with_another_setting_replaces_ours(self):
        done = {MARK: "1.0 2026-12-22T00:00:00Z 3 added"}
        r = {**self.US_RECIPE, **plan(self.US_RECIPE, ALL).changes, "extras": done}
        self.assertTrue(plan(r, ALL).empty)
        self.assertEqual(notes_of(r, lines="rule"), ["(1 lb = 454 g)", "(1 cup = 240 ml)", ""])
        more = copy_with(r, 0, quantity=4)
        self.assertEqual(notes_of(more, lines="amount")[0], "(1.8 kg)")
        self.assertIn("4 pounds (1.8 kg) ground beef", plan(more, MeasureSettings(note=True)).changes["notes"][0]["text"])
        self.assertEqual(len(plan(more, MeasureSettings(note=True)).changes["notes"]), 1)

    def test_the_words_do_not_depend_on_what_mealie_made_of_the_line(self):
        r = recipe([line(2, "pound", "beef", display="2.0 pound beef")])
        self.assertEqual(plan(r, MeasureSettings(note=True)).changes["notes"][0]["text"], "2 pounds (905 g) beef")
        r["recipeIngredient"][0]["unit"].update(useAbbreviation=True, abbreviation="lb")
        self.assertEqual(plan(r, MeasureSettings(note=True)).changes["notes"][0]["text"], "2 lb (905 g) beef")

    def test_strange_recipes(self):
        for r in ({"id": "r", "recipeIngredient": None, "recipeInstructions": None, "notes": None},
                  {"id": "r", "recipeIngredient": [{}], "recipeInstructions": [{"text": None}], "notes": [{}]}, recipe(servings=None)):
            self.assertTrue(plan(r, ALL).empty)
        self.assertEqual(plan(recipe([line(1, "cup", "milk")], servings=0), MeasureSettings(note=True)).changes["notes"][0]["title"],
                         "Ingredients in the other measurements")


def copy_with(r, index, **changes):
    lines = [dict(x) for x in r["recipeIngredient"]]
    lines[index].update(changes)
    return {**r, "recipeIngredient": lines}


class ServiceTest(unittest.TestCase):
    def setUp(self):
        self.fake = FakeMealie().start()
        self.addCleanup(self.fake.stop)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.data, self.clock, self.notes = Path(tmp.name), Ticking(), Recorder()
        for unit in ("cup", "gram"):
            self.fake.add_unit(unit, unit + "s", standard=(1, unit))
        for food in ("flour", "sugar", "butter"):
            self.fake.add_food(food)
        self.config = Config(dry_run=False, mealie_url=self.fake.url, token=TOKEN, data_dir=self.data, settle_seconds=0, stale_seconds=1800,
                             poll_seconds=120, measure_steps=True, measure_lines="amount", measure_note=True)
        self.client = MealieClient(self.fake.url, TOKEN, timeout=2, retries=0, sleep=lambda s: None)

    def companion(self, ai=None, **changes):
        config = dataclasses.replace(self.config, **changes)
        return Companion(config, MealieClient(self.fake.url, TOKEN, timeout=2, retries=0, sleep=lambda s: None), notifier=self.notes, now=self.clock, ai=ai)

    def with_ai(self, **changes):
        self.ai = FakeAI().__enter__()
        self.addCleanup(self.ai.__exit__)
        return self.companion(AiClient(self.ai.url, "m", timeout=2), cleanup=True, ai_base_url=self.ai.url, ai_model="m", **changes)

    def add(self, comp, lines=("2 cups flour", "1 cup sugar"), steps=("Bake at 350°F.",), name="Cake"):
        comp.cycle()
        return self.fake.add_recipe(name, list(lines), steps=list(steps))["slug"]

    def cycles(self, comp, n=3):
        for _ in range(n):
            self.clock.advance(61)
            comp.cycle()

    def now(self, slug):
        r = self.fake.recipes[slug]
        return ([x.get("note") or "" for x in r["recipeIngredient"]], [s["text"] for s in r["recipeInstructions"]], [n["title"] for n in r["notes"]])


class LoopTests(ServiceTest):
    DONE = (["(480 ml)", "(240 ml)"], ["Bake at 350°F (175°C)."], ["Ingredients in the other measurements"])

    def test_a_new_recipe_gets_them_once(self):
        comp = self.companion()
        slug = self.add(comp)
        self.cycles(comp)
        lines, steps, notes = self.now(slug)
        self.assertEqual((lines, steps), self.DONE[:2])
        self.assertTrue(notes[0].startswith(self.DONE[2][0]))
        self.assertEqual(comp.totals["measured"], 1)
        writes = len(SnapshotStore(self.data).history(self.fake.recipes[slug]["id"]))
        self.assertEqual(writes, 2)  # the ingredients, and this
        self.cycles(comp, 4)
        self.cycles(self.companion(), 2)  # and after a restart
        self.assertEqual(len(SnapshotStore(self.data).history(self.fake.recipes[slug]["id"])), writes)

    def test_a_recipe_in_grams(self):
        comp = self.companion()
        slug = self.add(comp, ["500 grams flour", "100 grams butter"], ["Bake at 180°C."])
        self.cycles(comp)
        self.assertEqual(self.now(slug)[:2], (["(1.1 lb)", "(3.5 oz)"], ["Bake at 180°C (350°F)."]))

    def test_off_does_nothing(self):
        comp = self.companion(measure_steps=False, measure_lines="off", measure_note=False)
        slug = self.add(comp)
        self.cycles(comp)
        self.assertEqual(self.now(slug), (["", ""], ["Bake at 350°F."], []))
        self.assertEqual(comp.state.to_measure, {})

    def test_older_recipes_stay_as_they_are(self):
        old = self.fake.add_recipe("Old", ["1 cup flour"], steps=["Bake at 350°F."])["slug"]
        comp = self.companion()
        self.cycles(comp)
        self.assertEqual(self.now(old)[1], ["Bake at 350°F."])

    def test_undo_and_then_not_again(self):
        comp = self.companion()
        slug = self.add(comp)
        self.cycles(comp)
        undo(self.client, SnapshotStore(self.data), slug)
        self.assertEqual(self.now(slug), (["", ""], ["Bake at 350°F."], []))
        self.cycles(comp, 4)
        self.assertEqual(self.now(slug)[1], ["Bake at 350°F."])

    def test_a_tag_to_leave_it_alone(self):
        comp = self.companion(leave_alone_tag="Hands off")
        comp.cycle()
        slug = self.fake.add_recipe("Cake", ["1 cup flour"], steps=["Bake at 350°F."])["slug"]
        self.fake.recipes[slug]["tags"] = [self.client.create_tag("Hands off")]
        self.cycles(comp)
        self.assertEqual(self.now(slug)[1], ["Bake at 350°F."])

    def test_the_history_shows_it(self):
        comp = self.companion()
        self.add(comp)
        self.cycles(comp)
        change = recipe_changes(self.data)[0]
        self.assertIn("other measurements added", describe_change(change))
        path = SnapshotStore(self.data).history(change.recipe_id)[-1][1]
        lines, steps, notes = before_after(change, path)
        self.assertEqual([p["name"] for p in (lines, steps, notes)], ["Ingredients", "Steps", "Notes"])
        self.assertEqual([lines["old"][0]["text"], lines["new"][0]["text"]], ["2 cups flour", "2 cups flour (480 ml)"])
        self.assertEqual(notes["new"][0]["text"], "2 cups (480 ml) flour · 1 cup (240 ml) sugar")

    def test_waits_for_the_ai_and_for_the_ok(self):
        comp = self.with_ai()
        slug = self.add(comp, ["1 cup butter", "1 cup sugar", "2 cups flour"], STEPS)
        self.ai.down = True
        self.cycles(comp)
        self.assertEqual(self.now(slug)[1], STEPS)
        self.assertEqual(len(comp.state.to_measure), 1)
        self.ai.down = False
        self.ai.replies.append(json.dumps(GOOD))
        self.clock.advance(700)
        self.cycles(comp)
        store = SuggestionStore(self.data)
        self.assertEqual(len(store.waiting()), 1)
        self.assertEqual(self.now(slug)[1], STEPS)
        apply_suggestion(self.client, SnapshotStore(self.data), store, self.client.get_recipe(slug), now=self.clock)
        self.cycles(comp)
        self.assertEqual(self.now(slug)[1][2], "Add the flour. Bake at 350°F (175°C) for 12 minutes.")
        self.assertEqual(comp.state.to_measure, {})

    def test_after_a_no_the_old_steps_get_them(self):
        comp = self.with_ai()
        slug = self.add(comp, ["1 cup butter", "1 cup sugar", "2 cups flour"], STEPS)
        self.ai.replies.append(json.dumps(GOOD))
        self.cycles(comp)
        reject_suggestion(SuggestionStore(self.data), self.client.get_recipe(slug), now=self.clock)
        self.cycles(comp)
        self.assertEqual(self.now(slug)[1][1], "add the flour then bake 12 minutes at 350°F (175°C)")
        self.assertEqual(SuggestionStore(self.data).waiting(), [])

    def test_only_the_lines_do_not_wait_and_the_suggestion_still_fits(self):
        comp = self.with_ai(measure_steps=False, measure_note=False)
        slug = self.add(comp, ["1 cup butter", "1 cup sugar", "2 cups flour"], STEPS)
        self.ai.replies.append(json.dumps(GOOD))
        self.cycles(comp)
        self.assertEqual(self.now(slug)[0], ["(240 ml)", "(240 ml)", "(480 ml)"])
        store = SuggestionStore(self.data)
        self.assertEqual(len(store.waiting()), 1)
        apply_suggestion(self.client, SnapshotStore(self.data), store, self.client.get_recipe(slug), now=self.clock)
        self.assertEqual(self.now(slug)[1][0], "Grease the pan.")


class DryRunTests(ServiceTest):
    def real(self, entry, **kw):
        return do_for_real(self.client, self.data, entry["recipeId"], mark(entry), Catalog(self.client.list_foods(), self.client.list_units()),
                           dataclasses.replace(_parse_settings(self.config), dry_run=False), now=self.clock, **kw)

    def test_shown_and_not_written(self):
        comp = self.companion(dry_run=True)
        slug = self.add(comp)
        self.cycles(comp)
        self.assertEqual(self.now(slug)[1], ["Bake at 350°F."])
        entry = PreviewStore(self.data).all()[0]
        self.assertIn("Step 1: Bake at 350°F (175°C).", entry["measures"])
        self.real(entry, measure=MeasureSettings.of(self.config))
        self.assertEqual(self.now(slug)[:2], LoopTests.DONE[:2])
        self.assertEqual(PreviewStore(self.data).all(), [])

    def test_a_recipe_with_nothing_to_parse_is_shown_too(self):
        comp = self.companion(dry_run=True)
        slug = self.add(comp, [])
        self.cycles(comp)
        entry = PreviewStore(self.data).all()[0]
        self.assertEqual((entry["of"], entry["measures"]), (0, ["Step 1: Bake at 350°F (175°C)."]))
        with self.assertRaises(Changed):  # switched off in the meantime
            self.real(entry)
        comp = self.companion()
        self.cycles(comp)
        self.assertEqual(self.now(slug)[1], ["Bake at 350°F (175°C)."])

    def test_new_steps_come_first_and_the_page_says_so(self):
        comp = self.with_ai(dry_run=True)
        slug = self.add(comp, ["1 cup butter", "1 cup sugar", "2 cups flour"], STEPS)
        self.ai.replies.append(json.dumps(GOOD))
        self.cycles(comp)
        entry = PreviewStore(self.data).all()[0]
        said = for_real(comp.config, self.client, entry["recipeId"], mark(entry))
        self.assertIn("The other measurements are not in it yet", " ".join(said["lines"]))
        self.assertEqual(self.now(slug), (["", "", ""], STEPS, []))
        self.assertEqual(len(SuggestionStore(self.data).waiting()), 1)

    def test_an_entry_of_before_this_was_there_still_counts(self):
        comp = self.companion(dry_run=True, measure_steps=False, measure_lines="off", measure_note=False)
        self.add(comp)
        self.cycles(comp)
        self.assertNotIn("measures", PreviewStore(self.data).all()[0])


class CommandTests(ServiceTest):
    def run_it(self, slug, for_real=False, **changes):
        out = io.StringIO()
        code = commands.measure_cmd(dataclasses.replace(self.config, **changes), slug, out, self.client, for_real=for_real)
        return code, out.getvalue()

    def test_an_older_recipe(self):
        slug = self.fake.add_recipe("Old", ["1 cup flour"], steps=["Bake at 350°F."])["slug"]
        code, text = self.run_it(slug, dry_run=True)
        self.assertEqual(code, commands.OK)
        self.assertIn("350°F (175°C)", text)
        self.assertEqual(self.now(slug)[1], ["Bake at 350°F."])
        code, text = self.run_it(slug, dry_run=True, for_real=True)
        self.assertIn(f"undo {slug}", text)
        self.assertEqual(self.now(slug)[1], ["Bake at 350°F (175°C)."])
        self.assertIn("Nothing to add", self.run_it(slug)[1])

    def test_refused_when_all_are_off(self):
        slug = self.fake.add_recipe("Old", [], steps=["Bake at 350°F."])["slug"]
        code, text = self.run_it(slug, measure_steps=False, measure_lines="off", measure_note=False)
        self.assertEqual(code, commands.REFUSED)
        self.assertIn("MEASURE_STEPS", text)


if __name__ == "__main__":
    unittest.main()
