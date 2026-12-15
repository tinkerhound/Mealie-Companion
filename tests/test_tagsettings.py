import tempfile
import unittest
from pathlib import Path

from companion import tagsettings as t

try:
    import yaml  # noqa: F401
    HAVE_YAML = True
except ImportError:
    HAVE_YAML = False


class Names(unittest.TestCase):
    def test_near_duplicates(self):
        for a, b in [("Dessert", "desserts"), ("Drink", " DRINKS "), ("Gluten-Free", "gluten free"),
                     ("Valentine's Day", "Valentines Day"), ("Cookie", "Cookies"), ("Berry", "Berries"),
                     ("Peach", "Peaches")]:
            self.assertTrue(t.near_duplicate(a, b), (a, b))
        for a, b in [("Drink", "Drinks Party"), ("Glass", "Gla"), ("Easy", "Easter")]:
            self.assertFalse(t.near_duplicate(a, b), (a, b))


class Parse(unittest.TestCase):
    def test_defaults(self):
        s = t.parse({})
        self.assertEqual(s, t.TagSettings())
        self.assertEqual((s.max_categories, s.max_tags, s.new_names, s.write, s.sorting),
                         (2, 6, "approve", "direct", "not-sorted"))
        self.assertFalse(s.cleanup_allowed)
        self.assertNotIn("Christmas", s.category_choices())

    def test_category_options(self):
        s = t.parse({"holidays_as_categories": True, "cuisine_as_categories": True})
        self.assertIn("Christmas", s.category_choices())
        self.assertIn("Italian", s.category_choices())
        self.assertEqual(s.canonical_category("desserts"), "Dessert")

    def test_canonical(self):
        s = t.parse({"keep": ["Mocktail"], "merge": {"Drinks": "Drink", "Beverage": "Drink"},
                     "remove": ["Recipe", "Coal"], "sorting": "reviewed"})
        self.assertEqual(s.canonical("quick"), "Quick")
        self.assertEqual(s.canonical("mocktails"), "Mocktail")
        self.assertEqual(s.canonical("beverages"), "Drink")
        self.assertIsNone(s.canonical("Recipe"))
        self.assertIsNone(s.canonical("Brand New"))
        self.assertTrue(s.is_junk("recipes"))
        self.assertTrue(s.cleanup_allowed)

    def test_vocabulary_has_no_near_duplicates(self):
        s = t.parse({"keep": ["easy", "Lemon"]})
        v = s.vocabulary()
        self.assertEqual(len({t.name_key(n) for n in v}), len(v))
        self.assertIn("Lemon", v)
        self.assertNotIn("easy", v)  # "Easy" from the starter list wins

    def test_all_problems_listed(self):
        with self.assertRaises(t.TagSettingsError) as cm:
            t.parse({"max_tags": 0, "max_categories": "two", "new_names": "sometimes", "write": "now",
                     "holidays_as_categories": "yes", "categories": [], "colour": "red",
                     "merge": {"A": ""}, "keep": "Easy"})
        text = "\n".join(cm.exception.problems)
        for word in ("max_tags", "max_categories", "new_names", "write", "holidays_as_categories",
                     "categories", "colour", "merge", "keep"):
            self.assertIn(word, text)

    def test_never_list(self):
        s = t.parse({"never": ["Italian", "Snacks"], "keep": ["Borscht"]})
        self.assertNotIn("Italian", s.vocabulary())
        self.assertIsNone(s.canonical("italian"))
        self.assertIsNone(s.canonical_category("Snack"))
        self.assertTrue(s.is_blocked("ITALIAN"))
        self.assertEqual(t.parse(s.to_data()), s)

    def test_starter_list_has_no_near_duplicates(self):
        names = [n for group in t.DEFAULT_TAGS.values() for n in group]
        self.assertEqual(len({t.name_key(n) for n in names}), len(names))
        self.assertIn("Canada Day", names)
        self.assertIn("Ukrainian", names)

    def test_remove_clashes_with_list(self):
        with self.assertRaises(t.TagSettingsError):
            t.parse({"remove": ["Easy"]})

    def test_choices_case_insensitive(self):
        self.assertEqual(t.parse({"write": "Suggest"}).write, "suggest")

    def test_to_data_round_trip(self):
        s = t.parse({"keep": ["Lemon"], "merge": {"Drinks": "Drink"}, "max_tags": 4})
        self.assertEqual(t.parse(s.to_data()), s)

    def test_options_cover_dataclass(self):
        fields = set(t.TagSettings.__dataclass_fields__)
        self.assertTrue({o.key for o in t.OPTIONS} <= fields)
        for o in t.OPTIONS:
            self.assertEqual(getattr(t.TagSettings(), o.key), o.default, o.key)


@unittest.skipUnless(HAVE_YAML, "PyYAML not installed")
class File(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.data = Path(tmp.name)

    def test_first_load_writes_defaults(self):
        s = t.load(self.data)
        self.assertEqual(s, t.TagSettings())
        text = (self.data / t.TAGS_FILE).read_text()
        self.assertIn("# Categories", text)
        self.assertEqual(t.load(self.data), t.TagSettings())  # and reads back the same

    def test_no_create(self):
        t.load(self.data, create=False)
        self.assertFalse((self.data / t.TAGS_FILE).exists())

    def test_broken_file_left_alone(self):
        path = self.data / t.TAGS_FILE
        path.write_text("max_tags: [6\n")
        with self.assertRaises(t.TagSettingsError) as cm:
            t.load(self.data)
        self.assertIn("line", cm.exception.problems[0])
        self.assertEqual(path.read_text(), "max_tags: [6\n")

    def test_save_and_load(self):
        s = t.parse({"keep": ["Lemon"], "merge": {"Drinks": "Drink"}, "sorting": "proposed"})
        t.save(self.data, s)
        self.assertEqual(t.load(self.data), s)

    def test_hand_edit(self):
        path = self.data / t.TAGS_FILE
        t.load(self.data)
        path.write_text(path.read_text().replace("max_tags: 6", "max_tags: 3"))
        self.assertEqual(t.load(self.data).max_tags, 3)


if __name__ == "__main__":
    unittest.main()
