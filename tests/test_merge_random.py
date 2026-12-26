"""Random foods, recipes, merges and faults. After each step: nothing is lost, only what was asked was merged, and the truth is told.

MERGE_SEED=123 runs one again; MERGE_SECONDS=60 for a long run (the normal one is short)."""

import copy
import os
import random
import time
import unittest

from companion import merge
from companion.httpclient import HttpError
from companion.same_names import FOOD, UNIT
from tests.test_merge import MergeCase

WORDS = ["egg", "tomato", "olive oil", "bay leaf", "cherry", "crème fraîche", "yogurt", "all-purpose flour", "butter", "peanut butter", "salt"]
FORMS = [str, str.upper, str.title, lambda n: n + "s", lambda n: n.replace("-", " ").replace("è", "e").replace("î", "i") + " "]
UNITS = [("tbsp", "tablespoon", "T"), ("cup", "cups", "Cup"), ("g", "gram", "grams")]
FAULTS = [400, 401, 403, 404, 409, 422, 500, 502, 504, "drop", "lost", ("body", b"no json"), ("body", b"{}")]


class RandomTests(MergeCase):
    def world(self, r):
        self.fake.foods.clear(), self.fake.units.clear(), self.fake.recipes.clear(), self.fake.faults.clear(), self.fake.merges.clear()
        for word in r.sample(WORDS, 4):
            for name in {f(word) for f in r.sample(FORMS, r.randint(1, 3))}:
                self.fake.add_food(name, aliases=r.sample(["one", "two", word.upper()], r.randint(0, 2)))
        for names in UNITS:
            for name in r.sample(names, r.randint(1, 3)):
                self.fake.add_unit(name, standard=r.choice([None, None, (15, "milliliter")]))
        for n in range(r.randint(1, 9)):
            self.recipe(f"Recipe {n}", *(self.line(r.choice([None, *self.fake.foods]), r.choice([None, *self.fake.units]), r.choice([0, 0.333, 1, 2.5, 100]), r.choice(["", "cut", "½ cold"]))
                                         for _ in range(r.randint(0, 6))), locked=r.random() < 0.2)

    def expected(self, before, kind, gone, kept):
        out = copy.deepcopy(before)
        for recipe in out.values():
            for line in recipe["recipeIngredient"]:
                if line[kind] == gone:
                    line[kind] = kept
        return out

    def step(self, r):
        """One merge with something that may go wrong. Returns what happened."""
        data = merge.load(self.data)
        rows = [(g["kind"], row) for g in merge.groups(self.data, data) for row in g["rows"]] if data else []
        if not rows:
            return "none"
        kind, row = r.choice(rows)
        gone, kept = (row["from"], row["to"]) if r.random() < 0.7 else (row["to"], row["from"])
        ask = merge.question(self.data, kind, gone, kept)
        before, events, done = self.content(), len(self.events()), len(self.fake.merges)
        fault, bad, only_said = r.random(), None, False
        if fault < 0.35:
            method, path = r.choice([("PUT", f"/api/{kind}s/merge"), ("PUT", f"/api/{kind}s/{kept}"), ("GET", "/api/recipes"), ("GET", f"/api/{kind}s"), ("GET", "/api/admin")])
            action = r.choice(FAULTS)
            only_said = action == ("body", b"{}") and path.endswith("/merge")  # a yes from Mealie, and nothing done
            self.fake.fail_next(method, path, action, times=r.randint(1, 3))
        elif fault < 0.45 and before:
            slug = r.choice(list(before))

            def bad(first, second):
                self.fake.really_merge(first, second)
                others = [x for x in self.fake.foods + self.fake.units if x is not second]
                if others and r.random() < 0.3:
                    other = r.choice(others)
                    return other.update(aliases=[*(other.get("aliases") or []), {"name": "odd"}])  # never what it was: that would be no fault
                if r.random() < 0.3:
                    return self.fake.recipes[slug].update(rating=4 if self.fake.recipes[slug].get("rating") == 5 else 5)
                lines = self.fake.recipes[slug]["recipeIngredient"]
                lines.pop() if lines and r.random() < 0.5 else lines.append(self.line(note="odd"))
            self.fake.merge_does = bad
        try:
            note, refused = self.merge({"id": gone}, {"id": kept}, kind, seen=ask["seen"]), ""
        except (merge.MergeRefused, HttpError) as exc:
            note, refused = None, str(exc)
        self.fake.merge_does = None
        self.fake.faults.clear()
        merged = len(self.fake.merges) - done
        self.assertLessEqual(merged, 1)
        if merged:
            self.assertEqual(self.fake.merges[-1][0], kind)
        after, right = self.content(), self.expected(before, kind, gone, kept)
        self.assertEqual(set(after), set(before))  # no recipe is lost
        if refused:
            self.assertEqual((merged, after), (0, before), refused)
            return "refused"
        self.assertGreater(len(self.events()), events)
        title = self.events()[0]["title"]
        if bad and merged or only_said:
            self.assertTrue(note["bad"])
            self.assertIn("did not go as it should", note["text"])
            self.assertIn("did not go as it should", title)
            merge.looked(self.data)
            self.look()
            return "problem"
        self.assertEqual(after, right if merged else before)
        if "can't tell yet" in note["text"]:
            self.assertIn("not clear yet", title)
            with self.assertRaises(merge.MergeRefused):
                self.merge({"id": gone}, {"id": kept}, kind, seen=ask["seen"])
            self.now += merge.STILL_AT_IT * 2
            self.fake.backups.clear()
            self.backup()
            note = merge.settle(self.config, self.client, lambda: self.now)
            title = self.events()[0]["title"]
        self.assertEqual("is merged into" in note["text"], bool(merged), note)
        self.assertTrue(title.startswith("Merged the" if merged else "Did not merge"), title)
        self.assertEqual(note["bad"], not merged)
        self.assertIsNone(merge.open_record(self.data))
        return "merged" if merged else "nothing"

    def test_random(self):
        seed = int(os.environ.get("MERGE_SEED") or random.randrange(10**6))
        until, worlds, seen = time.monotonic() + float(os.environ.get("MERGE_SECONDS") or 8), 0, {}
        print(f"\nrandom merges: MERGE_SEED={seed}")
        r = random.Random(seed)
        self.backup()
        while time.monotonic() < until or worlds < 5:
            worlds += 1
            self.now += merge.STILL_AT_IT
            self.fake.merge_touches = r.random() < 0.5
            (self.data / merge.HIDDEN_FILE).unlink(missing_ok=True)
            self.world(r)
            self.fake.backups.clear()
            self.backup()
            self.look()
            for _ in range(6):
                with self.subTest(seed=seed, world=worlds):
                    what = self.step(r)
                    seen[what] = seen.get(what, 0) + 1
                    if what == "refused":  # as the page says: look again
                        self.look()
                if what == "none":
                    break
        print(f"{worlds} worlds: {seen}")
        self.assertGreater(seen.get("merged", 0), 0)


del MergeCase


if __name__ == "__main__":
    unittest.main()
