"""What waits for a recipe that was deleted in Mealie goes off the Waiting list, and nothing else does."""

import dataclasses
import tempfile
import unittest
from pathlib import Path

from companion.cleanup_feature import SuggestionStore
from companion.config import Config
from companion.easy import EasyStore
from companion.gone import PER_CYCLE
from companion.loop import Companion
from companion.mealie import MealieClient
from companion.step_names import NameSuggestionStore
from companion.titles import TitleStore
from companion.tagging import TagSuggestionStore
from companion.waiting import TagQueue, list_waiting
from tests.fake_mealie import TOKEN, FakeMealie
from tests.test_loop import Clock, Recorder


class GoneTest(unittest.TestCase):
    def setUp(self):
        self.fake = FakeMealie().start()
        self.addCleanup(self.fake.stop)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.data, self.clock = Path(tmp.name), Clock()
        self.config = Config(dry_run=True, mealie_url=self.fake.url, token=TOKEN, data_dir=self.data, settle_seconds=0)
        self.comp = Companion(self.config, self.client(), notifier=Recorder(), now=self.clock)
        self.steps, self.tags, self.queue = SuggestionStore(self.data), TagSuggestionStore(self.data), TagQueue(self.data)
        self.names, self.titles = NameSuggestionStore(self.data), TitleStore(self.data)
        self.easy = EasyStore(self.data)

    def client(self):
        return MealieClient(self.fake.url, TOKEN, timeout=2, retries=0, sleep=lambda s: None)

    def waits(self, name="Pancakes"):
        """A recipe with steps, tags and a new name waiting."""
        r = self.fake.add_recipe(name, ["1 cup flour"], steps=["Mix."])
        base = {"recipeId": r["id"], "slug": r["slug"], "name": name, "createdAt": "2026-12-13T12:00:00+00:00"}
        self.steps.save({**base, "oldSteps": [], "newSteps": []})
        self.names.save({**base, "names": {"1": "Mix"}, "sections": {}})
        self.titles.save({**base, "newName": "Cakes"})
        self.tags.save({**base, "tags": ["Easy"], "categories": []})
        self.queue.want_name("Brunch", kind="tag", recipe_id=r["id"], recipe_name=name)
        return r

    def delete(self, recipe):
        self.fake.recipes = {k: r for k, r in self.fake.recipes.items() if r["id"] != recipe["id"]}

    def cycle(self, seconds=0):
        self.clock.advance(seconds)
        return self.comp.cycle()

    def test_goes_after_mealie_said_it_twice(self):
        self.delete(self.waits())
        self.cycle()
        self.assertEqual(len(list_waiting(self.data)), 5)
        self.cycle(300)  # too soon to be sure
        self.assertEqual(len(list_waiting(self.data)), 5)
        self.cycle(301)
        self.assertEqual(list_waiting(self.data), [])
        for store in (self.steps, self.names, self.titles, self.tags):
            self.assertEqual(len(list((store.root / "log").glob("*-recipe-deleted.json"))), 1)

    def test_ideas_made_only_from_mealies_stand_in_go_after_a_start(self):
        ids = {}
        for name, old in {"Soup": ["Could not detect instructions"], "Stew": [" could NOT detect  instructions. ", ""],
                          "Pie": ["Could not detect instructions", "Bake the pie."], "Cake": ["Mix."], "Tart": []}.items():
            r = self.fake.add_recipe(name, ["1 cup flour"], steps=old or ["Mix."])
            ids[r["id"]] = name
            texts = [{"title": "", "summary": "", "text": t} for t in old]
            base = {"recipeId": r["id"], "slug": r["slug"], "name": name, "createdAt": "2026-12-13T12:00:00+00:00", "oldSteps": texts}
            self.steps.save({**base, "newSteps": []})
            self.names.save({**base, "names": {"1": "Detect instructions"}, "sections": {}})
            self.easy.save({**base, "basis": {}, "items": []})
            self.titles.save({**base, "newName": "Short"})
        kept = self.fake.add_recipe("Named", ["1 cup flour"], steps=["Mix."])  # someone gave the step a name, or a section title
        self.names.save({"recipeId": kept["id"], "slug": kept["slug"], "name": "Named", "names": {"1": "Boil"}, "sections": {},
                         "oldSteps": [{"title": "Pasta", "summary": "", "text": "Could not detect instructions"}]})
        self.easy.save({**self.easy.waiting()[0], "oldSteps": "damaged"})
        damaged = ids[self.easy.waiting()[0]["recipeId"]]
        self.cycle()
        left = {"Pie", "Cake", "Tart"}
        self.assertEqual({s["name"] for s in self.steps.waiting()}, left)
        self.assertEqual({s["name"] for s in self.names.waiting()}, left | {"Named"})
        self.assertEqual({s["name"] for s in self.easy.waiting()}, left | {damaged})
        self.assertEqual({s["name"] for s in self.titles.waiting()}, set(ids.values()))  # a title is made from the name
        self.assertEqual(len(list((self.names.root / "log").glob("*-no-steps.json"))), 2)
        soup = next(i for i, n in ids.items() if n == "Soup")
        self.assertFalse(self.names.was_rejected(soup, ["Could not detect instructions"]))
        self.assertEqual(self.fake.count("PATCH"), 0)

    def test_a_recipe_that_is_there_stays_and_is_asked_once_an_hour(self):
        r = self.waits()
        path = f"/api/recipes/{r['id']}"
        self.cycle()
        first = self.fake.count("GET", path)
        self.assertGreaterEqual(first, 1)
        self.cycle(700)
        self.assertEqual(self.fake.count("GET", path), first)
        self.cycle(3600)
        self.assertEqual(self.fake.count("GET", path), first + 1)
        self.assertEqual(len(list_waiting(self.data)), 5)

    def test_no_answer_or_an_error_never_counts(self):
        r = self.waits()
        for action in (500, 503, 403, 401, "drop"):
            with self.subTest(action):
                self.comp.gone.reset()
                for _ in range(3):
                    self.fake.fail_next("GET", f"/api/recipes/{r['id']}", action)
                    self.cycle(4000)
                self.fake.faults.clear()
                self.assertEqual(len(list_waiting(self.data)), 5)

    def test_gone_once_and_then_back(self):
        r = self.waits()
        path = f"/api/recipes/{r['id']}"
        self.fake.fail_next("GET", path, 404)
        self.cycle()
        self.cycle(700)  # it is there: the count starts again
        self.fake.fail_next("GET", path, 404)
        self.cycle(3700)
        self.assertEqual(len(list_waiting(self.data)), 5)

    def test_a_name_that_another_recipe_wants_stays(self):
        gone, stays = self.waits("Old Pancakes"), self.waits("Waffles")
        self.delete(gone)
        self.cycle()
        self.cycle(700)
        self.assertEqual({i.recipes for i in list_waiting(self.data)}, {("Waffles",)})
        self.assertEqual(self.queue.new_names()["brunch"]["wantedBy"], {stays["id"]: "Waffles"})

    def test_a_long_list_in_parts(self):
        for n in range(PER_CYCLE + 3):
            self.delete(self.waits(f"Test {n}"))
        for _ in range(5):
            self.cycle(700)
        self.assertEqual(list_waiting(self.data), [])

    def test_another_mealie_starts_the_count_again(self):
        self.delete(self.waits())
        self.cycle()
        self.clock.advance(700)
        self.comp._make_client = lambda c: self.client()
        self.comp._use(dataclasses.replace(self.config, token="another"), None)
        self.comp.cycle()
        self.assertEqual(len(list_waiting(self.data)), 5)


if __name__ == "__main__":
    unittest.main()
