"""The small lines above the steps of an easy copy (easy_notes.py)."""

import json
import tempfile
import unittest
from pathlib import Path

from companion import easy, easy_notes, easy_sync
from companion.ai import AiClient
from companion.easy_sync import SyncStore
from companion.store import SnapshotStore
from companion.timing import Times
from tests.test_easy import EasyTest, answer, recipe

CAKE = ["Mix the flour and butter.", "Bake at 350°F for 45 minutes."]
KNOWN = Times(20, 65, 65, False)


class WholeRecipeTest(unittest.TestCase):
    def line(self, steps, times=KNOWN, total=None):
        return easy_notes.whole_recipe(recipe(steps, totalTime=total), times)

    def test_the_total_and_the_hands_on_time(self):
        self.assertEqual(self.line(CAKE), "Whole recipe: about 1 hour 5 minutes, hands-on about 20 minutes")
        self.assertEqual(self.line(CAKE, total="1 hour 32 minutes"), "Whole recipe: about 1 hour 30 minutes, hands-on about 20 minutes")
        self.assertEqual(self.line(CAKE, None, "about 1 hour and 30 min"), "Whole recipe: about 1 hour 30 minutes")

    def test_nothing_rather_than_a_guess(self):
        self.assertEqual(self.line(CAKE, None), "")
        for wait in ("Let the dough rise until doubled.", "Refrigerate overnight.", "Bake until golden.", "Cook in the slow cooker."):
            self.assertEqual(self.line([*CAKE, wait]), "", wait)
        self.assertEqual(self.line(CAKE, Times(20, 700, 60, True)), "")
        for total in ("30 minutes", "1 day 2 hours", "1 hour plus chilling", "90", "PT1H30M"):
            self.assertEqual(self.line(CAKE, None, total), "", total)
        self.assertEqual(self.line([*CAKE, "Chill overnight."], KNOWN, "2 hours"), "")  # can't be true

    def test_the_work_in_the_steps_counts_and_is_never_more_than_the_total(self):
        self.assertIn("hands-on about 30 minutes", self.line(["Knead the dough for 30 minutes.", CAKE[1]], Times(10, 80, 80, False)))
        self.assertEqual(self.line(CAKE, Times(90, 90, 90, False), "1 hour"), "Whole recipe: about 1 hour")

    def test_the_line_follows_the_first_step(self):
        old = recipe(CAKE)["recipeInstructions"]
        old[0]["summary"] = "Whole recipe: about 1 hour"
        new = [recipe(["Take out: a bowl."])["recipeInstructions"][0], *[dict(s) for s in old]]
        easy_notes.follow(old, new)
        self.assertEqual([s["summary"] for s in new], ["Whole recipe: about 1 hour", "", ""])
        new = [dict(s) for s in old]
        new[1]["text"] = "Bake at 350°F for 50 minutes."
        easy_notes.follow(old, new)
        self.assertEqual([s["summary"] for s in new], ["", ""])


class CopyTest(EasyTest):
    """A recipe with a version waiting, made with EASY_TIMES."""

    def version(self, notes=("times",), total="1 hour 30 minutes"):
        comp = self.easy_only(easy_for="chosen", easy_sync="ask")
        comp.cycle()
        r = self.fake.add_recipe("Plain Cake", ["1 cup butter", "2 cups flour"], steps=CAKE)
        self.fake.recipes[r["slug"]]["totalTime"] = total
        self.ai.replies.append(answer({1: ["Mix the flour and butter."], 2: ["Bake at 350°F for 45 minutes."]}))
        return comp, easy.suggest(AiClient(self.ai.url, "fake-model"), self.store, comp.client.get_recipe(r["id"]), notes=notes, now=self.clock)

    def test_the_copy_gets_what_the_card_showed_and_the_original_nothing(self):
        comp, saved = self.version()
        line = "Whole recipe: about 1 hour 30 minutes"
        self.assertEqual(easy.card(saved)["new"][0]["summary"], line)
        self.assertIn(f"  ({line})", easy.describe(saved))
        original = comp.client.get_recipe(saved["recipeId"])
        self.apply(comp, original)
        steps = self.the_copy()["recipeInstructions"]
        self.assertEqual([s["summary"] for s in steps], [line] + [""] * (len(steps) - 1))
        self.assertEqual([s["text"] for s in steps], [i["text"] for i in saved["items"]])
        self.assertEqual(comp.client.get_recipe(saved["recipeId"]), original)

    def test_off_and_dry_run(self):
        comp, saved = self.version(notes=())
        self.assertFalse(any("note" in i for i in saved["items"]))
        self.assertEqual(comp.config.easy_notes, ())
        comp, saved = self.version()
        before = len(self.fake.recipes)
        self.apply(comp, comp.client.get_recipe(saved["recipeId"]), dry_run=True)
        self.assertEqual(len(self.fake.recipes), before)

    def test_syncing_does_not_see_the_line(self):
        comp, saved = self.version()
        rid = saved["recipeId"]
        self.apply(comp, comp.client.get_recipe(rid))
        live, queue = self.the_copy(), SyncStore(self.data)

        def look():
            return easy_sync.look(self.store, queue, comp.client.get_recipe(rid), comp.client.get_recipe(live["id"]), ai=None, style="standard",
                                  now=self.clock)
        self.assertEqual(list(look()), [])
        for words in ("Whole recipe: about 9 hours", ""):  # a person changes it, or takes it off
            live["recipeInstructions"][0]["summary"] = words
            live["updatedAt"] = f"2099-01-01T00:00:0{len(words) % 9}+00:00"
            self.assertEqual(list(look()), [])

    def test_a_time_that_changes_takes_the_line_off(self):
        comp, saved = self.version()
        rid, queue = saved["recipeId"], SyncStore(self.data)
        self.apply(comp, comp.client.get_recipe(rid))
        original = next(r for r in self.fake.recipes.values() if r["id"] == rid)
        original["recipeInstructions"][1]["text"] = "Bake at 350°F for 55 minutes."
        original["updatedAt"] = "2099-01-01T00:00:00+00:00"
        [item] = easy_sync.look(self.store, queue, comp.client.get_recipe(rid), comp.client.get_recipe(self.the_copy()["id"]), ai=None,
                                style="standard", now=self.clock)
        easy_sync.approve(comp.client, SnapshotStore(self.data), self.store, queue, item["key"], now=self.clock)
        steps = self.the_copy()["recipeInstructions"]
        self.assertIn("55 minutes", " ".join(s["text"] for s in steps))
        self.assertEqual({s["summary"] for s in steps}, {""})


    def test_a_new_recipe_gets_the_hands_on_time_from_its_tags(self):
        comp = self.companion(cleanup=False, easy=True, easy_for="new", easy_times=True, ai_tags=True)
        comp.cycle()
        r = self.fake.add_recipe("Plain Cake", ["1 cup butter", "2 cups flour"], steps=CAKE)
        time = {"handsOnMinutes": 20, "totalMinutes": 65, "eveningMinutes": 65, "overnight": False}
        self.ai.replies += [json.dumps({"time": time, "categories": [], "tags": [], "newNames": []}),
                            answer({1: ["Mix the flour and butter."], 2: ["Bake at 350°F for 45 minutes."]})]
        comp.cycle()
        self.assertEqual(self.store.get(r["id"])["items"][0]["note"], "Whole recipe: about 1 hour 5 minutes, hands-on about 20 minutes")


class RememberTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.data = Path(folder.name)

    def test_kept_while_only_companion_changes_the_words(self):
        r = recipe(CAKE)
        easy_notes.remember(self.data, r, KNOWN)
        self.assertEqual(easy_notes.known_times(self.data, r), KNOWN)
        other = recipe(["Mix the butter and the flour.", CAKE[1]])
        self.assertIsNone(easy_notes.known_times(self.data, other))  # a person changed the steps
        easy.follow_own_write(self.data, r, other)
        self.assertEqual(easy_notes.known_times(self.data, other), KNOWN)
        longer = recipe([CAKE[0], "Bake at 350°F for 90 minutes."])
        easy.follow_own_write(self.data, other, longer)
        self.assertIsNone(easy_notes.known_times(self.data, longer))

    def test_a_damaged_file_is_nothing_known(self):
        (self.data / "recipe-times").mkdir()
        for text in ("{", '{"times": {"total": "x"}}', "[]"):
            (self.data / "recipe-times" / f"{recipe(CAKE)['id']}.json").write_text(text)
            self.assertIsNone(easy_notes.known_times(self.data, recipe(CAKE)))


for name in [n for n in dir(EasyTest) if n.startswith("test")]:
    setattr(CopyTest, name, None)  # they run in test_easy.py
del EasyTest

if __name__ == "__main__":
    unittest.main()
