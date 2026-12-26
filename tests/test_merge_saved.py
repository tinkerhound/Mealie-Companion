"""What Companion keeps for itself about recipes (easy copies, suggestions that wait, older versions) after two foods are merged."""

import copy
import json
import unittest
from unittest import mock

from companion import easy, mealie_backup, merge
from companion.as_is import AsIsStore, content
from companion.config import load_config
from companion.same_names import FOOD
from companion.store import SnapshotStore, utc_now
from companion.web.jobs import Job
from companion.writer import UndoRefused, undo
from tests.test_easy_sync import SyncTest
from tests.test_web import TOKEN


class SavedTests(SyncTest):
    locals().update({n: None for n in dir(SyncTest) if n.startswith("test_")})  # only its helpers

    def setUp(self):
        super().setUp()
        self.fake.user["admin"] = True

    def food_of(self, recipe):
        return [(i["food"] or {}).get("name") for i in recipe["recipeIngredient"]]

    def merge_flour(self, comp):
        """The food of the flour lines goes into another one. What it is called changes; the recipes keep their time."""
        gone = next(f for f in self.fake.foods if f["name"] == "flour")
        kept = next((f for f in self.fake.foods if f["name"] == "Flours"), None) or self.fake.add_food("Flours")
        config = load_config({"DATA_DIR": str(self.data), "MEALIE_URL": self.fake.url, "MEALIE_TOKEN": TOKEN, "DRY_RUN": "false"})
        mealie_backup.backup_now(self.data, comp.client, keep=3, now=utc_now)
        with mock.patch("companion.merge.time.sleep"):
            merge.look(config, comp.client, Job("x"), utc_now)
        ask = merge.question(self.data, FOOD, gone["id"], kept["id"])
        note = merge.merge(config, comp.client, Job("x"), FOOD, gone["id"], kept["id"], ask["seen"], utc_now, lambda: "")
        self.assertFalse(note["bad"], note)
        self.assertNotIn("flour", [f["name"] for f in self.fake.foods])
        return ask

    def test_easy_copy_and_original_both_get_it_and_nothing_waits(self):
        comp = self.pair_up()
        self.assertIn("flour", self.food_of(self.original()))
        times = self.original()["updatedAt"], self.copied()["updatedAt"]
        ask = self.merge_flour(comp)
        self.assertEqual(len(ask["recipes"]), 2)
        for recipe in (self.original(), self.copied()):
            self.assertIn("Flours", self.food_of(recipe))
        self.assertEqual((self.original()["updatedAt"], self.copied()["updatedAt"]), times)
        self.quiet(comp)
        # A person's edit after it is still handed on, with the food that is there now.
        self.set_flour(self.original(), 3)
        item = self.look(comp)
        self.yes(comp, item)
        self.assertEqual(self.flour(self.copied()), 3)
        self.assertEqual([f["name"] for f in self.fake.foods].count("flour"), 0)
        self.assertIn("Flours", self.food_of(self.copied()))

    def test_a_change_that_waited_for_a_copy(self):
        """Saved before the merge, approved after it: written with the food that is there now, or refused. Never with the old one."""
        comp = self.pair_up()
        self.set_flour(self.original(), 3)
        item = self.look(comp)
        self.assertTrue(item)
        self.merge_flour(comp)
        foods = len(self.fake.foods)
        try:
            self.yes(comp, item)
        except Exception as exc:  # it says why
            self.assertTrue(str(exc))
            self.assertEqual(self.flour(self.copied()), 2)
        else:
            self.assertEqual(self.flour(self.copied()), 3)
        self.assertEqual(len(self.fake.foods), foods)
        self.assertNotIn("flour", self.food_of(self.copied()))

    def test_an_easy_version_that_waits_still_fits(self):
        comp, r = self.made()
        self.merge_flour(comp)
        saved = self.store.get(r["id"])
        self.assertEqual(saved["basis"], easy.basis(comp.client.get_recipe(r["id"])))
        if not saved.get("remake"):
            self.apply(comp, r)
            self.assertIn("Flours", self.food_of(self.the_copy()))
        self.assertNotIn("flour", [f["name"] for f in self.fake.foods])

    def test_left_as_it_is_stays_so(self):
        comp = self.pair_up()
        r = comp.client.get_recipe(self.id)
        AsIsStore(self.data)._change(lambda data: data["recipes"].update({self.id: {"name": r["name"], "slug": r["slug"], "at": "x", "updatedAt": r["updatedAt"],
                                                                                    "content": content(r), "put": []}}))
        self.merge_flour(comp)
        self.assertEqual(AsIsStore(self.data).all()[self.id]["content"], content(comp.client.get_recipe(self.id)))

    def test_older_undos(self):
        """Reading the lines (before: only text) can still be undone; a version that holds the old food can't."""
        comp, r = self.made()
        self.merge_flour(comp)
        before = json.dumps(self.fake.recipes[r["slug"]], sort_keys=True)
        old = copy.deepcopy(self.fake.foods)
        store = SnapshotStore(self.data)
        path, snap = next((p, s) for p, s in reversed(store.history(r["id"])) if "recipeIngredient" in s["old"])
        lines = snap["old"]["recipeIngredient"]
        lines[0]["food"] = {"id": "11111111-1111-4111-8111-111111111111", "name": "flour"}
        store.update(path, old=snap["old"])
        with self.assertRaisesRegex(UndoRefused, "food 'flour'"):
            undo(comp.client, store, r["id"], force=True)
        self.assertEqual((json.dumps(self.fake.recipes[r["slug"]], sort_keys=True), self.fake.foods), (before, old))
        lines[0]["food"] = None
        lines[0]["substitutions"] = [{"substituteFoodId": "11111111-1111-4111-8111-111111111111", "substituteFood": {"name": "flour"}, "note": ""}]
        store.update(path, old=snap["old"])
        with self.assertRaisesRegex(UndoRefused, "substitute 'flour'"):
            undo(comp.client, store, r["id"], force=True)
        lines[0]["substitutions"] = []
        store.update(path, old=snap["old"])
        undo(comp.client, store, r["id"], force=True)
        self.assertEqual(self.fake.foods, old)


del SyncTest


if __name__ == "__main__":
    unittest.main()
