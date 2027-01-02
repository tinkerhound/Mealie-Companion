"""Links from the steps as they are to the ingredients, without an AI (LINK_STEPS)."""

import dataclasses
import io
import json
import unittest

from companion import commands
from companion.catalog import Catalog
from companion.cleanup_feature import SuggestionStore, apply_suggestion
from companion.measure_feature import MeasureSettings, name_of, plan
from companion.preview import Changed, PreviewStore, do_for_real, mark
from companion.state import stop_writes
from companion.step_links import own
from companion.store import SnapshotStore
from companion.writer import MARKERS, undo
from tests.test_loop_ai import GOOD, STEPS as MESSY
from tests.test_measure_feature import ServiceTest, line, recipe

LINKS = MeasureSettings(links=True)
STEPS = ("Mix the flour and sugar.", "Bake for 25 minutes.")


def linked(r):
    return [[x["referenceId"] for x in s.get("ingredientReferences") or []] for s in r["recipeInstructions"]]


class PlanTests(unittest.TestCase):
    LINES = [line(2, "cup", "flour"), line(1, "cup", "sugar")]

    def test_only_the_links_change(self):
        r = recipe(self.LINES, STEPS)
        out = plan(r, LINKS)
        self.assertEqual(list(out.changes), ["recipeInstructions"])
        new = out.changes["recipeInstructions"]
        self.assertEqual([[x["referenceId"] for x in s.get("ingredientReferences") or []] for s in new], [["flour-", "sugar-"], []])
        self.assertEqual([{k: v for k, v in s.items() if k != "ingredientReferences"} for s in new], r["recipeInstructions"])
        self.assertEqual((out.said, name_of(out.said)), (["Step 1, linked to: 2 cups flour · 1 cup sugar"], "ingredient links"))

    def test_unsure_is_no_link(self):
        for steps in (["Mix half the flour with the sugar.", "Add the rest."], ["Mix the flour.", "Knead in more flour."], ["Mix everything."], ["Warm the milk."]):
            with self.subTest(steps):
                self.assertNotIn("flour-", sum(linked({"recipeInstructions": plan(recipe(self.LINES, steps), LINKS).changes.get("recipeInstructions", [])}), []))

    def test_one_link_that_is_there_and_nothing_is_added(self):
        r = recipe(self.LINES, STEPS)
        r["recipeInstructions"][1]["ingredientReferences"] = [{"referenceId": "sugar-"}]
        self.assertTrue(plan(r, LINKS).empty)
        self.assertIs(own(r["recipeInstructions"], self.LINES), r["recipeInstructions"])

    def test_a_line_that_is_still_text_gets_none(self):
        text = {**line(None, None, None), "note": "2 cups flour", "referenceId": "t"}
        self.assertTrue(plan(recipe([text], STEPS), LINKS).empty)

    def test_only_in_english_and_only_when_on(self):
        german = recipe([line(500, "gram", "Mehl")], ["Das Mehl mit der Butter und dem Zucker verrühren und nicht zu lange kneten."])
        self.assertTrue(plan(german, LINKS).empty)
        self.assertTrue(plan(recipe(self.LINES, STEPS), MeasureSettings(times=True)).empty)

    def test_beside_the_other_measurements(self):
        r = recipe(self.LINES, ["Mix the 2 cups flour and the sugar.", "Bake at 350°F."])
        out = plan(r, MeasureSettings(steps=True, links=True))
        new = out.changes["recipeInstructions"]
        self.assertEqual([s["text"] for s in new], ["Mix the 2 cups (480 ml) flour and the sugar.", "Bake at 350°F (175°C)."])
        self.assertEqual(linked({"recipeInstructions": new}), [["flour-", "sugar-"], []])
        self.assertEqual(name_of(out.said), "other measurements and ingredient links")


class LoopTests(ServiceTest):
    def only(self, **changes):
        return self.companion(**{"link_steps": True, "measure_steps": False, "measure_lines": "off", "measure_note": False, **changes})

    def refs(self, slug):
        r = self.fake.recipes[slug]
        names = {x["referenceId"]: (x["food"] or {}).get("name") for x in r["recipeIngredient"]}
        return [[names[ref] for ref in some] for some in linked(r)]

    def history(self, slug):
        return SnapshotStore(self.data).history(self.fake.recipes[slug]["id"])

    def test_a_new_recipe_gets_them_once_and_undo_is_for_good(self):
        comp = self.only()
        slug = self.add(comp, steps=STEPS)
        self.cycles(comp)
        self.assertEqual(self.refs(slug), [["flour", "sugar"], []])
        self.assertEqual(self.now(slug)[1], list(STEPS))
        self.cycles(comp, 3), self.cycles(self.only(), 2)
        self.assertEqual(len(self.history(slug)), 2)  # the ingredients, and this
        undo(self.client, SnapshotStore(self.data), slug)
        self.assertEqual(self.refs(slug), [[], []])
        self.cycles(comp, 4)
        self.assertEqual(self.refs(slug), [[], []])
        self.assertIn("undone", self.fake.recipes[slug]["extras"][MARKERS["measure"]])

    def test_off_older_tagged_and_dry(self):
        old = self.fake.add_recipe("Old", ["2 cups flour"], steps=["Sift the flour."])["slug"]
        for changes in ({"link_steps": False}, {"dry_run": True}, {"dry_run_parts": "measurements"}, {"only_tag": "Companion"}, {"leave_alone_tag": "Hands off"}, {"archive_tag": "Archive"}):
            with self.subTest(changes):
                comp = self.only(**changes)
                slug = self.add(comp, steps=STEPS, name=f"Cake {list(changes)[0]}")
                if name := changes.get("leave_alone_tag") or changes.get("archive_tag"):
                    self.fake.recipes[slug]["tags"] = [{"id": name, "name": name, "slug": name.lower().replace(" ", "-")}]
                self.cycles(comp)
                self.assertEqual(self.refs(slug), [[], []])
        self.assertEqual(linked(self.fake.recipes[old]), [[]])

    def test_nothing_while_writing_is_stopped(self):
        comp = self.only()
        slug = self.add(comp, steps=STEPS)
        stop_writes(self.data, "test", self.clock())
        self.cycles(comp)
        self.assertEqual(linked(self.fake.recipes[slug]), [[], []])

    def test_an_undo_after_a_persons_edit_takes_them_off_and_keeps_the_edit(self):
        comp = self.only(measure_steps=True)
        slug = self.add(comp, steps=("Mix the flour and sugar.", "Bake at 350°F."))
        self.cycles(comp)
        step = self.fake.recipes[slug]["recipeInstructions"][1]
        step["text"] = step["text"].replace("350°F", "375°F")
        self.fake.recipes[slug]["updatedAt"] = self.fake.now()
        self.cycles(comp)
        self.assertEqual(self.now(slug)[1][1], "Bake at 375°F (190°C).")
        undo(self.client, SnapshotStore(self.data), slug), undo(self.client, SnapshotStore(self.data), slug)
        self.assertEqual((self.refs(slug), self.now(slug)[1][1]), ([[], []], "Bake at 375°F."))

    def test_the_dry_run_shows_exactly_what_for_real_writes_new_foods_too(self):
        comp = self.only(dry_run=True, create_foods="any")
        slug = self.add(comp, lines=("2 cups flour", "1 cup oats"), steps=("Mix the flour and oats.",))
        self.cycles(comp)
        [entry] = PreviewStore(self.data).all()
        self.assertEqual((entry["foods"], entry["measures"]), (["oats"], ["Step 1, linked to: 2 cups flour · 1 cup oats"]))
        config = dataclasses.replace(comp.config, dry_run=False)
        do = lambda seen, settings=LINKS: do_for_real(self.client, self.data, entry["recipeId"], seen, Catalog(self.client.list_foods(), self.client.list_units()),  # noqa: E731
                                                      commands.settings_for(config, dry_run=False), measure=settings)
        with self.assertRaises(Changed):
            do("something else")
        self.assertEqual(self.refs(slug), [[]])
        do(mark(entry))
        self.assertEqual(self.refs(slug), [["flour", "oats"]])

    def test_the_command_for_an_older_one(self):
        self.fake.add_recipe("Old", ["2 cups flour", "1 cup sugar"], steps=list(STEPS))
        config, out = dataclasses.replace(self.only().config, dry_run=True), io.StringIO()
        commands.process(config, "old", out, self.client, for_real=True)
        commands.measure_cmd(config, "old", out, self.client)
        self.assertEqual(self.refs("old"), [[], []])
        commands.measure_cmd(config, "old", out, self.client, for_real=True)
        self.assertIn("Step 1, linked to: 2 cups flour", out.getvalue())
        self.assertEqual(self.refs("old"), [["flour", "sugar"], []])

    def test_clearer_steps_come_first_and_nothing_is_linked_twice(self):
        comp = self.with_ai(link_steps=True, measure_steps=False, measure_lines="off", measure_note=False)
        slug = self.add(comp, lines=("1 cup butter", "1 cup sugar", "2 cups flour"), steps=MESSY)
        steps = [{**s, "uses": uses} for s, uses in zip(GOOD["steps"], ([], [1, 2], [3]))]
        self.ai.replies.append(json.dumps({**GOOD, "steps": steps}))
        self.cycles(comp)
        store, rid = SuggestionStore(self.data), self.fake.recipes[slug]["id"]
        self.assertIsNotNone(store.get(rid))
        self.cycles(comp)  # it waits, and the suggestion still fits
        self.assertEqual(self.refs(slug), [[], [], []])
        apply_suggestion(self.client, SnapshotStore(self.data), store, self.client.get_recipe(slug), now=self.clock)
        there = self.refs(slug)
        self.assertEqual(there, [[], [], ["flour"]])  # "mix butter and sugar good": not certain
        self.cycles(comp)
        self.assertEqual(self.refs(slug), there)


if __name__ == "__main__":
    unittest.main()
