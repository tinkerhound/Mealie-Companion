"""companion/known_foods.txt: people add to it by hand, so its form is checked here."""

import re
import unittest
from pathlib import Path

from companion.catalog import normalize, word_variants

LIST = Path(__file__).parent.parent / "companion" / "known_foods.txt"


class KnownFoodsTests(unittest.TestCase):
    def setUp(self):
        self.groups, foods = {}, None
        for n, line in enumerate(LIST.read_text(encoding="utf-8").splitlines(), 1):
            if not line or line.startswith("#"):
                continue
            if m := re.fullmatch(r"\[([A-Z][^\]]+)\]", line):
                self.assertNotIn(m[1], self.groups)
                foods = self.groups[m[1]] = []
                continue
            name, _, others = line.partition(" = ")
            foods.append((n, name, others.split(", ") if others else []))

    def test_every_name_once(self):
        seen = {}
        for foods in self.groups.values():
            for n, name, others in foods:
                for x in [name, *others]:
                    words = normalize(x).split()
                    key = min(" ".join([*words[:-1], v]) for v in word_variants(words[-1]))
                    self.assertNotIn(key, seen, f"line {n}: {x!r} is in line {seen.get(key)} already")
                    seen[key] = n
        self.assertGreater(len(seen), 400)

    def test_only_names_in_order(self):
        for group, foods in self.groups.items():
            self.assertTrue(foods, group)
            names = [normalize(name) for _, name, _ in foods]
            self.assertEqual(names, sorted(names), group)
            for n, name, others in foods:
                for x in [name, *others]:
                    self.assertRegex(x, r"\A[^\W\d_][^\W\d_'-]*(?:[ -][^\W\d_][^\W\d_'-]*)*'?(?: [^\W\d_]+)?\Z", f"line {n}")


if __name__ == "__main__":
    unittest.main()
