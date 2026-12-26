"""Companion's own lines in an easy copy (easy_notes.py) when one of the two is edited: a wrong one goes, with the same yes as every other change."""

import copy
import html
import io
import json
from unittest import mock
import unittest

from companion import commands, easy, easy_notes, easy_sync, mealie_backup
from companion.ai import AiClient
from companion.cleanup_feature import Outdated
from companion.store import SnapshotStore
from companion.writer import undo
from tests.test_easy import EasyTest, answer
from tests.test_easy_sync import SyncPageTest, SyncTest

STEPS = ["Mix the flour and butter.", "Bake at 350°F for 45 minutes.", "Chill for 30 minutes."]
TOTAL = "Whole recipe: about 2 hours"
BAKE, CHILL = "You can sit down for about 45 minutes", "You can sit down for about 30 minutes"


def setUpModule():
    """The rules for "You can sit down" are kept and tested, although nobody is shown that line now (easy_notes.OFFER_SIT)."""
    patch = mock.patch.object(easy_notes, "OFFER_SIT", True)
    patch.start()
    unittest.addModuleCleanup(patch.stop)


class LinesTest(SyncTest):
    def pair_up(self, notes=("times", "breaks"), steps=STEPS, **changes):
        comp = self.easy_only(**{"easy_for": "chosen", "easy_sync": "ask", "mealie_backup": "daily", **changes})
        comp.cycle()
        r = self.fake.add_recipe("Plain Cake", ["1 cup butter", "2 cups flour"], steps=steps)
        self.slug, self.id = r["slug"], r["id"]
        self.original()["totalTime"] = "2 hours"
        self.ai.replies.append(answer({n: [s] for n, s in enumerate(steps, 1)}))
        easy.suggest(AiClient(self.ai.url, "fake-model"), self.store, comp.client.get_recipe(self.id), notes=notes, now=self.clock)
        self.apply(comp, r, now=self.clock)
        self.copy_slug = self.the_copy()["slug"]
        self.later(comp, 2)
        self.asked = self.chats()
        return comp

    def lines(self):
        return [s["summary"] for s in self.copied()["recipeInstructions"]]

    def at(self, words):
        [n] = [n for n, text in enumerate(self.texts(self.copied())) if words in text]
        return n

    def line(self, words):
        return self.lines()[self.at(words)]

    def summary(self, words, text):
        self.copied()["recipeInstructions"][self.at(words)]["summary"] = text
        self.saved(self.copied())

    def own(self):
        """The item about the lines."""
        return next((x for x in self.queue.of(self.id) if x["keys"] == [easy_sync.OWN_LINES]), None)

    def test_a_time_changed_in_the_copy_offers_to_take_the_lines_off(self):
        comp = self.pair_up()
        self.assertEqual((self.lines()[0], self.line("Bake"), self.line("Chill")), (TOTAL, BAKE, CHILL))
        self.quiet(comp)
        self.set_step(self.copied(), self.at("Bake"), "Bake at 350°F for 5 minutes.")
        self.look(comp)
        item = self.own()
        self.assertEqual(easy_sync.ready_ways(item), ["to-copy"])
        [way] = easy_sync.card(item)["ways"]
        self.assertEqual(len([s for s in way["new"]["steps"] if s.get("mark") == "changed"]), 2)
        self.assertIn(BAKE, easy_sync.changes_text(item))
        before, texts = frozen_steps(self.original()), self.texts(self.copied())
        self.yes(comp, item, dry_run=True)
        self.assertEqual(self.line("Bake"), BAKE)
        self.yes(comp, item)
        self.assertEqual((self.lines()[0], self.line("Bake"), self.line("Chill")), ("", "", CHILL))
        self.assertEqual([s.get("summary", "") for s in way["new"]["steps"]], self.lines())  # what the card showed
        self.assertEqual((frozen_steps(self.original()), self.texts(self.copied())), (before, texts))
        [left] = self.queue.of(self.id)  # the change itself still waits
        self.assertEqual(easy_sync.ready_ways(left), ["to-original"])
        self.yes(comp, left)
        self.assertIn("5 minutes", self.texts(self.original())[1])
        self.quiet(comp)

    def test_a_longer_time_gives_a_longer_break_and_a_word_can_end_it(self):
        comp = self.pair_up()
        self.set_step(self.copied(), self.at("Bake"), "Bake at 350°F for 55 minutes.")
        self.look(comp)
        self.yes(comp, self.own())
        self.assertEqual(self.line("Bake"), "You can sit down for about 55 minutes")
        self.set_step(self.copied(), self.at("Chill"), "Chill for 30 minutes, turning once.")  # no fact, so nothing else is offered
        self.look(comp)
        self.yes(comp, self.own())
        self.assertEqual(self.line("Chill"), "")

    def test_only_words_changed_in_the_original(self):
        comp = self.pair_up()
        self.set_step(self.original(), 1, "Bake at 350°F for 45 minutes, turning once.")
        self.look(comp)
        self.yes(comp, self.own())
        self.assertEqual((self.line("Bake"), self.line("Chill"), self.lines()[0]), ("", CHILL, TOTAL))

    def test_by_hand_leaves_no_stale_line(self):
        comp = self.pair_up()
        steps = self.copied()["recipeInstructions"]
        steps.insert(self.at("Bake") + 1, {**copy.deepcopy(steps[0]), "id": "new", "summary": "", "title": "", "text": "Halfway through, rotate the pan."})
        self.saved(self.copied())
        self.look(comp)
        self.assertTrue(any(not easy_sync.ready_ways(x) for x in self.queue.of(self.id)))  # by hand
        self.yes(comp, self.own())
        self.assertEqual(self.line("Bake"), "")

    def test_a_change_that_goes_to_the_copy_takes_the_lines_along(self):
        comp = self.pair_up()
        self.set_step(self.original(), 1, "Bake at 350°F for 50 minutes.")
        self.look(comp)
        self.assertIsNone(self.own())  # one card, not two
        self.yes(comp)
        self.assertEqual((self.lines()[0], self.line("Bake"), self.line("Chill")), ("", "You can sit down for about 50 minutes", CHILL))
        self.quiet(comp)

    def test_auto_does_both(self):
        self.fake.user["admin"] = True
        comp = self.pair_up(easy_sync="auto", easy_sync_where="both")
        with mock.patch.object(mealie_backup, "fresh_backup_there", return_value=True):
            self.set_step(self.copied(), self.at("Bake"), "Bake at 350°F for 5 minutes.")
            self.look(comp)
            self.assertIn("5 minutes", self.texts(self.original())[1])
            self.assertEqual((self.lines()[0], self.line("Bake")), ("", ""))
            self.quiet(comp, rounds=4)
            undo(comp.client, SnapshotStore(self.data), self.copied()["id"], force=True)
            self.assertEqual(self.line("Bake"), BAKE)
            self.quiet(comp, rounds=4)  # a person undid it: not again

    def test_auto_that_may_not_write_the_copy_asks(self):
        comp = self.pair_up(easy_sync="auto", easy_sync_where="to-original")
        with mock.patch.object(mealie_backup, "fresh_backup_there", return_value=True):
            self.set_step(self.copied(), self.at("Chill"), "Chill for 30 minutes, stirring often.")
            self.look(comp)
        self.assertIn("may not change the copy", self.own()["why"])
        self.assertEqual(self.line("Chill"), CHILL)

    def test_leave_them_different_is_not_asked_again(self):
        comp = self.pair_up()
        self.set_step(self.copied(), self.at("Chill"), "Chill for 30 minutes, stirring often.")
        self.look(comp)
        easy_sync.leave(self.store, self.queue, self.own()["key"])
        self.assertFalse(self.store.pair(self.id).get("differs"))
        self.saved(self.copied())
        self.quiet(comp)
        self.assertEqual(self.line("Chill"), CHILL)

    def test_a_no_is_only_about_the_step_as_it_was(self):
        for undone in (False, True):
            with self.subTest(undone=undone):
                comp = self.pair_up(notes=("breaks",))
                self.set_step(self.copied(), self.at("Bake"), "Bake at 350°F for 45 minutes, turning once.")
                self.look(comp)
                if undone:
                    self.yes(comp, self.own())
                    undo(comp.client, SnapshotStore(self.data), self.copied()["id"], force=True)
                    self.later(comp, 2)
                else:
                    easy_sync.leave(self.store, self.queue, self.own()["key"])
                self.assertEqual(self.line("Bake"), BAKE)
                self.quiet(comp, rounds=3)  # the same state: not again
                self.set_step(self.copied(), self.at("Chill"), "Chill for 30 minutes, stirring often.")
                self.look(comp)
                self.assertEqual([x.split("“")[1][:len(CHILL)] for x in self.own()["changes"]["copy"]], [CHILL])  # the other line is still left
                self.yes(comp, self.own())
                self.assertEqual((self.line("Bake"), self.line("Chill")), (BAKE, ""))
                self.set_step(self.copied(), self.at("Bake"), "Bake at 350°F for 5 minutes.")
                self.look(comp)
                self.yes(comp, self.own())
                self.assertEqual(self.line("Bake"), "")
                for r in list(self.fake.recipes):
                    del self.fake.recipes[r]
                self.setUp()

    def test_what_an_earlier_version_saved_about_a_no(self):
        comp = self.pair_up(notes=("breaks",))
        self.set_step(self.copied(), self.at("Bake"), "Bake at 350°F for 45 minutes, turning once.")
        self.look(comp)
        said = self.own()["changes"]["copy"]
        easy_sync.leave(self.store, self.queue, self.own()["key"])
        pair = self.store.pair(self.id)
        lines = {k: v for k, v in pair["sync"]["lines"].items() if k != "kept"}
        self.store.set_pair(self.id, {**pair, "sync": {**pair["sync"], "lines": {**lines, "left": said}}})
        self.saved(self.copied())
        self.quiet(comp)
        self.set_step(self.copied(), self.at("Bake"), "Bake at 350°F for 5 minutes.")
        self.look(comp)
        self.assertEqual(self.own()["changes"]["copy"], said)

    def test_the_words_of_this_card(self):
        comp = self.pair_up(notify_level="review")
        self.set_step(self.copied(), self.at("Chill"), "Chill for 30 minutes, stirring often.")
        self.look(comp)
        self.assertIn("The easy copy of Plain Cake has lines that do not fit any more: Step 4: ", "\n".join(m for _, m, _ in self.notes.sent))
        out = io.StringIO()
        commands.easy_sync_cmd(comp.config, None, out, comp.client)
        self.assertIn("Lines that do not fit any more:\n  - Step 4: ", out.getvalue())
        self.assertNotIn("Changed in", out.getvalue())
        self.assertEqual(commands.easy_sync_leave_cmd(comp.config, self.slug, out), commands.OK)
        self.assertIn("The lines stay.", out.getvalue())

    def test_a_line_with_a_persons_words_is_theirs(self):
        comp = self.pair_up()
        mine = {"Preheat": f"{TOTAL} in my kitchen", "Bake": f"{BAKE} (no, watch my oven)"}
        for words, text in mine.items():
            self.summary(words, text)
        self.quiet(comp)
        self.set_step(self.original(), 1, "Bake at 350°F for 50 minutes.")
        self.look(comp)
        self.yes(comp)
        self.assertIn("50 minutes", self.texts(self.copied())[self.at("Bake")])
        self.assertEqual({words: self.line(words) for words in mine}, mine)

    def test_a_break_line_that_was_taken_off_stays_off(self):
        comp = self.pair_up()
        self.summary("Bake", "")
        self.set_step(self.original(), 1, "Bake at 350°F for 50 minutes.")
        self.look(comp)
        self.yes(comp)
        self.assertEqual((self.line("50 minutes"), self.line("Chill")), ("", CHILL))
        self.quiet(comp)

    def test_the_recipes_own_total_changed(self):
        comp = self.pair_up()
        self.original()["totalTime"] = "3 hours"
        self.saved(self.original())
        self.look(comp)
        self.yes(comp, self.own())
        self.assertEqual((self.lines()[0], self.line("Bake")), ("", BAKE))

    def test_the_total_changed_before_the_yes(self):
        comp = self.easy_only(easy_for="chosen")
        comp.cycle()
        r = self.fake.add_recipe("Plain Cake", ["1 cup butter"], steps=STEPS)
        for notes, refused in ((("times",), True), (("breaks",), False)):
            self.fake.recipes[r["slug"]]["totalTime"] = "2 hours"
            self.ai.replies.append(answer({n: [s] for n, s in enumerate(STEPS, 1)}))
            easy.suggest(AiClient(self.ai.url, "fake-model"), self.store, comp.client.get_recipe(r["id"]), notes=notes, now=self.clock)
            self.fake.recipes[r["slug"]]["totalTime"] = "3 hours"
            if refused:
                with self.assertRaises(Outdated):
                    self.apply(comp, r, now=self.clock)
                self.assertFalse([x for x in self.fake.recipes.values() if x["name"].endswith("(Easy to follow)")])
            else:
                self.apply(comp, r, now=self.clock)

    def test_with_both_settings_off_nothing_looks_at_a_summary(self):
        comp = self.pair_up(notes=())
        self.assertNotIn("lines", self.store.pair(self.id)["sync"])
        self.summary("Bake", BAKE)  # a person typed just these words
        self.set_step(self.copied(), self.at("Chill"), "Chill for 30 minutes, turning once.")
        self.quiet(comp)
        self.set_step(self.original(), 1, "Bake at 350°F for 5 minutes.")
        self.look(comp)
        self.yes(comp)
        self.assertEqual(self.line("Bake"), BAKE)


class LinesPageTest(SyncPageTest):
    def recipe(self, name="Plain Cake"):
        return self.fake.add_recipe(name, ["1 cup butter"], steps=STEPS[:2])

    def test_the_card_on_the_page(self):
        with mock.patch("tests.test_easy_sync.GOOD_EASY", {n: [s] for n, s in enumerate(STEPS[:2], 1)}):
            self.pair_up(EASY_BREAKS="true")
        copied = self.copied()
        [step] = [s for s in copied["recipeInstructions"] if s["summary"]]
        step["text"] = step["text"].rstrip(".") + ", turning once."
        copied["updatedAt"] = self.fake.now()
        self.look()
        page = html.unescape(self.b.get("/waiting").text)
        for words in ("Lines that do not fit any more:", "Keep these lines"):
            self.assertIn(words, page)
        for words in ("Changed in", "Leave them different"):
            self.assertNotIn(words, page)
        self.assertIn("The lines stay.", self.click(self.b, "reject"))
        self.look()
        self.assertNotIn("Keep these lines", self.b.get("/waiting").text)


def frozen_steps(recipe):
    return json.dumps(recipe["recipeInstructions"], sort_keys=True)


for there, here in ((SyncTest, LinesTest), (SyncPageTest, LinesPageTest)):
    for name in [n for n in dir(there) if n.startswith("test")]:
        setattr(here, name, None)  # they run in their own files
del EasyTest, SyncTest, SyncPageTest, there, here

if __name__ == "__main__":
    unittest.main()
