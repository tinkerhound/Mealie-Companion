"""What Companion does by itself: the progress and what waits on Home, and Stop and Continue (background.py)."""

import dataclasses
import json
import unittest
from datetime import timedelta
from unittest import mock

from companion import ai_pause, background, easy, loop, tagsettings
from companion.ai import AiClient
from companion.cleanup_feature import SuggestionStore
from companion.health import read_status
from companion.history import ActivityLog
from companion.state import iso
from companion.store import SnapshotStore
from companion.waiting import TagQueue
from tests import test_easy_sync, test_everything, test_tag_cleanup, test_web
from tests.test_web import NOW

WRITES = ("PATCH", "PUT", "DELETE")


def watch(comp, step="", then=None):
    """[(step, recipe, done, total)] of all recipes it starts with. ``then``: done at the first one of ``step``."""
    seen, real = [], comp._working

    def working(rid, name, *numbers):
        real(rid, name, *numbers)
        now = comp.progress.now()
        first = step and now["step"] == step and step not in [s[0] for s in seen]
        seen.append((now["step"], now["recipe"], now["done"], now["total"]))
        if first:
            then()

    comp._working = working
    return seen


class Files(unittest.TestCase):
    setUp = test_web.WebTest.setUp

    def test_stop_and_continue(self):
        self.assertIsNone(background.stopped(self.data))
        self.assertEqual(background.stop(self.data, "Alex", NOW), (background.Stopped("Alex", NOW), True))
        self.assertEqual(background.stop(self.data, "Robin", NOW + timedelta(hours=1)), (background.Stopped("Alex", NOW), False))
        self.assertEqual((background.go_on(self.data), background.go_on(self.data), background.stopped(self.data)), (True, False, None))

    def test_a_damaged_file_is_stopped(self):
        for text in ("", "{", "[" * 100_000, "[]", "null", "{}", '{"by": 1, "since": "x"}', '{"by": "Alex", "since": "yesterday"}'):
            (self.data / background.FILE).write_text(text)
            self.assertEqual(background.stopped(self.data), background.Stopped(damaged=True), text)
            self.assertFalse(background.stop(self.data, "Alex", NOW)[1])
        self.assertTrue(background.go_on(self.data))

    def test_progress_is_cleared_after_a_step_also_when_it_fails(self):
        p = background.Progress()
        p.at("Cake", 1, 2)  # outside a step: nothing
        self.assertIsNone(p.now())
        with self.assertRaises(ZeroDivisionError), p.step(background.TITLES):
            self.assertIsNone(p.now())
            p.at("Cake", 1, 2)
            self.assertEqual(p.now(), {"step": "titles", "text": "Looking at titles", "recipe": "Cake", "done": 1, "total": 2})
            1 / 0
        self.assertIsNone(p.now())


class Stages(test_everything.AllOnTest):
    """Three new recipes; Stop while the first one is in hand, for each step."""

    def simple(self, **changes):
        return self.all_on(**{"cleanup": False, "step_names": "off", "easy": False, "keep_author": True, "mealie_backup": "off", **changes})

    def three(self, comp):
        comp.cycle()
        out = []
        for i in "123":
            url = f"https://example.com/{i}"
            self.fake.pages[url] = {"@type": "Recipe", "author": {"@type": "Person", "name": f"Jane {i}"}}
            r = self.fake.add_recipe(f"The Best Cake {i}", ["1 cup butter", "2 cups flour"], steps=["Pour in 1 cup milk. Bake at 350°F."])
            r = self.fake.recipes[r["slug"]]
            r["orgURL"] = url
            out.append(r)
        return out

    def names(self):
        return {w["step"]: w["count"] for w in self.comp.progress.waits}

    def stop(self):
        background.stop(self.data, "Alex", self.clock())

    def during(self, step, **changes):
        comp = self.comp = self.simple(**changes)
        recipes = self.three(comp)
        seen = watch(comp, step, self.stop)
        for _ in range(8):
            self.later(comp, 3)
            if background.stopped(self.data):
                break
        self.assertEqual(seen[-1][0], step)  # it was the last recipe that was started
        begun, marks = len(seen), self.marks()
        self.rounds(comp, 4)
        self.assertEqual((len(seen), self.marks()), (begun, marks))
        self.assertGreaterEqual(self.names().get(step, 0), 1)
        status = read_status(self.data / "status.json")
        self.assertEqual((status["healthy"], status["progress"], status["background"]["stopped"]["by"]), (True, None, "Alex"))

        again = self.comp = self.simple(**changes)  # a restart
        seen = watch(again)
        self.rounds(again, 4)
        self.assertEqual((seen, self.marks()), ([], marks))
        background.go_on(self.data)
        self.rounds(again, 10)
        self.assertEqual(self.names(), {})
        for r in (r for r in self.fake.recipes.values() if r["id"] in [x["id"] for x in recipes]):
            if not changes.get("dry_run"):
                self.assertEqual(r["recipeIngredient"][0]["food"]["name"], "butter")
                self.assertIn("(175°C)", r["recipeInstructions"][0]["text"])
                self.assertNotIn("Best", r["name"])
                self.assertIn("author", " ".join(r["extras"]).lower())
        return begun

    def test_lines(self):
        self.during(background.LINES)

    def test_ai(self):
        self.during(background.AI)

    def test_measures(self):
        self.during(background.MEASURES)

    def test_titles(self):
        self.during(background.TITLES)

    def test_authors(self):
        self.during(background.AUTHORS)

    def test_dry_run(self):
        self.during(background.LINES, dry_run=True)

    def test_dry_run_during_the_ai(self):
        self.during(background.AI, dry_run=True)
        self.assertEqual([self.fake.count(m) for m in WRITES], [0, 0, 0])

    def test_the_numbers_are_what_this_check_does_and_the_rest_waits(self):
        comp = self.comp = self.simple(ai_tags=False)
        self.three(comp)
        waits, seen = [], watch(comp)
        real = comp._process_one
        comp._process_one = lambda *a: (waits.append((self.names()["lines"], comp.progress.now()["done"])), real(*a))
        comp.config = dataclasses.replace(comp.config, recipes_per_check=2)
        self.later(comp, 3)
        self.assertEqual([s for s in seen if s[0] == "lines"], [("lines", "The Best Cake 1", 0, 2), ("lines", "The Best Cake 2", 1, 2)])
        self.assertEqual(waits, [(2, 0), (1, 1)])  # without the one in hand
        self.assertEqual(self.names()["lines"], 1)
        self.assertIsNone(comp.progress.now())

    def test_cleared_when_mealie_goes_away_or_a_bug_ends_the_check(self):
        for trouble in (loop._Abort(), ValueError("a bug")):
            comp = self.comp = self.simple()
            self.three(comp)
            with mock.patch.object(comp, "_process_one", side_effect=trouble):
                self.later(comp, 3)
            self.assertIsNone(comp.progress.now())
            self.assertIsNone(read_status(self.data / "status.json")["progress"])
            self.assertEqual(self.names()["lines"], 3)
            self.rounds(comp, 6)

    def test_a_deleted_or_left_alone_recipe_does_not_wait(self):
        comp = self.comp = self.simple(leave_alone_tag="Hands off")
        recipes = self.three(comp)
        self.ai.down = True
        self.later(comp, 3)
        self.assertEqual(self.names()["ai"], 3)
        self.stop()
        del self.fake.recipes[recipes[0]["slug"]]
        new = self.fake.recipes[self.fake.add_recipe("Tea", ["1 cup water"])["slug"]]
        new["tags"] = [{"id": "t1", "name": "Hands off", "slug": "hands-off"}]
        self.later(comp, 3)
        self.assertEqual(self.names()["ai"], 2)
        self.assertNotIn("lines", self.names())
        self.assertNotIn("The Best Cake 1", str(comp.progress.waits))

    def test_what_waits_is_known_after_a_restart_without_mealie(self):
        comp = self.comp = self.simple()
        self.three(comp)
        self.ai.down = True
        self.later(comp, 3)
        self.assertTrue(comp.progress.ai_down)
        self.fake.stop()
        self.comp = self.simple()
        self.assertEqual((self.names()["ai"], self.comp.progress.recipes), (3, 3))  # they wait for more than one step
        self.fake.stop = lambda: None  # (the clean-up of the test)

    def test_no_look_whether_a_paused_ai_is_back(self):
        comp = self.simple()
        self.rounds(comp, 2)
        ai_pause.start(self.data, "", "", 15, self.clock())
        self.rounds(comp, 1)
        self.stop()
        ai_pause.end(self.data, self.clock())
        asked = len(self.ai.requests)
        self.rounds(comp, 3)
        self.assertEqual(len(self.ai.requests), asked)

    def test_the_time_it_was_stopped_is_not_time_the_ai_was_away(self):
        comp = self.comp = self.simple(ai_unavailable="wait-then-continue", ai_wait_hours=2, ai_catch_up=False)
        self.three(comp)
        self.ai.down = True
        self.later(comp, 3)
        self.stop()
        self.later(comp, 60 * 24)
        sent = len(self.notes.sent)
        self.assertEqual((len(comp.state.ai_waiting), sent), (3, 0))
        background.go_on(self.data)
        self.later(comp, 3)
        self.assertEqual((len(comp.state.ai_waiting), len(self.notes.sent)), (3, 0))

    def test_checks_and_undo_data_go_on(self):
        comp = self.simple(undo_days=1)
        comp.cycle()
        self.stop()
        with mock.patch.object(comp, "_run_self_test") as test, mock.patch.object(comp, "_forget_undo_data") as forget, \
                mock.patch.object(comp, "_backup_stage") as backup:
            report = self.later(comp, 120)
        self.assertEqual((report["good"], test.called, forget.called, backup.called), (True, True, True, True))

    def test_an_easy_version_is_not_made_again(self):
        comp = self.all_on(cleanup=False, step_names="off", measure_steps=False, measure_lines="off", measure_note=False,
                           easy_for="chosen", ai_tags=False, mealie_backup="off")
        r = self.add(comp, "Cake")
        self.rounds(comp, 3)
        store = easy.EasyStore(self.data)
        easy.suggest(AiClient(self.ai.url, "fake-model"), store, comp.client.get_recipe(r["id"]))
        comp = self.comp = self.all_on(cleanup=False, step_names="off", ai_tags=False, easy_for="chosen", mealie_backup="off")
        comp.state.measure_later(r["id"], "Cake")
        comp._measure_stage()
        self.stop()
        marks = self.marks()
        self.rounds(comp, 3)
        self.assertEqual((self.marks(), self.names()), (marks, {"easy": 1}))
        background.go_on(self.data)
        self.rounds(comp, 2)
        self.assertEqual((self.chats(), self.names()), (marks[1] + 1, {}))

    def test_what_waits_for_an_ok_is_not_on_the_list(self):
        comp = self.comp = self.simple(cleanup=True, title_remove_words="")
        self.three(comp)
        self.rounds(comp, 6)
        self.assertEqual(len(SuggestionStore(self.data).waiting()), 3)
        self.assertNotIn("measures", self.names())
        self.assertNotIn("ai", self.names())


for _name in [n for n in dir(test_everything.AllOnTest) if n.startswith("test_") and n not in vars(Stages)]:
    setattr(Stages, _name, None)  # those run in their own file


class Sync(test_easy_sync.SyncTest):
    def test_an_edit_does_not_go_over_while_stopped(self):
        comp = self.pair_up()
        self.original()["recipeInstructions"][1]["text"] = test_easy_sync.MORE_IN_STEP_2
        self.original()["updatedAt"] = self.fake.now()
        background.stop(self.data, "Alex", self.clock())
        for _ in range(3):
            self.later(comp, 3)
        self.assertEqual((self.queue.waiting(), self.chats()), ([], self.asked))
        self.assertEqual([(w["step"], w["count"]) for w in comp.progress.waits], [("lines", 1), ("sync", 1)])
        background.go_on(self.data)
        seen = watch(comp)
        self.ai.replies.append(json.dumps({"steps": [{"number": 2, "actions": test_easy_sync.NEW_STEP_2}], "tools": [], "prepare": []}))
        self.later(comp, 3)
        self.assertEqual([(s[0], s[2], s[3]) for s in seen], [("lines", 0, 1), ("ai", 0, 1), ("sync", 0, 1)])
        self.assertEqual(comp.progress.waits, [])
        self.assertEqual(len(self.queue.waiting()), 1)


@unittest.skipUnless(test_tag_cleanup.HAVE_YAML, "PyYAML not installed")
class Tags(test_tag_cleanup.Service):
    def test_older_recipes_are_not_tidied(self):
        slugs = [self.recipe(f"Old {i}", ["Coal"]) for i in range(loop.TIDY_PER_CYCLE + 2)]
        tagsettings.save(self.data, test_tag_cleanup.settings(existing_recipes="auto"))
        comp = self.companion()
        seen = watch(comp, "tags", lambda: background.stop(self.data, "Alex", self.clock()))
        for _ in range(3):
            comp.cycle()
        self.assertEqual((seen, self.fake.count("PATCH")), ([("tags", "Old 0", 0, 5)], 1))
        self.assertEqual([(w["step"], w["count"]) for w in comp.progress.waits], [("tags", 6)])
        background.go_on(self.data)
        for _ in range(2):
            comp.cycle()
        self.assertTrue(all(self.on(s)[0] == [] for s in slugs))
        self.assertEqual(comp.progress.waits, [])

    def test_no_tag_is_deleted(self):
        for name in ("Coal", "Simple"):
            self.tag(name)
        comp = self.companion(tag_cleanup="auto")
        background.stop(self.data, "Alex", self.clock())
        comp.cycle()
        self.assertEqual((self.fake.count("DELETE"), TagQueue(self.data).deletes()), (0, {}))
        background.go_on(self.data)
        real = loop.tag_cleanup.delete_unused

        def then_stop(*args, **kw):
            real(*args, **kw)
            background.stop(self.data, "Alex", self.clock())

        with mock.patch.object(loop.tag_cleanup, "delete_unused", then_stop):
            comp.cycle()
            comp.cycle()
        self.assertEqual(self.fake.count("DELETE"), 1)
        background.go_on(self.data)
        comp.cycle()
        self.assertEqual(self.fake.count("DELETE"), 2)


for _cls, _base in ((Sync, test_easy_sync.SyncTest), (Tags, test_tag_cleanup.Service)):
    for _name in [n for n in dir(_base) if n.startswith("test_") and n not in vars(_cls)]:
        setattr(_cls, _name, None)


class Home(test_web.WebTest):
    def start(self, **env):
        self.connected(**env)
        self.site().people.start_in("look")
        return self.signed_in()

    def home(self, b):
        return b.get("/").get_data(as_text=True)

    def busy(self, **more):
        p = self.page.progress
        step = p.step(background.MEASURES)
        step.__enter__()
        self.addCleanup(step.__exit__, None, None, None)
        p.at("Pie <b>", 4, 12)
        p.recipes = 12
        p.waits = [{"step": "measures", "count": 12, "names": [f"Cake {i}" for i in range(10)]}]
        return p

    def test_an_idle_home_has_only_stop(self):
        for dry in ("true", "false"):
            b = self.start(DRY_RUN=dry)
            for text in (self.home(b), b.get("/working").get_data(as_text=True)):
                self.assertIn('data-state=""', text)
                self.assertIn('value="stop"', text)
                self.assertIn("Companion is not busy now.", text)
                for word in ("<progress", "What waits", ">Continue<", 'http-equiv="refresh"'):
                    self.assertNotIn(word, text)
        b.post("/background", {"do": "stop"}, page="/")
        text = self.home(b)
        self.assertIn(">Continue<", text)
        for word in ('value="stop"', "Companion is not busy now."):
            self.assertNotIn(word, text)
        b.post("/background", {"do": "continue"}, page="/")
        self.assertIn('value="stop"', self.home(b))
        text = self.home(self.signed_in("robin"))  # may not change settings: no button, and no empty card
        for word in ('value="stop"', "Companion is not busy now."):
            self.assertNotIn(word, text)

    def test_the_card(self):
        b = self.start()
        self.busy()
        for text in (self.home(b), b.get("/working").get_data(as_text=True)):
            for word in ("Adding the other measurements", "Pie &lt;b&gt;", "4 of 12 done", 'max="12" value="4"', "What waits: 12 recipes", "Cake 9 and 2 more",
                         'value="stop"', 'data-state="working waits"'):
                self.assertIn(word, text)
        self.assertIn('http-equiv="refresh"', self.home(b))
        self.assertNotIn('class="big', b.get("/working").get_data(as_text=True))

    def test_no_total_is_a_bar_without_numbers(self):
        b = self.start()
        self.busy().at("Pie")
        text = b.get("/working").get_data(as_text=True)
        self.assertIn('<progress aria-label="Adding the other measurements"></progress>', text)

    def test_waiting_for_the_ai_says_so(self):
        b = self.start()
        self.page.progress.waits = [{"step": "ai", "count": 1, "names": ["Pie"]}, {"step": "titles", "count": 1, "names": ["Pie"]}]
        self.assertNotIn("until it is back", self.home(b))
        self.page.progress.ai_down = True
        self.assertEqual(self.home(b).count("The AI is not answering. These wait"), 1)
        ai_pause.start(self.data, "too_hot", "", 15, NOW)
        self.assertEqual(self.home(b).count("The AI is paused: its computer is too hot. These wait"), 1)

    def test_stop_and_continue(self):
        b = self.start()
        self.busy()
        self.assertEqual(b.post("/background", {"do": "stop"}, page="/").status_code, 303)
        text = self.home(b)
        for word in ("Stopping. The recipe it is busy with is finished first.", "Stopped by Alex", "Since today, ", ">Continue<", "only this one is finished"):
            self.assertIn(word, text)
        self.assertNotIn('value="stop"', text)
        self.assertNotIn("Stopping. The recipe", self.home(b))  # said once
        b.post("/background", {"do": "stop"}, page="/")
        self.assertIn("It was stopped already, by Alex.", self.home(b))
        self.page.check_now.clear()
        b.post("/background", {"do": "continue"}, page="/")
        self.assertTrue(self.page.check_now.is_set())
        self.assertIn("Companion goes on.", self.home(b))
        b.post("/background", {"do": "continue"}, page="/")
        self.assertIn("It was not stopped any more.", self.home(b))
        self.assertEqual([(e["lines"], e["who"]) for e in ActivityLog(self.data).recent()], [(["Going on"], "Alex"), (["Stopped"], "Alex")])

    def test_stop_when_nothing_runs(self):
        b = self.start()
        b.post("/background", {"do": "stop"}, page="/")
        self.assertIn("Companion was not busy with a recipe", self.home(b))
        self.assertIsNotNone(background.stopped(self.data))

    def test_a_damaged_file_and_a_problem(self):
        b = self.start()
        (self.data / background.FILE).write_text("{")
        text = self.home(b)
        self.assertIn("can&#39;t be read, so Companion stays stopped", text)
        self.assertIn(">Continue<", text)
        (self.data / "status.json").write_text(json.dumps({
            "lastGoodCycle": iso(NOW), "lastCycle": {"at": iso(NOW)}, "startedAt": iso(NOW), "staleSeconds": 1800,
            "problems": [{"code": "writes_stopped", "level": "hard", "message": "Writing stopped: x"}]}))
        text = self.home(b)
        self.assertIn("<h2>Something is wrong</h2>", text)
        self.assertIn(">Continue<", text)

    def test_who_may(self):
        self.start()
        self.busy()
        robin = self.signed_in("robin")
        text = self.home(robin)
        self.assertIn("4 of 12 done", text)
        self.assertNotIn('value="stop"', text)
        self.assertEqual(robin.post("/background", {"do": "stop"}, page="/").status_code, 403)
        self.assertIsNone(background.stopped(self.data))
        background.stop(self.data, "Alex", NOW)
        text = self.home(robin)
        self.assertIn("Stopped by Alex", text)
        self.assertNotIn(">Continue<", text)
        self.assertEqual(robin.post("/background", {"do": "continue"}, page="/").status_code, 403)
        self.assertIsNotNone(background.stopped(self.data))
        self.assertEqual(self.signed_in().raw_post("/background", {"do": "continue"}).status_code, 400)  # no form token
        self.assertIsNotNone(background.stopped(self.data))
        self.assertEqual(self.browser().get("/working").status_code, 302)  # not signed in


if __name__ == "__main__":
    unittest.main()
