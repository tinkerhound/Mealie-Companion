"""LEAVE_ALONE_TAG: recipes with this tag are never changed, whoever asks. Only Undo still works."""

import contextlib
import dataclasses
import io
import tempfile
import unittest
from datetime import timezone
from pathlib import Path

from companion import tagsettings as ts
from companion.__main__ import main
from companion.config import Config, load_config
from companion.loop import Companion
from companion.mealie import MealieClient
from companion.store import SnapshotStore
from companion.tagging import Picks, TagSuggestionStore, save_suggestion
from companion.web import waiting_page
from companion.writer import LeftAlone, apply_change, left_alone_by, undo
from tests.fake_ai import FakeAI
from tests.fake_mealie import TOKEN, FakeMealie
from tests.test_loop import Clock

TAG = "Hands off"


class LeaveAlone(unittest.TestCase):
    def setUp(self):
        self.fake = FakeMealie().start()
        self.addCleanup(self.fake.stop)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.data, self.clock = Path(tmp.name), Clock()
        self.fake.add_unit("cup", "cups", standard=(1, "cup")), self.fake.add_food("flour")
        self.tag = self.fake.add_tag(TAG)
        self.config = Config(dry_run=False, mealie_url=self.fake.url, token=TOKEN, data_dir=self.data, settle_seconds=0, leave_alone_tag="hands OFF")
        self.client = self.make(self.config)

    def make(self, config):
        return MealieClient(config.mealie_url, config.token, timeout=2, retries=0, sleep=lambda s: None, leave_alone=config.leave_alone_tags)

    def companion(self, ai=None, **changes):
        config = dataclasses.replace(self.config, **changes)
        return Companion(config, self.make(config), now=self.clock, tz=timezone.utc, ai=ai)

    def recipe(self, name="Cake", tags=()):
        slug = self.fake.add_recipe(name, ["2 cups flour"], steps=["Mix.", "Bake."])["slug"]
        self.fake.recipes[slug]["tags"] = [dict(t) for t in tags]
        return self.fake.recipes[slug]  # the stored one, so a test can change it behind Companion's back

    def live(self, r):
        return self.client.get_recipe(r["id"])

    def test_the_service_leaves_it_alone_until_the_tag_is_gone(self):
        comp = self.companion()
        comp.cycle()
        mine, other = self.recipe(tags=[self.tag]), self.recipe("Pie")
        before = self.live(mine)
        comp.cycle(), comp.cycle()
        self.assertEqual(self.live(mine), before)
        self.assertNotEqual(self.live(other)["recipeIngredient"][0].get("food"), None)
        self.client.patch_recipe(before["slug"], {"tags": []})
        comp.cycle()
        self.assertNotEqual(self.live(mine)["recipeIngredient"][0].get("food"), None)

    def test_no_ai_for_it(self):
        with FakeAI() as ai:
            comp = self.companion(ai_base_url=ai.url, ai_model="m", ai_tags=True, cleanup=True)
            comp.cycle()
            r = self.recipe(tags=[self.tag])
            before = self.live(r)
            comp._queue_for_ai(r["id"], "Cake", before["updatedAt"])  # the tag came after it was put in line
            comp.cycle(), comp.cycle()
            self.assertEqual((ai.requests, comp.state.ai_waiting, self.live(r)), ([], {}, before))

    def test_no_change_gets_past_the_writer(self):
        r, store = self.recipe(), SnapshotStore(self.data)
        base = self.live(r)
        done = apply_change(self.client, store, base, {"tags": [self.tag]}, feature="tags")  # this puts the tag on
        with self.assertRaises(LeftAlone):
            apply_change(self.client, store, done.recipe, {"tags": []}, feature="tags")
        with self.assertRaises(LeftAlone):
            apply_change(self.client, store, done.recipe, {"tags": []}, feature="tags", dry_run=True)
        undo(self.client, store, done.recipe["slug"])  # the owner's own click
        self.assertEqual(self.live(r)["tags"], [])

    def test_approve_on_the_web_page_says_why(self):
        easy, r = self.fake.add_tag("Easy"), self.recipe()
        recipe = self.live(r)
        save_suggestion(TagSuggestionStore(self.data), recipe, Picks(tags=[easy["name"]]), "m")
        saved = waiting_page.saved_item(self.data, f"tags:{r['id']}")
        saved_mark = waiting_page.mark(saved)
        r["tags"] = [dict(self.tag)]  # the same version, so it is not "edited since"
        with self.assertRaisesRegex(waiting_page.CantDo, "has the tag 'hands OFF'.*Take the tag off"):
            waiting_page.approve(self.config, self.client, f"tags:{r['id']}", saved_mark)
        self.assertEqual([t["name"] for t in self.live(r)["tags"]], [TAG])

    def test_the_command_says_why(self):
        r, out = self.recipe(tags=[self.tag]), io.StringIO()
        env = {"MEALIE_URL": self.fake.url, "MEALIE_TOKEN": TOKEN, "DRY_RUN": "false", "DATA_DIR": str(self.data), "LEAVE_ALONE_TAG": TAG}
        before = self.live(r)
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            code = main(["process", r["slug"]], env)
        self.assertEqual((code, self.live(r)), (1, before), out.getvalue())
        self.assertIn("has the tag", out.getvalue())

    def test_the_tag_itself_is_never_tidied_or_used_by_the_ai(self):
        self.assertIn(TAG, dataclasses.replace(self.config, leave_alone_tag=TAG).own_tags)
        from companion.tag_cleanup import look_for_unused, plan_recipe
        settings = ts.parse({"remove": [TAG], "sorting": "reviewed"})
        self.assertFalse(look_for_unused(self.client, settings, own_tags=self.config.own_tags))
        self.assertTrue(plan_recipe(self.live(self.recipe(tags=[self.tag])), settings, own_tags=self.config.own_tags).empty)

    def test_off_by_default(self):
        c = load_config({"MEALIE_URL": "http://m:1", "MEALIE_TOKEN": "a"})
        self.assertEqual(c.leave_alone_tag, "")
        self.assertEqual(left_alone_by({"tags": [{"name": ""}]}, c.leave_alone_tags), "")


if __name__ == "__main__":
    unittest.main()
