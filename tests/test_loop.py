"""The service loop against the fake Mealie, with a fake clock and a recording notifier."""

import copy
import dataclasses
import json
import tempfile
import threading
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

from companion import loop as loop_mod
from companion.__main__ import healthcheck
from companion.config import Config
from companion.health import (CYCLE_ERROR, HARD, SELF_TEST, SOFT, STATE, TOKEN, UNREACHABLE, VERSION,
                              WRITES_STOPPED, evaluate, read_status)
from companion.loop import Companion
from companion.mealie import MealieClient
from companion.state import STOP_FILE, AlreadyRunning, State, acquire_lock, resume_writes
from companion.writer import MARKERS
from tests.fake_mealie import TOKEN as GOOD_TOKEN, FakeMealie

MARK = MARKERS["parse"]


class Clock:
    def __init__(self):
        self.t = datetime(2026, 12, 13, 12, 0, 0, tzinfo=timezone.utc)

    def __call__(self):
        return self.t

    def advance(self, seconds):
        self.t += timedelta(seconds=seconds)


class Recorder:
    def __init__(self):
        self.sent = []
        self.fail = False

    def send(self, title, message, level):
        if self.fail:
            raise RuntimeError("notify service down")
        self.sent.append((title, message, level))

    def titles(self):
        return [t for t, _, _ in self.sent]


class LoopTest(unittest.TestCase):
    def setUp(self):
        self.fake = FakeMealie().start()
        self.addCleanup(self.fake.stop)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.data = Path(tmp.name)
        self.clock = Clock()
        self.notes = Recorder()
        self.fake.add_unit("cup", "cups", standard=(1, "cup"))
        self.fake.add_food("flour")
        self.fake.add_food("sugar")
        self.config = Config(dry_run=False, mealie_url=self.fake.url, token=GOOD_TOKEN, data_dir=self.data, settle_seconds=60,
                             stale_seconds=1800, poll_seconds=120)

    # --- helpers ----------------------------------------------------------------------

    def companion(self, token=GOOD_TOKEN, **changes):
        config = dataclasses.replace(self.config, **changes)
        client = MealieClient(self.fake.url, token, timeout=2, retries=0, sleep=lambda s: None)
        return Companion(config, client, notifier=self.notes, now=self.clock)

    def recipe(self, name, lines=("2 cups flour",), **kw):
        r = self.fake.add_recipe(name, lines, **kw)
        return r["slug"]

    def settle(self, comp, cycles=1):
        """Run a cycle that notices new recipes, wait out SETTLE_SECONDS, run again."""
        comp.cycle()
        for _ in range(cycles):
            self.clock.advance(61)
            report = comp.cycle()
        return report

    def marked(self, slug):
        return MARK in self.fake.recipes[slug]["extras"]

    def status(self):
        return read_status(self.data / "status.json")

    def gets_of(self, slug):
        rid = self.fake.recipes[slug]["id"]
        return sum(1 for r in self.fake.requests if r["method"] == "GET" and r["path"] in
                   (f"/api/recipes/{rid}", f"/api/recipes/{slug}"))

    def self_tests(self):
        return sum(1 for r in self.fake.requests if r["path"] == "/api/parser/ingredients"
                   and r["body"]["ingredients"] == [loop_mod.SELF_TEST_LINE])

    # --- cutoff and finding recipes ---------------------------------------------------

    def test_first_start_sets_cutoff_and_only_new_recipes_are_processed(self):
        old = self.recipe("Old Bread")
        comp = self.companion()
        comp.cycle()
        state = json.loads((self.data / "state.json").read_text())
        self.assertEqual(state["cutoff"], self.fake.recipes[old]["createdAt"].replace("Z", "+00:00"))
        new = self.recipe("New Cake")
        self.settle(comp)
        self.assertTrue(self.marked(new))
        self.assertFalse(self.marked(old))
        status = self.status()
        self.assertTrue(status["healthy"], status["unhealthyReasons"])
        self.assertEqual(status["totalsSinceStart"]["updated"], 1)
        self.assertEqual(status["lastCycle"]["processed"], 1)

    def test_empty_library_includes_everything_later(self):
        comp = self.companion()
        comp.cycle()
        self.assertIsNone(json.loads((self.data / "state.json").read_text())["cutoff"])
        slug = self.recipe("First Recipe")
        self.settle(comp)
        self.assertTrue(self.marked(slug))

    def test_backfill_includes_old_recipes(self):
        old = self.recipe("Old Bread")
        comp = self.companion(backfill=True)
        self.settle(comp)
        self.assertTrue(self.marked(old))

    def test_cutoff_survives_restart(self):
        self.recipe("Old Bread")
        self.companion().cycle()
        cutoff = json.loads((self.data / "state.json").read_text())["cutoff"]
        new = self.recipe("New Cake")
        comp = self.companion()  # restart: the cutoff must not move to the new recipe
        self.settle(comp)
        self.assertEqual(json.loads((self.data / "state.json").read_text())["cutoff"], cutoff)
        self.assertTrue(self.marked(new))

    def test_settle_waits_for_quiet(self):
        comp = self.companion()
        comp.cycle()
        slug = self.recipe("Cake")
        comp.cycle()  # first seen
        self.clock.advance(30)
        comp.cycle()
        self.assertFalse(self.marked(slug), "processed before SETTLE_SECONDS")
        self.fake.recipes[slug]["updatedAt"] = self.fake.now()  # still being edited
        self.clock.advance(40)
        comp.cycle()
        self.assertFalse(self.marked(slug), "an edit must restart the settle time")
        self.clock.advance(61)
        comp.cycle()
        self.assertTrue(self.marked(slug))

    def test_settle_zero_processes_at_once(self):
        comp = self.companion(settle_seconds=0)
        comp.cycle()
        slug = self.recipe("Cake")
        comp.cycle()
        self.assertTrue(self.marked(slug))

    def test_handled_recipes_are_not_fetched_again(self):
        comp = self.companion()
        comp.cycle()
        slug = self.recipe("Cake")
        self.settle(comp)
        gets = self.gets_of(slug)
        for _ in range(3):
            self.clock.advance(120)
            comp.cycle()
        self.assertEqual(self.gets_of(slug), gets)
        # A later edit by someone: fetched once, seen to be marked, not written again.
        patches = self.fake.count("PATCH")
        self.fake.recipes[slug]["updatedAt"] = self.fake.now()
        self.settle(comp, cycles=2)
        self.assertEqual(self.gets_of(slug), gets + 1)
        self.assertEqual(self.fake.count("PATCH"), patches)

    def test_nothing_to_parse_is_remembered(self):
        comp = self.companion()
        comp.cycle()
        slug = self.recipe("Empty", lines=())
        self.settle(comp)
        gets = self.gets_of(slug)
        self.clock.advance(120)
        comp.cycle()
        self.assertEqual(self.gets_of(slug), gets)
        self.assertEqual(self.fake.count("PATCH"), 0)
        self.assertEqual(comp.totals["nothingToDo"], 1)

    def test_max_per_cycle(self):
        comp = self.companion(recipes_per_check=2)
        comp.cycle()
        slugs = [self.recipe(f"Cake {i}") for i in range(3)]
        report = self.settle(comp)
        self.assertEqual(report["processed"], 2)
        self.clock.advance(120)
        comp.cycle()
        self.assertTrue(all(self.marked(s) for s in slugs))

    def test_deleted_meanwhile_is_quiet(self):
        comp = self.companion()
        comp.cycle()
        slug = self.recipe("Cake")
        comp.cycle()
        self.fake.fail_next("GET", f"/api/recipes/{self.fake.recipes[slug]['id']}", 404)
        self.clock.advance(61)
        report = comp.cycle()
        self.assertTrue(report["good"])
        self.assertEqual(report["errors"], 0)

    # --- dry run ----------------------------------------------------------------------

    def test_dry_run_writes_nothing_and_does_not_remember(self):
        comp = self.companion(dry_run=True)
        comp.cycle()
        slug = self.recipe("Cake")
        report = self.settle(comp)
        self.assertEqual(report["processed"], 1)
        self.assertEqual(self.fake.count("PATCH"), 0)
        gets = self.gets_of(slug)
        self.clock.advance(120)
        comp.cycle()
        self.assertEqual(self.gets_of(slug), gets, "a dry run reports each recipe once")
        live = self.companion()  # DRY_RUN switched off and restarted
        self.settle(live)
        self.assertTrue(self.marked(slug))

    # --- skip list and failures -------------------------------------------------------

    def test_locked_recipe_of_another_user_is_skipped(self):
        comp = self.companion()
        comp.cycle()
        slug = self.recipe("Their Cake", owner="someone-else", locked=True)
        self.settle(comp)
        self.assertEqual(self.fake.count("PATCH"), 0)
        self.assertIn(self.fake.recipes[slug]["id"], json.loads((self.data / "state.json").read_text())["skip"])
        gets = self.gets_of(slug)
        self.clock.advance(120)
        comp.cycle()
        self.assertEqual(self.gets_of(slug), gets)
        self.assertEqual(self.notes.sent, [], "a skip is logged, not alerted")
        # Unlocked by its owner (which changes updatedAt): tried again.
        self.fake.recipes[slug]["settings"]["locked"] = False
        self.fake.recipes[slug]["updatedAt"] = self.fake.now()
        self.settle(comp)
        self.assertTrue(self.marked(slug))
        self.assertNotIn(self.fake.recipes[slug]["id"], json.loads((self.data / "state.json").read_text())["skip"])

    def test_forbidden_save_is_skipped(self):
        comp = self.companion()
        comp.cycle()
        slug = self.recipe("Cake")
        self.fake.fail_next("PATCH", "/api/recipes", 403)
        self.settle(comp)
        self.assertFalse(self.marked(slug))
        self.assertEqual(len(comp.state.skip_list), 1)
        self.assertTrue(self.status()["healthy"])

    def test_refused_save_sends_a_message(self):
        comp = self.companion()
        comp.cycle()
        self.recipe("Refused")
        self.fake.fail_next("PATCH", "/api/recipes/", 403)
        self.settle(comp)
        [(title, text)] = [x[:2] for x in self.notes.sent]
        self.assertIn("Skipped Refused: Mealie refused the edit", text)

    def test_a_deleted_recipe_leaves_the_skip_list(self):
        comp = self.companion()
        comp.cycle()
        slug = self.recipe("Locked", owner="someone-else", locked=True)
        self.settle(comp)
        self.assertEqual(len(comp.state.skip_list), 1)
        del self.fake.recipes[slug]
        comp.cycle()
        self.assertEqual(comp.state.skip_list, {})

    # --- new foods --------------------------------------------------------------------

    def problems(self):
        return {p["code"]: p["message"] for p in self.status()["problems"]}

    def test_missing_right_to_add_foods_is_said_even_in_a_dry_run(self):
        self.fake.user["canOrganize"] = False
        comp = self.companion(create_foods="any", dry_run=True)
        comp.cycle()
        self.assertIn("may not add foods", self.problems()["mealie_rights"])
        self.assertTrue(self.status()["healthy"])  # everything else works
        self.fake.user["canOrganize"] = True
        comp.cycle()
        self.assertEqual(self.problems(), {})
        self.fake.user["canOrganize"] = False
        self.companion(create_foods="off").cycle()  # CREATE_FOODS off: nothing to say
        self.assertEqual(self.problems(), {})

    def test_refused_food_is_said_and_the_recipe_needs_a_look(self):
        comp = self.companion(create_foods="any")
        comp.cycle()
        slug = self.recipe("Berries", ["2 cups blackberries"])
        self.fake.fail_next("POST", "/api/foods", 403)
        self.settle(comp)
        recipe = self.fake.recipes[slug]
        self.assertEqual(recipe["recipeIngredient"][0]["note"], "blackberries")
        self.assertEqual([t["name"] for t in recipe["tags"]], ["Needs review"])
        self.assertIn("mealie_rights", self.problems())

    def test_refused_review_tag_leaves_no_foods_behind(self):
        comp = self.companion(create_foods="any")
        comp.cycle()
        self.recipe("Mixed", ["2 cups blackberries", "2-3 cups flour"])
        self.fake.fail_next("POST", "/api/organizers/tags", 403)
        foods = len(self.fake.foods)
        self.settle(comp)
        self.assertEqual(len(self.fake.foods), foods)
        self.assertEqual(len(comp.state.skip_list), 1)

    def test_foods_of_a_recipe_that_was_never_saved_are_named(self):
        comp = self.companion(create_foods="any")
        comp.cycle()
        self.recipe("Stew", ["2 cups turnips"])
        self.fake.fail_next("PATCH", "/api/recipes/", 422, times=3)
        self.settle(comp, cycles=3)
        [entry] = comp.state.skip_list.values()
        self.assertIn("new foods made for it stay in Mealie: turnips", entry["reason"])

    def test_repeated_failure_skips_after_three_attempts_and_alerts_once(self):
        comp = self.companion()
        comp.cycle()
        slug = self.recipe("Cake")
        self.fake.fail_next("PATCH", "/api/recipes", 500, times=3)
        self.settle(comp)
        self.assertEqual(comp.state.skip_list, {})
        self.clock.advance(120)
        comp.cycle()
        self.assertEqual(comp.state.skip_list, {})
        self.clock.advance(120)
        comp.cycle()
        self.assertEqual(len(comp.state.skip_list), 1)
        self.assertEqual(self.notes.titles(), ["Mealie Companion: recipe skipped"])
        self.clock.advance(120)
        comp.cycle()
        self.assertEqual(self.fake.count("PATCH"), 3)
        self.assertFalse(self.marked(slug))
        self.assertTrue(self.status()["healthy"])

    def test_unexpected_error_in_one_recipe_does_not_stop_others(self):
        comp = self.companion()
        comp.cycle()
        bad = self.recipe("Bad Cake")
        good = self.recipe("Good Cake")
        real = loop_mod.process_recipe

        def flaky(client, store, recipe, *a, **kw):
            if recipe["slug"] == bad:
                raise KeyError("surprise")
            return real(client, store, recipe, *a, **kw)

        with mock.patch.object(loop_mod, "process_recipe", flaky), self.assertLogs("companion.loop", "ERROR"):
            report = self.settle(comp)
        self.assertEqual(report["errors"], 1)
        self.assertTrue(self.marked(good))
        self.assertTrue(report["good"])

    def test_edited_meanwhile_retries_later(self):
        comp = self.companion()
        comp.cycle()
        slug = self.recipe("Cake")
        comp.cycle()
        self.clock.advance(61)
        real = self.fake._find_recipe
        calls = {"n": 0}

        def bump(key):  # someone saves the recipe between our read and the edit guard
            r = real(key)
            calls["n"] += 1
            if calls["n"] == 2 and r is not None:
                r["updatedAt"] = self.fake.now()
            return r

        with mock.patch.object(self.fake, "_find_recipe", bump):
            comp.cycle()
        self.assertFalse(self.marked(slug))
        self.settle(comp)
        self.assertTrue(self.marked(slug))

    # --- Mealie and token checks ------------------------------------------------------

    def test_wrong_token_fails_health_at_once_and_alerts_once(self):
        comp = self.companion(token="wrong-token")
        comp.cycle()
        status = self.status()
        self.assertFalse(status["healthy"])
        self.assertIn(TOKEN, [p["code"] for p in status["problems"]])
        self.assertEqual(self.notes.titles(), ["Mealie Companion: problem"])
        self.clock.advance(120)
        comp.cycle()
        self.assertEqual(len(self.notes.sent), 1, "alert once per problem")
        self.assertNotIn("wrong-token", json.dumps(status))
        # The token is fixed (same token now accepted): resolved message.
        self.fake.token = "wrong-token"
        self.clock.advance(120)
        comp.cycle()
        self.assertEqual(self.notes.titles()[-1], "Mealie Companion: resolved")
        self.assertTrue(self.status()["healthy"])

    def test_alert_not_repeated_after_restart(self):
        self.companion(token="wrong-token").cycle()
        self.assertEqual(len(self.notes.sent), 1)
        self.companion(token="wrong-token").cycle()
        self.assertEqual(len(self.notes.sent), 1)

    def test_failed_alert_is_retried(self):
        self.notes.fail = True
        comp = self.companion(token="wrong-token")
        with self.assertLogs("companion.loop", "WARNING"):
            comp.cycle()
        self.notes.fail = False
        self.clock.advance(120)
        comp.cycle()
        self.assertEqual(self.notes.titles(), ["Mealie Companion: problem"])

    def test_short_outage_does_not_alert_long_one_does(self):
        comp = self.companion()
        comp.cycle()
        self.assertTrue(self.status()["healthy"])
        for _ in range(5):  # 10 minutes of Mealie down
            self.fake.fail_next("GET", "/api/app/about", 503)
            self.clock.advance(120)
            comp.cycle()
        status = self.status()
        self.assertTrue(status["healthy"], status["unhealthyReasons"])
        self.assertEqual([p["code"] for p in status["problems"]], [UNREACHABLE])
        self.assertEqual(self.notes.sent, [])
        for _ in range(11):  # past 30 minutes
            self.fake.fail_next("GET", "/api/app/about", "drop")
            self.clock.advance(120)
            comp.cycle()
        self.assertFalse(self.status()["healthy"])
        self.assertEqual(self.notes.titles(), ["Mealie Companion: problem"])
        self.clock.advance(120)
        comp.cycle()  # back
        self.assertTrue(self.status()["healthy"])
        self.assertEqual(self.notes.titles()[-1], "Mealie Companion: resolved")

    def test_redirecting_address_is_a_hard_problem(self):
        self.fake.fail_next("GET", "/api/app/about", ("redirect", "https://login.example.test/"))
        comp = self.companion()
        comp.cycle()
        status = self.status()
        self.assertFalse(status["healthy"])
        self.assertIn("MEALIE_URL", status["problems"][0]["message"])

    def test_token_revoked_mid_cycle(self):
        comp = self.companion()
        comp.cycle()
        self.recipe("Cake")
        comp.cycle()
        self.clock.advance(61)
        self.fake.fail_next("GET", "/api/foods", 401)
        report = comp.cycle()
        self.assertFalse(report["good"])
        self.assertIn(TOKEN, comp.problems)

    def test_untested_version_warns_once_but_keeps_working(self):
        self.fake.version = "v9.9.9"
        comp = self.companion()
        comp.cycle()
        slug = self.recipe("Cake")
        self.settle(comp)
        self.assertTrue(self.marked(slug))
        status = self.status()
        self.assertTrue(status["healthy"])
        self.assertEqual(status["problems"][0]["code"], VERSION)
        self.assertEqual(self.notes.titles(), ["Mealie Companion: warning"])

    # --- self-test --------------------------------------------------------------------

    def test_tries_before_skipping_can_be_changed(self):
        comp = self.companion(attempts_per_recipe=1)
        comp.cycle()
        self.recipe("Cake")
        self.fake.fail_next("PATCH", "/api/recipes", 500, times=3)
        self.settle(comp)
        self.assertEqual((len(comp.state.skip_list), self.fake.count("PATCH")), (1, 1))

    def test_self_test_can_run_more_often(self):
        comp = self.companion(self_test_minutes=5)
        comp.cycle()
        for _ in range(3):
            self.clock.advance(120)
            comp.cycle()
        self.assertEqual(self.self_tests(), 2)

    def test_self_test_runs_at_start_then_hourly(self):
        comp = self.companion()
        comp.cycle()
        self.assertEqual(self.self_tests(), 1)
        for _ in range(29):
            self.clock.advance(120)
            comp.cycle()
        self.assertEqual(self.self_tests(), 1)
        self.clock.advance(120)
        comp.cycle()
        self.assertEqual(self.self_tests(), 2)
        self.assertTrue(self.status()["selfTest"]["ok"])

    def test_failed_self_test_blocks_writing_until_it_passes(self):
        wrong = self.fake._parse("2 cups flour")
        wrong["ingredient"]["quantity"] = 0
        self.fake.parse_results["2 cups flour"] = wrong
        comp = self.companion()
        comp.cycle()
        slug = self.recipe("Cake")
        self.settle(comp)
        self.assertFalse(self.marked(slug))
        status = self.status()
        self.assertFalse(status["healthy"])
        self.assertIn(SELF_TEST, [p["code"] for p in status["problems"]])
        self.assertIn("quantity", status["selfTest"]["detail"])
        self.assertEqual(self.notes.titles(), ["Mealie Companion: problem"])
        del self.fake.parse_results["2 cups flour"]
        self.clock.advance(120)
        comp.cycle()  # retried every cycle while failing
        self.assertTrue(self.marked(slug))
        self.assertTrue(self.status()["healthy"])
        self.assertEqual(self.notes.titles()[-1], "Mealie Companion: resolved")

    def test_self_test_unknown_id_fails(self):
        wrong = self.fake._parse("2 cups flour")
        wrong["ingredient"]["unit"]["id"] = "not-a-real-id"
        self.fake.parse_results["2 cups flour"] = wrong
        comp = self.companion()
        comp.cycle()
        self.assertIn("unit id", comp.self_test["detail"])

    def test_parser_error_fails_self_test(self):
        self.fake.fail_next("POST", "/api/parser/ingredients", 500)
        comp = self.companion()
        comp.cycle()
        self.assertIn(SELF_TEST, comp.problems)

    # --- writing stopped --------------------------------------------------------------

    def test_wrong_save_stops_all_writing_across_restart_until_resumed(self):
        comp = self.companion()
        comp.cycle()
        first = self.recipe("Cake One")
        second = self.recipe("Cake Two")
        self.fake.patch_mutator = lambda r: r["recipeIngredient"].pop()
        self.settle(comp)
        self.fake.patch_mutator = None
        self.assertEqual(self.fake.count("PATCH"), 1, "nothing written after a wrong answer")
        self.assertFalse(self.marked(second))
        status = self.status()
        self.assertFalse(status["healthy"])
        self.assertIsNotNone(status["writesStopped"])
        self.assertIn(WRITES_STOPPED, [p["code"] for p in status["problems"]])
        self.assertEqual(self.notes.titles(), ["Mealie Companion: problem"])

        comp = self.companion()  # restart: still stopped
        self.clock.advance(120)
        comp.cycle()
        self.assertEqual(self.fake.count("PATCH"), 1)
        self.assertFalse(self.status()["healthy"])
        self.assertEqual(len(self.notes.sent), 1, "no second alert after the restart")

        self.assertTrue(resume_writes(self.data))
        self.clock.advance(120)
        comp.cycle()
        self.assertFalse((self.data / STOP_FILE).exists())
        self.assertTrue(self.marked(second))
        self.assertEqual(self.fake.count("PATCH"), 2)
        self.assertTrue(self.status()["healthy"])
        self.assertEqual(self.notes.titles()[-1], "Mealie Companion: resolved")

    # --- state file -------------------------------------------------------------------

    def test_lost_state_is_not_guessed(self):
        comp = self.companion()
        comp.cycle()
        (self.data / "state.json").unlink()
        self.recipe("Cake")
        comp = self.companion()  # restart with the state gone
        self.settle(comp)
        self.assertEqual(self.fake.count("PATCH"), 0)
        self.assertFalse((self.data / "state.json").exists(), "must not silently make a new cutoff")
        status = self.status()
        self.assertFalse(status["healthy"])
        self.assertEqual(status["problems"][0]["code"], STATE)
        self.assertIn("set-cutoff", status["problems"][0]["message"])
        # The owner sets a cutoff (what set-cutoff will do); the running service picks it up.
        repaired = State.load(self.data)
        repaired.set_cutoff(None, reason="owner", now=self.clock())
        repaired.save()
        self.settle(comp)
        self.assertNotIn(STATE, comp.problems)
        self.assertEqual(self.fake.count("PATCH"), 1)

    def test_a_request_for_a_cutoff_that_is_no_time_is_ignored(self):
        self.recipe("Old")
        comp = self.companion()
        comp.cycle()
        cutoff = State.load(self.data).cutoff
        for bad in ("1.12.2026", "yesterday", "2999-01-01", 5, ""):
            (self.data / "set-cutoff.json").write_text(json.dumps({"cutoff": bad}))
            self.settle(comp)
            self.assertEqual(State.load(self.data).cutoff, cutoff, bad)
            self.assertFalse((self.data / "set-cutoff.json").exists())
        self.assertEqual(self.fake.count("PATCH"), 0)

    def test_unreadable_state_is_left_alone(self):
        self.companion().cycle()
        (self.data / "state.json").write_text("{ broken")
        comp = self.companion()
        self.settle(comp)
        self.assertEqual((self.data / "state.json").read_text(), "{ broken")
        self.assertIn(STATE, comp.problems)

    def test_mealie_down_at_first_start_is_not_a_lost_cutoff(self):
        self.fake.fail_next("GET", "/api/app/about", 503)
        self.companion().cycle()  # status.json now exists, no cutoff yet
        comp = self.companion()
        comp.cycle()
        self.assertNotIn(STATE, comp.problems)
        self.assertIn("cutoff", json.loads((self.data / "state.json").read_text()))

    def test_files_are_private(self):
        self.companion().cycle()
        for name in ("state.json", "status.json"):
            self.assertEqual((self.data / name).stat().st_mode & 0o777, 0o640)

    # --- unexpected trouble -----------------------------------------------------------

    def test_bug_in_cycle_is_soft_and_recovers(self):
        comp = self.companion()
        with mock.patch.object(comp, "_list_candidates", side_effect=RuntimeError("bug")), \
                self.assertLogs("companion.loop", "ERROR"):
            comp.cycle()
        self.assertEqual(comp.problems[CYCLE_ERROR].level, SOFT)
        self.clock.advance(120)
        comp.cycle()
        self.assertNotIn(CYCLE_ERROR, comp.problems)

    def test_run_stops_on_request(self):
        comp = self.companion()
        comp.config = dataclasses.replace(comp.config, poll_seconds=3600)
        thread = threading.Thread(target=comp.run)
        thread.start()
        for _ in range(100):
            if comp.last_cycle:
                break
            threading.Event().wait(0.02)
        comp.stop.set()
        thread.join(5)
        self.assertFalse(thread.is_alive())
        self.assertTrue(comp.last_cycle["good"])


class CheckNowTest(unittest.TestCase):
    """An access key can ask for a check now; otherwise the loop waits for POLL_SECONDS."""

    def running(self, poll=3600):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        config = Config(dry_run=False, mealie_url="http://127.0.0.1:9", token="t", data_dir=Path(tmp.name), poll_seconds=poll)
        comp = Companion(config, MealieClient(config.mealie_url, config.token))
        cycles = threading.Semaphore(0)
        comp.cycle = lambda: cycles.release()
        thread = threading.Thread(target=comp.run, daemon=True)
        thread.start()
        self.addCleanup(lambda: (comp.stop.set(), thread.join(5)))
        self.assertTrue(cycles.acquire(timeout=5))
        return comp, cycles, thread

    def test_asked_for(self):
        comp, cycles, _ = self.running()
        self.assertFalse(cycles.acquire(timeout=0.3))
        comp.check_now.set()
        self.assertTrue(cycles.acquire(timeout=3))
        self.assertFalse(cycles.acquire(timeout=1.5))  # once, then it waits again
        self.assertFalse(comp.check_now.is_set())

    def test_asked_for_during_a_check_gives_another_one(self):
        comp, cycles, _ = self.running()
        asked = []

        def cycle():
            if not asked:
                asked.append(1), comp.check_now.set()
            cycles.release()
        comp.cycle = cycle
        comp.check_now.set()
        self.assertTrue(cycles.acquire(timeout=3))
        self.assertTrue(cycles.acquire(timeout=3))

    def test_stopping_is_quick_and_the_normal_wait_still_works(self):
        comp, cycles, thread = self.running(poll=1)
        self.assertTrue(cycles.acquire(timeout=3))
        comp.config = dataclasses.replace(comp.config, poll_seconds=3600)
        time.sleep(1.2)
        start = time.monotonic()
        comp.stop.set()
        thread.join(5)
        self.assertFalse(thread.is_alive())
        self.assertLess(time.monotonic() - start, 1)


class LockTest(unittest.TestCase):
    def test_second_copy_refused_and_lock_released(self):
        with tempfile.TemporaryDirectory() as tmp:
            first = acquire_lock(Path(tmp))
            with self.assertRaises(AlreadyRunning) as ctx:
                acquire_lock(Path(tmp))
            self.assertIn("pid", str(ctx.exception))
            first.close()
            acquire_lock(Path(tmp)).close()

    def test_lock_file_alone_is_not_used_before(self):
        with tempfile.TemporaryDirectory() as tmp:
            acquire_lock(Path(tmp)).close()
            self.assertTrue(State.load(Path(tmp)).usable)


class HealthTest(unittest.TestCase):
    NOW = datetime(2026, 12, 13, 12, 0, 0, tzinfo=timezone.utc)

    def status(self, **kw):
        base = {"startedAt": "2026-12-13T11:59:00Z", "lastGoodCycle": "2026-12-13T11:58:00Z",
                "staleSeconds": 1800, "problems": []}
        return {**base, **kw}

    def test_healthy(self):
        self.assertEqual(evaluate(self.status(), self.NOW), (True, []))

    def test_missing_status(self):
        healthy, reasons = evaluate(None, self.NOW)
        self.assertFalse(healthy)
        self.assertIn("no status", reasons[0])

    def test_hard_problem_fails_at_once_soft_does_not(self):
        hard = {"code": TOKEN, "level": HARD, "message": "token rejected"}
        soft = {"code": UNREACHABLE, "level": SOFT, "message": "down"}
        self.assertEqual(evaluate(self.status(problems=[hard]), self.NOW), (False, ["token rejected"]))
        self.assertTrue(evaluate(self.status(problems=[soft]), self.NOW)[0])

    def test_stale(self):
        healthy, reasons = evaluate(self.status(lastGoodCycle="2026-12-13T11:20:00Z"), self.NOW)
        self.assertFalse(healthy)
        self.assertIn("40 min", reasons[0])

    def test_start_grace_then_stale(self):
        self.assertTrue(evaluate(self.status(lastGoodCycle=None), self.NOW)[0])
        healthy, _ = evaluate(self.status(lastGoodCycle=None, startedAt="2026-12-13T10:00:00Z"), self.NOW)
        self.assertFalse(healthy)

    def test_garbage(self):
        self.assertFalse(evaluate(self.status(startedAt="x", lastGoodCycle=5), self.NOW)[0])

    def test_healthcheck_command(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch("sys.stdout"):
            env = {"DATA_DIR": tmp}
            self.assertEqual(healthcheck(env), 1)
            now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
            (Path(tmp) / "status.json").write_text(json.dumps(self.status(startedAt=now, lastGoodCycle=now)))
            self.assertEqual(healthcheck(env), 0)
            bad = self.status(startedAt=now, lastGoodCycle=now,
                              problems=[{"code": WRITES_STOPPED, "level": HARD, "message": "stopped"}])
            (Path(tmp) / "status.json").write_text(json.dumps(bad))
            self.assertEqual(healthcheck(env), 1)


if __name__ == "__main__":
    unittest.main()
