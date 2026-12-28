"""Merging two foods or units, which can't be undone: what is refused, what is compared afterwards, and that the truth is told."""

import copy
import json
import tempfile
import threading
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

from companion import mealie_backup, merge, server
from companion.actor import WEB, Actor, act_as
from companion.config import load_config
from companion.history import MERGED, ActivityLog
from companion.httpclient import HttpError
from companion.mealie import LeaveAlone, MealieClient
from companion.same_names import FOOD, UNIT
from companion.state import stop_writes, write_lock
from companion.store import SnapshotStore, read_json, write_json
from companion.web.jobs import Job
from companion.writer import EditedMeanwhile, UndoRefused, apply_change, undo
from tests.fake_mealie import TOKEN, FakeMealie

NOW = datetime(2026, 12, 15, 18, 0, tzinfo=timezone.utc)


class Requests(list):
    """What the fake was asked. ``at``: run ``do`` when request ``n`` arrives, before it is answered."""
    n, do = 0, None

    def append(self, r):
        super().append(r)
        if self.do and len(self) == self.n:
            do, self.do = self.do, None
            do()


class MergeCase(unittest.TestCase):
    def setUp(self):
        self.fake = FakeMealie().start()
        self.addCleanup(self.fake.stop)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.data, self.now = Path(tmp.name), NOW
        for what in ("companion.httpclient.pause", "companion.merge.wait"):
            p = mock.patch(what)
            setattr(self, what.rsplit(".")[-1], p.start())
            self.addCleanup(p.stop)
        self.fake.user["admin"] = True
        self.client = MealieClient(self.fake.url, TOKEN, leave_alone=LeaveAlone("Hands off"), timeout=5, retries=1)
        self.config = self.make_config()
        self.addCleanup(act_as, Actor())

    def make_config(self, **env):
        return load_config({"DATA_DIR": str(self.data), "MEALIE_URL": self.fake.url, "MEALIE_TOKEN": TOKEN, "DRY_RUN": "false",
                            "LEAVE_ALONE_TAG": "Hands off", **env})

    def backup(self):
        out = mealie_backup.backup_now(self.data, self.client, keep=3, now=lambda: self.now)
        self.assertEqual(out.result, mealie_backup.DONE, out.message)

    def line(self, food=None, unit=None, quantity=1, note="", **more):
        return {**self.fake.text_line(note), "quantity": quantity, "food": copy.deepcopy(food), "unit": copy.deepcopy(unit), **more}

    def recipe(self, name, *lines, **more):
        made = self.fake.add_recipe(name, steps=["Mix all", "Bake 20 minutes"], **more)
        live = self.fake.recipes[made["slug"]]
        live["recipeIngredient"] = list(lines)
        if lines:
            live["recipeInstructions"][0]["ingredientReferences"] = [{"referenceId": lines[0]["referenceId"]}]
        return live

    def eggs(self, backup=True):
        """egg in 2 recipes, eggs in 1, one recipe without."""
        self.egg, self.old = self.fake.add_food("egg"), self.fake.add_food("eggs")
        self.cup = self.fake.add_unit("cup")
        self.flour = self.fake.add_food("flour")
        self.recipe("Omelet", self.line(self.egg, quantity=3))
        self.recipe("Custard", self.line(self.egg, quantity=4))
        self.cake = self.recipe("Cake", self.line(self.flour, self.cup, 2.5, "sifted"), self.line(self.old, quantity=2, note="beaten", originalText="2 eggs, beaten"))
        self.bread = self.recipe("Bread", self.line(self.flour, self.cup, 3))
        if backup:
            self.backup()
        self.look()

    def look(self):
        return merge.look(self.config, self.client, Job("x"), lambda: self.now)

    def ask(self, gone=None, kept=None, kind=FOOD):
        return merge.question(self.data, kind, (gone or self.old)["id"], (kept or self.egg)["id"])

    def merge(self, gone=None, kept=None, kind=FOOD, *, seen=None, stop=lambda: "", config=None):
        gone, kept = gone or self.old, kept or self.egg
        seen = seen or self.ask(gone, kept, kind)["seen"]
        return merge.merge(config or self.config, self.client, Job("x"), kind, gone["id"], kept["id"], seen, lambda: self.now, stop)

    def asked(self, kind="food"):
        return self.fake.count("PUT", f"/api/{kind}s/merge")

    def at(self, n, do):
        """Do this at the n-th request from now, counted from 1."""
        self.fake.requests = Requests(self.fake.requests)
        self.fake.requests.n, self.fake.requests.do = len(self.fake.requests) + n, do

    def content(self):
        """All recipes, without what a merge may change."""
        out = copy.deepcopy(self.fake.recipes)
        for r in out.values():
            for key in ("updatedAt", "dateUpdated"):
                r.pop(key)
            for line in r["recipeIngredient"]:
                line["food"], line["unit"] = (line["food"] or {}).get("id"), (line["unit"] or {}).get("id")
        return out

    def refused(self, words="", **kw):
        """Nothing is merged, and Mealie is not even asked."""
        before, names = self.content(), [f["name"] for f in self.fake.foods + self.fake.units]
        asked = self.asked() + self.asked("unit")
        with self.assertRaises(merge.MergeRefused) as caught:
            self.merge(**kw)
        self.assertIn(words, str(caught.exception))
        self.assertIn("Nothing was merged", str(caught.exception))
        self.assertEqual((self.content(), [f["name"] for f in self.fake.foods + self.fake.units], self.asked() + self.asked("unit")), (before, names, asked))
        return str(caught.exception)

    def events(self):
        return ActivityLog(self.data).recent(limit=100_000, kind=MERGED)


class LookTests(MergeCase):
    def group(self, n=0):
        return merge.groups(self.data, merge.load(self.data))[n]

    def names(self, group):
        return [i["name"] for i in group["items"]]

    def test_it_changes_nothing_and_counts(self):
        self.eggs(backup=False)
        self.assertTrue(all(r["method"] == "GET" for r in self.fake.requests))
        self.assertEqual(self.names(self.group()), ["egg", "eggs"])
        data = merge.load(self.data)
        self.assertEqual({i: len(r) for i, r in data["uses"].items()}, {self.egg["id"]: 2, self.old["id"]: 1})

    def test_which_one_is_kept(self):
        a, b, c = (self.fake.add_food(n) for n in ("leek", "leeks", "Leek"))
        self.look()
        self.assertEqual(self.names(self.group()), ["leek", "leeks", "Leek"])  # none is used: the oldest, as Mealie gives no time
        b["aliases"] = [{"name": "porree"}]
        self.look()
        self.assertEqual(self.names(self.group())[0], "leeks")
        self.recipe("Soup", self.line(c))
        self.look()
        self.assertEqual(self.names(self.group())[0], "Leek")
        c["createdAt"], a["createdAt"], b["aliases"] = "2026-02-01", "2026-01-01", []
        self.fake.recipes.clear()
        self.look()
        self.assertEqual(self.names(self.group())[0], "leek")

    def test_a_chain_never_offers_its_ends(self):
        a, b, c = self.fake.add_food("scallion"), self.fake.add_food("green onion", aliases=["scallion", "spring onion"]), self.fake.add_food("spring onion")
        self.recipe("One", self.line(a))
        self.recipe("Two", self.line(a), self.line(c))
        self.look()
        group = self.group()
        self.assertEqual(self.names(group)[0], "scallion")
        self.assertEqual({frozenset((r["from"], r["to"])) for r in group["rows"]}, {frozenset((a["id"], b["id"])), frozenset((b["id"], c["id"]))})
        with self.assertRaises(merge.MergeRefused):
            self.ask(a, c)

    def test_hidden_pairs(self):
        self.eggs(backup=False)
        self.assertIn("not shown together", merge.hide(self.data, FOOD, self.old["id"], self.egg["id"]))
        self.assertEqual(merge.groups(self.data, merge.load(self.data)), [])
        with self.assertRaises(merge.MergeRefused):
            self.ask()
        self.look()
        self.assertEqual(merge.groups(self.data, merge.load(self.data)), [])
        merge.show_again(self.data, self.egg["id"], self.old["id"])
        self.assertEqual(len(merge.groups(self.data, merge.load(self.data))), 1)
        with self.assertRaises(merge.MergeRefused):
            merge.hide(self.data, FOOD, self.egg["id"], self.flour["id"])

    def test_paging_through_many_recipes_and_foods(self):
        old, new = self.fake.add_food("tomatoes"), self.fake.add_food("tomato")
        for n in range(230):
            self.fake.add_food(f"thing {'abcdefghij'[n % 10]}{'abcdefghij'[n // 10 % 10]}{'abc'[n // 100]}x")
        for n in range(500):
            self.recipe(f"Soup {n}", self.line(old, quantity=n))
        self.backup()
        with mock.patch("companion.merge.time.sleep"):
            self.look()
        self.assertEqual(len(self.ask(old, new)["recipes"]), 500)
        before = self.content()
        note = self.merge(old, new)
        self.assertIn("500 recipes changed", note["text"])
        for r in before.values():
            r["recipeIngredient"][0]["food"] = new["id"]
        self.assertEqual(self.content(), before)

    def test_unreadable_recipes_are_named(self):
        self.eggs(backup=False)
        self.fake.fail_next("GET", f"/api/recipes/{self.cake['id']}", 500, times=2)
        with mock.patch("companion.merge.time.sleep"):
            self.look()
        self.assertEqual(merge.load(self.data)["unread"], ["Cake"])

    def test_a_failed_look_keeps_the_last_one(self):
        self.eggs(backup=False)
        before = (self.data / merge.LOOK_FILE).read_bytes()
        for path in ("/api/foods", "/api/units", "/api/recipes"):
            for fault in (500, 401, "drop", ("body", b"{}")):
                self.fake.fail_next("GET", path, fault, times=2)
                with self.assertRaises(HttpError):
                    self.look()
                self.fake.faults.clear()
        self.assertEqual((self.data / merge.LOOK_FILE).read_bytes(), before)

    def test_damaged_files(self):
        self.eggs(backup=False)
        good = read_json(self.data / merge.LOOK_FILE)
        for change in ({"pairs": 3}, {"uses": {"x": [1]}}, {"items": {}}, {"pairs": [{"kind": "food", "a": "x", "b": "y", "why": ""}]}, {"at": None}, {"taken": []}):
            write_json(self.data / merge.LOOK_FILE, {**good, **change})
            self.assertIsNone(merge.load(self.data))
        write_json(self.data / merge.LOOK_FILE, {**good, "rule": 0})
        self.assertIsNone(merge.load(self.data))

    def test_a_damaged_list_of_hidden_pairs_stops_everything(self):
        """Else a pair that someone took off is offered again, and even merged, without a word."""
        self.eggs()
        seen, path = self.ask()["seen"], self.data / merge.HIDDEN_FILE
        merge.hide(self.data, FOOD, self.old["id"], self.egg["id"])
        good = path.read_text()
        for bad in ("{", "[]", "{}", '{"pairs": 3}', '{"pairs": [{"kind": "food"}]}', '{"pairs": [{"kind": "food", "a": "x", "b": "y", "names": ["z"]}]}'):
            path.write_text(bad)
            self.assertTrue(merge.hidden_damaged(self.data), bad)
            self.refused("not-the-same.json", seen=seen)
            for do in (lambda: merge.hide(self.data, FOOD, self.old["id"], self.egg["id"]), lambda: merge.show_again(self.data, self.old["id"], self.egg["id"])):
                with self.assertRaisesRegex(merge.MergeRefused, "not-the-same.json"):
                    do()
            self.assertEqual(path.read_text(), bad)  # it stays for a person to look at
        path.write_text(good)  # someone put a good copy back
        self.assertIn("nothing to look at", merge.start_hidden_over(self.data))
        self.assertEqual(len(merge.hidden(self.data)), 1)
        path.write_text("{")
        self.assertIn("starts empty", merge.start_hidden_over(self.data))
        self.assertEqual(((self.data / f"{merge.HIDDEN_FILE}.damaged").read_text(), merge.hidden(self.data)), ("{", []))
        self.assertIn("could not be read", self.events()[0]["title"])
        self.assertFalse(self.merge(seen=seen)["bad"])

    def test_its_files_belong_to_one_mealie(self):
        for name in (merge.LOOK_FILE, merge.HIDDEN_FILE, merge.FOLDER):
            self.assertIn(name, server.BELONGS)


class MergeTests(MergeCase):
    def test_the_normal_way(self):
        act_as(Actor(WEB, "Alex", "x"))
        self.eggs()
        self.old.update(pluralName="eggz", aliases=[{"name": "hen egg"}, {"name": "EGG"}])
        self.look()
        ask = self.ask()
        self.assertEqual((ask["add"], [r["name"] for r in ask["recipes"]]), (["eggs", "eggz", "hen egg"], ["Cake"]))
        before = self.content()
        whole = copy.deepcopy(self.fake.recipes["cake"])
        self.fake.requests.clear()
        note = self.merge()
        self.assertFalse(note["bad"], note)
        self.assertIn("1 recipe changed", note["text"])
        before["cake"]["recipeIngredient"][1]["food"] = self.egg["id"]
        self.assertEqual(self.content(), before)
        self.assertEqual(self.fake.merges, [("food", "eggs", "egg")])
        self.assertEqual([a["name"] for a in self.egg["aliases"]], ["eggs", "eggz", "hen egg"])
        self.assertEqual([(r["method"], r["path"]) for r in self.fake.requests if r["method"] != "GET"],
                         [("PUT", f"/api/foods/{self.egg['id']}"), ("PUT", "/api/foods/merge")])
        self.assertEqual(self.fake.requests[[r["path"] for r in self.fake.requests].index("/api/foods/merge")]["body"], {"fromFood": self.old["id"], "toFood": self.egg["id"]})
        folder, = (self.data / merge.FOLDER).iterdir()
        self.assertEqual(read_json(folder / "before.json"), {"recipes": [whole]})
        record = read_json(folder / "merge.json")
        self.assertEqual((record["status"], record["who"], record["recipes"][0]["name"]), (merge.DONE, "Alex", "Cake"))
        event, = self.events()
        self.assertEqual((event["who"], event["title"]), ("Alex", "Merged the food “eggs” into “egg”"))
        self.assertIn("Cake", event["lines"])
        self.assertIn("can't be undone", event["lines"][-1])
        self.assertEqual(SnapshotStore(self.data).history(self.cake["id"]), [])  # so there is no Undo for it
        self.assertEqual(merge.groups(self.data, merge.load(self.data)), [])

    def test_the_other_way_round(self):
        self.eggs()
        self.assertFalse(self.merge(self.egg, self.old)["bad"])
        self.assertEqual(self.fake.merges, [("food", "egg", "eggs")])
        self.assertEqual([a["name"] for a in self.old["aliases"]], ["egg"])

    def test_all_fields_of_the_kept_one_stay(self):
        self.eggs()
        self.egg.update(description="From hens", labelId="label-1", extras={"a": "b"}, pluralName="egges", aliases=[{"name": "oeuf"}])
        self.look()
        self.merge()
        self.assertEqual({k: self.egg[k] for k in ("description", "labelId", "extras", "pluralName", "aliases")},
                         {"description": "From hens", "labelId": "label-1", "extras": {"a": "b"}, "pluralName": "egges", "aliases": [{"name": "oeuf"}, {"name": "eggs"}]})

    def test_no_double_aliases(self):
        a, b = self.fake.add_food("Butter", plural="butters", aliases=["Beurre", "beurre"]), self.fake.add_food("butter", aliases=["BUTTERS"])
        self.backup()
        self.look()
        self.assertEqual(self.ask(a, b)["add"], ["Beurre"])
        self.merge(a, b)
        b2, c = b, self.fake.add_food("butter ")
        self.look()
        self.assertEqual(self.ask(c, b2)["add"], [])
        n = self.fake.count("PUT", f"/api/foods/{b['id']}")
        self.assertFalse(self.merge(c, b2)["bad"])
        self.assertEqual(self.fake.count("PUT", f"/api/foods/{b['id']}"), n)  # nothing to add, nothing saved

    def test_twice_and_both_in_one_recipe(self):
        self.eggs()
        self.recipe("Pasta", self.line(self.old, quantity=2), self.line(self.egg, quantity=1), self.line(self.old, quantity=0.333, note="for later"), self.line(note="salt"))
        self.look()
        self.assertTrue(any("1 recipe uses both" in n for n in self.ask()["notes"]))
        self.assertFalse(self.merge()["bad"])
        lines = self.fake.recipes["pasta"]["recipeIngredient"]
        self.assertEqual([(x["quantity"], (x["food"] or {}).get("name"), x["note"]) for x in lines],
                         [(2, "egg", ""), (1, "egg", ""), (0.333, "egg", "for later"), (1, None, "salt")])

    def test_a_food_nobody_uses(self):
        self.eggs()
        self.fake.recipes.pop("cake")
        self.look()
        note = self.merge()
        self.assertIn("No recipe used it", note["text"])
        self.assertEqual(len(self.fake.merges), 1)

    def test_strange_names(self):
        self.backup()
        for a, b in (("<b>egg</b>", "<B>EGG</B>"), ("яйцо", "ЯЙЦО"), ("🥚 egg", "🥚 EGG"), ("x" * 3000, "X" * 3000), ("crème fraîche", "creme fraiche"), ("a'b \"c\"", "A'B \"C\"")):
            one, two = self.fake.add_food(a), self.fake.add_food(b)
            self.recipe(f"R{len(self.fake.recipes)}", self.line(one))
            self.look()
            self.assertFalse(self.merge(one, two)["bad"], a[:20])
        self.fake.add_food(""), self.fake.add_food(" ")
        self.look()
        self.assertEqual(merge.load(self.data)["pairs"], [])

    def test_a_chain_one_after_the_other(self):
        a, b, c = self.fake.add_food("tomato"), self.fake.add_food("tomatoes"), self.fake.add_food("Tomato")
        for n, f in enumerate((a, b, c, b)):
            self.recipe(f"S{n}", self.line(f))
        self.backup()
        self.look()
        self.assertFalse(self.merge(a, b)["bad"])
        self.assertFalse(self.merge(c, b)["bad"])  # without looking again: the list was brought up to date
        self.assertEqual({r["recipeIngredient"][0]["food"]["id"] for r in self.fake.recipes.values()}, {b["id"]})

    def test_two_pairs_in_one_recipe_without_looking_again(self):
        self.eggs()
        old, new = self.fake.add_food("flours"), self.flour
        self.cake["recipeIngredient"][0]["food"] = copy.deepcopy(old)
        self.look()
        self.assertFalse(self.merge()["bad"])
        self.assertFalse(self.merge(old, new)["bad"])  # the first merge changed the recipe, and that is no surprise
        self.assertEqual([i["food"]["name"] for i in self.cake["recipeIngredient"]], ["flour", "egg"])

    def test_not_the_same_goes_along_with_a_merge(self):
        a, b, c = self.fake.add_food("tomato"), self.fake.add_food("tomatoes"), self.fake.add_food("Tomato")
        self.backup()
        self.look()
        merge.hide(self.data, FOOD, a["id"], c["id"])
        self.merge(a, b)
        self.assertEqual({merge.hidden(self.data)[0][k] for k in ("a", "b")}, {b["id"], c["id"]})
        self.assertEqual(merge.groups(self.data, merge.load(self.data)), [])
        self.refused_question(c, b)

    def refused_question(self, a, b):
        with self.assertRaises(merge.MergeRefused):
            self.ask(a, b)

    def test_mealie_that_touches_the_recipes(self):
        self.fake.merge_touches = True
        self.eggs()
        self.assertFalse(self.merge()["bad"])

    def test_an_older_undo_is_refused_after_it(self):
        self.eggs()
        base = self.client.get_recipe("cake")
        lines = copy.deepcopy(base["recipeIngredient"])
        lines[0]["note"] = "sifted twice"
        apply_change(self.client, SnapshotStore(self.data), base, {"recipeIngredient": lines}, feature="parse")
        self.look()
        self.assertFalse(self.merge()["bad"])
        with self.assertRaisesRegex(UndoRefused, "food 'eggs'"):
            undo(self.client, SnapshotStore(self.data), "cake")
        self.assertEqual([f["name"] for f in self.fake.foods], ["egg", "flour"])

    def test_a_change_read_before_the_merge_does_not_bring_the_food_back(self):
        self.eggs()
        base = self.client.get_recipe("cake")
        self.assertFalse(self.merge()["bad"])
        self.assertEqual(self.client.get_recipe("cake")["updatedAt"], base["updatedAt"])
        with self.assertRaises(EditedMeanwhile):
            apply_change(self.client, SnapshotStore(self.data), base, {"recipeIngredient": base["recipeIngredient"]}, feature="parse")
        self.assertNotIn("eggs", [f["name"] for f in self.fake.foods])

    def test_a_list_of_foods_read_before_the_merge_does_not_bring_one_back(self):
        """The recipe itself never used the old food: Companion only found it in a list that it read a moment too early."""
        self.eggs()
        soup, store = self.recipe("Soup", self.line(note="2 eggs")), SnapshotStore(self.data)
        self.look()
        self.assertFalse(self.merge()["bad"])
        base, foods = self.client.get_recipe("soup"), [f["name"] for f in self.fake.foods]
        for bad in ({"food": {"id": self.old["id"], "name": "eggs"}}, {"substitutions": [{"substituteFoodId": self.old["id"], "note": ""}]}):
            with self.assertRaisesRegex(EditedMeanwhile, "merged into another one"):
                apply_change(self.client, store, base, {"recipeIngredient": [{**base["recipeIngredient"][0], **bad}]}, feature="parse")
        self.assertEqual((self.fake.count("PATCH", "/api/recipes/soup"), [f["name"] for f in self.fake.foods], store.history(soup["id"])[0][1]["status"]), (0, foods, "failed"))
        apply_change(self.client, store, base, {"recipeIngredient": [{**base["recipeIngredient"][0], "food": self.egg}]}, feature="parse")
        self.assertEqual(self.fake.recipes["soup"]["recipeIngredient"][0]["food"]["name"], "egg")

    def test_a_food_that_was_not_merged_after_all_can_be_used(self):
        self.eggs()
        self.fake.fail_next("PUT", "/api/foods/merge", 500)
        self.assertTrue(self.merge()["bad"])
        base = self.client.get_recipe("cake")
        lines = copy.deepcopy(base["recipeIngredient"])
        lines[0]["note"] = "x"
        apply_change(self.client, SnapshotStore(self.data), base, {"recipeIngredient": lines}, feature="parse")

    def test_a_save_is_not_repeated_over_a_merge(self):
        """The first try got no answer, and then someone merged the food in Mealie itself: that may leave the time as it was."""
        self.eggs()
        base, real = self.client.get_recipe("cake"), self.client.http.request

        def request(method, path, *a, **kw):
            if method == "PATCH":
                self.fake.really_merge(self.old, self.egg)
            return real(method, path, *a, **kw)
        self.fake.fail_next("PATCH", "/api/recipes/cake", 502)
        with mock.patch.object(self.client.http, "request", request), self.assertRaises(EditedMeanwhile):
            apply_change(self.client, SnapshotStore(self.data), base, {"recipeIngredient": base["recipeIngredient"]}, feature="parse")
        self.assertEqual(self.fake.recipes["cake"]["recipeIngredient"][1]["food"]["name"], "egg")

    def test_a_name_of_another_food_is_no_alias(self):
        """Else Mealie finds two foods for one name, and may take the wrong one in the next recipe."""
        self.eggs()
        self.old["aliases"] = [{"name": "Flour"}, {"name": "hen egg"}]
        self.look()
        self.assertEqual((self.ask()["add"], self.ask()["not_added"]), (["eggs", "hen egg"], ["Flour"]))
        self.assertFalse(self.merge()["bad"])
        self.assertEqual([a["name"] for a in self.egg["aliases"]], ["eggs", "hen egg"])

    def test_on_hand_is_said(self):
        self.eggs()
        self.old["householdsWithIngredientFood"] = ["home"]
        self.look()
        self.assertTrue(any("on hand" in n for n in self.ask()["notes"]))
        self.egg["householdsWithIngredientFood"] = ["home"]
        self.look()
        self.assertFalse(any("on hand" in n for n in self.ask()["notes"]))


class UnitTests(MergeCase):
    def units(self, a=("tbsp",), b=("tablespoon",), **kw):
        self.a, self.b = self.fake.add_unit(*a, **kw.get("a_more", {})), self.fake.add_unit(*b, **kw.get("b_more", {}))
        self.salt = self.fake.add_food("salt")
        self.stew = self.recipe("Stew", self.line(self.salt, self.a, 2))
        self.backup()
        self.look()

    def test_a_unit(self):
        self.units()
        self.assertFalse(self.merge(self.a, self.b, UNIT)["bad"])
        self.assertEqual((self.stew["recipeIngredient"][0]["unit"]["name"], self.stew["recipeIngredient"][0]["quantity"]), ("tablespoon", 2))
        self.assertEqual(self.fake.requests[[r["path"] for r in self.fake.requests].index("/api/units/merge")]["body"], {"fromUnit": self.a["id"], "toUnit": self.b["id"]})

    def test_sizes(self):
        self.units(a_more={"standard": (15, "milliliter")})
        self.assertTrue(any("That size is lost" in n for n in self.ask(self.a, self.b, UNIT)["notes"]))
        self.assertTrue(any("get the size" in n for n in self.ask(self.b, self.a, UNIT)["notes"]))
        seen = self.ask(self.a, self.b, UNIT)["seen"]
        self.b.update(standardQuantity=20, standardUnit="milliliter")  # someone fills it in, another size
        self.refused("different now", gone=self.a, kept=self.b, kind=UNIT, seen=seen)
        self.look()
        self.assertEqual(merge.load(self.data)["pairs"], [])

    def test_T_is_no_alias_when_t_is_a_teaspoon(self):
        self.fake.add_unit("teaspoon", abbreviation="t")
        self.units(a=("T",))
        ask = self.ask(self.a, self.b, UNIT)
        self.assertEqual((ask["add"], ask["not_added"]), ([], ["T"]))
        self.assertFalse(self.merge(self.a, self.b, UNIT)["bad"])
        self.assertEqual(self.b["aliases"], [])

    def test_a_lost_abbreviation_of_one_letter_is_said(self):
        self.units(a=("tsp", None, "t"), b=("teaspoon", None, "tsp"))
        ask = self.ask(self.a, self.b, UNIT)
        self.assertEqual((ask["add"], [n for n in ask["notes"] if "“t” of “tsp” goes away" in n and "not added as an alias" in n]), (["tsp"], ask["notes"][:1]))
        self.assertFalse(any("goes away" in n for n in self.ask(self.b, self.a, UNIT)["notes"]))  # that one has no short one of a single letter
        self.b["abbreviation"] = "t"
        self.look()
        self.assertFalse(any("goes away" in n for n in self.ask(self.a, self.b, UNIT)["notes"]))
        self.b["abbreviation"] = "T"
        self.look()
        self.assertTrue(any("“t” of “tsp” goes away" in n for n in self.ask(self.a, self.b, UNIT)["notes"]))

    def test_a_food_and_a_unit_do_not_mix(self):
        self.units()
        clove = self.fake.add_food("tbsp")
        self.look()
        self.assertEqual({p["kind"] for p in merge.load(self.data)["pairs"]}, {UNIT})
        self.refused("different now", gone=clove, kept=self.b, kind=FOOD, seen="x")
        self.refused("different now", gone=self.a, kept=self.b, kind=FOOD, seen="x")
        self.refused("different now", gone=self.a, kept=self.b, kind="tag", seen="x")


class RefusedTests(MergeCase):
    def test_dry_run_and_stopped(self):
        self.eggs()
        self.refused("dry run", config=self.make_config(DRY_RUN="true"))
        self.refused("no more", stop=lambda: "Nothing was merged: no more")
        self.assertIn("dry run", merge.dry_or_stopped(self.make_config(DRY_RUN="true")))
        stop_writes(self.data, "a test", NOW)
        self.assertIn("a test", merge.dry_or_stopped(self.config))

    def test_the_dry_run_switched_on_half_way(self):
        self.eggs()
        answers = iter(["", "Nothing was merged: the dry run is on."])
        self.refused("dry run", stop=lambda: next(answers))
        self.assertIsNone(merge.open_record(self.data))

    def test_a_backup_that_opens_is_needed(self):
        self.eggs(backup=False)
        self.refused("no backup")
        self.fake.backup_file = b"no zip"
        mealie_backup.backup_now(self.data, self.client, keep=3, now=lambda: self.now)
        self.refused("no backup")
        self.fake.__dict__.pop("backup_file")
        from tests.fake_mealie import backup_zip
        self.fake.backup_file = backup_zip()
        mealie_backup.backup_now(self.data, self.client, keep=3, now=lambda: self.now, check=False)
        self.refused("no backup")
        self.backup()
        self.now += timedelta(hours=25)
        self.refused("no backup")
        self.now -= timedelta(hours=2)
        kept, self.fake.backups = self.fake.backups, []
        self.refused("no backup")
        self.fake.backups = kept
        self.assertFalse(self.merge()["bad"])

    def test_changed_since_the_page(self):
        self.eggs()
        seen = self.ask()["seen"]

        def back():
            self.fake.foods[:], self.fake.recipes = copy.deepcopy(foods), copy.deepcopy(recipes)
        foods, recipes = copy.deepcopy(self.fake.foods), copy.deepcopy(self.fake.recipes)
        for what, change in {
            "renamed": lambda: self.fake.foods[1].update(name="Eggs"), "kept renamed": lambda: self.fake.foods[0].update(name="ei"),
            "alias": lambda: self.fake.foods[0].update(aliases=[{"name": "ei"}]), "label": lambda: self.fake.foods[1].update(labelId="x"),
            "another recipe uses it": lambda: self.fake.recipes["bread"]["recipeIngredient"].append(self.line(self.old)),
            "a new recipe uses it": lambda: self.recipe("New", self.line(self.old)),
            "a recipe does not use it any more": lambda: self.fake.recipes["cake"]["recipeIngredient"].pop(),
            "a recipe is gone": lambda: self.fake.recipes.pop("cake"), "a recipe has another name": lambda: self.fake.recipes["cake"].update(name="Pie"),
            "another uses the kept one": lambda: self.fake.recipes["bread"]["recipeIngredient"].append(self.line(self.egg)),
            "an amount in a recipe that uses it": lambda: self.fake.recipes["cake"]["recipeIngredient"][1].update(quantity=3),
            "a step in a recipe that uses it": lambda: self.fake.recipes["cake"]["recipeInstructions"][0].update(text="Mix nothing"),
            "a recipe that uses it was locked": lambda: self.fake.recipes["cake"]["settings"].update(locked=True),
            "on hand": lambda: self.fake.foods[1].update(householdsWithIngredientFood=["home"]),
        }.items():
            with self.subTest(what):
                change()
                self.refused("different now", seen=seen)
                back()
        for name in ("egg", "eggs"):
            self.fake.foods[:] = [f for f in self.fake.foods if f["name"] != name]
            self.refused("not in Mealie any more", seen=seen)
            back()
        for wrong in ("", "x", "0" * 24):
            with self.assertRaises(merge.MergeRefused):
                merge.merge(self.config, self.client, Job("x"), FOOD, self.old["id"], self.egg["id"], wrong, lambda: NOW, lambda: "")
        self.assertEqual(self.asked(), 0)

    def test_the_mark_of_one_direction_is_not_for_the_other(self):
        self.eggs()
        self.refused("different now", gone=self.egg, kept=self.old, seen=self.ask()["seen"])

    def test_leave_alone_and_substitutes(self):
        self.eggs()
        self.cake["tags"] = [self.fake.add_tag("Hands off")]
        seen = self.ask()["seen"]
        self.refused("leave it alone", seen=seen)
        self.look()
        self.assertIn("leave it alone", self.ask()["refused"])
        self.cake["tags"] = []
        self.bread["recipeIngredient"][0]["substitutions"] = [{"food": {"id": self.old["id"]}}]
        self.refused("as a substitute", seen=seen)
        self.look()
        self.assertIn("as a substitute", self.ask()["refused"])

    def test_locked_recipes_are_said(self):
        self.eggs()
        self.cake["settings"]["locked"] = True
        self.look()
        self.assertTrue(any("1 recipe is locked" in n for n in self.ask()["notes"]))
        self.assertFalse(self.merge()["bad"])

    def test_edited_while_the_aliases_are_saved(self):
        for what, change, words in (("edited", lambda: self.cake.update(updatedAt=self.fake.now()), "edited"), ("deleted", lambda: self.fake.recipes.pop("cake"), "deleted"),
                                    ("new use", lambda: self.recipe("New", self.line(self.old)), "edited"),
                                    ("food gone", lambda: self.fake.foods.remove(self.old), "different"), ("renamed", lambda: self.old.update(name="Ei"), "different"),
                                    ("a new alias on the one that goes", lambda: self.old.update(aliases=[{"name": "ei"}]), "different"),
                                    ("another food merged away by someone", lambda: self.fake.foods.remove(self.flour), "different")):
            with self.subTest(what):
                self.fake.foods.clear(), self.fake.units.clear(), self.fake.recipes.clear()
                self.now += timedelta(minutes=1)
                self.eggs()
                self.fake.put_does = lambda item, change=change: change()
                with self.assertRaisesRegex(merge.MergeRefused, words):
                    self.merge()
                self.fake.put_does = None
                self.assertEqual((self.asked(), merge.open_record(self.data)), (0, None))

    def test_another_recipe_edited_meanwhile_is_no_problem(self):
        self.eggs()
        self.fake.put_does = lambda item: self.bread.update(description="new", updatedAt=self.fake.now())
        self.assertFalse(self.merge()["bad"])

    def test_two_at_once(self):
        self.eggs()
        seen, out = self.ask()["seen"], []

        back = self.ask(self.egg, self.old)["seen"]  # someone else keeps the other one

        def press(n):
            a, b, mark = (self.old, self.egg, seen) if n % 2 else (self.egg, self.old, back)
            try:
                out.append(merge.merge(self.config, MealieClient(self.fake.url, TOKEN), Job("x"), FOOD, a["id"], b["id"], mark, lambda: NOW, lambda: ""))
            except merge.MergeRefused as exc:
                out.append(str(exc))
        threads = [threading.Thread(target=press, args=(n,)) for n in range(4)]
        [t.start() for t in threads], [t.join() for t in threads]
        self.assertEqual((sum(isinstance(x, dict) for x in out), len(out), self.asked()), (1, 4, 1))

    def test_busy_with_a_recipe(self):
        self.eggs()
        with write_lock(self.data), mock.patch.object(merge, "LOCK_WAIT", 0):
            self.refused("busy")

    def test_another_mealie(self):
        self.eggs()
        self.fake.user["groupId"] = "another"
        with self.assertRaises(merge.MergeRefused):
            self.merge()
        with self.assertRaises(merge.MergeRefused):
            self.look()
        self.assertEqual(self.asked(), 0)

    def test_errors_before_the_merge(self):
        """At each request that reads or saves, every kind of error: never a merge."""
        self.eggs()
        for path in ("/api/users/self", "/api/recipes", f"/api/recipes/{self.cake['id']}", "/api/foods", "/api/admin/backups"):
            for fault in (401, 403, 409, 500, "drop", ("body", b"no json"), ("body", b"{}"), ("redirect", "http://127.0.0.1:1/")):
                with self.subTest(path=path, fault=fault):
                    self.fake.fail_next("GET", path, fault, times=2)
                    with self.assertRaises((merge.MergeRefused, HttpError)):
                        self.merge()
                    self.fake.faults.clear()
                    self.assertEqual((self.asked(), merge.open_record(self.data)), (0, None))
                    self.assertEqual(self.egg["aliases"], [])

    def test_errors_while_saving_the_aliases(self):
        self.eggs()
        for fault in (400, 401, 403, 404, 409, 422, 500, 502, "drop", ("body", b"no json"), ("body", b'{"id": 1}')):
            with self.subTest(fault=fault):
                self.fake.fail_next("PUT", f"/api/foods/{self.egg['id']}", fault)
                self.refused("other names could not be added")
        self.assertIsNone(merge.open_record(self.data))
        self.fake.fail_next("PUT", f"/api/foods/{self.egg['id']}", "lost")
        self.refused("gave no clear answer when the other names were added to “egg” (network). “egg” has these other names now: eggs.")
        self.assertEqual([a["name"] for a in self.egg["aliases"]], ["eggs"])
        self.assertEqual(self.ask()["add"], [])  # and the page knows
        self.assertFalse(self.merge()["bad"])

    def test_aliases_that_are_saved_wrong(self):
        self.eggs()
        self.fake.put_does = lambda item: item.update(aliases=[])
        self.refused("other names could not be added")
        self.fake.put_does = lambda item: item.update(name="something")
        with self.assertRaisesRegex(merge.MergeRefused, "Nothing was merged. Mealie did not save"):
            self.merge()
        self.assertEqual(self.asked(), 0)
        self.assertIsNotNone(merge.open_record(self.data))
        self.assertEqual(len(self.events()), 1)

    def test_a_full_disk(self):
        self.eggs()
        with mock.patch.object(merge, "write_json", side_effect=OSError("full")), self.assertRaises(OSError):
            self.merge()
        self.assertEqual((self.asked(), self.egg["aliases"]), (0, []))


class WrongTests(MergeCase):
    """Mealie does something else than it should, or its answer does not arrive."""

    def problem(self, *words):
        note = self.merge()
        self.assertTrue(note["bad"], note)
        self.assertIn("did not go as it should", note["text"])
        text = json.dumps(note["lines"], ensure_ascii=False)
        for w in words:
            self.assertIn(w, text)
        self.assertIn("did not go as it should", self.events()[0]["title"])
        self.assertIn("can't be undone", self.events()[0]["lines"][-1])
        self.assertEqual(merge.open_record(self.data)[1]["status"], merge.PROBLEM)
        return note

    def after_that(self):
        """No other merges until someone has looked."""
        a, b = self.fake.add_food("leek"), self.fake.add_food("leeks")
        self.look()
        self.refused("an earlier merge has to be looked at", gone=a, kept=b)
        self.assertIn("merge again", merge.looked(self.data))
        self.assertFalse(self.merge(a, b)["bad"])

    def broken(self, change):
        def does(first, second):
            self.fake.really_merge(first, second)
            change()
        self.fake.merge_does = does

    def test_a_yes_without_doing_it(self):
        self.eggs()
        self.fake.merge_does = lambda a, b: None
        self.problem("nothing changed")
        self.fake.merge_does = None
        self.after_that()

    def test_everything_else_that_changes_is_seen(self):
        for what, change, words in (
            ("line lost", lambda: self.cake["recipeIngredient"].pop(), "ingredient count 1, sent 2"),
            ("line added", lambda: self.cake["recipeIngredient"].append(self.line(note="x")), "ingredient count 3"),
            ("amount", lambda: self.cake["recipeIngredient"][1].update(quantity=3), "ingredient 2: quantity"),
            ("other amount", lambda: self.cake["recipeIngredient"][0].update(quantity=2.4), "ingredient 1: quantity"),
            ("unit", lambda: self.cake["recipeIngredient"][0].update(unit=None), "ingredient 1: unit"),
            ("note", lambda: self.cake["recipeIngredient"][1].update(note=""), "ingredient 2: note"),
            ("original text", lambda: self.cake["recipeIngredient"][1].update(originalText=None), "originalText"),
            ("order", lambda: self.cake["recipeIngredient"].reverse(), "ingredient 1"),
            ("substitutions", lambda: self.cake["recipeIngredient"][0].update(substitutions=[{"substituteFoodId": self.egg["id"], "note": ""}]), "ingredient 1: substitutions"),
            ("other food", lambda: self.cake["recipeIngredient"][0].update(food=None), "ingredient 1: food"),
            ("no food", lambda: self.cake["recipeIngredient"][1].update(food=None), "ingredient 2: food"),
            ("link", lambda: self.cake["recipeInstructions"][0].update(ingredientReferences=[]), "step 1: ingredientReferences"),
            ("step", lambda: self.cake["recipeInstructions"].pop(), "step count"), ("text", lambda: self.cake["recipeInstructions"][1].update(text="x"), "step 2: text"),
            ("servings", lambda: self.cake.update(recipeServings=8), "recipeServings"), ("extras", lambda: self.cake.update(extras={"a": "b"}), "extras"),
            ("recipe gone", lambda: self.fake.recipes.pop("cake"), "Cake: the recipe is not in Mealie any more"),
            ("another recipe gone", lambda: self.fake.recipes.pop("bread"), "Bread: the recipe is not in Mealie any more"),
            ("another recipe", lambda: self.bread["recipeIngredient"][0].update(quantity=1), "Bread, which did not use"),
            ("one with the kept food", lambda: self.fake.recipes["omelet"]["recipeIngredient"][0].update(quantity=1), "Omelet, which did not use"),
            ("another food gone", lambda: self.fake.foods.remove(self.flour), "1 other food disappeared"),
            ("another food renamed", lambda: self.flour.update(name="rice flour"), "The food “flour” is called “rice flour” now."),
            ("aliases of another food", lambda: self.flour.update(aliases=[{"name": "x"}]), "The food “flour” is not as it was."),
            ("a unit gone", lambda: self.fake.units.remove(self.cup), "1 other unit disappeared: cup."),
            ("a unit renamed", lambda: self.cup.update(name="mug"), "The unit “cup” is called “mug” now."),
            ("rating", lambda: self.cake.update(rating=1), "Cake: rating differs"), ("photo", lambda: self.cake.update(image="zz"), "Cake: image differs"),
            ("rating of another recipe", lambda: self.bread.update(rating=1), "Bread, which did not use “eggs”: rating differs"),
            ("the kept one gone", lambda: self.fake.foods.remove(self.egg), "“egg” is not in Mealie any more"),
            ("the kept one renamed", lambda: self.egg.update(name="x"), "“egg” is not as it was"),
            ("aliases lost", lambda: self.egg.update(aliases=[]), "“egg” is not as it was"),
        ):
            with self.subTest(what):
                self.fake.foods.clear(), self.fake.units.clear(), self.fake.recipes.clear()
                self.now += timedelta(minutes=1)
                self.eggs()
                self.broken(change)
                self.problem(words)
                self.fake.merge_does = None
                merge.looked(self.data)

    def test_a_substitute_that_changes_is_seen(self):
        self.eggs()
        self.cake["recipeIngredient"][0]["substitutions"] = [{"substituteFoodId": self.flour["id"], "note": "rye"}]
        self.broken(lambda: self.cake["recipeIngredient"][0]["substitutions"][0].update(note=""))
        self.problem("ingredient 1: substitutions differ")

    def test_half_a_merge(self):
        self.eggs()
        self.recipe("Pie", self.line(self.old))
        self.look()

        def half(first, second):
            self.cake["recipeIngredient"][1]["food"] = copy.deepcopy(second)
        self.fake.merge_does = half
        self.problem("Cake: ingredient 2: food differs")
        self.fake.merge_does = None
        self.after_that()

    def test_a_clear_no(self):
        self.eggs()
        for status in (400, 401, 403, 404, 409, 422, 500):
            with self.subTest(status):
                self.fake.fail_next("PUT", "/api/foods/merge", status)
                note = self.merge()
                self.assertTrue(note["bad"])
                self.assertIn("Nothing was merged: Mealie did not do it", note["text"])
                self.assertIsNone(merge.open_record(self.data))
        self.assertIn("Did not merge", self.events()[0]["title"])
        self.assertEqual(self.fake.merges, [])
        self.assertFalse(self.merge()["bad"])

    def test_a_lost_answer_after_it_was_done(self):
        for fault in ("lost",):
            self.eggs()
            self.fake.fail_next("PUT", "/api/foods/merge", fault)
            self.assertFalse(self.merge()["bad"])
            self.assertEqual(self.asked(), 1)

    def test_done_but_the_answer_is_an_error(self):
        for status in (500, 502, 504, 404):
            with self.subTest(status):
                self.fake.foods.clear(), self.fake.units.clear(), self.fake.recipes.clear()
                self.now += timedelta(minutes=1)
                self.eggs()
                real, asked = self.fake._merge, self.asked()
                self.fake._merge = lambda *a: (real(*a), (status, {}))[1]
                self.assertFalse(self.merge()["bad"])
                self.fake._merge = real
                self.assertEqual(self.asked(), asked + 1)

    def test_it_comes_late(self):
        self.eggs()
        self.fake.fail_next("PUT", "/api/foods/merge", "drop")
        self.wait.side_effect = lambda s: s == 5 and self.fake.really_merge(self.old, self.egg)
        self.assertFalse(self.merge()["bad"])
        self.assertEqual(self.asked(), 1)

    def test_it_comes_while_companion_reads(self):
        """The list of foods was read before Mealie was ready, the recipes after it: that is no problem, only too early."""
        self.eggs()
        self.fake.fail_next("PUT", "/api/foods/merge", "drop")
        real, reads = self.client.list_foods, []

        def list_foods():
            out = real()
            if self.asked() and not reads:
                reads.append(1)
                self.fake.really_merge(self.old, self.egg)
            return out
        with mock.patch.object(self.client, "list_foods", list_foods):
            note = self.merge()
        self.assertFalse(note["bad"], note)
        self.assertEqual((len(reads), self.asked()), (1, 1))

    def test_a_wrong_merge_without_an_answer(self):
        self.eggs()
        self.broken(lambda: self.cake["recipeIngredient"][1].update(quantity=3))
        self.fake.fail_next("PUT", "/api/foods/merge", "lost")
        self.problem("ingredient 2: quantity")

    def test_the_disk_is_full_right_after_the_merge(self):
        """It is done, and Companion can't write that down. Then it says it does not know, and finds out later."""
        self.eggs()
        real = self.client.merge_items

        def ask(*a):
            real(*a)
            full.start()
        full = mock.patch.object(merge, "write_json", side_effect=OSError("full"))
        with mock.patch.object(self.client, "merge_items", ask), self.assertRaises(OSError):
            self.merge()
        full.stop()
        self.refused_again()
        note = merge.settle(self.config, self.client, lambda: self.now)
        self.assertIn("is merged into", note["text"])
        self.assertFalse(note["bad"])  # everything could still be compared
        self.assertEqual(self.asked(), 1)

    def refused_again(self):
        with self.assertRaisesRegex(merge.MergeRefused, "an earlier merge"):
            self.merge()

    def test_cut_off_before_asking_and_then_someone_deleted_it(self):
        """No recipe used it, so nothing but Companion's own note tells that this was no merge."""
        self.eggs()
        self.fake.recipes.pop("cake")
        self.look()
        with mock.patch.object(self.client, "update_item", side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt):
            self.merge()
        self.fake.foods.remove(self.old)
        note = merge.settle(self.config, self.client, lambda: self.now)
        self.assertTrue(note["bad"])
        self.assertIn("had not asked Mealie to merge yet", json.dumps(note["lines"]))
        self.assertEqual(self.asked(), 0)

    def test_no_answer_and_nothing_there(self):
        self.eggs()
        self.fake.fail_next("PUT", "/api/foods/merge", 504)
        note = self.merge()
        self.assertIn("can't tell yet", note["text"])
        self.refused("an earlier merge")
        with self.assertRaises(merge.MergeRefused):
            merge.looked(self.data)
        settle = lambda: merge.settle(self.config, self.client, lambda: self.now)  # noqa: E731
        self.assertIn("can't tell yet", settle()["text"])
        self.now += timedelta(minutes=11)
        self.assertIn("Nothing was merged", settle()["text"])
        self.assertEqual((self.asked(), merge.open_record(self.data)), (1, None))
        self.assertIn("nothing to look up", settle()["text"])
        self.assertFalse(self.merge()["bad"])

    def test_no_answer_and_then_it_is_there(self):
        self.eggs()
        self.fake.fail_next("PUT", "/api/foods/merge", 504)
        self.merge()
        self.fake.really_merge(self.old, self.egg)
        note = merge.settle(self.config, self.client, lambda: self.now)
        self.assertIn("“eggs” is merged into “egg”", note["text"])
        self.assertIn("Merged the food", self.events()[0]["title"])
        self.assertEqual(self.asked(), 1)

    def test_mealie_is_away_right_after(self):
        self.eggs()

        def gone(first, second):
            self.fake.really_merge(first, second)
            self.fake.fail_next("GET", "/api/", 500, times=2)
        self.fake.merge_does = gone
        self.assertIn("can't tell yet", self.merge()["text"])
        self.assertFalse(merge.settle(self.config, self.client, lambda: self.now)["bad"])

    def test_a_restart_in_the_middle(self):
        class Power(BaseException):
            pass

        for done in (False, True):
            for when in ("before the aliases", "after the aliases", "at the merge"):
                with self.subTest(when=when, done=done):
                    self.fake.foods.clear(), self.fake.units.clear(), self.fake.recipes.clear()
                    self.now += timedelta(minutes=1)
                    self.eggs()
                    real_update, real_merge, asked = self.client.update_item, self.client.merge_items, self.asked()

                    def update(*a):
                        if when == "after the aliases":
                            real_update(*a)
                        raise Power()

                    def ask(*a):
                        if done:
                            real_merge(*a)
                        raise Power()
                    with mock.patch.object(self.client, "merge_items", ask), self.assertRaises(Power):
                        with mock.patch.object(self.client, "update_item", real_update if when == "at the merge" else update):
                            self.merge()
                    self.refused("an earlier merge") if not done or when != "at the merge" else None
                    self.now += timedelta(minutes=11)
                    note = merge.settle(self.config, self.client, lambda: self.now)
                    merged = done and when == "at the merge"
                    self.assertIn("is merged into" if merged else "Nothing was merged", note["text"])
                    self.assertEqual(self.asked(), asked + merged)
                    self.assertIsNone(merge.open_record(self.data))

    def test_damaged_notes_stop_other_merges(self):
        self.eggs()
        self.fake.fail_next("PUT", "/api/foods/merge", 504)
        self.merge()
        path = merge.open_record(self.data)[0]
        path.write_text("{")
        self.refused("an earlier merge")
        merge.looked(self.data)
        self.assertIsNone(merge.open_record(self.data))

    def test_the_copies_are_damaged(self):
        self.eggs()
        self.fake.fail_next("PUT", "/api/foods/merge", 504)
        self.merge()
        (merge.open_record(self.data)[0].parent / "before.json").write_text("[")
        self.assertIn("can't compare", merge.settle(self.config, self.client, lambda: self.now)["text"])
        self.assertEqual(merge.open_record(self.data)[1]["status"], merge.PROBLEM)

    def test_refused_because_someone_deleted_it(self):
        self.eggs()
        self.fake.recipes.pop("cake")
        self.look()
        real = self.fake._merge

        def gone(kind, body):
            self.fake.foods.remove(self.old)
            return 404, {}
        self.fake._merge = gone
        self.problem("Mealie refused")
        self.fake._merge = real

    def test_a_long_list_of_recipes_in_the_history(self):
        self.eggs()
        for n in range(300):
            self.recipe(f"A cake with quite a long name number {n}", self.line(self.old))
        with mock.patch("companion.merge.time.sleep"):
            self.look()
        self.assertFalse(self.merge()["bad"])
        event = self.events()[0]
        self.assertLessEqual(len(event["lines"]), 40)
        self.assertIn("301 recipes changed", event["lines"][0])


class Power(BaseException):
    """The process is killed."""


class StoppedAfterTheNamesTests(MergeCase):
    """The kept one has the other names already, and then it stops: that is told, on the page and in the history."""

    def world(self):
        self.fake.foods.clear(), self.fake.units.clear(), self.fake.recipes.clear(), self.fake.faults.clear()
        self.now += timedelta(minutes=1)
        self.eggs()
        self.old["aliases"] = [{"name": "hen egg"}]
        self.look()

    def stopped(self, change, *words, **kw):
        self.world()
        events = len(self.events())
        self.fake.put_does = lambda item: self.at(1, change)  # right after that answer
        text = self.refused_with_names(**kw)
        self.fake.put_does = None
        self.fake.faults.clear()
        self.assertEqual(len(self.events()), events + 1)
        event = self.events()[0]
        self.assertEqual(event["title"], "Did not merge “eggs” into “egg”")
        for w in words:
            self.assertIn(w, text)
            self.assertIn(w, " ".join(event["lines"]))
        self.assertIsNone(merge.open_record(self.data))

    def refused_with_names(self, **kw):
        asked = self.asked()
        with self.assertRaises(merge.MergeRefused) as caught:
            self.merge(**kw)
        self.assertEqual(self.asked(), asked)
        self.assertIn("Nothing was merged", str(caught.exception))
        return str(caught.exception)

    def test_told(self):
        has = "“egg” has these other names now: eggs, hen egg."
        for what, change, words in (
            ("recipe edited", lambda: self.cake.update(updatedAt=self.fake.now()), (has, "edited")),
            ("recipe added", lambda: self.recipe("New", self.line(self.old)), (has,)),
            ("recipe deleted", lambda: self.fake.recipes.pop("cake"), (has, "deleted")),
            ("the first renamed", lambda: self.old.update(name="Ei"), (has,)), ("the first gone", lambda: self.fake.foods.remove(self.old), (has,)),
            ("the kept one renamed", lambda: self.egg.update(name="egg (hen)"), ("“egg (hen)” has these other names now: eggs, hen egg. It was called “egg” before.",)),
            ("the kept one gone", lambda: self.fake.foods.remove(self.egg), ("“egg” is not in Mealie any more. It had just got these other names: eggs, hen egg.",)),
            ("one of them taken off", lambda: self.egg.update(aliases=[{"name": "eggs"}]), ("“egg” has these other names now: eggs.",)),
            *((f"error {fault}", lambda fault=fault: self.fake.fail_next("GET", "/api/recipes", fault, times=2), (has, "could not be read"))
              for fault in (401, 404, 409, 422, 500, "drop", ("body", b"nonsense<"))),
            ("Mealie away", lambda: self.fake.fail_next("GET", "/api/", 500, times=9), ("“egg” got these other names before that: eggs, hen egg. Mealie gives no answer now",)),
        ):
            with self.subTest(what):
                self.stopped(change, *words)

    def test_told_when_the_dry_run_is_switched_on(self):
        answers = iter(["", "Nothing was merged: the dry run is on."])
        self.stopped(lambda: None, "“egg” has these other names now: eggs, hen egg.", "dry run", stop=lambda: next(answers))

    def test_told_when_the_save_had_no_clear_answer(self):
        for fault, there, words in (("lost", True, "“egg” has these other names now: eggs, hen egg."), ("drop", False, "“egg” may still get these other names: eggs, hen egg.")):
            with self.subTest(fault):
                self.world()
                self.fake.fail_next("PUT", f"/api/foods/{self.egg['id']}", fault)
                self.assertIn(words, self.refused_with_names())
                self.assertIn(words, " ".join(self.events()[0]["lines"]))
                self.assertEqual(bool(self.egg["aliases"]), there)
        self.world()
        self.fake.fail_next("PUT", f"/api/foods/{self.egg['id']}", "lost")
        real = self.client.update_item

        def update(*a):
            try:
                return real(*a)
            finally:
                self.fake.fail_next("GET", "/api/foods", 500, times=9)
        with mock.patch.object(self.client, "update_item", update):
            self.assertIn("“egg” may have got these other names before that: eggs, hen egg.", self.refused_with_names())
        self.assertIn("may have got these other names", " ".join(self.events()[0]["lines"]))

    def test_nothing_is_told_when_nothing_was_added(self):
        self.world()
        self.fake.fail_next("PUT", f"/api/foods/{self.egg['id']}", 422)
        self.assertNotIn("other names now", self.refused_with_names())
        self.assertEqual(self.events(), [])

    def test_told_when_mealie_saved_it_wrong(self):
        self.world()
        self.fake.put_does = lambda item: item.update(description="odd")
        self.assertIn("“egg” has these other names now: eggs, hen egg.", self.refused_with_names())
        self.assertIn("“egg” has these other names now: eggs, hen egg.", self.events()[0]["lines"])

    def test_told_when_the_merge_went_wrong_or_was_refused(self):
        for status, does in ((409, None), (None, lambda a, b: None)):
            with self.subTest(status):
                self.world()
                self.fake.merge_does = does
                if status:
                    self.fake.fail_next("PUT", "/api/foods/merge", status)
                note = self.merge()
                self.assertIn("“egg” has these other names now: eggs, hen egg.", note["lines"])
                self.assertIn("“egg” has these other names now: eggs, hen egg.", self.events()[0]["lines"])
                self.fake.merge_does = None
                merge.looked(self.data)

    def test_a_cut_off_before_the_merge_says_that_mealie_was_not_asked(self):
        for saved in (False, True):
            with self.subTest(saved=saved):
                self.world()
                real = self.client.update_item

                def update(*a):
                    if saved:
                        real(*a)
                    raise Power()
                with mock.patch.object(self.client, "update_item", update), self.assertRaises(Power):
                    self.merge()
                note = merge.settle(self.config, self.client, lambda: self.now)
                self.assertIn("Companion was stopped before it asked Mealie", note["text"])
                self.assertNotIn("Mealie did not do it", json.dumps([note, self.events()[0]], ensure_ascii=False))
                self.assertEqual("“egg” has these other names now: eggs, hen egg." in note["lines"], saved)

    def test_very_many_names_are_all_told(self):
        self.world()
        self.old["aliases"] = [{"name": f"another name for it number {n}"} for n in range(40)]
        self.look()
        self.fake.put_does = lambda item: self.cake.update(updatedAt=self.fake.now())
        self.refused_with_names()
        said = " ".join(self.events()[0]["lines"])
        self.assertTrue(all(f"another name for it number {n}" in said for n in range(40)))


class LastMomentTests(MergeCase):
    """What a person does in Mealie while Companion is at it."""

    def path(self):
        """The requests of a normal merge."""
        self.eggs()
        start = len(self.fake.requests)
        self.merge()
        return [(r["method"], r["path"]) for r in self.fake.requests[start:]]

    def again(self):
        self.fake.foods.clear(), self.fake.units.clear(), self.fake.recipes.clear()
        self.now += timedelta(minutes=1)
        self.eggs()

    def test_the_recipes_are_the_last_thing_it_looks_at(self):
        """After them only the two foods, in one request."""
        path = self.path()
        last = path.index(("PUT", "/api/foods/merge")) - 2
        self.assertEqual(path[last:last + 2], [("GET", "/api/recipes"), ("GET", "/api/foods")])
        for n in range(1, last + 2):  # a recipe with the first one is added or edited at any request before that
            for what, do in (("added", lambda: self.recipe("Latecomer", self.line(self.old))),
                             ("edited", lambda: self.bread.update(recipeIngredient=[self.line(self.old)], updatedAt=self.fake.now())),
                             ("edited, it used it already", lambda: self.cake.update(description="x", updatedAt=self.fake.now()))):
                with self.subTest(n=n, what=what):
                    self.again()
                    asked = self.asked()
                    self.at(n, do)
                    with self.assertRaises(merge.MergeRefused):
                        self.merge()
                    self.assertEqual(self.asked(), asked)

    def test_a_recipe_edited_while_it_reads_an_edited_one(self):
        """Each look finds something, so it looks again: the last one must find nothing."""
        self.eggs()
        self.fake.put_does = lambda item: self.bread.update(description="new", updatedAt=self.fake.now())
        real = self.client.get_recipe

        def get_recipe(rid):
            out = real(rid)
            if out["description"] == "new" and rid == self.bread["id"] and "latecomer" not in self.fake.recipes:
                self.recipe("Latecomer", self.line(self.old))
            return out
        with mock.patch.object(self.client, "get_recipe", get_recipe), self.assertRaisesRegex(merge.MergeRefused, "edited in Mealie at the same moment"):
            self.merge()
        self.assertEqual(self.asked(), 0)

    def test_recipes_that_are_edited_all_the_time(self):
        self.eggs()
        real = self.client.iter_recipes

        def iter_recipes(**kw):
            self.bread["updatedAt"] = self.fake.now()
            return real(**kw)
        with mock.patch.object(self.client, "iter_recipes", iter_recipes), self.assertRaisesRegex(merge.MergeRefused, "edited in Mealie all the time"):
            self.merge()
        self.assertEqual(self.asked(), 0)

    def test_a_recipe_in_the_very_last_moment_is_named(self):
        last = self.merge_at()
        for names in (("Latecomer",), ("Latecomer", "Second one")):
            self.again()
            self.at(last, lambda names=names: [self.recipe(n, self.line(self.old)) for n in names])
            note = self.merge()
            self.assertTrue(note["bad"])
            self.assertIn("“eggs” is merged into “egg”. 1 recipe changed", note["text"])
            said = f"{len(names)} recipe{'s' if len(names) > 1 else ''} more"
            for text in (note["lines"][0], " ".join(self.events()[0]["lines"])):
                self.assertIn(said, text)
                self.assertIn(", ".join(names), text)
                self.assertIn("There is no copy of how", text)
            self.assertIsNone(merge.open_record(self.data))

    def merge_at(self):
        return self.path().index(("PUT", "/api/foods/merge")) + 1

    def test_a_recipe_that_gets_the_first_one_in_the_very_last_moment(self):
        last = self.merge_at()
        self.again()
        self.at(last, lambda: self.bread["recipeIngredient"].append(self.line(self.old)))
        note = self.merge()
        self.assertIn("did not go as it should", note["text"])
        said = " ".join(note["lines"])
        self.assertIn("Bread, which did not use “eggs”: ingredient count 2, sent 1.", said)
        self.assertIn("1 recipe more has “egg” now", said)

    def test_a_new_name_while_the_recipes_are_read_for_the_last_time(self):
        path = self.path()
        last = max(n for n, x in enumerate(path[:path.index(("PUT", "/api/foods/merge"))]) if x == ("GET", "/api/recipes"))
        self.assertEqual(path[last + 1:last + 3], [("GET", "/api/foods"), ("PUT", "/api/foods/merge")])
        for do in (lambda: self.old.update(name="quail eggs"), lambda: self.egg.update(name="egg white"), lambda: self.fake.foods.remove(self.old)):
            self.again()
            asked = self.asked()
            self.at(last + 1, do)
            with self.assertRaisesRegex(merge.MergeRefused, "different now"):
                self.merge()
            self.assertEqual(self.asked(), asked)
            self.assertIsNone(merge.open_record(self.data))

    def test_a_new_recipe_without_it_is_nothing_to_tell(self):
        last = self.merge_at()
        self.again()
        self.at(last, lambda: self.recipe("New", self.line(self.flour)))
        self.assertFalse(self.merge()["bad"])

    def test_the_kept_one_is_read_again_right_before_its_names_are_saved(self):
        path = self.path()
        put = next(n for n, (method, p) in enumerate(path) if method == "PUT" and p != "/api/foods/merge")
        self.assertEqual(path[put - 1], ("GET", "/api/foods"))
        self.assertEqual(path[put - 2], ("GET", "/api/foods"))
        real = merge.write_json
        for what, do, name in (("renamed", lambda: self.egg.update(name="egg (hen)"), "egg (hen)"), ("described", lambda: self.egg.update(description="From hens"), "egg"),
                               ("an alias", lambda: self.egg.update(aliases=[{"name": "ei"}]), "egg"), ("the other one renamed", lambda: self.old.update(name="Ei"), "egg")):
            with self.subTest(what):
                self.again()
                puts, was = self.fake.count("PUT"), []

                def write(path, data, do=do):  # while the copies are written
                    if path.name == "before.json":
                        do()
                        was.append(copy.deepcopy(self.egg))
                    real(path, data)
                with mock.patch.object(merge, "write_json", write), self.assertRaisesRegex(merge.MergeRefused, "different now"):
                    self.merge()
                self.assertEqual((self.fake.count("PUT"), self.egg, self.egg["name"]), (puts, was[0], name))
                self.assertIsNone(merge.open_record(self.data))


class AfterARestartTests(MergeCase):
    """Mealie merged, and Companion was killed before it could compare."""

    def killed(self, change=lambda: None, asked=True):
        self.fake.foods.clear(), self.fake.units.clear(), self.fake.recipes.clear()
        self.now += timedelta(minutes=1)
        self.eggs(backup=False)
        self.milk, self.pinch = self.fake.add_food("milk", aliases=["cow juice"]), self.fake.add_unit("pinch")
        self.backup()
        self.look()
        real = self.client.merge_items

        def ask(*a):
            if asked:
                real(*a)
            change()
            raise Power()
        with mock.patch.object(self.client, "merge_items", ask), self.assertRaises(Power):
            self.merge()

    def settle(self, minutes=11):
        return merge.settle(self.config, self.client, lambda: self.now + timedelta(minutes=minutes))

    def test_all_well(self):
        self.killed()
        note = self.settle()
        self.assertFalse(note["bad"], note)
        self.assertIn("only the food is different", note["text"])
        record = read_json(merge._records(self.data)[0])
        self.assertEqual((record["status"], "compare" in record), (merge.DONE, False))  # it is read at every save, so it stays small

    def test_what_else_changed_is_seen(self):
        for what, change, words in (
            ("another recipe", lambda: self.bread["recipeIngredient"][0].update(quantity=30), "Bread, which did not use “eggs”: something in it differs."),
            ("its rating", lambda: self.bread.update(rating=1), "Bread, which did not use “eggs”"), ("its photo", lambda: self.bread.update(image="zz"), "Bread, which did not use “eggs”"),
            ("a step", lambda: self.bread["recipeInstructions"][1].update(text="Bake"), "Bread, which did not use “eggs”"),
            ("another recipe gone", lambda: self.fake.recipes.pop("bread"), "Bread: the recipe is not in Mealie any more"),
            ("food gone", lambda: self.fake.foods.remove(self.flour), "1 other food disappeared: flour."), ("food renamed", lambda: self.flour.update(name="rice flour"), "The food “flour” is called “rice flour” now."),
            ("aliases of a food", lambda: self.milk.update(aliases=[]), "The food “milk” is not as it was."), ("unit gone", lambda: self.fake.units.remove(self.pinch), "1 other unit disappeared: pinch."),
        ):
            with self.subTest(what):
                self.killed(change)
                note = self.settle()
                self.assertTrue(note["bad"])
                self.assertIn("did not go as it should", note["text"])
                self.assertIn(words, " ".join(note["lines"]))
                self.assertEqual(merge.open_record(self.data)[1]["status"], merge.PROBLEM)
                merge.looked(self.data)

    def test_what_a_person_edited_since_is_named_and_not_called_fine(self):
        self.killed(lambda: self.bread.update(description="new", updatedAt=self.fake.now()))
        note = self.settle()
        self.assertTrue(note["bad"])
        self.assertIn("not everything could be checked", note["text"])
        self.assertIn("1 recipe that did not use “eggs” was edited since, so Companion can't compare it: Bread.", note["lines"])
        self.assertIn("1 recipe that did not use “eggs” was edited since, so Companion can't compare it: Bread.", self.events()[0]["lines"])
        self.assertIsNone(merge.open_record(self.data))

    def test_a_recipe_that_came_since_is_named(self):
        self.killed(lambda: self.recipe("Latecomer", self.line(self.egg)))
        note = self.settle()
        self.assertTrue(note["bad"])
        self.assertIn("Latecomer", note["lines"][0])

    def test_without_what_is_needed_to_compare_it_says_so(self):
        for bad in (None, 3, {}, {"items": {"food": {}, "unit": {}}}, {"items": {"food": {"x": [1]}, "unit": {}}, "recipes": {}}, {"items": {"food": {}, "unit": {}}, "recipes": {"x": ["a"]}}):
            with self.subTest(bad=bad):
                self.killed()
                path, record = merge.open_record(self.data)
                write_json(path, {**record, "compare": bad})
                note = self.settle()
                self.assertTrue(note["bad"])
                self.assertIn("not everything could be checked", note["text"])
                self.assertIn("could not compare the other recipes, foods and units", " ".join(note["lines"]))
                self.assertIn("could not compare the other recipes, foods and units", " ".join(self.events()[0]["lines"]))

    def test_not_merged_but_something_else_changed(self):
        self.killed(lambda: self.flour.update(name="x"), asked=False)
        self.assertIn("The food “flour” is called “x” now.", self.settle()["lines"])

    def test_the_sum_stands_for_everything_that_is_compared(self):
        """Else a change that is seen right after a merge would be missed after a restart."""
        self.eggs(backup=False)
        was = self.client.get_recipe("cake")
        self.assertEqual(merge._recipe_sum(was), merge._recipe_sum(copy.deepcopy(was)))
        for key in ("quantity", "unit", "food", "note", "title", "originalText", "referenceId", "referencedRecipe", "substitutions"):
            now = copy.deepcopy(was)
            now["recipeIngredient"][0][key] = {"quantity": 9, "unit": None, "food": None, "referencedRecipe": {"id": "r"}, "substitutions": [{"substituteFoodId": "s"}]}.get(key, "other")
            self.assertTrue(merge.differences(was, now), key)
            self.assertNotEqual(merge._recipe_sum(was), merge._recipe_sum(now), key)
        for key, value in (("text", "x"), ("title", "x"), ("summary", "x"), ("durationSeconds", 5), ("ingredientReferences", []), ("noteReferences", [{"referenceId": "n"}])):
            now = copy.deepcopy(was)
            now["recipeInstructions"][0][key] = value
            self.assertTrue(merge.differences(was, now), key)
            self.assertNotEqual(merge._recipe_sum(was), merge._recipe_sum(now), key)
        for key in merge._WHOLE:
            self.assertNotEqual(merge._recipe_sum(was), merge._recipe_sum({**was, key: "other"}), key)
            self.assertTrue(merge.differences(was, {**was, key: "other"}), key)


if __name__ == "__main__":
    unittest.main()
