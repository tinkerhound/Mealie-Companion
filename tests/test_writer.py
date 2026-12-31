import copy
import errno
import json
import tempfile
import unittest
import uuid
from pathlib import Path
from unittest import mock

from companion import httpclient as h
from companion.catalog import Catalog
from companion.lines import Rules
from companion.mealie import MealieClient
from companion.parse_feature import ALREADY_DONE, DONE, NOTHING_TO_DO, ParseSettings, process_recipe
from companion.store import FAILED, PENDING, UNDONE, WRITTEN, SnapshotStore
from companion.report import describe
from companion.writer import (MARKERS, AlreadyUndone, EditedMeanwhile, EditedSince, NotNoted, UndoRefused, VerifyError, apply_change, take_back_undo, undo, _compare_ingredients,
                              verify_answer)
from tests.fake_mealie import TOKEN, FakeMealie
from tests.test_mealie_client import in_a_hurry

MARK = MARKERS["parse"]


class EndToEnd(unittest.TestCase):
    def setUp(self):
        self.fake = FakeMealie().start()
        self.addCleanup(self.fake.stop)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.data = Path(tmp.name)
        self.store = SnapshotStore(self.data)
        self.client = MealieClient(self.fake.url, TOKEN, timeout=2, retries=1, sleep=lambda s: None)
        self.cup = self.fake.add_unit("cup", "cups", standard=(1, "cup"))
        self.tbsp = self.fake.add_unit("tablespoon", "tablespoons", "tbsp")
        self.flour = self.fake.add_food("flour")
        self.sugar = self.fake.add_food("sugar")
        self.existing_tag = self.fake.add_tag("Dessert")

    def catalog(self):
        return Catalog(self.client.list_foods(), self.client.list_units())

    def add(self, name, lines, **kw):
        self.fake.add_recipe(name, lines, steps=["Mix everything.", "Bake."], **kw)
        slug = name.lower().replace(" ", "-")
        r = self.fake.recipes[slug]
        r["tags"] = [copy.deepcopy(self.existing_tag)]
        r["extras"] = {"source": "photo"}
        return slug

    def run_parse(self, slug, **settings):
        rules = settings.pop("rules", Rules())
        recipe = self.client.get_recipe(slug)
        return process_recipe(self.client, self.store, recipe, self.catalog(),
                              ParseSettings(rules=rules, **settings))

    # --- processing ------------------------------------------------------------------

    def test_undo_after_a_food_got_other_capitals(self):
        slug = self.add("Cookies", ["2 cups flour", "1 tbsp sugar"])
        before = copy.deepcopy(self.fake.recipes[slug]["recipeIngredient"])
        self.run_parse(slug)
        self.client.update_item("food", {**self.client.get_item("food", self.flour["id"]), "name": "FLOUR"})
        self.assertEqual(self.fake.recipes[slug]["recipeIngredient"][0]["food"]["name"], "FLOUR")
        undo(self.client, self.store, slug)
        self.assertEqual(self.fake.recipes[slug]["recipeIngredient"], before)
        self.assertEqual(self.fake.foods[0]["name"], "FLOUR")

    def test_happy_path(self):
        slug = self.add("Cookies", ["2 cups flour", "1 tbsp sugar"])
        before = copy.deepcopy(self.fake.recipes[slug])
        out = self.run_parse(slug)
        self.assertEqual(out.outcome, DONE)
        after = self.fake.recipes[slug]
        lines = after["recipeIngredient"]
        self.assertEqual([l["food"]["id"] for l in lines], [self.flour["id"], self.sugar["id"]])
        self.assertEqual([l["unit"]["id"] for l in lines], [self.cup["id"], self.tbsp["id"]])
        self.assertEqual([l["referenceId"] for l in lines], [l["referenceId"] for l in before["recipeIngredient"]])
        self.assertEqual(after["extras"]["source"], "photo")  # merged, not replaced
        self.assertTrue(after["extras"][MARK].endswith(" 2/2"))
        self.assertEqual([t["name"] for t in after["tags"]], ["Dessert"])  # no review needed
        for key in ("name", "recipeServings", "settings", "description"):
            self.assertEqual(after[key], before[key], key)
        no_ids = lambda steps: [{k: v for k, v in s.items() if k != "id"} for s in steps]  # noqa: E731
        self.assertEqual(no_ids(after["recipeInstructions"]), no_ids(before["recipeInstructions"]))
        self.assertNotEqual(after["recipeInstructions"][0]["id"], before["recipeInstructions"][0]["id"])
        self.assertNotEqual(after["updatedAt"], before["updatedAt"])
        sent = self.fake.requests[-1]
        self.assertEqual(sent["method"], "PATCH")
        self.assertEqual(set(sent["body"]), {"recipeIngredient", "extras"})  # tags not sent
        [(path, snap)] = self.store.history(before["id"])
        self.assertEqual(snap["status"], WRITTEN)
        self.assertEqual(snap["old"]["recipeIngredient"], before["recipeIngredient"])
        self.assertEqual(snap["updatedAtAfter"], after["updatedAt"])
        self.assertEqual(oct(path.stat().st_mode & 0o777), "0o640")

    def test_rejected_line_gets_review_tag(self):
        slug = self.add("Lemonade", ["2 cups flour", "2-3 cups sugar"])
        old_second = copy.deepcopy(self.fake.recipes[slug]["recipeIngredient"][1])
        out = self.run_parse(slug)
        self.assertTrue(out.review)
        after = self.fake.recipes[slug]
        self.assertEqual(after["recipeIngredient"][1], old_second)
        self.assertEqual(sorted(t["name"] for t in after["tags"]), ["Dessert", "Needs review"])
        self.assertTrue(after["extras"][MARK].endswith(" 1/2"))
        # a second recipe reuses the tag instead of creating another
        slug2 = self.add("Mocktail", ["1-2 cups sugar"])
        self.run_parse(slug2)
        self.assertEqual(sum(1 for t in self.fake.tags if t["name"] == "Needs review"), 1)
        self.assertEqual(self.fake.count("POST", "/api/organizers/tags"), 1)

    def test_done_tag(self):
        def tags(slug):
            return sorted(t["name"] for t in self.fake.recipes[slug]["tags"])

        plain, look, dry = self.add("Cookies", ["2 cups flour"]), self.add("Odd", ["2-3 cups flour"]), self.add("Later", ["2 cups flour"])
        out = self.run_parse(dry, done_tag="Parsed", dry_run=True)
        self.assertEqual((out.outcome, tags(dry), [t for t in self.fake.tags if t["name"] == "Parsed"]), (DONE, ["Dessert"], []))
        self.run_parse(plain, done_tag="Parsed")
        self.assertEqual(tags(plain), ["Dessert", "Parsed"])
        self.assertTrue(self.run_parse(look, done_tag="parsed").review)  # an existing tag, whatever its capitals
        self.assertEqual(tags(look), ["Dessert", "Needs review", "Parsed"])
        self.assertEqual(sum(t["name"].lower() == "parsed" for t in self.fake.tags), 1)
        same = self.add("Same", ["2-3 cups flour"])
        self.run_parse(same, done_tag="Needs review")
        self.assertEqual(tags(same), ["Dessert", "Needs review"])  # once

    def test_a_done_tag_that_cannot_be_made_does_not_stop_the_saving(self):
        slug = self.add("Cookies", ["2 cups flour"])
        with mock.patch.object(self.client, "create_tag", side_effect=h.HttpError(h.FORBIDDEN, "no", status=403)):
            out = self.run_parse(slug, done_tag="Parsed")
        self.assertEqual((out.outcome, [t["name"] for t in self.fake.recipes[slug]["tags"]]), (DONE, ["Dessert"]))
        self.assertIn(MARK, self.fake.recipes[slug]["extras"])

    def test_review_tag_disabled(self):
        slug = self.add("Coal", ["2-3 cups sugar"])
        self.run_parse(slug, review_tag="")
        self.assertEqual([t["name"] for t in self.fake.recipes[slug]["tags"]], ["Dessert"])

    def test_unsure_lines_are_asked_again_in_one_go(self):
        salt, pepper, chicken, beef = (self.fake.add_food(x) for x in ("salt", "pepper", "chicken stock", "beef stock"))
        lines = ["Salt and pepper to taste", "2 cups flour", "3 cups chicken or beef stock"]

        def says(line, avg, qty, unit, food, note=""):
            self.fake.parse_results[line] = {"input": line, "confidence": {"average": avg, "food": 0.9}, "ingredient": {
                "quantity": qty, "unit": copy.deepcopy(unit), "food": copy.deepcopy(food), "note": note, "substitutions": []}}
        cup = next(u for u in self.fake.units if u["name"] == "cup")
        says(lines[0], 0.78, 0, None, salt, "and pepper to taste")
        says(lines[2], 0.83, 3, cup, {"id": None, "name": "chicken or beef stock"})
        says("Salt to taste", 0.9, 0, None, salt, "to taste"), says("pepper to taste", 0.9, 0, None, pepper, "to taste"), says("3 cups chicken stock", 0.95, 3, cup, chicken)
        slug = self.add("Soup", lines)
        before = copy.deepcopy(self.fake.recipes[slug])
        self.run_parse(slug, rules=Rules(split_two=True))
        asked = [r["body"]["ingredients"] for r in self.fake.requests if r["path"] == "/api/parser/ingredients"]
        self.assertEqual(asked, [lines, ["Salt to taste", "pepper to taste", "3 cups chicken stock"]])
        new = self.fake.recipes[slug]["recipeIngredient"]
        self.assertEqual([(x["quantity"], x["food"]["name"], x["note"], x["originalText"]) for x in new][:2] + [(new[3]["quantity"], new[3]["food"]["name"], new[3]["note"], new[3]["originalText"])],
                         [(0, "salt", "to taste", lines[0]), (0, "pepper", "to taste", lines[0]), (3, "chicken stock", "or beef stock", lines[2])])
        self.assertEqual([x["substituteFoodId"] for x in new[3]["substitutions"]], [beef["id"]])
        undo(self.client, self.store, slug)
        self.assertEqual([x["note"] for x in self.fake.recipes[slug]["recipeIngredient"]], [x["note"] for x in before["recipeIngredient"]])

    def test_a_line_just_under_the_limit_is_parsed_once_more_without_its_bracket(self):
        cream, yogurt, line = self.fake.add_food("sour cream"), self.fake.add_food("Greek yogurt"), "2 tbsp sour cream (or Greek yogurt)"
        self.fake.parse_results[line] = {"input": line, "confidence": {"average": 0.83, "food": 0.9}, "ingredient": {
            "quantity": 2, "unit": copy.deepcopy(self.tbsp), "food": copy.deepcopy(cream), "note": "or Greek yogurt", "substitutions": []}}
        slug = self.add("Small Bread", ["2 cups flour", line, "1 tbsp sugar"])
        before = copy.deepcopy(self.fake.recipes[slug])

        def asked():
            return [r["body"]["ingredients"] for r in self.fake.requests if r["path"] == "/api/parser/ingredients"]

        out = self.run_parse(slug, dry_run=True)
        self.assertIn("(substitute in Mealie: Greek yogurt)", describe(out.decisions[1]))
        self.assertEqual((out.counts()["accepted"], out.review, self.fake.recipes[slug]), (3, False, before))
        self.assertEqual(asked(), [["2 cups flour", line, "1 tbsp sugar"], ["2 tbsp sour cream"]])
        self.run_parse(slug)
        new = self.fake.recipes[slug]["recipeIngredient"][1]
        self.assertEqual((new["quantity"], new["unit"]["id"], new["food"]["id"], new["note"], new["originalText"], new["referenceId"]),
                         (2, self.tbsp["id"], cream["id"], "or Greek yogurt", line, before["recipeIngredient"][1]["referenceId"]))
        swaps = [{"substituteFoodId": yogurt["id"], "note": None}]
        self.assertEqual([x["substitutions"] for x in self.fake.recipes[slug]["recipeIngredient"]], [[], swaps, []])
        undo(self.client, self.store, slug)
        self.assertEqual(self.fake.recipes[slug]["recipeIngredient"], before["recipeIngredient"])
        take_back_undo(self.client, self.store, slug)
        self.assertEqual(self.fake.recipes[slug]["recipeIngredient"][1]["substitutions"], swaps)
        self.fake.requests.clear()
        self.assertEqual(self.run_parse(self.add("Other Bread", [line]), parser="openai").counts()["rejected"], 1)
        self.assertEqual(asked(), [[line]])  # no second question to the AI

    def test_marker_only_when_nothing_changes(self):
        slug = self.add("Tea", ["hot water"])
        # parser is confident but finds no amount, unit or known food: nothing to change
        self.fake.parse_results["hot water"] = {
            "input": "hot water", "confidence": {"average": 0.95},
            "ingredient": {"quantity": 0, "unit": None, "food": None, "note": "hot water"}}
        self.run_parse(slug)
        sent = self.fake.requests[-1]["body"]
        self.assertEqual(set(sent), {"extras"})
        self.assertIn(MARK, self.fake.recipes[slug]["extras"])

    def test_already_marked_and_nothing_to_do(self):
        slug = self.add("Done", ["2 cups flour"])
        self.fake.recipes[slug]["extras"][MARK] = "0.1.0 earlier 1/1"
        self.assertEqual(self.run_parse(slug).outcome, ALREADY_DONE)
        self.assertEqual(self.fake.count("PATCH"), 0)
        slug2 = self.add("Titles", [])
        self.assertEqual(self.run_parse(slug2).outcome, NOTHING_TO_DO)

    def test_dry_run_changes_nothing(self):
        slug = self.add("Dry", ["2 cups flour", "2-3 cups sugar", "1 cup blackberries"])
        before = copy.deepcopy(self.fake.recipes[slug])
        out = self.run_parse(slug, dry_run=True, rules=Rules(create_foods=True))
        self.assertTrue(out.write.dry_run)
        self.assertIn("recipeIngredient", out.write.body)
        self.assertEqual(self.fake.recipes[slug], before)
        self.assertEqual(self.fake.count("PATCH") + self.fake.count("POST", "/api/foods")
                         + self.fake.count("POST", "/api/organizers/tags"), 0)
        self.assertFalse((self.data / "snapshots").exists())

    def test_food_created_when_allowed(self):
        slug = self.add("Berries", ["1 cup blackberries", "2 cups blackberries"])
        out = self.run_parse(slug, rules=Rules(create_foods=True))
        self.assertEqual(out.created_foods, ["blackberries"])
        self.assertEqual(self.fake.count("POST", "/api/foods"), 1)  # once, reused for line 2
        lines = self.fake.recipes[slug]["recipeIngredient"]
        self.assertEqual(lines[0]["food"]["id"], lines[1]["food"]["id"])
        [(_, snap)] = self.store.history(self.fake.recipes[slug]["id"])
        self.assertEqual(snap["createdFoods"], ["blackberries"])

    def test_food_creation_failure_falls_back(self):
        slug = self.add("Berries", ["1 cup blackberries"])
        self.fake.fail_next("POST", "/api/foods", 500)
        self.run_parse(slug, rules=Rules(create_foods=True))
        line = self.fake.recipes[slug]["recipeIngredient"][0]
        self.assertIsNone(line["food"])
        self.assertEqual(line["note"], "blackberries")
        self.assertEqual(line["unit"]["id"], self.cup["id"])

    def test_no_food_created_by_default(self):
        slug = self.add("Berries", ["1 cup blackberries"])
        foods_before = len(self.fake.foods)
        self.run_parse(slug)
        self.assertEqual(len(self.fake.foods), foods_before)  # none, not even via the PATCH

    # --- write path safety -----------------------------------------------------------

    def test_edit_guard(self):
        slug = self.add("Guard", ["2 cups flour"])
        recipe = self.client.get_recipe(slug)
        self.fake.recipes[slug]["updatedAt"] = "2026-12-13T13:00:00.000000"  # someone saved meanwhile
        with self.assertRaises(EditedMeanwhile):
            process_recipe(self.client, self.store, recipe, self.catalog(), ParseSettings())
        self.assertEqual(self.fake.count("PATCH"), 0)
        [(_, snap)] = self.store.history(recipe["id"])
        self.assertEqual(snap["status"], FAILED)

    def test_forbidden(self):
        slug = self.add("Locked", ["2 cups flour"], owner="someone-else", locked=True)
        with self.assertRaises(h.HttpError) as ctx:
            self.run_parse(slug)
        self.assertEqual(ctx.exception.kind, h.FORBIDDEN)
        [(_, snap)] = self.store.history(self.fake.recipes[slug]["id"])
        self.assertEqual(snap["status"], FAILED)

    def test_timeout_keeps_snapshot_pending(self):
        slug = self.add("Slow", ["2 cups flour"])
        self.fake.fail_next("PATCH", "/api/recipes/", 503, times=5)
        with self.assertRaises(h.HttpError):
            self.run_parse(slug)
        [(_, snap)] = self.store.history(self.fake.recipes[slug]["id"])
        self.assertEqual(snap["status"], PENDING)

    def while_waiting(self, do):
        """A client whose first wait between two tries runs ``do``."""
        todo = [do]
        self.client = MealieClient(self.fake.url, TOKEN, timeout=2, retries=2,
                                   sleep=lambda s: todo and todo.pop()())

    def test_retry_never_overwrites_an_edit(self):
        slug = self.add("Edited", ["2 cups flour"])
        other = MealieClient(self.fake.url, TOKEN)

        def edit():
            lines = other.get_recipe(slug)["recipeIngredient"]
            other.patch_recipe(slug, {"recipeIngredient": lines + [{**lines[0], "note": "1 egg", "referenceId": str(uuid.uuid4())}]})

        self.while_waiting(edit)
        self.fake.fail_next("PATCH", "/api/recipes/", 500)
        with self.assertRaises(EditedMeanwhile):
            self.run_parse(slug)
        self.assertEqual([l["note"] for l in self.fake.recipes[slug]["recipeIngredient"]], ["2 cups flour", "1 egg"])
        [(_, snap)] = self.store.history(self.fake.recipes[slug]["id"])
        self.assertEqual(snap["status"], FAILED)
        self.assertEqual(self.run_parse(slug).outcome, "done")  # the next check does the edited recipe

    def test_retry_goes_on_when_nobody_edited(self):
        slug = self.add("Quiet", ["2 cups flour"])
        self.fake.fail_next("PATCH", "/api/recipes/", 500)
        self.assertEqual(self.run_parse(slug).outcome, "done")
        [(_, snap)] = self.store.history(self.fake.recipes[slug]["id"])
        self.assertEqual((snap["status"], self.fake.count("PATCH")), (WRITTEN, 2))

    def test_save_that_arrived_without_an_answer_is_not_sent_twice(self):
        slug = self.add("Lost answer", ["2 cups flour"])
        send = self.client.http._once

        def once(method, path, *args):
            out = send(method, path, *args)
            if method == "PATCH":
                raise h.HttpError(h.TIMEOUT, "no answer")
            return out

        self.client.http._once = once
        self.assertEqual(self.run_parse(slug).outcome, "done")
        [(_, snap)] = self.store.history(self.fake.recipes[slug]["id"])
        self.assertEqual((snap["status"], self.fake.count("PATCH")), (WRITTEN, 1))

        # and when someone edits it right after: the edit stays, and undo still knows the change
        slug = self.add("Lost and edited", ["2 cups flour"])
        other = MealieClient(self.fake.url, TOKEN)
        self.while_waiting(lambda: other.patch_recipe(slug, {"name": "Mine"}))
        send = self.client.http._once
        self.client.http._once = once
        with self.assertRaises(EditedMeanwhile):
            self.run_parse(slug)
        recipe = next(r for r in self.fake.recipes.values() if r["name"] == "Mine")
        [(_, snap)] = self.store.history(recipe["id"])
        self.assertEqual(snap["status"], PENDING)

    def test_save_with_an_answer_that_never_ends_is_not_sent_twice(self):
        in_a_hurry(self.client, "PATCH")
        slug = self.add("Dripping", ["2 cups flour"])
        self.fake.fail_next("PATCH", "/api/recipes/", "drip")
        self.assertEqual(self.run_parse(slug).outcome, "done")
        [(_, snap)] = self.store.history(self.fake.recipes[slug]["id"])
        self.assertEqual((snap["status"], self.fake.count("PATCH")), (WRITTEN, 1))

    def test_a_new_food_with_an_answer_that_never_ends_is_not_asked_twice(self):
        in_a_hurry(self.client, "POST")
        slug = self.add("Dripping food", ["2 cups lavender"])
        self.fake.fail_next("POST", "/api/foods", "drip")
        out = self.run_parse(slug, rules=Rules(create_foods=True))
        self.assertEqual((out.failed_foods, self.fake.count("POST", "/api/foods")), (["lavender"], 1))

    def test_thirds_are_what_mealie_keeps(self):

        def keep_three_decimals(recipe):
            for line in recipe["recipeIngredient"]:
                line["quantity"] = round(line["quantity"], 3)

        self.fake.patch_mutator = keep_three_decimals
        cup, flour = (next(x for x in xs if x["name"] == n) for xs, n in ((self.fake.units, "cup"), (self.fake.foods, "flour")))
        for mode, want in (("low", 0.333), ("high", 0.667), ("middle", 0.5), ("middle-exact", 0.5)):
            slug = self.add(f"Thirds {mode}", ["1/3-2/3 cup flour"])
            self.fake.parse_results["1/3-2/3 cup flour"] = {
                "input": "", "confidence": {"average": 0.97, "food": 0.97},
                "ingredient": {"quantity": 0.333, "unit": cup, "food": flour, "note": "", "substitutions": []}}
            out = self.run_parse(slug, rules=Rules(ranges=mode))
            self.assertEqual(out.write.recipe["recipeIngredient"][0]["quantity"], want)

    def test_wrong_answer_is_caught(self):
        slug = self.add("Wrong", ["2 cups flour"])
        bad = copy.deepcopy(self.fake.recipes[slug])
        bad["name"] = "Something else"  # a field we did not send changed
        self.fake.fail_next("PATCH", "/api/recipes/", ("body", json.dumps(bad).encode()))
        with self.assertRaises(VerifyError) as ctx:
            self.run_parse(slug)
        self.assertIn("name changed", str(ctx.exception))
        self.assertIn("ingredient 1: food differs", str(ctx.exception))  # and the parse did not land
        [(_, snap)] = self.store.history(bad["id"])
        self.assertTrue(snap["verifyProblems"])

    def test_only_writable_fields(self):
        recipe = self.client.get_recipe(self.add("X", ["1 cup flour"]))
        with self.assertRaises(ValueError):
            apply_change(self.client, self.store, recipe, {"description": "Y"}, feature="parse")
        with self.assertRaises(ValueError):
            apply_change(self.client, self.store, recipe, {}, feature="parse")

    def test_only_a_new_name_may_change_the_address(self):
        before = {"id": "1", "name": "A Recipe", "slug": "a-recipe"}
        renamed = {"id": "1", "name": "A", "slug": "a"}
        self.assertEqual(verify_answer({"name": "A"}, before, renamed), [])
        self.assertEqual(verify_answer({"name": "A"}, before, {**renamed, "slug": ""}), ["slug is missing"])
        self.assertIn("name differs", verify_answer({"name": "A"}, before, before))
        same = {"name": "A Recipe"}
        self.assertEqual(verify_answer(same, before, {**before, "slug": "b"}), ["slug changed although it was not sent"])
        self.assertIn("slug changed although it was not sent",
                      verify_answer({"extras": {}}, before, {**before, "slug": "b", "extras": {}}))

    def test_verify_answer_details(self):
        before = {"id": "1", "name": "A", "tags": [], "extras": {}, "recipeIngredient": []}
        line = {"referenceId": "r", "quantity": 2.0, "unit": {"id": "u"}, "food": {"id": "f"}, "note": ""}
        after = {**before, "recipeIngredient": [{**line, "food": {"id": "other"}, "quantity": 2.0000001}]}
        problems = verify_answer({"recipeIngredient": [line]}, before, after)
        self.assertEqual(problems, ["ingredient 1: food differs"])
        self.assertEqual(verify_answer({"extras": {"a": "1"}}, before, {**before, "extras": {"a": "1"}}), [])

    # --- undo ------------------------------------------------------------------------

    def test_undo_restores_everything(self):
        slug = self.add("Undo me", ["2 cups flour", "2-3 cups sugar"])
        before = copy.deepcopy(self.fake.recipes[slug])
        self.run_parse(slug)
        undo(self.client, self.store, slug)
        after = self.fake.recipes[slug]
        self.assertEqual(after["recipeIngredient"], before["recipeIngredient"])
        self.assertEqual(after["tags"], before["tags"])
        self.assertEqual(after["extras"]["source"], "photo")
        self.assertIn("undone", after["extras"][MARK])  # not picked up again straight away
        snaps = self.store.history(before["id"])
        self.assertEqual([s["status"] for _, s in snaps], [UNDONE, WRITTEN])
        self.assertEqual(snaps[1][1]["feature"], "undo")
        with self.assertRaises(UndoRefused):  # nothing left to undo
            undo(self.client, self.store, slug)

    def test_undo_refused_after_later_edit(self):
        slug = self.add("Edited", ["2 cups flour"])
        self.run_parse(slug)
        self.fake.recipes[slug]["updatedAt"] = "2026-12-14T09:00:00.000000"
        with self.assertRaises(UndoRefused) as ctx:
            undo(self.client, self.store, slug)
        self.assertIn("--force", str(ctx.exception))
        undo(self.client, self.store, slug, force=True)
        self.assertIsNone(self.fake.recipes[slug]["recipeIngredient"][0]["food"])

    def test_undo_twice_walks_back(self):
        slug = self.add("Twice", ["2 cups flour"])
        rid = self.fake.recipes[slug]["id"]
        original = copy.deepcopy(self.fake.recipes[slug]["recipeIngredient"])
        self.run_parse(slug)
        first = copy.deepcopy(self.fake.recipes[slug]["recipeIngredient"])
        recipe = self.client.get_recipe(slug)
        recipe_lines = copy.deepcopy(recipe["recipeIngredient"])
        recipe_lines[0]["note"] = "second change"
        apply_change(self.client, self.store, recipe, {"recipeIngredient": recipe_lines}, feature="cleanup")
        undo(self.client, self.store, slug)
        self.assertEqual(self.fake.recipes[slug]["recipeIngredient"], first)
        undo(self.client, self.store, slug)
        self.assertEqual(self.fake.recipes[slug]["recipeIngredient"], original)
        self.assertEqual(len(self.store.history(rid)), 4)

    def test_undo_refused_if_food_gone(self):
        slug = self.add("Gone", ["2 cups flour"])
        self.run_parse(slug)
        recipe = self.client.get_recipe(slug)
        lines = copy.deepcopy(recipe["recipeIngredient"])
        lines[0]["note"] = "edited by companion again"
        apply_change(self.client, self.store, recipe, {"recipeIngredient": lines}, feature="cleanup")
        self.fake.foods = [f for f in self.fake.foods if f["id"] != self.flour["id"]]
        with self.assertRaises(UndoRefused) as ctx:
            undo(self.client, self.store, slug)
        self.assertIn("no longer exist", str(ctx.exception))

    def test_undo_uses_pending_snapshot_if_marker_landed(self):
        slug = self.add("Lost answer", ["2 cups flour"])
        rid = self.fake.recipes[slug]["id"]
        self.fake.fail_next("PATCH", "/api/recipes/", ("delay", 3))  # applied, answer too late
        client = MealieClient(self.fake.url, TOKEN, timeout=0.5, retries=0)
        recipe = client.get_recipe(slug)
        with self.assertRaises(h.HttpError):
            process_recipe(client, self.store, recipe, self.catalog(), ParseSettings())
        # The fake applies a delayed PATCH after the delay; wait for it.
        import time
        for _ in range(40):
            if MARK in self.fake.recipes[slug]["extras"]:
                break
            time.sleep(0.1)
        self.assertEqual(self.store.history(rid)[0][1]["status"], PENDING)
        self.assertIn(MARK, self.fake.recipes[slug]["extras"])
        undo(self.client, self.store, slug)
        self.assertIsNone(self.fake.recipes[slug]["recipeIngredient"][0]["food"])

    # --- the answer was lost, and then a person edited it -------------------------------

    def lost(self, slug, changes, feature="measure"):
        """Saved in Mealie, but Companion never heard so."""
        recipe = self.client.get_recipe(slug)
        extras = {**(recipe.get("extras") or {}), MARKERS[feature]: "2026-12-24 done"}
        result = apply_change(self.client, self.store, recipe, {**changes, "extras": extras}, feature=feature)
        self.store.update(result.snapshot, status=PENDING, updatedAtAfter=None)
        return result.snapshot

    def texts(self, slug):
        return [s["text"] for s in self.fake.recipes[slug]["recipeInstructions"]]

    def steps(self, slug, *texts):
        return {"recipeInstructions": [{**copy.deepcopy(self.fake.recipes[slug]["recipeInstructions"][0]), "text": t} for t in texts]}

    def test_undo_goes_back_past_a_change_that_was_never_confirmed(self):
        """Killed after Mealie saved it, and then the same kind of change came again: its marker is gone from the recipe."""
        slug = self.add("Cookies", ["2 cups flour", "1 tbsp sugar"])
        rid, before = self.fake.recipes[slug]["id"], copy.deepcopy(self.fake.recipes[slug]["recipeIngredient"])
        self.run_parse(slug)
        first = self.store.history(rid)[0][0]
        self.store.update(first, status=PENDING, updatedAtAfter=None)
        recipe = self.client.get_recipe(slug)
        apply_change(self.client, self.store, recipe, {"tags": [], "extras": {**recipe["extras"], MARK: "0.1.0 later 0/2"}}, feature="parse")
        undo(self.client, self.store, slug)
        self.assertEqual([t["name"] for t in self.fake.recipes[slug]["tags"]], ["Dessert"])
        undo(self.client, self.store, slug)
        self.assertEqual([l["note"] for l in self.fake.recipes[slug]["recipeIngredient"]], [l["note"] for l in before])
        self.assertEqual([l["food"] for l in self.fake.recipes[slug]["recipeIngredient"]], [None, None])
        with self.assertRaises(UndoRefused):
            undo(self.client, self.store, slug)

    def test_a_change_that_never_reached_mealie_is_passed_over(self):
        slug = self.add("Cookies", ["2 cups flour", "1 tbsp sugar"])
        rid = self.fake.recipes[slug]["id"]
        self.run_parse(slug)
        first = self.store.history(rid)[0][0]
        self.store.update(first, status=PENDING, updatedAtAfter=None, markerValue="0.1.0 never 2/2")
        recipe = self.client.get_recipe(slug)
        apply_change(self.client, self.store, recipe, {"tags": [], "extras": {**recipe["extras"], MARK: "0.1.0 later 0/2"}}, feature="parse")
        undo(self.client, self.store, slug)
        with self.assertRaises(UndoRefused):
            undo(self.client, self.store, slug)

    def test_undo_past_an_unconfirmed_change_still_asks_about_an_edit(self):
        slug = self.add("Cookies", ["2 cups flour", "1 tbsp sugar"])
        self.run_parse(slug)
        first = self.store.history(self.fake.recipes[slug]["id"])[0][0]
        self.store.update(first, status=PENDING, updatedAtAfter=None)
        recipe = self.client.get_recipe(slug)
        apply_change(self.client, self.store, recipe, {"tags": [], "extras": {**recipe["extras"], MARK: "0.1.0 later 0/2"}}, feature="parse")
        undo(self.client, self.store, slug)
        self.fake.recipes[slug]["recipeIngredient"][0]["quantity"] = 5  # a person
        with self.assertRaises(EditedSince):
            undo(self.client, self.store, slug)

    def test_undo_asks_before_it_drops_an_edit_after_a_lost_answer(self):
        slug = self.add("Lost", ["2 cups flour"])
        path = self.lost(slug, self.steps(slug, "Mix it.", "Bake it."))
        self.client.patch_recipe(slug, self.steps(slug, "Mix it.", "Bake it with cream.", "Added by hand."))
        for only in (None, path.name):
            with self.assertRaises(EditedSince):
                undo(self.client, self.store, slug, only=only)
        self.assertEqual(self.texts(slug), ["Mix it.", "Bake it with cream.", "Added by hand."])
        undo(self.client, self.store, slug, force=True)
        self.assertEqual(self.texts(slug), ["Mix everything.", "Bake."])
        take_back_undo(self.client, self.store, slug)
        self.assertEqual(self.texts(slug), ["Mix it.", "Bake it with cream.", "Added by hand."])
        with self.assertRaises(EditedSince):  # the edit is back, so it asks again
            undo(self.client, self.store, slug)

    def test_after_a_lost_answer_every_kind_of_edit_is_seen(self):
        for n, (ours, theirs) in enumerate((
                ({"name": "Better name"}, {"name": "My name"}), ({"tags": []}, {"tags": [self.existing_tag, self.fake.add_tag("Mine")]}),
                ({"extras": {"x": "1"}}, {"extras": {"x": "2"}}))):
            slug = self.add(f"Kind {n}", ["2 cups flour"])
            rid = self.fake.recipes[slug]["id"]
            self.lost(slug, ours) if "extras" not in ours else self.lost(slug, {"tags": []})
            now = self.client.get_recipe(rid)
            theirs = {"extras": {**now["extras"], "mine": "1"}} if "extras" in theirs else theirs
            self.client.patch_recipe(now["slug"], theirs)
            with self.subTest(theirs), self.assertRaises(EditedSince):
                undo(self.client, self.store, rid)

    def test_another_substitute_in_the_answer_is_seen(self):
        line = {"referenceId": "r", "substitutions": [{"substituteFoodId": "f1", "note": None}]}
        same = {"referenceId": "r", "substitutions": [{"substituteFoodId": "f1", "note": "", "substituteFood": {"id": "f1", "name": "x"}}]}
        self.assertEqual(_compare_ingredients([line], [same]), [])
        for other in ([], [{"substituteFoodId": "f2", "note": None}], [{"substituteFoodId": "f1", "note": "rye"}]):
            self.assertEqual(_compare_ingredients([line], [{**line, "substitutions": other}]), ["ingredient 1: substitutions differs"])

    def test_an_edited_substitution_is_an_edit_too(self):
        for n, (now, asks) in enumerate((({"note": "spelt"}, True), ({"substituteFoodId": "f2"}, True), ({}, False))):
            slug = self.add(f"Instead {n}", ["2 cups flour"])
            self.fake.recipes[slug]["recipeIngredient"][0]["substitutions"] = [{"substituteFoodId": None, "note": "rye"}]
            lines = copy.deepcopy(self.client.get_recipe(slug)["recipeIngredient"])
            lines[0]["note"] = "2 cups flour (480 ml)"
            self.lost(slug, {"recipeIngredient": lines})
            self.fake.recipes[slug]["recipeIngredient"][0]["substitutions"][0].update(now)
            with self.subTest(now):
                if asks:
                    self.assertRaises(EditedSince, undo, self.client, self.store, slug)
                    self.assertEqual(self.fake.recipes[slug]["recipeIngredient"][0]["note"], "2 cups flour (480 ml)")
                else:
                    undo(self.client, self.store, slug)
                    self.assertEqual(self.fake.recipes[slug]["recipeIngredient"][0]["note"], "2 cups flour")

    def test_undo_after_a_lost_answer_does_not_ask_when_nothing_of_it_was_edited(self):
        slug = self.add("Same", ["2 cups flour"])
        self.lost(slug, self.steps(slug, "Mix it."))
        self.client.patch_recipe(slug, {"description": "Mine"})  # undo does not touch this
        undo(self.client, self.store, slug)
        self.assertEqual((self.texts(slug), self.fake.recipes[slug]["description"]), (["Mix everything.", "Bake."], "Mine"))

    def test_an_edit_between_two_changes_is_asked_about_too(self):
        """Written, edited by a person, written again: after undoing the second one, the first one still has an edit on it."""
        for lost in (False, True):
            slug = self.add(f"Between {lost}", ["2 cups flour"])
            if lost:
                self.lost(slug, self.steps(slug, "Mix it.", "Bake it."))
            else:
                apply_change(self.client, self.store, self.client.get_recipe(slug), self.steps(slug, "Mix it.", "Bake it."), feature="cleanup")
            self.client.patch_recipe(slug, self.steps(slug, "Mix it.", "Bake it with cream."))
            apply_change(self.client, self.store, self.client.get_recipe(slug), {"tags": []}, feature="tags")
            undo(self.client, self.store, slug)
            with self.subTest(lost=lost), self.assertRaises(EditedSince):
                undo(self.client, self.store, slug)
            self.assertEqual(self.texts(slug), ["Mix it.", "Bake it with cream."])

    # --- Mealie has the undo, but a full disk kept Companion from noting it --------------

    def full_from(self, nth):
        """The snapshots can't be written any more from the ``nth`` time on."""
        real, calls = SnapshotStore.update, []

        def update(store, path, **changes):
            calls.append(path)
            if len(calls) >= nth:
                raise OSError(errno.ENOSPC, "No space left on device", str(path))
            return real(store, path, **changes)
        return mock.patch.object(SnapshotStore, "update", update)

    @property
    def once(self):
        """Asks only once: a lost answer stays lost."""
        return MealieClient(self.fake.url, TOKEN, timeout=5, retries=0)

    def statuses(self, slug):
        return [(s["feature"], s["status"]) for _, s in self.store.history(self.fake.recipes[slug]["id"])]

    def change(self, slug, *texts, feature="cleanup"):
        recipe = self.client.get_recipe(slug)
        extras = {**(recipe.get("extras") or {}), MARKERS[feature]: f"{feature} done"}
        return apply_change(self.client, self.store, recipe, {**self.steps(slug, *texts), "extras": extras}, feature=feature)

    def test_an_undo_that_could_not_be_noted_is_found_and_said(self):
        for nth in (1, 2):
            with self.subTest(nth):
                slug = self.add(f"Full {nth}", ["2 cups flour"])
                self.change(slug, "Mix it.")
                self.change(slug, "Mix it well.", feature="measure")
                with self.full_from(nth), self.assertRaises(NotNoted) as caught:
                    undo(self.client, self.store, slug)
                self.assertIn("No space left", str(caught.exception))
                self.assertEqual(self.texts(slug), ["Mix it."])
                patches = self.fake.count("PATCH")
                with self.assertRaises(AlreadyUndone) as caught:  # and not EditedSince: nobody edited it
                    undo(self.client, self.store, slug)
                self.assertIn("already as it was before that change", str(caught.exception))
                self.assertEqual(self.fake.count("PATCH"), patches)
                self.assertEqual(self.statuses(slug), [("cleanup", WRITTEN), ("measure", UNDONE), ("undo", WRITTEN)])
                undo(self.client, self.store, slug)  # the change before it: nothing to ask either
                self.assertEqual(self.texts(slug), ["Mix everything.", "Bake."])

    def test_after_such_an_undo_a_real_edit_is_still_asked_about(self):
        slug = self.add("Full", ["2 cups flour"])
        self.change(slug, "Mix it.")
        self.change(slug, "Mix it well.", feature="measure")
        with self.full_from(1), self.assertRaises(NotNoted):
            undo(self.client, self.store, slug)
        self.client.patch_recipe(slug, self.steps(slug, "Mix it by hand."))
        for _ in range(2):
            with self.assertRaises(EditedSince):
                undo(self.client, self.store, slug)
        self.assertEqual(self.texts(slug), ["Mix it by hand."])
        self.assertEqual(self.statuses(slug)[-1], ("undo", PENDING))

    def test_an_edit_between_the_undo_and_the_next_look_is_not_lost(self):
        """Of something the undo did not touch: it is noted, but the change before it asks when it would go over the edit."""
        slug = self.add("Full", ["2 cups flour"])
        self.change(slug, "Mix it.")
        apply_change(self.client, self.store, self.client.get_recipe(slug), {"tags": []}, feature="tags")
        with self.full_from(1), self.assertRaises(NotNoted):
            undo(self.client, self.store, slug)
        self.client.patch_recipe(slug, self.steps(slug, "Mix it by hand."))
        with self.assertRaises(AlreadyUndone):
            undo(self.client, self.store, slug)
        with self.assertRaises(EditedSince):
            undo(self.client, self.store, slug)
        self.assertEqual(self.texts(slug), ["Mix it by hand."])

    def test_an_undo_that_was_noted_late_can_be_taken_back(self):
        slug = self.add("Back", ["2 cups flour"])
        self.change(slug, "Mix it.")
        with self.full_from(1), self.assertRaises(NotNoted):
            undo(self.client, self.store, slug)
        with self.full_from(3), self.assertRaises(NotNoted):  # two notes about the undo, then its own can't be made
            take_back_undo(self.client, self.store, slug)
        self.assertEqual(self.texts(slug), ["Mix it."])
        with self.assertRaises(AlreadyUndone):
            take_back_undo(self.client, self.store, slug)
        self.assertEqual(self.statuses(slug), [("cleanup", WRITTEN), ("undo", UNDONE), ("undo", WRITTEN)])
        undo(self.client, self.store, slug)
        self.assertEqual(self.texts(slug), ["Mix everything.", "Bake."])

    def test_a_later_change_first_settles_an_undo_that_could_not_be_noted(self):
        """After that change the recipe can't tell any more what the undo did."""
        for how in ("full", "lost"):
            for back in (False, True):
                with self.subTest(how=how, back=back):
                    slug = self.add(f"Settle {how} {back}", ["2 cups flour"])
                    self.change(slug, "Mix it.")
                    act = undo
                    if back:
                        undo(self.client, self.store, slug)
                        act = take_back_undo
                    if how == "full":
                        with self.full_from(1), self.assertRaises(NotNoted):
                            act(self.client, self.store, slug)
                    else:
                        self.fake.fail_next("PATCH", "/api/recipes", "lost")
                        with self.assertRaises(h.HttpError):
                            act(self.once, self.store, slug)
                    before = self.texts(slug)
                    self.change(slug, "Mix it well.", feature="measure")
                    undo(self.client, self.store, slug)  # nobody edited it: nothing to ask
                    self.assertEqual(self.texts(slug), before)
                    if back:  # the change that was put back can still be undone
                        undo(self.client, self.store, slug)
                    self.assertEqual(self.texts(slug), ["Mix everything.", "Bake."])
                    with self.assertRaisesRegex(UndoRefused, "No change by Companion"):
                        undo(self.client, self.store, slug)

    def test_nothing_is_written_while_such_an_undo_can_still_not_be_noted(self):
        slug = self.add("Still full", ["2 cups flour"])
        self.change(slug, "Mix it.")
        with self.full_from(1), self.assertRaises(NotNoted):
            undo(self.client, self.store, slug)
        patches = self.fake.count("PATCH")
        with self.full_from(1), self.assertRaises(NotNoted):
            self.change(slug, "Mix it well.", feature="measure")
        self.assertEqual((self.fake.count("PATCH"), self.texts(slug)), (patches, ["Mix everything.", "Bake."]))

    def test_a_sync_without_an_answer_is_undone_without_a_question(self):
        """It has no marker, but the recipe says just what it sent. After an edit it asks."""
        for edited in (False, True):
            slug = self.add(f"Sync {edited}", ["2 cups flour"])
            self.change(slug, "Mix it.")
            self.fake.fail_next("PATCH", "/api/recipes", "lost")
            with self.assertRaises(h.HttpError):
                apply_change(self.once, self.store, self.client.get_recipe(slug), self.steps(slug, "Mix it well."), feature="easy-sync")
            if edited:
                self.client.patch_recipe(slug, self.steps(slug, "Mix it by hand."))
                with self.assertRaises(EditedSince):
                    undo(self.client, self.store, slug)
                self.assertEqual(self.texts(slug), ["Mix it by hand."])
                continue
            undo(self.client, self.store, slug)
            self.assertEqual(self.texts(slug), ["Mix it."])
            undo(self.client, self.store, slug)
            self.assertEqual(self.texts(slug), ["Mix everything.", "Bake."])

    def test_a_wrong_answer_is_noticed_on_a_full_disk_too(self):
        slug = self.add("Wrong", ["2 cups flour"])
        recipe = self.client.get_recipe(slug)
        real = self.client.patch_recipe
        self.client.patch_recipe = lambda *a, **kw: {**real(*a, **kw), "description": "?"}
        with self.full_from(1), self.assertRaises(VerifyError):
            apply_change(self.client, self.store, recipe, {"tags": []}, feature="tags")


class VerifyAnswerTests(unittest.TestCase):
    """Mealie 3.33 gives steps new ids on every save; only real changes must count."""

    def recipe(self):
        steps = [{"id": "s1", "title": "", "summary": "", "text": "Mix.", "durationSeconds": None,
                  "ingredientReferences": [{"referenceId": "r1"}], "noteReferences": []}]
        return {"id": "x", "name": "Lemonade", "recipeInstructions": steps, "extras": {}}

    def test_new_step_ids_are_fine(self):
        from companion.writer import verify_answer
        before = self.recipe()
        after = copy.deepcopy(before)
        after["recipeInstructions"][0]["id"] = "s2"
        self.assertEqual(verify_answer({"extras": {}}, before, after), [])

    def test_changed_step_text_still_caught(self):
        from companion.writer import verify_answer
        before = self.recipe()
        for change in ({"text": "Stir."}, {"ingredientReferences": []}):
            with self.subTest(change=change):
                after = copy.deepcopy(before)
                after["recipeInstructions"][0].update(change)
                self.assertEqual(verify_answer({"extras": {}}, before, after),
                                 ["recipeInstructions changed although it was not sent"])
        after = copy.deepcopy(before)
        after["recipeInstructions"].append(copy.deepcopy(before["recipeInstructions"][0]))
        self.assertEqual(verify_answer({"extras": {}}, before, after),
                         ["recipeInstructions changed although it was not sent"])


if __name__ == "__main__":
    unittest.main()
