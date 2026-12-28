import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

from companion import history as h
from companion.store import FAILED, PENDING, UNDONE, WRITTEN, SnapshotStore, write_json
from companion.tag_cleanup import deleted_names

T0 = datetime(2026, 12, 14, 23, 0, tzinfo=timezone.utc)
RID = "1f0c3a2e-aaaa-bbbb-cccc-0123456789ab"
RID2 = "2f0c3a2e-aaaa-bbbb-cccc-0123456789ab"


class Activity(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.data = Path(tmp.name)
        self.log = h.ActivityLog(self.data)

    def test_add_and_recent(self):
        self.log.add(h.TAG_CREATED, name="AI enhanced", now=T0)
        self.log.add(h.NAME_APPROVED, by="command", name="Brunch", now=T0 + timedelta(minutes=1))
        recent = self.log.recent()
        self.assertEqual([e["kind"] for e in recent], [h.NAME_APPROVED, h.TAG_CREATED])
        self.assertEqual(recent[0]["by"], "command")
        self.assertEqual(self.log.recent(kind=h.TAG_CREATED)[0]["name"], "AI enhanced")
        self.assertEqual(len(self.log.recent(limit=1)), 1)

    def test_unknown_kind_or_by(self):
        with self.assertRaises(ValueError):
            self.log.add("party")
        with self.assertRaises(ValueError):
            self.log.add(h.TAG_DELETED, by="someone")

    def test_damaged_line_skipped(self):
        self.log.add(h.TAG_DELETED, name="Coal", now=T0)
        with open(self.log.path, "a") as f:
            f.write("{half a line\n")
        self.log.add(h.TAG_DELETED, name="Lump", now=T0)
        self.assertEqual([e["name"] for e in self.log.recent()], ["Lump", "Coal"])

    def test_a_line_cut_off_in_the_middle_of_a_letter_costs_only_itself(self):
        self.log.add(h.TAG_DELETED, name="Coal", tagId="t1", now=T0)
        with open(self.log.path, "ab") as f:
            f.write('{"name":"Cr\u00e8'.encode()[:-1])  # no line end either
        self.log.add(h.TAG_DELETED, name="Crème", tagId="t2", now=T0)
        self.log.add(h.TAG_DELETED, name="Lump", tagId="t3", now=T0)
        self.assertEqual([e["name"] for e in self.log.recent()], ["Lump", "Crème", "Coal"])
        self.assertEqual(deleted_names(self.data), {"t1": "Coal", "t2": "Crème", "t3": "Lump"})  # what an undo asks
        self.assertEqual(h.timeline(self.data)[1], 3)
        self.assertEqual(len(self.log.path.read_bytes().splitlines()), 4)

    def test_other_damage_in_a_line(self):
        self.log.add(h.TAG_DELETED, name="Coal", now=T0)
        with open(self.log.path, "ab") as f:
            f.write(b'\xff\xfe\x00\n{"at": 5, "kind": "tag-deleted"}\n[]\n' + b"[" * 100_000 + b"\n")
        self.assertEqual([e["name"] for e in self.log.recent()], ["Coal"])
        self.assertEqual(h.timeline(self.data)[1], 1)

    def test_half_a_line_written_on_a_full_disk_is_an_error(self):
        self.log.add(h.TAG_DELETED, name="Coal", now=T0)
        real = h.os.write
        with mock.patch.object(h.os, "write", lambda fd, data: real(fd, data[:9])), self.assertRaises(OSError):
            self.log.add(h.TAG_DELETED, name="Lost", now=T0)
        self.log.add(h.TAG_DELETED, name="Lump", now=T0)
        self.assertEqual([e["name"] for e in self.log.recent()], ["Lump", "Coal"])

    def test_rotation(self):
        old = h.MAX_BYTES
        h.MAX_BYTES = 200
        self.addCleanup(setattr, h, "MAX_BYTES", old)
        for n in range(10):
            self.log.add(h.TAG_DELETED, name=f"t{n}", now=T0)
        self.assertTrue((self.log.folder / "activity.1.jsonl").exists())
        self.assertEqual(self.log.recent()[0]["name"], "t9")
        self.assertGreater(len(self.log.recent()), 1)  # reads the old file too


class Changes(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.data = Path(tmp.name)
        self.store = SnapshotStore(self.data)

    def snap(self, rid, feature, status, at):
        return self.store.save({"feature": feature, "recipeId": rid, "slug": f"r-{rid[:2]}", "name": f"R {rid[:2]}",
                                "status": status}, at)

    def test_empty(self):
        self.assertEqual(h.recipe_changes(self.data), [])

    def test_the_order_is_the_order_of_writing(self):
        """Also in the same moment, or when the clock was set back."""
        order = ["parse", "measure", "cleanup", "easy-sync", "archive"]
        for feature, at in zip(order, (T0, T0, T0 - timedelta(seconds=5), T0, T0 + timedelta(microseconds=2))):
            self.snap(RID, feature, WRITTEN, at)
        self.assertEqual([s["feature"] for _, s in self.store.history(RID)], order)
        self.assertEqual([c.feature for c in h.recipe_changes(self.data) if c.undo_next], ["archive"])
        self.assertTrue(self.snap(RID2, "parse", WRITTEN, T0).name.startswith("20261214T230000.000000Z-"))  # each recipe on its own

    def old_pair(self, *rows, rid=RID):
        """As an older version saved them: the same moment, so the names are in the order of the alphabet. (feature, found, left)"""
        folder = self.store.root / rid
        folder.mkdir(parents=True, exist_ok=True)
        for feature, before, after, *more in rows:
            write_json(folder / f"20261214T230000.500000Z-{feature}.json", {"feature": feature, "recipeId": rid, "slug": "r", "name": "R", "status": WRITTEN,
                                                                             "updatedAtBefore": before, "updatedAtAfter": after, **(more[0] if more else {})})

    def orders(self):
        return ([s["feature"] for _, s in self.store.history(RID)], [c.feature for c in reversed(h.recipe_changes(self.data))],
                [c.feature for c in reversed(h.latest_changes(self.data, 9))], [c.feature for c, _ in reversed(h.browse(self.data))])

    def test_an_old_pair_is_read_in_the_order_it_proves(self):
        self.old_pair(("measure", "t2", "t3"), ("parse", "t1", "t2"))
        names = sorted(p.name for p in (self.store.root / RID).iterdir())
        self.assertEqual(self.orders(), (["parse", "measure"],) * 4)
        self.assertEqual([c.feature for c in h.recipe_changes(self.data) if c.undo_next], ["measure"])
        self.assertEqual(h.undoable(self.data, RID), {f"{RID}/20261214T230000.500000Z-measure.json"})
        self.assertEqual(sorted(p.name for p in (self.store.root / RID).iterdir()), names)
        measure, parse = (self.store.root / RID / f"20261214T230000.500000Z-{f}.json" for f in ("measure", "parse"))
        self.assertEqual([s["feature"] for _, s in self.store.since(RID, measure)], ["measure"])  # by place, not by name
        self.assertEqual([s["feature"] for _, s in self.store.since(RID, parse)], ["parse", "measure"])
        self.old_pair(("cleanup", "t3", "t4"))
        self.snap(RID, "archive", WRITTEN, T0 - timedelta(days=1))  # comes after them, and has no such times
        self.assertEqual(self.orders(), (["parse", "measure", "cleanup", "archive"],) * 4)

    def test_an_old_pair_that_proves_nothing_keeps_its_order(self):
        for rows in ((("measure", "t9", "t3"), ("parse", "t1", "t2")),  # someone edited it in between
                     (("measure", "t2", "t3"), ("parse", "t1", None)), (("measure", None, "t3"), ("parse", "t1", "t2")),
                     (("measure", "t2", "t3", {"status": PENDING}), ("parse", "t1", "t2")), (("measure", "t2", "t3", {"status": FAILED}), ("parse", "t1", "t2")),
                     (("measure", "t2", "t1"), ("parse", "t1", "t2")), (("measure", "t1", "t1"), ("parse", "t1", "t1")),
                     (("measure", ["t2"], "t3"), ("parse", "t1", ["t2"]))):
            with self.subTest(rows):
                self.old_pair(*rows)
                self.assertEqual(self.orders(), (["measure", "parse"],) * 4)
        self.old_pair(("cleanup", "t8", "t9"), ("measure", "t2", "t3"), ("parse", "t1", "t2"))  # not all of them hang together
        self.assertEqual(self.orders()[0], ["cleanup", "measure", "parse"])

    def test_newest_first_and_undo_next(self):
        self.snap(RID, "parse", WRITTEN, T0)
        self.snap(RID, "cleanup", UNDONE, T0 + timedelta(minutes=1))
        self.snap(RID, "undo", WRITTEN, T0 + timedelta(minutes=2))
        self.snap(RID2, "parse", WRITTEN, T0 + timedelta(minutes=3))
        changes = h.recipe_changes(self.data)
        self.assertEqual([c.feature for c in changes], ["parse", "undo", "cleanup", "parse"])
        nxt = {(c.recipe_id, c.feature) for c in changes if c.undo_next}
        self.assertEqual(nxt, {(RID, "parse"), (RID2, "parse")})
        self.assertTrue(changes[0].at.startswith("2026-12-14T23:03"))
        self.assertEqual(len(h.recipe_changes(self.data, limit=2)), 2)
        json.dumps([c.to_data() for c in changes])  # plain data for the web page

    def test_added_and_removed(self):
        named = lambda *names: [{"name": n} for n in names]
        self.store.save({"feature": "tidy", "recipeId": RID, "slug": "r", "name": "R", "status": WRITTEN,
                         "old": {"recipeCategory": named("Soup", "Main"), "tags": named("Coal", "Easy")},
                         "sent": {"recipeCategory": named("Main", "Dinner"), "tags": named("Easy", "Soup")}}, T0)
        c = h.recipe_changes(self.data)[0]
        self.assertEqual(c.detail, "+Dinner, -Soup, +Soup, -Coal")  # the history command keeps its text
        self.assertEqual(c.added, ("Dinner", "Soup (tag)"))
        self.assertEqual(c.removed, ("Soup (category)", "Coal"))
        self.assertIn("(+Dinner, -Soup, +Soup, -Coal)", h.describe_change(c))

    def test_snapshot_by_id(self):
        self.snap(RID, "parse", WRITTEN, T0)
        cid = h.recipe_changes(self.data)[0].id
        self.assertEqual(h.snapshot(self.data, cid)["feature"], "parse")
        for bad in (f"{RID}/../x.json", "../../etc/passwd", f"{RID}/nothing.json", "x/y.json"):
            with self.assertRaises((KeyError, ValueError)):
                h.snapshot(self.data, bad)


if __name__ == "__main__":
    unittest.main()
