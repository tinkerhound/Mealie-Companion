import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from companion import waiting as w
from companion.cleanup_feature import SuggestionStore

T0 = datetime(2026, 12, 14, 23, 0, tzinfo=timezone.utc)
RID = "1f0c3a2e-aaaa-bbbb-cccc-0123456789ab"
RID2 = "2f0c3a2e-aaaa-bbbb-cccc-0123456789ab"


class Waiting(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.data = Path(tmp.name)
        self.q = w.TagQueue(self.data)

    def test_empty(self):
        self.assertEqual(w.list_waiting(self.data), [])

    def test_one_item_per_new_name(self):
        self.q.want_name("Brunch", kind="tag", recipe_id=RID, recipe_name="Eggs", now=T0)
        self.q.want_name("brunches", kind="tag", recipe_id=RID2, recipe_name="Waffles", now=T0 + timedelta(1))
        items = w.list_waiting(self.data)
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0].kind, w.NEW_TAG)
        self.assertEqual(items[0].title, "New tag: Brunch")
        self.assertEqual(set(items[0].recipes), {"Eggs", "Waffles"})
        self.assertIn("2 recipes", items[0].detail)
        self.assertEqual(self.q.drop_name("BRUNCH")["name"], "Brunch")
        self.assertEqual(w.list_waiting(self.data), [])

    def test_damaged_tags_json_is_put_aside_and_kept(self):
        for n, damaged in enumerate(("{broken", "[]", '{"keepTags": []}', '{"deletes": {"t": {}}}',
                                     '{"newNames": {"x": {"name": "X", "wantedBy": 3}}}'), 1):
            with self.subTest(damaged=damaged):
                self.q.path.parent.mkdir(exist_ok=True)
                self.q.path.write_text(damaged)
                self.assertEqual(w.count_waiting(self.data), 0)
                self.assertEqual(w.list_waiting(self.data), [])
                self.assertEqual(len(self.q.put_aside()), n)
        self.assertEqual(sorted(p.read_text() for p in self.q.put_aside())[0], "[]")

    def test_bad_kind(self):
        with self.assertRaises(ValueError):
            self.q.want_name("X", kind="food", recipe_id=RID, recipe_name="R")

    def test_deletes_and_steps_together_oldest_first(self):
        self.q.want_delete({"id": "t1", "name": "Coal", "slug": "coal"}, reason="junk, on no recipe",
                           now=T0 + timedelta(hours=1))
        self.q.want_delete({"id": "t1", "name": "Coal"}, reason="again", now=T0 + timedelta(hours=2))
        SuggestionStore(self.data).save({"recipeId": RID, "slug": "lasagna", "name": "Lasagna", "model": "m",
                                         "createdAt": T0.isoformat(), "oldSteps": [{}] * 11,
                                         "newSteps": [{}] * 11})
        items = w.list_waiting(self.data)
        self.assertEqual([i.kind for i in items], [w.STEPS, w.DELETE_TAG])
        self.assertEqual(items[0].id, f"steps:{RID}")
        self.assertIn("11 steps -> 11", items[0].detail)
        self.assertEqual(items[1].detail, "junk, on no recipe")
        self.assertEqual(self.q.drop_delete("t1")["name"], "Coal")
        self.assertIsNone(self.q.drop_delete("t1"))
        items[0].to_data()


if __name__ == "__main__":
    unittest.main()
