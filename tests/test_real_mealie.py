"""The test of real Mealie releases, tested itself: against the fake Mealie, whole and with one thing broken at a time."""

import contextlib
import io
import json
import os
import re
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import yaml

from tests import mealie_release as release
from tests import real_mealie as real
from tests.fake_mealie import FakeMealie, backup_zip

WORKFLOW = Path(__file__).parent.parent / ".github" / "workflows" / "mealie-release.yml"
GITHUB = {"GITHUB_REPOSITORY": "someone/Companion", "GITHUB_SERVER_URL": "https://github.com", "GITHUB_RUN_ID": "7"}


class NewMealie(FakeMealie):
    """As its container starts: only the default admin. A backup holds as many recipes as there are."""

    def __init__(self, change=None):
        super().__init__()
        self.user = self.add_person("admin", real.PASSWORD, admin=True)
        self.user["email"] = real.ADMIN
        self.change = change  # (method, path, status, answer) -> (status, answer)

    def add_backup(self, *args, **kwargs):
        self.backup_file = backup_zip(len(self.recipes))
        return super().add_backup(*args, **kwargs)

    def route(self, method, path, query, auth, body):
        status, answer = super().route(method, path, query, auth, body)
        return self.change(method, path, status, answer) if self.change else (status, answer)


def writes(fake):
    return [r["path"] for r in fake.requests if r["method"] != "GET" and r["path"] != "/api/auth/token"]


class Base(unittest.TestCase):
    def mealie(self, change=None):
        fake = NewMealie(change).start()
        self.addCleanup(fake.stop)
        return fake

    def go(self, fake, **more):
        self.said = []
        return real.run(fake.url, **{"throwaway": True, "say": self.said.append, **more})


class Works(Base):
    def test_all_checks_pass_with_the_fake(self):
        out = Path(self.enterContext(tempfile.TemporaryDirectory()))
        fake = self.mealie()
        with contextlib.redirect_stdout(io.StringIO()) as said, mock.patch.dict(os.environ, MEALIE_TOKEN="never-used", MEALIE_URL="http://192.0.2.1"):
            code = real.main([fake.url, "--throwaway", "--expect", "v3.33.0", "--summary", str(out / "s.md"), "--result", str(out / "r.json")])
        self.assertEqual(code, 0, said.getvalue())
        result = json.loads((out / "r.json").read_text())
        self.assertEqual([c["name"] for c in result["checks"]][1:], [name for name, _ in real.CHECKS])
        self.assertEqual({c["result"] for c in result["checks"]}, {"ok"})
        self.assertIn("Mealie v3.33.0 works with Companion", (out / "s.md").read_text())
        self.assertNotIn("Bearer never-used", {r["auth"] for r in fake.requests})
        self.assertEqual(fake.backups, [])


class Broken(Base):
    def caught(self, check, change=None, fake=None, **more):
        """This check fails, and one that has nothing to do with it still runs and passes."""
        fake = fake or self.mealie(change)
        other = "Cookbook that fills itself by a tag"
        result = self.go(fake, only=(check, other), **more)
        found = {c["name"]: c for c in result["checks"]}
        self.assertEqual((result["outcome"], found[check]["result"], found[other]["result"]), ("failed", "failed", "ok"), self.said)
        return found[check]["why"]

    def test_a_field_with_another_name(self):
        def change(method, path, status, answer):
            if path == "/api/recipes" and method == "GET":
                for r in answer["items"]:
                    r["changedAt"] = r.pop("updatedAt")
            return status, answer
        self.assertIn("missing updatedAt", self.caught("Recipe list, order and search", change))

    def test_a_save_that_drops_extras(self):
        fake = self.mealie()
        fake.patch_mutator = lambda recipe: recipe.update(extras={})
        self.assertIn("extras", self.caught("Saving a part leaves the rest alone", fake=fake))

    def test_a_save_that_loses_the_links_of_steps(self):
        fake = self.mealie()
        fake.patch_mutator = lambda recipe: [s.update(ingredientReferences=[]) for s in recipe["recipeInstructions"]]
        self.assertIn("links from steps", self.caught("Saving a part leaves the rest alone", fake=fake))

    def test_a_save_that_does_not_move_the_time(self):
        def change(method, path, status, answer):
            if isinstance(answer, dict) and "recipeIngredient" in answer:
                answer["updatedAt"] = "2026-01-01T00:00:00Z"
            return status, answer
        self.assertIn("updatedAt", self.caught("Saving a part leaves the rest alone", change))

    def test_the_wrong_order(self):
        def change(method, path, status, answer):
            if path == "/api/recipes" and method == "GET":
                answer["items"].reverse()
            return status, answer
        self.assertIn("order", self.caught("Recipe list, order and search", change))

    def test_a_filter_or_search_that_is_ignored(self):
        for ignored, words in (("queryFilter", "made after"), ("search", "nowhere")):
            with self.subTest(ignored):
                fake = self.mealie()
                route = fake.route
                fake.route = lambda m, p, q, a, b, route=route, ignored=ignored: route(m, p, {k: v for k, v in q.items() if k != ignored}, a, b)
                self.assertIn(words, self.caught("Recipe list, order and search", fake=fake))

    def test_another_answer_of_the_parser(self):
        def renamed(method, path, status, answer):
            return (status, [{"input": x["input"], "result": x["ingredient"]} for x in answer]) if path == "/api/parser/ingredients" else (status, answer)

        def no_ids(method, path, status, answer):
            if path == "/api/parser/ingredients":
                for x in answer:
                    x["ingredient"]["food"] = {"name": (x["ingredient"]["food"] or {}).get("name")}
            return status, answer
        self.assertIn("missing ingredient", self.caught("Ingredient parser", renamed))
        self.assertIn("without its id", self.caught("Ingredient parser", no_ids))

    def test_a_backup_that_fails_or_is_damaged(self):
        self.assertIn("500", self.caught("Backup: make, open and delete", lambda m, p, s, a: (500, {"detail": "no"}) if (m, p) == ("POST", "/api/admin/backups") else (s, a)))
        fake = self.mealie()
        add = fake.add_backup
        fake.add_backup = lambda *a, **k: (add(*a, **k), setattr(fake, "backup_file", b"PK no zip"))[0]
        self.assertIn("Damaged", self.caught("Backup: make, open and delete", fake=fake))

    def test_a_save_that_loses_an_amount(self):
        fake = self.mealie()
        fake.patch_mutator = lambda recipe: [line.update(quantity=0) for line in recipe["recipeIngredient"]]
        self.assertIn("quantity differs", self.caught("Everything Companion writes, and undo", fake=fake))

    def test_the_process_does_not_trust_this_mealie(self):
        def change(method, path, status, answer):
            if path == "/api/parser/ingredients":
                for x in answer:
                    x["ingredient"]["quantity"] += x["input"] == "2 cups flour"
            return status, answer
        self.assertIn("Companion is not healthy", self.caught("The service: a new recipe from start to undo", change))

    def test_another_version_than_was_started(self):
        self.assertIn("v3.99.0", self.caught("Version and signed-in user", expected="v3.99.0"))

    def test_without_recipes_the_rest_is_said_to_be_not_checked(self):
        fake = self.mealie(lambda m, p, s, a: (500, {"detail": "no"}) if (m, p) == ("GET", "/api/foods") else (s, a))
        with mock.patch("companion.httpclient.pause"):
            result = self.go(fake, only=("Version and signed-in user", "Tags and categories"))
        self.assertEqual([c["result"] for c in result["checks"]], ["failed", "ok", "not checked"])


class MayWe(Base):
    def refused(self, fake, words, **more):
        result = self.go(fake, **more)
        self.assertEqual(result["outcome"], "refused")
        self.assertIn(words, result["why"])
        self.assertEqual((writes(fake), result["checks"]), ([], []))
        self.assertIn("Nothing was tested or changed", self.said[-1])

    def test_without_the_flag(self):
        fake = self.mealie()
        self.refused(fake, "--throwaway", throwaway=False)
        self.assertEqual(fake.requests, [])
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(real.main([fake.url]), 1)

    def test_a_mealie_in_use(self):
        fake = self.mealie()
        fake.add_recipe("Family Soup")
        self.refused(fake, "has recipes")
        fake = self.mealie()
        fake.add_backup()
        self.refused(fake, "has backups")
        fake = self.mealie()
        fake.people[0]["password"] = "changed"
        self.refused(fake, "can't sign in")
        self.refused(self.mealie(lambda m, p, s, a: (403, {}) if p == "/api/admin/backups" else (s, a)), "could not see")

    def test_only_this_computer(self):
        for url in ("http://192.168.1.5:9925", "http://mealie.example.com", "http://127.0.0.1.example.com", "http://127.0.0.1@example.com", "https://127.0.0.1",
                    "http://127.0.0.1/mealie", "http://0.0.0.0:9000", "http://[::", "http://127.0.0.1:x", "127.0.0.1:9925", ""):
            with self.subTest(url), mock.patch.object(real, "MealieClient", side_effect=AssertionError("asked")):
                self.assertEqual(real.run(url, throwaway=True, say=lambda _: None)["outcome"], "refused")
        for url in ("http://127.0.0.1:9925/", "http://localhost:9925", "http://[::1]:9925"):
            self.assertEqual(real.loopback_address(url), url.rstrip("/"))

    def test_not_started_is_not_the_same_as_does_not_work(self):
        fake = NewMealie().start()
        fake.stop()
        result = self.go(fake)
        self.assertEqual(result["outcome"], "not_run")
        self.assertIn("could not be tested", self.said[-1])
        self.assertIn("says nothing about Companion", real.markdown(result))

    def test_going_away_halfway_is_not_a_result(self):
        fake = self.mealie()
        with mock.patch.object(real, "_still_there", return_value=False):
            fake.fail_next("GET", "/api/users/self", 500, times=9)
            with mock.patch("companion.httpclient.pause"):
                result = self.go(fake, only=("Version and signed-in user", "Tags and categories"))
        self.assertEqual(result["outcome"], "not_run")
        self.assertIn("Version and signed-in user", result["why"])


def issue(title, number=5, login=release.BOT, **more):
    return {"number": number, "title": title, "user": {"login": login}, "labels": [{"name": "bug"}, {"name": "later"}], **more}


class Releases(unittest.TestCase):
    TESTED = ("v3.9.0", "v3.33.0")

    def test_versions(self):
        for good in ("v3.33.0", "v10.0.12"):
            self.assertTrue(release.is_version(good))
        for bad in ("3.33.0", "v3.33", "v3.33.0-beta.1", "v3.33.0\n", "v3.33.0; ls", "v3.33.٣", "nightly", "", None):
            self.assertFalse(release.is_version(bad), bad)

    def test_what_is_tested(self):
        plan = lambda event, latest="v3.34.0", asked="", issues=(): release.versions_to_test(event, latest, asked, list(issues), self.TESTED)  # noqa: E731
        self.assertEqual(plan("schedule"), ["v3.34.0"])
        self.assertEqual(plan("schedule", "v3.33.0"), [])
        for title in release.titles("v3.34.0").values():
            self.assertEqual(plan("schedule", issues=[issue(title, state="closed")]), [])
            self.assertEqual(plan("schedule", issues=[issue(title, login="a-stranger")]), ["v3.34.0"])
        self.assertEqual(plan("schedule", issues=[issue(release.titles("v3.34.1")["passed"])]), ["v3.34.0"])
        self.assertEqual(plan("workflow_dispatch", asked="v3.33.0"), ["v3.33.0"])
        self.assertEqual(plan("push"), ["v3.33.0", "v3.34.0"])
        self.assertEqual(plan("push", "v3.33.0"), ["v3.33.0"])
        for latest, asked in (("v4.0.0-rc.1", ""), ("v3.34.0", "$(ls)")):
            with self.assertRaises(ValueError):
                plan("workflow_dispatch", latest, asked)

    def result(self, outcome, version="v3.34.0", why="PATCH `x` @someone [link](http://example.com)"):
        bad = outcome == "failed"
        return {"version": version, "outcome": outcome, "why": "", "notes": [], "checks": [{"name": "Ingredient parser", "result": "failed" if bad else "ok", "why": why if bad else ""}]}

    def test_a_new_issue(self):
        made = release.report(self.result("passed"), [], "https://run", self.TESTED)
        self.assertEqual((made["number"], made["fields"]["title"], made["fields"]["labels"]),
                         (None, "Mealie v3.34.0 works with Companion: add it to the tested versions", ["enhancement"]))
        self.assertIn("add `v3.34.0` to `TESTED_MEALIE_VERSIONS`", made["fields"]["body"])
        made = release.report(self.result("failed"), [], "https://run", self.TESTED)
        self.assertEqual((made["fields"]["title"], made["fields"]["labels"]), ("Mealie v3.34.0 does not work with Companion yet", ["bug"]))
        self.assertIn("❌ Ingredient parser: `PATCH 'x' @someone [link](http://example.com)`", made["fields"]["body"])

    def test_nothing_is_said_twice(self):
        for outcome in ("passed", "failed"):
            for state in ("open", "closed"):
                self.assertIsNone(release.report(self.result(outcome), [issue(release.titles("v3.34.0")[outcome], state=state)], "", self.TESTED))

    def test_another_result_changes_the_same_issue(self):
        made = release.report(self.result("passed"), [issue(release.titles("v3.34.0")["failed"], 9)], "", self.TESTED)
        self.assertEqual((made["number"], made["fields"]["state"], made["fields"]["labels"]), (9, "open", ["enhancement", "later"]))

    def test_no_issue(self):
        for result in (self.result("not_run"), self.result("refused"), self.result("passed", "v3.33.0"), self.result("failed", "nightly"), {}):
            self.assertIsNone(release.report(result, [], "", self.TESTED))

    def test_the_commands(self):
        folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        output, asked = folder / "output", []

        def gh(*args, send=None):
            asked.append((args, send))
            return {"tag_name": "v99.0.0"} if args[0].endswith("releases/latest") else [[]]
        with mock.patch.object(release, "gh", gh), contextlib.redirect_stdout(io.StringIO()):
            env = {**GITHUB, "GITHUB_EVENT_NAME": "schedule", "GITHUB_OUTPUT": str(output)}
            self.assertEqual(release.main(["plan"], env), 0)
            self.assertEqual(output.read_text(), 'versions=["v99.0.0"]\n')
            self.assertEqual(release.main(["plan"], {**env, "ASKED": "v1.0.0 && ls"}), 1)
            (folder / "result-v99.0.0").mkdir()
            (folder / "result-v99.0.0" / "result-v99.0.0.json").write_text(json.dumps(self.result("failed", "v99.0.0")))
            self.assertEqual(release.main(["report", str(folder)], env), 0)
        self.assertEqual(asked[-1][0], ("-X", "POST", "repos/someone/Companion/issues"))
        self.assertIn("https://github.com/someone/Companion/actions/runs/7", asked[-1][1]["body"])


class Workflow(unittest.TestCase):
    def test_rights_and_no_outside_text_in_a_shell_line(self):
        jobs = yaml.safe_load(WORKFLOW.read_text())
        self.assertEqual(jobs["permissions"], {"contents": "read"})
        self.assertEqual([n for n, j in jobs["jobs"].items() if (j.get("permissions") or {}).get("issues") == "write"], ["report"])
        for job in jobs["jobs"].values():
            for part in job["steps"]:
                self.assertNotIn("${{", part.get("run", ""))
        self.assertIsNone(re.search(r"\bsecrets\.", WORKFLOW.read_text()))


if __name__ == "__main__":
    unittest.main()
