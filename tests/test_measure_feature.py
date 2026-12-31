"""The other measurements in a recipe: the three places, both directions, the loop, the dry run, undo and the command."""

import dataclasses
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from companion import commands, measure_feature
from companion.ai import AiClient
from companion.catalog import Catalog
from companion.cleanup_feature import SuggestionStore, apply_suggestion, reject_suggestion
from companion.config import Config
from companion.history import describe_change, recipe_changes, undoable
from companion.loop import Companion, _parse_settings
from companion.mealie import MealieClient
from companion.measure_feature import MeasureSettings, Wrote, plan
from companion.measures import METRIC, US
from companion.preview import Changed, PreviewStore, do_for_real, mark
from companion.store import SnapshotStore
from companion.web.history_page import before_after
from companion.web.preview_page import for_real
from companion.writer import MARKERS, EditedSince, undo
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

    def test_only_the_list_that_companion_wrote_is_replaced(self):
        settings, milk = MeasureSettings(note=True), [line(1, "cup", "milk")]
        [ours] = plan(recipe(milk), settings).changes["notes"]
        old = {**ours, "text": "2 cups (480 ml) milk"}  # what Companion wrote for the amounts before
        plain, theirs = {"title": "Ingredients in metric", "text": "mine"}, {"title": "Ingredients in metric (for 4 servings)", "text": "mine too"}
        done = {**recipe(milk, notes=[plain, theirs, old]), "extras": {MARK: json.dumps({"result": "1 added"})}}
        self.assertEqual(plan(done, settings, Wrote(notes={(old["title"], old["text"])})).changes["notes"], [plain, theirs, ours])
        self.assertEqual(plan(done, settings, Wrote()).changes["notes"], [plain, ours])  # the undo data is gone: the title has to tell

    def test_what_the_import_left_in_the_name_or_the_note(self):
        everything = MeasureSettings(lines="amount", note=True)
        for x in (line(2, "pound", "ground beef", "lean, about 900 g"), line(2, "pound", "(900g) ground beef"), line(2, "pound", "/ 900g ground beef"),
                  line(1, "cup", "flour", "sifted (120g)"), line(1, "cup", "(120g) flour"), line(500, "gram", "flour", "about 4 cups"),
                  line(2, "pound", "beef", "1.8-2 lb / 0.9 kg")):
            self.assertTrue(plan(recipe([x]), everything).empty, x)
        # another amount, or a size: not the conversion
        self.assertEqual(notes_of(recipe([line(8, "ounce", "cheese", "(50 g extra for the top)"), line(2, "pound", "beef", "in 1-inch cubes")]), lines="amount"),
                         ["(50 g extra for the top) (225 g)", "in 1-inch cubes (905 g)"])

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

    def test_a_size_of_the_writer_that_does_not_match(self):
        """No second one beside it, and a person hears about it: the wrong half may be either one."""
        everything = MeasureSettings(lines="amount", note=True)
        for x in (line(3, "pound", "beef", "(905 g)"), line(3, "pound", "beef", "(905 g, trimmed)"), line(3, "pound", "beef", "905 g"),
                  line(3, "pound", "beef", "lean, about 905 g"), line(3, "pound", "beef", "/ 905 g"), line(3, "pound", "beef", "or 905 g"),
                  line(3, "pound", "(905g) ground beef"), line(3, "pound", "/ 905g ground beef"), line(500, "gram", "flour", "(3 lb)"),
                  line(1, "cup", "milk", "(480 ml)"), line(1, "tablespoon", "milk", "(60 ml)"), line(1.5, "pound", "beef", "(905 g)"),
                  line(5, "pound", "beef", "(900 g-1.35 kg)"), line(2, "can", "beans", "14 oz (200 g)")):
            with self.subTest(x["note"] or x["food"]["name"]):
                out = plan(recipe([x]), everything)
                self.assertTrue(out.empty, out.changes)
                self.assertEqual(len(out.doubts), 1, out.doubts)
                self.assertIn("the two sizes do not match", out.doubts[0])
        self.assertIn("3 pounds beef (905 g)", plan(recipe([line(3, "pound", "beef", "(905 g)")]), everything).doubts[0])

    def test_no_doubt_about_what_fits_or_can_not_be_judged(self):
        for x in (line(2, "pound", "beef", "(900 g)"), line(2, "pound", "beef", "(1 kg)"), line(1, "cup", "flour", "(120 g)"),
                  line(1, "tablespoon", "cornstarch", "(8 g)"), line(0.125, "teaspoon", "salt", "(1 ml)"), line(2, "pound", "beef", "1.8-2 lb / 0.9 kg"),
                  line(2, "can", "beans", "14 oz (400 g)"), line(2, "pound", "beef", "(2 x 450 g)")):
            out = plan(recipe([x]), ALL)
            self.assertEqual((out.empty, out.doubts), (True, []), x)
        for note in ("plus 50 g for the top", "or 500 g turkey"):  # ours would stand behind another amount
            self.assertTrue(plan(recipe([line(8, "ounce", "tuna", note)]), MeasureSettings(lines="amount")).empty)
        for note in ("(400 g can)", "in 1-inch (2.5 cm) cubes", "(50 g extra for the top)"):
            out = plan(recipe([line(8, "ounce", "tuna", note)]), MeasureSettings(lines="amount"))
            self.assertEqual((out.changes["recipeIngredient"][0]["note"], out.doubts), (f"{note} (225 g)", []))
        fits = ["2 pounds (900 g) beef", "2 lb/900 g beef", "1 cup (120 g) flour", "350°F (180°C)", "1-1/2 cups (360 ml)", "2-3 pounds (0.9-1.35 kg)",
                "9- by 13-inch (23- by 33-cm) pan", "1 cup plus 2 tablespoons (270 ml)", "1/4 oz (7 g)", "3 pounds (905 g each)"]
        out = plan(recipe(steps=fits), MeasureSettings(steps=True))
        self.assertEqual((out.empty, out.doubts), (True, []))

    def test_a_step_with_two_sizes_that_do_not_match(self):
        wrong = ["3 pounds (905 g) beef", "3 pounds beef (905 g)", "3 pounds (905 g, trimmed)", "3 lb/900 g beef", "500 g (3 lb) flour", "1½ cups (240 ml) milk",
                 "a 12-inch (23 cm) pan", "a 9x13-inch (20x20 cm) pan", "400°F (175°C)", "4-5 pounds (0.9-1.35 kg)", "2 cups plus 2 tablespoons (150 ml)",
                 "1 can (14 oz / 200 g)"]
        out = plan(recipe(steps=wrong), MeasureSettings(steps=True))
        self.assertTrue(out.empty, out.changes)
        self.assertEqual([d.split(":")[0] for d in out.doubts], [f"Step {n}" for n in range(1, len(wrong) + 1)])
        self.assertIn("“3 pounds (905 g)”: the two sizes do not match", out.doubts[0])
        self.assertEqual(plan(recipe(steps=wrong), MeasureSettings(lines="amount")).doubts, [])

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


class WhatTests(unittest.TestCase):
    """Smaller and bigger units, each on its own switch, in all three places."""
    BOTH_SYSTEMS = recipe([line(1.4, "kilogram", "potatoes"), line(1500, "gram", "flour"), line(2, "pound", "beef", "lean"), line(32, "ounce", "ham"),
                           line(200, "gram", "butter"), line(1, "quart", "stock"), line(1, "tablespoon", "salt"), line(2, "can", "beans", "28 oz")],
                          ["Boil 1.4 kg potatoes in 1.5 l water.", "Brown 2 lb beef at 350°F."])

    def test_smaller_alone(self):
        out = plan(self.BOTH_SYSTEMS, dataclasses.replace(ALL, other=False, smaller=True)).changes
        self.assertEqual([x["note"] for x in out["recipeIngredient"]], ["(1400 g)", "", "lean (32 oz)", "", "", "(4 cups)", "", "28 oz"])
        self.assertEqual([x["text"] for x in out["recipeInstructions"]], ["Boil 1.4 kg (1400 g) potatoes in 1.5 l (1500 ml) water.", "Brown 2 lb (32 oz) beef at 350°F."])
        self.assertEqual(out["notes"][0]["text"], "1 2/5 kilograms (1400 g) potatoes\n\n2 pounds (32 oz) beef, lean\n\n1 quart (4 cups) stock")

    def test_bigger_alone(self):
        self.assertEqual(notes_of(self.BOTH_SYSTEMS, lines="amount", other=False, bigger=True),
                         ["", "(1.5 kg)", "lean", "(2 lb)", "", "", "", "28 oz (1.75 lb)"])

    def test_all_three(self):
        self.assertEqual(notes_of(self.BOTH_SYSTEMS, lines="amount", smaller=True, bigger=True),
                         ["(1400 g / 3.1 lb)", "(1.5 kg / 3.3 lb)", "lean (32 oz / 905 g)", "(2 lb / 905 g)", "(7 oz)", "(4 cups / 945 ml)", "", "28 oz (1.75 lb / 795 g)"])
        self.assertEqual(notes_of(self.BOTH_SYSTEMS, lines="rule", smaller=True, bigger=True),
                         ["(1 kg = 1000 g = 2.2 lb)", "(1000 g = 1 kg = 2.2 lb)", "lean (1 lb = 16 oz = 454 g)", "(16 oz = 1 lb = 454 g)", "(100 g = 3.5 oz)",
                          "(1 quart = 4 cups = 945 ml)", "", "28 oz (1.75 lb / 795 g)"])

    def test_where_or_what_off_is_all_off(self):
        for off in ({"other": False}, {"kinds": ()}, {"other": False, "smaller": True, "kinds": ("temperature", "length")}, {"steps": False, "lines": "off", "note": False}):
            settings = dataclasses.replace(ALL, **off)
            self.assertFalse(settings.on)
            self.assertTrue(plan(self.BOTH_SYSTEMS, settings).empty)
            self.assertIn("off", settings.why_nothing)
        self.assertEqual((ALL.on, ALL.why_nothing), (True, ""))

    def test_once_more_changes_nothing_and_another_choice_replaces_ours(self):
        every = [dataclasses.replace(ALL, lines=lines, other=a, smaller=b, bigger=c) for lines in ("amount", "rule") for a in (True, False) for b in (True, False)
                 for c in (True, False) if a or b or c]
        for first in every:
            r = {**self.BOTH_SYSTEMS, **plan(self.BOTH_SYSTEMS, first).changes, "extras": {MARK: "1.0 2026-12-22T00:00:00Z 3 added"}}
            self.assertTrue(plan(r, first).empty, plan(r, first).said)
            for then in every:
                self.assertEqual([x["note"] for x in plan(r, then).changes.get("recipeIngredient", r["recipeIngredient"])],
                                 [x["note"] for x in plan(self.BOTH_SYSTEMS, then).changes.get("recipeIngredient", self.BOTH_SYSTEMS["recipeIngredient"])])

    def test_the_line_says_it_already(self):
        both = MeasureSettings(lines="amount", note=True, smaller=True, bigger=True)
        self.assertEqual(notes_of(recipe([line(2, "pound", "beef", "32 oz")]), lines="amount", smaller=True), ["32 oz (905 g)"])
        self.assertEqual(notes_of(recipe([line(2, "pound", "beef", "32 oz")]), lines="amount", smaller=True, bigger=True, other=False), ["32 oz"])
        for note in ("(900 g)", "(32 oz / 905 g)"):
            self.assertTrue(plan(recipe([line(2, "pound", "beef", note)]), both).empty)
        out = plan(recipe([line(2, "kilogram", "beef", "(1400 g)")]), dataclasses.replace(both, other=False))
        self.assertEqual((out.empty, len(out.doubts)), (True, 1))
        self.assertIn("do not match", out.doubts[0])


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
                             poll_seconds=120, measure_steps=True, measure_lines="amount", measure_note=True,
                             measure_lines_always=True)  # (MealieConvertsTests has the default)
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

    def test_two_sizes_that_do_not_match_are_in_the_log(self):
        comp = self.companion()
        slug = self.add(comp, steps=("Brown 3 pounds (905 g) beef.",))
        with self.assertLogs("companion.measure", "INFO") as logs:
            self.cycles(comp)
        self.assertEqual(self.now(slug)[1], ["Brown 3 pounds (905 g) beef."])
        self.assertEqual(sum("Step 1: “3 pounds (905 g)”: the two sizes do not match" in x for x in logs.output), 1)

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
        self.assertIn(": other measurements added", describe_change(change))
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

    def test_with_a_line_left_as_text_they_come_later(self):
        comp = self.companion(dry_run=True)
        slug = self.add(comp, ["2 cups flour", "1 cup sugar"])
        self.cycles(comp)
        entry = PreviewStore(self.data).all()[0]
        said = for_real(comp.config, self.client, entry["recipeId"], mark(entry), ["0"])
        self.assertIn("because you left something as text", " ".join(said["lines"]))
        self.assertEqual(self.now(slug), (["", "1 cup sugar"], ["Bake at 350°F."], []))
        self.cycles(comp)
        self.assertEqual(self.now(slug)[1], ["Bake at 350°F."])
        comp = self.companion()  # the dry run is off
        self.cycles(comp)
        lines, steps, _ = self.now(slug)
        self.assertEqual(steps, ["Bake at 350°F (175°C)."])
        self.assertEqual(self.client.get_recipe(slug)["recipeIngredient"][1]["quantity"], 0)  # still text

    def bread_for_real(self, **settings):
        """A dough on the Dry run page, with "Do this one for real". The clock stands still, as in do_for_real."""
        for name in ("water", "salt", "yeast"):
            self.fake.add_food(name)
        comp = self.companion(dry_run=True, **settings)
        slug = self.add(comp, ["4 cups flour", "300 grams water", "8 grams salt", "5 grams yeast"], ["Knead it.", "Bake at 450°F."])
        self.cycles(comp)
        start, entry = self.now(slug), PreviewStore(self.data).all()[0]
        for_real(comp.config, self.client, entry["recipeId"], mark(entry))
        return slug, start, SnapshotStore(self.data), entry["recipeId"]

    def test_undo_after_for_real_asks_nothing_and_goes_back_one_by_one(self):
        for settings in ({}, {"measure_grams": True, "bakers_percent": True}):
            with self.subTest(settings):
                self.setUp()
                slug, start, store, rid = self.bread_for_real(**settings)
                self.assertEqual([s["feature"] for _, s in store.history(rid)], ["parse", "measure"])
                self.assertEqual([c.feature for c in recipe_changes(self.data)][:2], ["measure", "parse"])
                self.assertEqual(any("percent" in n["title"] for n in self.client.get_recipe(slug)["notes"]), bool(settings))
                newest = store.history(rid)[-1][0].name
                self.assertEqual(undoable(self.data, rid), {f"{rid}/{newest}"})
                undo(self.client, store, slug, only=newest)
                self.assertEqual(self.client.get_recipe(slug)["notes"], [])
                undo(self.client, store, slug)
                self.assertEqual(self.now(slug), start)

    def test_undo_after_for_real_still_asks_about_every_edit_of_a_person(self):
        """Before, between and after Companion's two writes."""
        def edit(slug):
            steps = self.client.get_recipe(slug)["recipeInstructions"]
            self.client.patch_recipe(slug, {"recipeInstructions": [{**steps[0], "text": steps[0]["text"] + " Mine."}, *steps[1:]]})
            lines = self.client.get_recipe(slug)["recipeIngredient"]
            self.client.patch_recipe(slug, {"recipeIngredient": [{**lines[0], "note": "mine"}, *lines[1:]]})

        with self.subTest("after"):
            slug, _, store, _ = self.bread_for_real()
            edit(slug)
            with self.assertRaises(EditedSince):
                undo(self.client, store, slug)
        with self.subTest("between the undo of one and the other"):
            self.setUp()
            slug, _, store, _ = self.bread_for_real()
            undo(self.client, store, slug)
            edit(slug)
            with self.assertRaises(EditedSince):
                undo(self.client, store, slug)
        with self.subTest("between the two writes"):
            self.setUp()
            real = measure_feature.write

            def late(client, store, suggestions, recipe, *a, **kw):
                edit(recipe["slug"])
                return real(client, store, suggestions, client.get_recipe(recipe["id"]), *a, **kw)
            with mock.patch("companion.measure_feature.write", late):
                slug, _, store, _ = self.bread_for_real()
            undo(self.client, store, slug)  # the measurements alone: they came after the edit
            self.assertIn("Mine.", self.now(slug)[1][0])
            with self.assertRaises(EditedSince):
                undo(self.client, store, slug)
        with self.subTest("before: nothing is written"):
            self.setUp()
            comp = self.companion(dry_run=True)
            slug = self.add(comp)
            self.cycles(comp)
            entry = PreviewStore(self.data).all()[0]
            edit(slug)
            with self.assertRaises(Changed):
                self.real(entry, measure=MeasureSettings.of(self.config))
            self.assertEqual(SnapshotStore(self.data).history(entry["recipeId"]), [])

    def as_noted_before(self, store, rid):
        """The two changes with the same moment in their names, as older versions saved them."""
        (parse, _), (measure, _) = store.history(rid)
        parse.rename(new := parse.with_name(measure.name.replace("-measure", "-parse")))
        self.assertLess(measure.name, new.name)

    def test_undo_of_a_pair_noted_in_the_wrong_order(self):
        slug, start, store, rid = self.bread_for_real()
        self.as_noted_before(store, rid)
        before = {p.name: p.read_bytes() for p in (store.root / rid).iterdir()}
        self.assertEqual([s["feature"] for _, s in store.history(rid)], ["parse", "measure"])
        self.assertEqual(before, {p.name: p.read_bytes() for p in (store.root / rid).iterdir()})
        undo(self.client, store, slug, only=store.history(rid)[-1][0].name)
        undo(self.client, store, slug)
        self.assertEqual(self.now(slug), start)

    def test_undo_of_such_a_pair_still_asks_about_every_edit(self):
        def edit(slug):
            steps = self.client.get_recipe(slug)["recipeInstructions"]
            self.client.patch_recipe(slug, {"recipeInstructions": [{**steps[0], "text": steps[0]["text"] + " Mine."}, *steps[1:]]})
            lines = self.client.get_recipe(slug)["recipeIngredient"]
            self.client.patch_recipe(slug, {"recipeIngredient": [{**lines[0], "note": "mine"}, *lines[1:]]})

        with self.subTest("after"):
            slug, _, store, rid = self.bread_for_real()
            self.as_noted_before(store, rid)
            edit(slug)
            with self.assertRaises(EditedSince):
                undo(self.client, store, slug)
        with self.subTest("between the undo of one and the other"):
            self.setUp()
            slug, _, store, rid = self.bread_for_real()
            self.as_noted_before(store, rid)
            undo(self.client, store, slug)
            edit(slug)
            with self.assertRaises(EditedSince):
                undo(self.client, store, slug)
        with self.subTest("between the two writes: no proof, so the old order and the old question"):
            self.setUp()
            real = measure_feature.write

            def late(client, store, suggestions, recipe, *a, **kw):
                edit(recipe["slug"])
                return real(client, store, suggestions, client.get_recipe(recipe["id"]), *a, **kw)
            with mock.patch("companion.measure_feature.write", late):
                slug, _, store, rid = self.bread_for_real()
            self.as_noted_before(store, rid)
            self.assertEqual([s["feature"] for _, s in store.history(rid)], ["measure", "parse"])
            with self.assertRaises(EditedSince):
                undo(self.client, store, slug)

    def test_two_sizes_that_do_not_match_are_shown(self):
        comp = self.companion(dry_run=True)
        slug = self.add(comp, steps=("Bake at 350°F.", "Brown 3 pounds (905 g) beef."))
        self.cycles(comp)
        entry = PreviewStore(self.data).all()[0]
        self.assertIn("Step 2: “3 pounds (905 g)”: the two sizes do not match", entry["measures"][-1])
        self.real(entry, measure=MeasureSettings.of(self.config))
        self.assertEqual(self.now(slug)[1], ["Bake at 350°F (175°C).", "Brown 3 pounds (905 g) beef."])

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

    def edited(self, slug, lines=(), steps=()):
        """Someone edits it in Mealie: ``lines`` = new amounts, ``steps`` = new texts."""
        r = self.client.get_recipe(slug)
        for x, quantity in zip(r["recipeIngredient"], lines):
            x["quantity"] = quantity
        for x, text in zip(r["recipeInstructions"], steps):
            x["text"] = text
        self.client.patch_recipe(slug, {k: r[k] for k in ("recipeIngredient", "recipeInstructions")})

    def test_an_old_size_of_ours_is_updated_and_the_writers_is_not(self):
        comp = self.companion()
        slug = self.add(comp, ["2 cups flour", "2 cups sugar"], ["Mix 2 cups flour.", "Add 2 cups (480 ml) milk.", "Bake at 350°F.", "Pour in 1 cup milk.",
                                                                    "Add 1 can (14 oz) beans."])
        cup, sugar = (next(x for x in rows if x["name"] == name) for rows, name in ((self.client.list_units(), "cup"), (self.client.list_foods(), "sugar")))
        # by the writer, exactly as we would say it
        self.fake.recipes[slug]["recipeIngredient"][1].update(quantity=2, unit=cup, food=sugar, note="(480 ml)")
        self.cycles(comp)
        self.assertEqual(self.now(slug)[:2], (["(480 ml)", "(480 ml)"], ["Mix 2 cups (480 ml) flour.", "Add 2 cups (480 ml) milk.",
                                                                       "Bake at 350°F (175°C).", "Pour in 1 cup (240 ml) milk.",
                                                                       "Add 1 can (14 oz / 395 g) beans."]))
        self.edited(slug, (3, 3), ["Mix 3 cups (480 ml) flour.", "Add 3 cups (480 ml) milk.", "Bake at 400°F (175°C).", "Slowly pour in 2 cups (240 ml) milk.",
                                    "Add 1 can (28 oz / 395 g) beans."])
        code, text = self.run_it(slug, for_real=True)
        self.assertEqual(code, commands.OK)
        self.assertEqual(self.now(slug)[:2], (["(720 ml)", "(480 ml)"], ["Mix 3 cups (720 ml) flour.", "Add 3 cups (480 ml) milk.",
                                                                       "Bake at 400°F (205°C).", "Slowly pour in 2 cups (240 ml) milk.",
                                                                       "Add 1 can (28 oz / 795 g) beans."]))
        for said in ("“3 cups sugar (480 ml)”", "Step 2: “3 cups (480 ml)”", "Step 4: “2 cups (240 ml)”"):
            self.assertIn(said, text)
        self.assertEqual(text.count("do not match"), 3)
        text = self.run_it(slug, for_real=True)[1]  # nothing left to do, and it still says so
        self.assertIn("Nothing to add", text)
        self.assertEqual(text.count("do not match"), 3)

    def test_a_size_inside_the_words_of_a_line_and_the_note(self):
        """The second time, the note under the recipe lost that line, or went away."""
        comp = self.companion()
        slug = self.add(comp, ["2 14 oz cans, drained"], ["Mix."])
        self.fake.recipes[slug]["recipeIngredient"][0].update(quantity=2, unit=None, food=None, note="14 oz each, drained", display="")
        self.run_it(slug, for_real=True)
        before = self.now(slug)
        self.assertEqual((before[0], len(before[2])), (["14 oz (395 g) each, drained"], 1))
        self.assertIn("Nothing to add", self.run_it(slug, for_real=True)[1])
        self.assertEqual(self.now(slug), before)

    def test_never_two_brackets_side_by_side(self):
        """"1 cup (8 oz) butter" became "1 cup (240 ml) (8 oz / 225 g) butter", in a line "(8 oz) (240 ml)"."""
        for food, note, want, row in (("butter", "(8 oz)", "(8 oz / 225 g)", "1 cup (240 ml) butter (8 oz)"),
                                      ("butter", "softened (8 oz)", "softened (8 oz / 225 g)", "1 cup (240 ml) butter, softened (8 oz)"),
                                      ("butter", "(8 oz each)", "(8 oz each)", "1 cup (240 ml) butter (8 oz each)"),
                                      ("sugar", "(packed)", "(packed) (240 ml)", "1 cup (240 ml) sugar (packed)"),
                                      ("sugar", "(packed by hand)", "(packed by hand)", "1 cup (240 ml) sugar (packed by hand)"),
                                      ("sugar", "(2 sticks) (packed)", "(2 sticks) (packed) (240 ml)", "1 cup (240 ml) sugar (2 sticks) (packed)"),
                                      ("butter (8 oz)", "", "", "1 cup (240 ml) butter (8 oz)"),
                                      (None, "(8 oz) butter", "(8 oz) butter (240 ml)", "1 cup (8 oz / 225 g) butter")):
            with self.subTest(food=food, note=note):
                self.setUp()
                comp = self.companion(measure_steps=True, measure_lines="amount", measure_note=True)
                slug = self.add(comp, ["1 cup flour"], ["Melt 1 cup (8 oz) butter."])
                self.fake.recipes[slug]["recipeIngredient"][0].update(
                    quantity=1, unit=self.fake.add_unit("cup", "cups"), food=self.fake.add_food(food) if food else None, note=note, display="")
                before = self.now(slug)
                self.run_it(slug, for_real=True)
                lines, steps, notes = now = self.now(slug)
                self.assertEqual((lines, steps), ([want], ["Melt 1 cup (8 oz / 225 g) butter."]))
                self.assertEqual(self.fake.recipes[slug]["notes"][-1]["text"], row)
                self.assertIn("Nothing to add", self.run_it(slug, for_real=True)[1])
                self.assertEqual(self.now(slug), now)
                undo(self.client, SnapshotStore(self.data), slug)
                self.assertEqual(self.now(slug), before)
                self.doCleanups()

    def test_an_old_size_without_the_undo_data_is_not_known_to_be_ours(self):
        comp = self.companion()
        slug = self.add(comp, ["2 cups flour"], ["Mix 2 cups flour."])
        self.cycles(comp)
        store = SnapshotStore(self.data)
        for path, _ in store.history(self.fake.recipes[slug]["id"]):
            store.trim(path, self.clock())
        self.edited(slug, (3,), ["Mix 3 cups (480 ml) flour."])
        text = self.run_it(slug, for_real=True)[1]
        self.assertEqual(self.now(slug)[:2], (["(480 ml)"], ["Mix 3 cups (480 ml) flour."]))
        self.assertEqual(text.count("do not match"), 2)

    def test_ours_with_more_than_one_size_is_updated_too(self):
        comp = self.companion(measure_smaller=True, measure_bigger=True)
        slug = self.add(comp, ["1.4 kg flour"], ["Mix 2 lb flour.", "Add 1 can (32 oz) beans.", "Pour in 2 lb (32 oz) milk.", "Bake at 350°F."])
        self.cycles(comp)
        self.assertEqual(self.now(slug)[1], ["Mix 2 lb (32 oz / 905 g) flour.", "Add 1 can (32 oz / 2 lb / 905 g) beans.", "Pour in 2 lb (32 oz / 905 g) milk.",
                                             "Bake at 350°F (175°C)."])
        now = {"measure_smaller": True, "measure_bigger": True, "for_real": True}
        self.assertIn("Nothing to add", self.run_it(slug, **now)[1])
        self.edited(slug, steps=["Mix 3 lb (32 oz / 905 g) flour.", "Add 1 can (16 oz / 2 lb / 905 g) beans.", "Pour in 3 lb (32 oz / 905 g) milk.",
                                 "Bake at 400°F (175°C)."])
        text = self.run_it(slug, **now)[1]
        # the writer's "(32 oz)" is never changed, so that one is for a person
        self.assertEqual(self.now(slug)[1], ["Mix 3 lb (48 oz / 1.35 kg) flour.", "Add 1 can (16 oz / 1 lb / 455 g) beans.", "Pour in 3 lb (32 oz / 905 g) milk.",
                                             "Bake at 400°F (205°C)."])
        self.assertIn("“3 lb (32 oz)”: the two sizes do not match", text)

    def test_the_settings_reach_it(self):
        saved = MeasureSettings.of(self.config)
        self.assertEqual((saved.other, saved.smaller, saved.bigger, saved.kinds), (True, False, False, ("weight", "volume", "temperature", "length")))
        for key, field, value in (("measure_other", "other", False), ("measure_smaller", "smaller", True), ("measure_bigger", "bigger", True),
                                  ("measure_weights", "kinds", ("volume", "temperature", "length")), ("measure_volumes", "kinds", ("weight", "temperature", "length")),
                                  ("measure_temperatures", "kinds", ("weight", "volume", "length")), ("measure_lengths", "kinds", ("weight", "volume", "temperature"))):
            new = MeasureSettings.of(dataclasses.replace(self.config, **{key: not getattr(self.config, key)}))
            self.assertEqual(new, dataclasses.replace(saved, **{field: value}))

    def test_other_switches_later(self):
        """A finished recipe stays; ``measure`` by hand makes it again as the switches are now, and undo works."""
        comp = self.companion()
        slug = self.add(comp, ["2 cups flour"], ["Mix 2 lb flour and 1500 g sugar.", "Bake at 350°F."])
        self.cycles(comp)
        before = self.now(slug)
        self.assertEqual(before[1], ["Mix 2 lb (905 g) flour and 1500 g (3.3 lb) sugar.", "Bake at 350°F (175°C)."])
        self.cycles(self.companion(measure_smaller=True, measure_bigger=True))
        self.assertEqual(self.now(slug), before)
        for what, want in (({"measure_smaller": True, "measure_bigger": True}, "Mix 2 lb (32 oz / 905 g) flour and 1500 g (1.5 kg / 3.3 lb) sugar."),
                           ({"measure_smaller": True, "measure_other": False}, "Mix 2 lb (32 oz) flour and 1500 g (1.5 kg / 3.3 lb) sugar."),  # nothing instead: it stays
                           ({}, "Mix 2 lb (905 g) flour and 1500 g (3.3 lb) sugar.")):
            self.run_it(slug, for_real=True, **what)
            self.assertEqual(self.now(slug)[1], [want, "Bake at 350°F (175°C)."])
            self.assertIn("Nothing to add", self.run_it(slug, for_real=True, **what)[1])
        for _ in range(3):
            undo(self.client, SnapshotStore(self.data), slug)
        self.assertEqual(self.now(slug), before)

    def test_a_smaller_unit_on_and_off_later(self):
        slug = self.fake.add_recipe("Old", ["x"])["slug"]
        self.fake.recipes[slug]["recipeIngredient"][0].update(quantity=2, unit=self.fake.add_unit("quart", "quarts"), food=self.fake.foods[0], note="", display="")
        for smaller, want in ((False, "(1.9 l)"), (True, "(8 cups / 1.9 l)"), (True, "(8 cups / 1.9 l)"), (False, "(1.9 l)")):
            self.run_it(slug, measure_smaller=smaller)
            self.assertEqual((self.now(slug)[0], len(self.now(slug)[2])), ([want], 1))

    def test_refused_when_there_is_nothing_to_add(self):
        slug = self.fake.add_recipe("Old", [], steps=["Bake at 350°F."])["slug"]
        code, text = self.run_it(slug, measure_other=False)
        self.assertEqual(code, commands.REFUSED)
        self.assertIn("MEASURE_OTHER, MEASURE_SMALLER and MEASURE_BIGGER are all off", text)

    def test_refused_when_all_are_off(self):
        slug = self.fake.add_recipe("Old", [], steps=["Bake at 350°F."])["slug"]
        code, text = self.run_it(slug, measure_steps=False, measure_lines="off", measure_note=False)
        self.assertEqual(code, commands.REFUSED)
        self.assertIn("MEASURE_STEPS", text)


class MealieConvertsTests(ServiceTest):
    """Mealie's own unit switch converts a line whose unit has a standard value, but not its note: no bracket there."""
    STANDARD = {"standardQuantity": 1.0, "standardUnit": "cup"}

    def setUp(self):
        super().setUp()
        self.config = dataclasses.replace(self.config, measure_lines_always=False)
        self.fake.add_unit("pound", "pounds")  # no standard value: Mealie can't convert this one

    @staticmethod
    def with_standard(x, **standard):
        return {**x, "unit": {**x["unit"], **(standard or MealieConvertsTests.STANDARD)}}

    def test_only_the_lines_and_only_with_a_whole_standard_value(self):
        cup = line(2, "cup", "milk")
        r = recipe([self.with_standard(cup)], ["Warm 2 cups milk."])
        self.assertEqual(sorted(plan(r, ALL).changes), ["notes", "recipeInstructions"])
        self.assertIn("2 cups (480 ml) milk", plan(r, ALL).changes["notes"][0]["text"])
        self.assertEqual(notes_of(r, lines="rule"), [""])
        self.assertEqual(notes_of(r, lines="amount", always=True), ["(480 ml)"])
        for half in ({"standardQuantity": None, "standardUnit": None}, {"standardQuantity": 1, "standardUnit": None}, {"standardQuantity": None, "standardUnit": "cup"},
                     {"standardQuantity": 0, "standardUnit": "cup"}, {"standardQuantity": 1, "standardUnit": ""}):
            self.assertEqual(notes_of(recipe([self.with_standard(cup, **half)]), lines="amount"), ["(480 ml)"], half)

    def test_a_note_with_a_size_or_a_bracket_of_the_writer_stays(self):
        for note in ("(8 oz)", "softened (8 oz)", "14 oz", "(480 ml)", "(500 ml)", "plus 50 g for the top"):
            self.assertTrue(plan(recipe([self.with_standard(line(2, "cup", "butter", note))]), MeasureSettings(lines="amount")).empty, note)
        self.assertEqual(notes_of(recipe([self.with_standard(line(0, "cup", "beans", "1 can (14 oz)"))]), lines="amount"), ["1 can (14 oz)"])

    def test_a_unit_without_the_fields_is_looked_up(self):
        r = recipe([line(2, "cup", "milk")])
        for listed, want in (({"cup": {"id": "cup", **self.STANDARD}}, True), ({"cup": {"id": "cup"}}, False), ({}, False), (None, False)):
            self.assertEqual(plan(r, MeasureSettings(lines="amount"), units=listed).empty, want, listed)

    def test_a_new_recipe_and_its_dry_run_say_the_same(self):
        lines = ("2 cups flour", "1 pound butter")
        dry = self.companion(dry_run=True)
        slug = self.add(dry, lines)
        self.cycles(dry)
        [entry] = PreviewStore(self.data).all()
        self.assertEqual(entry["measures"][:2], ["1 pound butter (455 g)", "Step 1: Bake at 350°F (175°C)."])
        self.assertIn("2 cups (480 ml) flour", entry["measures"][2])
        self.assertEqual(len(entry["measures"]), 3)
        comp = self.companion()
        self.cycles(comp)
        self.assertEqual(self.now(slug)[:2], (["", "(455 g)"], ["Bake at 350°F (175°C)."]))
        writes = len(SnapshotStore(self.data).history(self.fake.recipes[slug]["id"]))
        self.cycles(comp, 3)  # not unfinished, not edited
        self.assertEqual(len(SnapshotStore(self.data).history(self.fake.recipes[slug]["id"])), writes)
        self.assertEqual(comp.state.to_measure, {})

    def test_the_command_asks_mealie_for_a_unit_without_the_fields(self):
        slug = self.fake.add_recipe("Old", ["x"])["slug"]
        old = self.fake.recipes[slug]
        cup = {k: v for k, v in self.fake.units[0].items() if not k.startswith("standard")}
        old["recipeIngredient"][0].update(quantity=2, unit=cup, food=self.fake.foods[0], note="", display="")
        only = {"measure_steps": False, "measure_note": False, "for_real": True}
        self.assertIn("Mealie can convert", self.run_it(slug, **only)[1])
        for key in self.STANDARD:  # a Mealie that knows no standard values has no unit switch either
            self.fake.units[0].pop(key)
        self.run_it(slug, **only)
        self.assertEqual(self.now(slug)[0], ["(480 ml)"])

    def run_it(self, slug, for_real=False, **changes):
        out = io.StringIO()
        code = commands.measure_cmd(dataclasses.replace(self.config, **changes), slug, out, self.client, for_real=for_real)
        return code, out.getvalue()

    def test_a_bracket_that_is_there_stays_and_is_never_stale(self):
        comp = self.companion(measure_lines_always=True)
        slug = self.add(comp)
        self.cycles(comp)
        self.assertEqual(self.now(slug)[0], ["(480 ml)", "(240 ml)"])
        before = self.now(slug)
        comp = self.companion()
        self.cycles(comp, 3)
        self.assertIn("Nothing to add", self.run_it(slug, for_real=True)[1])
        self.assertEqual(self.now(slug), before)
        r = self.fake.recipes[slug]
        r["recipeIngredient"][0]["quantity"] = 3
        r["updatedAt"] = r["dateUpdated"] = self.fake.now()
        self.cycles(comp, 3)
        self.assertEqual(self.now(slug)[0], ["(720 ml)", "(240 ml)"])
        r["recipeIngredient"][1]["quantity"] = 2  # and by hand, when the service did not look yet
        self.run_it(slug, for_real=True)
        self.assertEqual(self.now(slug)[0], ["(720 ml)", "(480 ml)"])
        for _ in range(3):
            undo(self.client, SnapshotStore(self.data), slug, force=True)
        self.assertEqual(self.now(slug)[0], ["", ""])


if __name__ == "__main__":
    unittest.main()
