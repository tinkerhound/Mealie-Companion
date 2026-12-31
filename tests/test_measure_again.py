"""A person edits a measurement and leaves the bracket behind it as Companion wrote it: Companion renews its own bracket,
and the change is offered to the other recipe as one."""

import functools
import io
import unittest
from unittest import mock

from companion import commands, easy_sync, mealie_backup
from companion.as_is import AsIsStore
from companion.history import describe_change, recipe_changes
from companion.measure_again import _line_again
from companion.measure_feature import MeasureSettings
from companion.measures import What, add_other, behind, followed, put_in, taken_back
from companion.state import stop_writes, writes_stopped
from companion.store import SnapshotStore, read_json, write_json
from companion.writer import LeftAlone, EditedSince, apply_change, undo
from tests.test_easy import GOOD_EASY, answer
from tests.test_easy_sync import SyncTest, frozen
from tests.test_loop_ai import Ticking
from tests.test_measure_feature import ServiceTest, line

ALL = What(smaller=True, bigger=True)
OVEN = ("350°F (175°C)", "375°F (175°C)")
OVEN_CHANGE = "350°F (175°C) -> 375°F (190°C)"


class TextTests(unittest.TestCase):
    """``text`` as the writer has it gets its brackets, a person puts ``new`` for ``old``, and this comes out."""

    def follow(self, text, old, new, what=What(), now=None):
        was = add_other(text, what)
        self.assertIn(old, was)
        ours = {(x.says, x.piece) for x in behind(was, put_in(text, was))}
        return followed(was, was.replace(old, new, 1), ours, now or what)[0]

    def test_every_form(self):
        for text, old, new, want in (
                ("Heat to 350°F.", "350°F", "375°F", "Heat to 375°F (190°C)."),
                ("Heat to 350°F.", "350°F", "355°F", "Heat to 355°F (180°C)."),
                ("Heat to 350°F.", "350°F", "180°C", "Heat to 180°C (350°F)."),
                ("Heat to 180°C.", "180°C", "190°C", "Heat to 190°C (375°F)."),
                ("Use a 9x13-inch pan.", "9x13", "8x8", "Use a 8x8-inch (20x20 cm) pan."),
                ("Use a 9x13-inch pan.", "9x13-inch", "20x20 cm", "Use a 20x20 cm (8x8 inches) pan."),
                ("Add 8 oz. cream cheese.", "8 oz.", "12 oz.", "Add 12 oz. (340 g) cream cheese."),
                ("Simmer 2-3 cups stock.", "2-3", "3-4", "Simmer 3-4 cups (720-960 ml) stock."),
                ("Add 1 can (14 oz, drained) beans.", "14 oz", "28 oz", "Add 1 can (28 oz / 795 g, drained) beans."),
                ("Add 1 can (14 oz, drained) beans.", "14 oz", "400 g", "Add 1 can (400 g / 14 oz, drained) beans."),
                ("Add 1 cup milk, 1 cup cream.", "1 cup", "2 cups", "Add 2 cups (480 ml) milk, 1 cup (240 ml) cream."),
                ("Add 1 cup milk.", "1 cup", "3 tablespoons", "Add 3 tablespoons milk."),
                ("Add 1 cup (packed) sugar.", "1 cup", "2 cups", "Add 2 cups (480 ml) (packed) sugar."),
                ("Bake at 350°F (375°F for glass).", "350°F", "325°F", "Bake at 325°F (165°C) (375°F / 190°C for glass)."),
                ("Bake at 350°F (375°F for glass).", "375°F", "400°F", "Bake at 350°F (175°C) (400°F / 205°C for glass)."),
                ("Add 1 cup milk.", "1 cup", "16 tablespoons", "Add 16 tablespoons (240 ml) milk.")):
            with self.subTest(text, new=new):
                self.assertEqual(self.follow(text, old, new), want)

    def test_more_sizes_in_one_bracket_and_the_switches_of_now(self):
        self.assertEqual(self.follow("Mix 2 lb beef.", "2 lb", "3 lb", ALL), "Mix 3 lb (48 oz / 1.35 kg) beef.")
        self.assertEqual(self.follow("Mix 2 lb beef.", "2 lb", "1 kg", ALL), "Mix 1 kg (1000 g / 2.2 lb) beef.")
        self.assertEqual(self.follow("Mix 2 lb beef.", "2 lb", "3 lb", ALL, What()), "Mix 3 lb (1.35 kg) beef.")
        # switched off for this one meanwhile: not a wrong one, the usual one
        self.assertEqual(self.follow("Heat to 350°F.", "350°F", "375°F", now=What(kinds=("weight",))), "Heat to 375°F (190°C).")

    def test_not_certain_stays(self):
        for text, old, new in (("Heat to 350°F.", "350°F ", ""), ("Heat to 350°F.", "350°F", "350"), ("Heat to 350°F.", "350°F", "medium"),
                               ("Heat to 350°F.", "175", "180"), ("Heat to 350°F.", "350°F (175°C)", "375°F (190 °C)"),
                               ("Heat to 350°F.", "Heat to", "Slowly heat to"),
                               ("Add 1 cup milk, 1 cup cream.", "1 cup (240 ml) milk, 1 cup", "2 cups")):
            was = add_other(text)
            self.assertEqual(self.follow(text, old, new), was.replace(old, new, 1))
        # another one than Companion wrote behind that amount
        self.assertEqual(followed("Heat to 360°F (175°C).", "Heat to 400°F (175°C).", {(behind("350°F (175°C)", ["(175°C)"])[0].says, "(175°C)")},
                                  What())[0], "Heat to 400°F (175°C).")

    def test_a_size_never_stays_behind_another_amount(self):
        was = "Add 1 cup (240 ml) milk."
        ours = {(x.says, x.piece) for x in behind(was, ["(240 ml)"])}
        for now, then in (("14 tablespoons", "14 tablespoons"), ("15 tbsp", "15 tbsp"), ("16 tablespoons", "16 tablespoons (240 ml)"),
                          ("batch 2 and 1/2 cup", "batch 2 and 1/2 cup"), ("11/2 cups", "11/2 cups"), ("1 cup or 2", "1 cup or 2"),
                          ("two cups", "two cups"), ("1 heaped cup", "1 heaped cup (240 ml)"), ("about 1 cup", "about 1 cup (240 ml)"), ("1 1/4 cups", "1 1/4 cups (300 ml)")):
            with self.subTest(now):
                self.assertEqual(followed(was, was.replace("1 cup", now), ours, What())[0], f"Add {then} milk.")

    def test_in_the_bracket_of_the_writer(self):
        for text, old, new, want in (
                ("Melt 1 cup (8 oz) butter.", "8 oz", "12 oz", "Melt 1 cup (12 oz / 340 g) butter."),
                ("Melt 1 cup (8 oz) butter.", "1 cup", "2 cups", "Melt 2 cups (8 oz / 225 g) butter."),
                ("Melt 1 cup (8 oz) butter.", "(8 oz", "(8 oz each", "Melt 1 cup (8 oz each / 225 g) butter."),
                ("Melt 1 cup (8 oz) butter.", "8 oz", "200 oz", "Melt 1 cup (200 oz / 5.65 kg) butter.")):
            self.assertEqual(self.follow(text, old, new), want)
        # two brackets, from before that was left out: Companion's own is still put right
        was = "Melt 1 cup (240 ml) (8 oz / 225 g) butter."
        ours = {(x.says, x.piece) for x in behind(was, ["(240 ml)", "/ 225 g"])}
        self.assertEqual(followed(was, was.replace("1 cup", "2 cups"), ours, What())[0], "Melt 2 cups (480 ml) (8 oz / 225 g) butter.")

    def test_undo_leaves_the_edit(self):
        self.assertEqual(taken_back("Heat to 375°F (175°C) now.", "Heat to 350°F (175°C).", "Heat to 350°F.", ["(175°C)"]), "Heat to 375°F now.")
        self.assertEqual(taken_back("Heat to 400°F (190°C).", "Heat to 375°F (190°C).", "Heat to 375°F (175°C).", ["(190°C)"]),
                         "Heat to 400°F (175°C).")
        self.assertIsNone(taken_back("1 cup (240 ml), 2 cups (240 ml)", "1 cup (240 ml)", "1 cup", ["(240 ml)"]))


class AgainTest(SyncTest):
    """A new recipe that got its brackets, and then its easy copy."""
    MEASURES = {"measure_steps": True, "measure_lines": "amount", "measure_lines_always": True, "measure_note": True}
    COPY_OVEN = "Bake for 12 minutes at 350°F (175°C)."

    def setUp(self):
        super().setUp()
        self.clock = Ticking()  # the undo data is sorted by time

    def yes(self, comp, item=None, **more):
        return super().yes(comp, item, now=self.clock, **more)

    def made(self, step=None, **changes):
        comp = self.easy_only(**{**self.MEASURES, "easy_sync": "ask", **changes})
        r = self.new_recipe(comp)
        if step:
            self.fake.recipes[r["slug"]]["recipeInstructions"][1]["text"] = step
        self.ai.replies.append(answer({**GOOD_EASY, 2: ["Add the flour.", self.COPY_OVEN]}))
        for _ in range(3):
            self.later(comp, 2)
        return comp, comp.client.get_recipe(r["id"])

    def edit(self, recipe, old=OVEN[0], new=OVEN[1]):
        """Everywhere: the copy says the oven in two steps."""
        n = self.at(recipe, old)
        for step in recipe["recipeInstructions"]:
            step["text"] = step["text"].replace(old, new)
        self.saved(recipe)
        return n

    def at(self, recipe, words):
        return next(n for n, t in enumerate(self.texts(recipe)) if words in t)

    def snaps(self, recipe):
        return [x["feature"] for _, x in SnapshotStore(self.data).history(recipe["id"]) if x["status"] == "written"]

    def undo(self, comp, recipe, **more):
        return undo(comp.client, SnapshotStore(self.data), recipe["slug"], now=self.clock, **more)

    def is_by_hand(self, comp, recipe):
        """Nothing is written, and a person is asked, as before this was there."""
        before = frozen(self.original()), frozen(self.copied())
        item = self.look(comp)
        self.assertEqual((frozen(self.original()), frozen(self.copied())), before)
        self.assertEqual(easy_sync.ready_ways(item), [])
        self.assertIn("do not match", next(iter(item["ways"].values()))["manual"])
        self.assertIn(OVEN[1], "\n".join(self.texts(recipe)))

    def flour_line(self, recipe):
        [line] = [i for i in recipe["recipeIngredient"] if "flour" in frozen(i)]
        return line["quantity"], line["note"]

    # --- both ways --------------------------------------------------------------------------------

    def test_edited_in_the_original(self):
        comp = self.pair_up()
        n = self.edit(self.original())
        self.look(comp)
        self.assertIn("375°F (190°C)", self.texts(self.original())[n])
        self.assertEqual(self.said(), [f"Step 2: {OVEN_CHANGE}"])
        self.assertEqual(self.snaps(self.original())[-1], "measure")
        self.assertIn("right again after an edit", describe_change(recipe_changes(self.data)[0]))
        told = len(self.notes.sent)
        for _ in range(3):
            self.later(comp, 2)
        self.assertEqual((self.said(), len(self.notes.sent)), ([f"Step 2: {OVEN_CHANGE}"], told))
        self.yes(comp)
        self.assertIn("Bake for 12 minutes at 375°F (190°C).", self.texts(self.copied()))
        self.quiet(comp)

    def test_the_time_of_a_step_goes_along_with_its_words(self):
        """12 minutes to 15 minutes in the original: the time Mealie shows with the step of the copy too."""
        comp = self.pair_up()
        n = self.at(self.copied(), "12 minutes")
        self.copied()["recipeInstructions"][n]["durationSeconds"] = 720
        self.edit(self.original(), "12 minutes", "15 minutes")
        self.look(comp)
        self.yes(comp)
        self.assertIn("15 minutes", self.texts(self.copied())[n])
        self.assertEqual(self.copied()["recipeInstructions"][n]["durationSeconds"], 900)

    def test_edited_in_the_copy_and_later_in_each_again(self):
        """The copy got its bracket from the original; the original got its new one from the copy."""
        comp = self.pair_up()
        self.edit(self.copied())
        self.look(comp)
        [said] = self.said()
        self.assertIn(OVEN_CHANGE, said)
        self.assertIn("Bake for 12 minutes at 375°F (190°C).", self.texts(self.copied()))
        self.yes(comp)
        self.assertIn("375°F (190°C)", self.texts(self.original())[1])
        self.quiet(comp)
        for recipe, old, new, want in ((self.original(), "375°F", "400°F", "400°F (205°C)"), (self.copied(), "400°F", "425°F", "425°F (220°C)"),
                                       (self.copied(), "425°F", "180°C", "180°C (350°F)"), (self.original(), "180°C", "190°C", "190°C (375°F)")):
            self.edit(recipe, old, new)
            self.look(comp)
            self.assertEqual(len(self.said()), 1, new)
            self.yes(comp)
            for each in (self.original(), self.copied()):
                self.assertIn(want, "\n".join(self.texts(each)))
            self.quiet(comp)

    def test_edited_in_both(self):
        comp = self.pair_up()
        self.edit(self.original())
        self.edit(self.copied(), OVEN[0], "400°F (175°C)")
        item = self.look(comp)
        self.assertEqual(sorted(easy_sync.ready_ways(item)), ["to-copy", "to-original"])
        self.yes(comp, way="to-copy")
        self.assertIn("Bake for 12 minutes at 375°F (190°C).", self.texts(self.copied()))
        self.quiet(comp)

    def test_an_ingredient_and_the_note_under_the_recipe(self):
        for side in ("original", "copied"):
            self.setUp()
            comp = self.pair_up()
            edited, other = (getattr(self, x)() for x in (side, {"original": "copied", "copied": "original"}[side]))
            self.assertEqual(self.flour_line(edited), (2, "(480 ml)"))
            self.set_flour(edited, 3)
            self.look(comp)
            self.assertEqual(self.flour_line(edited), (3, "(720 ml)"))
            self.assertIn("3 cups (720 ml) flour", edited["notes"][-1]["text"])
            self.assertEqual(self.said(), ["Flour: 2 cups (480 ml) -> 3 cups (720 ml)"])
            self.yes(comp)
            self.later(comp, 2)
            self.later(comp, 2)
            self.assertEqual(self.flour_line(other), (3, "(720 ml)"))
            for recipe in (edited, other):
                self.assertEqual(len(recipe["notes"]), 1)
                self.assertIn("3 cups (720 ml) flour", recipe["notes"][0]["text"], side)
            self.quiet(comp)
            self.doCleanups()

    def test_auto_writes_it(self):
        comp = self.pair_up(easy_sync="auto", easy_sync_where="both", mealie_backup="daily")
        with mock.patch.object(mealie_backup, "fresh_backup_there", return_value=True):
            self.edit(self.original())
            self.assertIsNone(self.look(comp))
        self.assertIn("Bake for 12 minutes at 375°F (190°C).", self.texts(self.copied()))
        self.quiet(comp)

    # --- not ours ---------------------------------------------------------------------------------

    def test_a_bracket_of_the_writer(self):
        for side in ("original", "copied"):
            self.setUp()
            comp = self.pair_up(step="add the flour then bake 12 minutes at 350°F (175°C)")
            self.edit(getattr(self, side)())
            self.is_by_hand(comp, getattr(self, side)())
            self.doCleanups()

    def test_a_bracket_that_a_person_changed(self):
        comp = self.pair_up()
        self.edit(self.original())
        self.look(comp)
        self.yes(comp)
        self.edit(self.original(), "375°F (190°C)", "375°F (185°C)")
        self.look(comp)
        [self.yes(comp, x) for x in self.queue.of(self.id)]
        for recipe in (self.original(), self.copied()):
            before = self.texts(recipe)
            self.edit(recipe, "375°F (185°C)", "450°F (185°C)")
            item = self.look(comp)
            self.assertIn("450°F (185°C)", "\n".join(self.texts(recipe)))
            self.assertEqual(easy_sync.ready_ways(item), [])
            for step, text in zip(recipe["recipeInstructions"], before):
                step["text"] = text
            self.saved(recipe)
            self.look(comp)

    def test_undo_data_thrown_away(self):
        comp = self.pair_up()
        store = SnapshotStore(self.data)
        for path, _ in store.history(self.id):
            store.trim(path, self.clock())
        self.edit(self.original())
        self.is_by_hand(comp, self.original())

    # --- when nothing may be written ------------------------------------------------------------------

    def test_dry_run_and_then_not(self):
        comp = self.pair_up()
        dry = self.easy_only(**self.MEASURES, easy_sync="ask", dry_run=True)
        self.edit(self.original())
        self.is_by_hand(dry, self.original())
        comp = self.easy_only(**self.MEASURES, easy_sync="ask")
        self.later(comp, 2)
        self.later(comp, 2)
        self.assertEqual(self.said(), [f"Step 2: {OVEN_CHANGE}"])

    def test_the_leave_alone_tag(self):
        for side in ("original", "copied"):
            self.setUp()
            comp = self.pair_up(leave_alone_tag="Hands off")
            getattr(self, side)()["tags"].append(self.fake.add_tag("Hands off"))
            self.edit(getattr(self, side)())
            self.is_by_hand(comp, getattr(self, side)())
            self.doCleanups()

    def test_switched_off(self):
        self.pair_up()
        self.edit(self.original())
        for off in ({"measure_steps": False}, {"measure_other": False}, {"measure_steps": False, "measure_lines": "off", "measure_note": False}):
            self.is_by_hand(self.easy_only(**{**self.MEASURES, "easy_sync": "ask", **off}), self.original())
            self.saved(self.original())
        comp = self.easy_only(**self.MEASURES, easy_sync="ask", measure_temperatures=False)  # only this kind: the usual one
        self.look(comp)
        self.assertEqual(self.said(), [f"Step 2: {OVEN_CHANGE}"])

    def test_nothing_else_of_the_measurements_goes_in_a_copy(self):
        comp = self.pair_up()
        with self.assertRaises(LeftAlone):
            apply_change(comp.client, SnapshotStore(self.data), self.copied(), {"notes": []}, feature="measure")

    # --- undo ---------------------------------------------------------------------------------------

    def test_undo_step_by_step_leaves_the_edits(self):
        comp = self.pair_up()
        self.set_flour(self.original(), 3)
        n = self.edit(self.original())
        self.look(comp)
        self.edit(self.original(), "375°F", "400°F")
        self.look(comp)
        self.assertIn("400°F (205°C)", self.texts(self.original())[n])
        self.undo(comp, self.original())
        self.assertIn("400°F (190°C)", self.texts(self.original())[n])
        self.later(comp, 2)  # and it does not come back
        self.later(comp, 2)
        self.assertIn("400°F (190°C)", self.texts(self.original())[n])
        self.undo(comp, self.original())
        self.assertIn("400°F (175°C)", self.texts(self.original())[n])
        self.assertEqual(self.flour_line(self.original()), (3, "(480 ml)"))
        self.undo(comp, self.original())
        self.assertTrue(self.texts(self.original())[n].endswith("at 400°F"), self.texts(self.original())[n])
        self.assertEqual((self.flour_line(self.original()), self.original()["notes"]), ((3, ""), []))
        self.later(comp, 2)
        self.assertTrue(self.texts(self.original())[n].endswith("at 400°F"))

    def test_undo_in_the_copy(self):
        comp = self.pair_up()
        n = self.edit(self.copied())
        self.look(comp)
        self.undo(comp, self.copied())
        self.assertIn(OVEN[1], self.texts(self.copied())[n])
        self.is_by_hand(comp, self.copied())

    def test_undo_after_it_went_over_is_no_new_change(self):
        comp = self.pair_up()
        self.edit(self.original())
        self.look(comp)
        self.yes(comp)
        self.undo(comp, self.original())
        self.assertIn(OVEN[1], self.texts(self.original())[1])
        self.quiet(comp)

    def test_undo_asks_when_it_is_not_clear(self):
        """The bracket is there twice now: which one is Companion's?"""
        comp = self.pair_up()
        n = self.edit(self.original(), OVEN[0], "375°F (175°C) or at 200°F (175°C)")
        self.set_flour(self.original(), 3)
        self.look(comp)
        self.assertIn("375°F (175°C) or at 200°F (175°C)", self.texts(self.original())[n])
        self.undo(comp, self.original())
        with self.assertRaises(EditedSince):
            self.undo(comp, self.original())
        self.undo(comp, self.original(), force=True)
        self.assertTrue(self.texts(self.original())[n].endswith("at 350°F"))


class AloneTest(ServiceTest):
    """A recipe without an easy copy."""

    def edit(self, slug, old, new):
        r = self.fake.recipes[slug]
        for step in r["recipeInstructions"]:
            step["text"] = step["text"].replace(old, new)
        self.clock.advance(1)
        r["updatedAt"] = self.fake.now()

    def test_it_is_right_again_after_an_edit(self):
        comp = self.companion()
        slug = self.add(comp, steps=("Bake at 350°F.", "Rest at 200°F (95°C)."))
        self.cycles(comp)
        self.edit(slug, "350°F", "375°F")
        self.edit(slug, "200°F", "300°F")
        self.fake.recipes[slug]["recipeIngredient"][0]["quantity"] = 3
        self.cycles(comp)
        lines, steps, notes = self.now(slug)
        self.assertEqual((lines, steps), (["(720 ml)", "(240 ml)"], ["Bake at 375°F (190°C).", "Rest at 300°F (95°C)."]))
        self.assertIn("3 cups (720 ml) flour", self.fake.recipes[slug]["notes"][0]["text"])
        self.assertEqual((len(notes), comp.totals["measured"], comp.state.to_measure), (1, 1, {}))
        writes = self.fake.count("PATCH")
        self.cycles(comp, 4)
        self.assertEqual(self.fake.count("PATCH"), writes)
        for want in ("Bake at 375°F (175°C).", "Bake at 375°F."):
            undo(self.client, SnapshotStore(self.data), slug)
            self.cycles(comp)
            self.assertEqual(self.now(slug)[1][0], want)

    def test_a_size_in_the_bracket_of_the_writer(self):
        comp = self.companion()
        slug = self.add(comp, ["1 cup butter"], ["Melt 1 cup (8 oz) butter."])
        self.fake.recipes[slug]["recipeIngredient"][0].update(quantity=1, unit=self.fake.add_unit("cup", "cups"), food=self.fake.add_food("butter"),
                                                              note="(8 oz)", display="")
        self.cycles(comp)
        self.assertEqual(self.now(slug)[:2], (["(8 oz / 225 g)"], ["Melt 1 cup (8 oz / 225 g) butter."]))
        writes = self.fake.count("PATCH")
        self.fake.recipes[slug]["recipeIngredient"][0]["quantity"] = 2
        self.edit(slug, "1 cup", "2 cups")  # the writer's 8 oz is not ours to change
        self.cycles(comp)
        self.assertEqual(self.now(slug)[:2], (["(8 oz / 225 g)"], ["Melt 2 cups (8 oz / 225 g) butter."]))
        self.fake.recipes[slug]["recipeIngredient"][0]["note"] = "(16 oz / 225 g)"
        self.edit(slug, "8 oz", "16 oz")
        self.cycles(comp)
        self.assertEqual(self.now(slug)[:2], (["(16 oz / 455 g)"], ["Melt 2 cups (16 oz / 455 g) butter."]))
        self.assertGreater(self.fake.count("PATCH"), writes)
        typed = (["(16 oz / 225 g)"], ["Melt 2 cups (16 oz / 225 g) butter."])
        for want in (typed, typed, (["(16 oz)"], ["Melt 2 cups (16 oz) butter."])):  # the second one: the note, for 2 cups
            undo(self.client, SnapshotStore(self.data), slug)
            self.assertEqual(self.now(slug)[:2], want)

    def test_two_brackets_from_before(self):
        """"(8 oz) (240 ml)" is no longer made, and is still put right."""
        settings = MeasureSettings(lines="amount")
        for note, quantity, want in (("(8 oz) (240 ml)", 2, "(8 oz / 225 g)"), ("(packed) (240 ml)", 2, "(packed) (480 ml)"), ("(8 oz) (240 ml)", 1, "(8 oz) (240 ml)")):
            was = line(1, "cup", "butter", note)
            self.assertEqual(_line_again(was, {**was, "quantity": quantity}, {"(240 ml)"}, settings)[0]["note"], want)

    def test_an_edit_of_something_else_writes_nothing(self):
        comp = self.companion()
        slug = self.add(comp)
        self.cycles(comp)
        writes = self.fake.count("PATCH")
        self.edit(slug, "Bake at", "Now bake it at")
        self.cycles(self.companion(measure_smaller=True))
        self.assertEqual(self.fake.count("PATCH"), writes)

    def test_dry_run_and_the_tag(self):
        comp = self.companion()
        slug = self.add(comp)
        self.cycles(comp)
        self.edit(slug, "350°F", "375°F")
        self.cycles(self.companion(dry_run=True))
        self.assertEqual(self.now(slug)[1], ["Bake at 375°F (175°C)."])
        self.fake.recipes[slug]["tags"].append(self.fake.add_tag("Hands off"))
        self.cycles(self.companion(leave_alone_tag="Hands off"))
        self.assertEqual(self.now(slug)[1], ["Bake at 375°F (175°C)."])


class OlderOnesTest(ServiceTest):
    """Recipes from before the start that a person had measured: the service does not list them, and still keeps its brackets right."""
    WRONG, RIGHT = "Bake at 375°F (175°C).", "Bake at 375°F (190°C)."
    edit = AloneTest.edit

    def older(self, n=1, comp=None, **changes):
        """``n`` older recipes with brackets, by the command, and one without."""
        self.slugs = [self.fake.add_recipe(f"Old {k + 1}", ["2 cups flour"], steps=["Bake at 350°F."])["slug"] for k in range(n)]
        self.other = self.fake.add_recipe("Never done", ["2 cups flour"], steps=["Bake at 350°F."])["slug"]
        for slug in (*self.slugs, self.other):
            self.fake.recipes[slug]["createdAt"] = "2020-01-01T00:00:00.000000+00:00"
        comp = comp or self.companion(**changes)
        comp.cycle()
        with mock.patch.object(commands, "write_measures", functools.partial(commands.write_measures, now=self.clock)):
            for slug in self.slugs:
                commands.measure_cmd(self.config, slug, io.StringIO(), self.client)
        return comp

    def step(self, slug):
        return self.now(slug)[1][0]

    def wait(self, comp, minutes=25):
        self.cycles(comp, minutes)

    def reads(self, slug):
        return self.fake.count("GET", f"/api/recipes/{self.fake.recipes[slug]['id']}")

    def lists(self):
        return self.fake.count("GET", "/api/recipes") - self.fake.count("GET", "/api/recipes/")

    def test_the_bracket_follows_an_edit_and_nothing_else_happens(self):
        comp = self.older(2)
        slug, still = self.slugs
        recipe = self.fake.recipes[slug]
        recipe["recipeIngredient"].append(self.fake.text_line("1 cup sugar"))
        recipe["recipeInstructions"].append({**recipe["recipeInstructions"][0], "id": "x", "text": "Rest at 200°F."})
        self.edit(slug, "350°F", "375°F")
        writes, alone = self.fake.count("PATCH"), frozen([self.fake.recipes[still], self.fake.recipes[self.other]])
        self.wait(comp)
        self.assertEqual(self.now(slug)[1], [self.RIGHT, "Rest at 200°F."])  # no new bracket
        self.assertEqual(recipe["recipeIngredient"][1]["note"], "1 cup sugar")  # not parsed
        self.assertEqual(self.fake.count("PATCH"), writes + 1)
        self.assertEqual(frozen([self.fake.recipes[still], self.fake.recipes[self.other]]), alone)
        self.assertIn("right again after an edit", describe_change(recipe_changes(self.data)[0]))
        self.edit(slug, "375°F", "400°F")
        self.wait(comp)
        self.assertEqual(self.step(slug), "Bake at 400°F (205°C).")
        undo(self.client, SnapshotStore(self.data), slug)  # that one is a person's choice now
        self.edit(slug, "400°F", "350°F")
        self.wait(comp)
        self.assertEqual(self.step(slug), "Bake at 350°F (190°C).")

    def test_it_is_light_for_mealie(self):
        comp = self.companion()
        self.fake.add_recipe("Never done", ["2 cups flour"])
        comp.cycle()
        before = self.lists()
        self.cycles(comp, 30)
        self.assertEqual(self.lists() - before, 30)  # only the look for new ones: nothing was measured
        self.older(2, comp)
        reads, before = [self.reads(s) for s in (*self.slugs, self.other)], self.lists()
        self.cycles(comp, 30)  # half an hour
        self.assertEqual([self.reads(s) for s in (*self.slugs, self.other)], reads)
        self.assertIn(self.lists() - before - 30, (3, 4))
        self.edit(self.slugs[0], "Bake", "Now bake")  # nothing to renew: read once, also after a restart
        self.wait(comp)
        self.wait(self.companion())
        self.assertEqual([self.reads(s) for s in (*self.slugs, self.other)], [reads[0] + 1, *reads[1:]])
        self.assertEqual(self.step(self.slugs[0]), "Now bake at 350°F (175°C).")
        before = self.lists()
        self.cycles(self.companion(backfill=True), 12)  # then they are on its list anyway
        self.assertEqual(self.lists() - before, 12)

    def test_an_edit_before_a_write_by_companion_is_seen_too(self):
        comp = self.older()
        [slug] = self.slugs
        self.edit(slug, "350°F", "375°F")
        recipe = self.client.get_recipe(slug)
        apply_change(self.client, SnapshotStore(self.data), recipe, {"tags": []}, feature="tags", now=self.clock)
        self.wait(comp)
        self.assertEqual(self.step(slug), self.RIGHT)

    def test_not_while_someone_is_editing(self):
        comp = self.older(settle_seconds=300)
        [slug] = self.slugs
        for old, new in (("350°F", "375°F"), ("375°F", "400°F"), ("400°F", "375°F")):
            self.edit(slug, old, new)
            self.cycles(comp, 4)
            self.assertIn("(175°C)", self.step(slug))
        self.wait(comp)
        self.assertEqual(self.step(slug), self.RIGHT)

    def test_when_nothing_may_be_written(self):
        for changes in ({"dry_run": True}, {"leave_alone_tag": "Hands off"}, {"measure_steps": False, "measure_lines": "off", "measure_note": False}, "locked", "stopped", "left"):
            with self.subTest(changes):
                self.setUp()
                self.older()
                [slug] = self.slugs
                recipe = self.fake.recipes[slug]
                self.edit(slug, "350°F", "375°F")
                recipe["tags"] = [self.fake.add_tag("Hands off")]
                if changes == "locked":
                    recipe["settings"]["locked"], recipe["userId"] = True, "someone"
                elif changes == "left":
                    AsIsStore(self.data).leave(self.client.get_recipe(slug), self.clock())
                elif changes == "stopped":
                    stop_writes(self.data, "a test", self.clock())
                writes = self.fake.count("PATCH")
                self.wait(self.companion(**changes if isinstance(changes, dict) else {}))
                self.assertEqual((self.step(slug), self.fake.count("PATCH")), (self.WRONG, writes))
                if isinstance(changes, dict):  # and it is not forgotten: once it may, it is done
                    self.wait(self.companion())
                    self.assertEqual(self.step(slug), self.RIGHT if "leave_alone_tag" not in changes else self.WRONG)
                self.doCleanups()

    def test_it_waits_for_an_answer_about_new_steps(self):
        comp = self.older()
        [slug] = self.slugs
        self.edit(slug, "350°F", "375°F")
        with mock.patch("companion.measure_feature.steps_wait", return_value=True):
            self.wait(comp)
        self.assertEqual(self.step(slug), self.WRONG)
        self.cycles(comp, 1)
        self.assertEqual(self.step(slug), self.RIGHT)

    def test_an_undone_one_and_a_deleted_one(self):
        comp = self.older(3)
        undone, gone, good = self.slugs
        undo(self.client, SnapshotStore(self.data), undone)
        self.edit(undone, "350°F", "375°F (175°C)")
        self.fake.recipes.pop(gone)
        self.edit(good, "350°F", "375°F")
        self.wait(comp)
        self.assertEqual([self.step(s) for s in (undone, good)], [self.WRONG, self.RIGHT])

    def test_a_wrong_result_stops_and_trouble_with_one_does_not(self):
        comp = self.older(3)
        for slug in self.slugs:
            self.edit(slug, "350°F", "375°F")
        self.fake.fail_next("PATCH", f"/api/recipes/{self.slugs[0]}", 403)
        self.fake.patch_mutator = lambda r: r["recipeInstructions"][0].update(text="Oops") if r["slug"] == self.slugs[1] else None
        self.wait(comp)
        self.assertEqual([self.step(s) for s in self.slugs], [self.WRONG, "Oops", self.WRONG])
        self.assertTrue(writes_stopped(self.data))

    def test_damaged_files(self):
        comp = self.older(2)
        for slug in self.slugs:
            self.edit(slug, "350°F", "375°F")
        [snap] = (self.data / "snapshots" / self.fake.recipes[self.slugs[0]]["id"]).glob("*.json")
        snap.write_text("{ broken")
        self.wait(comp)
        self.assertEqual([self.step(s) for s in self.slugs], [self.WRONG, self.RIGHT])
        self.edit(self.slugs[1], "375°F", "400°F")
        with mock.patch.object(comp.easy, "pairs", side_effect=OSError("damaged")):
            self.wait(comp)
        self.assertEqual((self.step(self.slugs[1]), comp.last_cycle["good"]), ("Bake at 400°F (190°C).", True))

    def test_another_mealie(self):
        comp = self.older()
        self.edit(self.slugs[0], "350°F", "375°F")
        data = read_json(self.data / "mealie-server.json")
        write_json(self.data / "mealie-server.json", {**data, "id": "another"})
        self.wait(comp)
        self.assertEqual(self.step(self.slugs[0]), self.WRONG)


class OlderPairTest(AgainTest):
    """An older recipe with an easy copy is the work of the comparison of the two, unless that is switched off."""

    def test_no_double_work(self):
        for sync, by_the_pair in (("ask", True), ("off", False)):
            with self.subTest(sync):
                self.setUp()
                comp = self.pair_up(easy_sync=sync)
                comp.state.set_cutoff("2030-01-01T00:00:00", reason="test")
                n = self.edit(self.original())
                real, calls = comp._older_one, []
                with mock.patch.object(comp, "_older_one", side_effect=lambda *a: calls.append(a) or real(*a)):
                    for _ in range(8):
                        self.later(comp, 5)
                self.assertIn("375°F (190°C)", self.texts(self.original())[n])
                self.assertEqual((self.snaps(self.original()).count("measure"), bool(calls)), (2, not by_the_pair))
                self.assertIn(self.COPY_OVEN, self.texts(self.copied()))
                self.doCleanups()


for _name in [n for n in dir(AgainTest) if n.startswith("test_")]:
    if _name not in OlderPairTest.__dict__:
        setattr(OlderPairTest, _name, None)
for _name in [n for n in dir(SyncTest) if n.startswith("test_")]:  # not a second time from here
    if _name not in AgainTest.__dict__:
        setattr(AgainTest, _name, None)
del SyncTest, ServiceTest

if __name__ == "__main__":
    unittest.main()
