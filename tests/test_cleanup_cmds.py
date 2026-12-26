"""Clean-up commands end to end: fake Mealie + fake AI. Recipes are written for these tests."""

import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from companion.__main__ import main
from companion.cleanup_feature import TASK, SuggestionStore, request_data
from companion.mealie import MealieClient
from companion.waiting import count_waiting, list_waiting
from companion.writer import MARKERS
from tests.fake_ai import FakeAI, chat
from tests.fake_mealie import TOKEN, FakeMealie

STEPS = ["mix butter and sugar good until creamy",
         "add the flour then bake 12 minutes at 350°F",
         "Preheat nothing, grease the pan first."]
GOOD = {"steps": [{"text": "Grease the pan.", "from": [3]},
                  {"text": "Mix the butter and sugar until creamy.", "from": [1]},
                  {"text": "Add the flour. Bake at 350°F for 12 minutes.", "from": [2]}],
        "additions": []}


class CleanupCommandTests(unittest.TestCase):
    def setUp(self):
        self.fake = FakeMealie().start()
        self.addCleanup(self.fake.stop)
        self.ai = FakeAI().__enter__()
        self.addCleanup(self.ai.__exit__)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.data = Path(tmp.name)
        self.slug = self.fake.add_recipe("Butter Cake", ["1 cup butter", "1 cup sugar", "2 cups flour"],
                                         steps=STEPS)["slug"]
        rec = self.fake.recipes[self.slug]
        rec["recipeInstructions"][1]["title"] = "Bake"
        rec["recipeInstructions"][1]["ingredientReferences"] = [{"referenceId": rec["recipeIngredient"][2]["referenceId"]}]
        self.env = {"MEALIE_URL": self.fake.url, "MEALIE_TOKEN": TOKEN, "DRY_RUN": "false", "DATA_DIR": str(self.data),
                    "LOG_LEVEL": "WARNING", "AI_BASE_URL": self.ai.url, "AI_MODEL": "fake-model"}

    def cli(self, *argv, **env):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            code = main(list(argv), {**self.env, **env})
        return code, out.getvalue()

    def steps(self):
        return self.fake.recipes[self.slug]["recipeInstructions"]

    def test_the_oven_never_goes_on_before_a_long_wait(self):
        dough, bake = "Mix the flour and butter. Cover and chill for 4 to 12 hours.", "Heat the oven to 300°F. Bake for 40 minutes."
        wrong = [{"text": "Preheat the oven to 300°F.", "from": [2]}, {"text": "Mix the flour and butter.", "from": [1]},
                 {"text": "Cover and chill for 4 to 12 hours.", "from": [1]}, {"text": "Bake for 40 minutes.", "from": [2]}]
        for texts, right in (([dough, bake], False), (["Heat the oven to 300°F.", dough, "Bake for 40 minutes."], True)):
            slug = self.fake.add_recipe("Butter Bars", ["1 cup butter", "2 cups flour"], steps=texts)["slug"]
            steps = wrong if not right else [{"text": "Preheat the oven to 300°F.", "from": [1]}, *({**x, "from": [2]} for x in wrong[1:3]), {**wrong[3], "from": [3]}]
            self.ai.replies.append(json.dumps({"steps": steps, "additions": []}))
            code, out = self.cli("suggest", slug)
            self.assertEqual("the oven would go on before a long wait" in out, not right, out)
            self.assertEqual(code == 0, right, out)

    def test_a_wait_after_the_oven_is_no_reason_to_refuse(self):
        heat = "Preheat the oven to 350°F."
        for use, wait in (("Put the dish in the oven at 350°F for 30 minutes.", "Cool for 1 hour."), ("Slide it into the oven at 350°F for 40 minutes.", "Cool completely."),
                          ("Cook in the oven at 350°F for 30 minutes.", "Chill overnight."), ("The cake is baked at 350°F for 30 minutes.", "Cool completely.")):
            slug = self.fake.add_recipe("Batter Cake", ["1 cup butter", "2 cups flour"], steps=["Mix the batter well.", use, wait])["slug"]
            new = [(heat, 2), ("Mix the batter well.", 1), (use, 2), (wait, 3)]
            self.ai.replies.append(json.dumps({"steps": [{"text": t, "from": [n]} for t, n in new], "additions": []}))
            code, out = self.cli("suggest", slug)
            self.assertEqual(code, 0, out)

    def test_splitting_a_sentence_does_not_move_the_oven(self):
        heat, soft, mix, bake = "Preheat the oven to 350°F.", "Let the butter come to room temperature.", "Mix it with the sugar.", "Bake for 20 minutes."
        chill = "Chill the dough for 4 hours."
        for old, new, right in (
                ([f"{heat} Let the butter come to room temperature, mix it with the sugar, bake for 20 minutes."], [(heat, 1), (soft, 1), (mix, 1), (bake, 1)], True),
                (["Preheat the oven to 350°F and bring the butter to room temperature.", "Mix the butter with the sugar and bake for 20 minutes."],
                 [(heat, 1), ("Bring the butter to room temperature.", 1), ("Mix the butter with the sugar and bake for 20 minutes.", 2)], True),
                ([chill, f"{heat} {soft} {bake}"], [(heat, 2), (chill, 1), (soft, 2), (bake, 2)], False)):  # another wait than the recipe's own
            slug = self.fake.add_recipe("Sugar Bars", ["1 cup butter", "2 cups sugar"], steps=old)["slug"]
            self.ai.replies.append(json.dumps({"steps": [{"text": t, "from": [n]} for t, n in new], "additions": []}))
            code, out = self.cli("suggest", slug)
            self.assertEqual(code == 0, right, out)
            self.assertEqual("the oven would go on before a long wait" in out, not right, out)

    def test_suggest_show_apply_undo(self):
        before = [s["text"] for s in self.steps()]
        self.ai.replies.append(json.dumps(GOOD))
        code, out = self.cli("suggest", self.slug)
        self.assertEqual(code, 0, out)
        self.assertIn("Suggested:", out)
        self.assertIn("1. (from 3) Grease the pan.", out)
        self.assertIn("Words not in the original", out)
        self.assertEqual(self.fake.count("PATCH"), 0)

        code, out = self.cli("show")
        self.assertIn(self.slug, out)
        code, out = self.cli("show", self.slug)
        self.assertIn("[Bake] Add the flour", out)

        code, out = self.cli("apply", self.slug)
        self.assertEqual(code, 0, out)
        steps = self.steps()
        self.assertEqual([s["text"] for s in steps], [x["text"] for x in GOOD["steps"]])
        self.assertEqual(steps[2]["title"], "Bake")
        self.assertEqual(len(steps[2]["ingredientReferences"]), 1)
        self.assertIn(MARKERS["cleanup"], self.fake.recipes[self.slug]["extras"])
        self.assertEqual(self.cli("show")[1].strip(), "No suggestions waiting.")

        code, out = self.cli("undo", self.slug)
        self.assertEqual(code, 0, out)
        self.assertEqual([s["text"] for s in self.steps()], before)

    def tag_names(self):
        return [t["name"] for t in self.fake.recipes[self.slug].get("tags") or []]

    def test_apply_adds_ai_tag_and_undo_removes_it(self):
        self.ai.replies.append(json.dumps(GOOD))
        self.cli("suggest", self.slug)
        code, out = self.cli("apply", self.slug)
        self.assertEqual(code, 0, out)
        self.assertIn("'AI enhanced'", out)
        self.assertEqual(self.tag_names(), ["AI enhanced"])
        code, out = self.cli("undo", self.slug)
        self.assertEqual(code, 0, out)
        self.assertEqual(self.tag_names(), [])

    def test_ai_tag_can_be_renamed_or_turned_off(self):
        self.ai.replies.append(json.dumps(GOOD))
        self.cli("suggest", self.slug)
        self.cli("apply", self.slug, AI_TAG="Tidied by AI")
        self.assertEqual(self.tag_names(), ["Tidied by AI"])
        self.cli("undo", self.slug)
        self.ai.replies.append(json.dumps(GOOD))
        self.cli("suggest", self.slug)
        code, out = self.cli("apply", self.slug, AI_TAG="")
        self.assertEqual(code, 0, out)
        self.assertEqual(self.tag_names(), [])

    def test_damaged_files_stop_nothing(self):
        self.ai.replies.append(json.dumps(GOOD))
        self.cli("suggest", self.slug)
        store = SuggestionStore(self.data)
        [good] = store.waiting()
        rid = good["recipeId"]
        for damaged in ("{broken", "[]", '{"name": "x"}', json.dumps({**good, "oldSteps": "x"}),
                        json.dumps({**good, "reply": []})):
            with self.subTest(damaged=damaged[:30]):
                store.path(rid).write_text(damaged)
                self.assertEqual(count_waiting(self.data), 0)
                self.assertEqual(list_waiting(self.data), [])
                self.assertEqual(self.cli("show"), (0, "No suggestions waiting.\n"))
        self.assertEqual(len(list(store.root.glob("*.damaged*"))), 5)  # each one kept

        store.save({k: v for k, v in good.items() if k != "newSteps"})
        code, out = self.cli("apply", self.slug)
        self.assertEqual((code, self.fake.count("PATCH")), (3, 0), out)

        (store.root / "log").mkdir(exist_ok=True)
        (store.root / "log" / f"20261201T000000.000000Z-{rid}-rejected.json").write_text("{broken")
        self.assertFalse(store.was_rejected(rid, good["basedOnUpdatedAt"]))
        store.save(good)
        store.moved(rid, good["basedOnUpdatedAt"], "later")
        self.assertEqual(store.get(rid)["basedOnUpdatedAt"], "later")

    def test_edit_during_apply_is_refused_in_words(self):
        self.ai.replies.append(json.dumps(GOOD))
        self.cli("suggest", self.slug)
        real = MealieClient.get_recipe

        def edited_right_after(client, slug):
            out = real(client, slug)
            MealieClient.get_recipe = real
            self.fake.recipes[self.slug]["updatedAt"] = "2030-01-01T00:00:00+00:00"
            return out

        with mock.patch.object(MealieClient, "get_recipe", edited_right_after):
            code, out = self.cli("apply", self.slug)
        self.assertEqual((code, self.fake.count("PATCH")), (3, 0), out)
        self.assertIn("Refused", out)
        self.assertEqual(len(SuggestionStore(self.data).waiting()), 1)

    def test_dry_run_apply_creates_no_tag(self):
        self.ai.replies.append(json.dumps(GOOD))
        self.cli("suggest", self.slug)
        self.cli("apply", self.slug, DRY_RUN="true")
        self.assertEqual(self.fake.count("POST"), 0)

    def test_dry_run_apply_changes_nothing_and_keeps_suggestion(self):
        self.ai.replies.append(json.dumps(GOOD))
        self.cli("suggest", self.slug)
        code, out = self.cli("apply", self.slug, DRY_RUN="true")
        self.assertEqual(code, 0, out)
        self.assertIn("DRY_RUN is on", out)
        self.assertEqual(self.fake.count("PATCH"), 0)
        self.assertIn(self.slug, self.cli("show")[1])

    def test_bad_suggestion_is_thrown_away(self):
        bad = json.loads(json.dumps(GOOD))
        bad["steps"][2]["text"] = "Add the flour. Bake at 375°F for 15 minutes."
        self.ai.replies.append(json.dumps(bad))
        code, out = self.cli("suggest", self.slug)
        self.assertEqual(code, 3, out)
        self.assertIn("time lost or changed: 12 min", out)
        self.assertIn("temperature not in the recipe: 375 f", out)
        self.assertEqual(self.cli("show")[1].strip(), "No suggestions waiting.")
        logs = list((self.data / "suggestions" / "log").glob("*-failed-checks.json"))
        self.assertEqual(len(logs), 1)

    def test_failed_suggestion_text_is_shown(self):
        bad = json.loads(json.dumps(GOOD))
        bad["steps"][2]["text"] = "Add the flour. Bake at 375°F for 12 minutes."
        self.ai.replies.append(json.dumps(bad))
        code, out = self.cli("suggest", self.slug)
        self.assertIn("Bake at 375°F", out)
        self.assertIn("Failed checks:", out)
        log = next((self.data / "suggestions" / "log").glob("*-failed-checks.json"))
        self.assertIn("reply", json.loads(log.read_text()))

    def test_no_change(self):
        same = {"steps": [{"text": t, "from": [n]} for n, t in enumerate(STEPS, 1)], "additions": []}
        self.ai.replies.append(json.dumps(same))
        code, out = self.cli("suggest", self.slug)
        self.assertEqual(code, 0, out)
        self.assertIn("suggests no changes", out)
        self.assertEqual(self.cli("show")[1].strip(), "No suggestions waiting.")

    def test_cut_off_reply(self):
        self.ai.replies += [chat('{"steps": [', finish="length")] * 2  # it is asked once more
        code, out = self.cli("suggest", self.slug)
        self.assertEqual(code, 3)
        self.assertIn("cut off", out)

    def test_apply_refuses_after_an_edit(self):
        self.ai.replies.append(json.dumps(GOOD))
        self.cli("suggest", self.slug)
        rec = self.fake.recipes[self.slug]
        rec["recipeInstructions"][0]["text"] = "Cream the butter and sugar."
        rec["updatedAt"] = self.fake.now()
        code, out = self.cli("show", self.slug)
        self.assertIn("apply will refuse", out)
        code, out = self.cli("apply", self.slug)
        self.assertEqual(code, 3)
        self.assertIn("changed after the suggestion", out)
        self.assertEqual(self.fake.count("PATCH"), 0)

    def test_reject(self):
        self.ai.replies.append(json.dumps(GOOD))
        self.cli("suggest", self.slug)
        code, out = self.cli("reject", self.slug)
        self.assertEqual(code, 0, out)
        self.assertEqual(self.cli("apply", self.slug)[0], 3)
        self.assertEqual(self.fake.count("PATCH"), 0)
        self.assertEqual(self.cli("reject", self.slug)[0], 3)

    def test_ai_off(self):
        code, out = self.cli("suggest", self.slug, AI_BASE_URL="", AI_MODEL="")
        self.assertEqual(code, 3)
        self.assertIn("the AI is off", out)

    def test_ai_asleep(self):
        self.ai.__exit__()
        code, out = self.cli("suggest", self.slug)
        self.assertEqual(code, 1)
        self.assertIn("Not now", out)

    def test_request_shape(self):
        self.ai.replies.append(json.dumps(GOOD))
        self.cli("suggest", self.slug)
        body = self.ai.requests[0]["body"]
        self.assertTrue(body["messages"][0]["content"].startswith(TASK))
        data = json.loads(body["messages"][1]["content"])["data"]
        self.assertEqual(data["steps"][1], {"number": 2, "title": "Bake", "text": STEPS[1]})
        self.assertEqual(data["ingredients"], [{"number": 1, "text": "1 cup butter"}, {"number": 2, "text": "1 cup sugar"},
                                               {"number": 3, "text": "2 cups flour"}])
        self.assertLessEqual(body["max_tokens"], 2048)

    def test_eval_cleanup(self):
        other = self.fake.add_recipe("Plain Toast", ["1 slice bread"], steps=["toast the bread 3 minutes"])["slug"]
        self.ai.replies.append(json.dumps(GOOD))
        self.ai.replies.append(json.dumps({"steps": [{"text": "Toast the bread for 4 minutes.", "from": [1]}],
                                           "additions": []}))
        f = self.data / "list.txt"
        f.write_text(f"{self.slug}\n{other}\nno-such-recipe\n")
        report = self.data / "r.md"
        code, out = self.cli("eval", "cleanup", str(f), "--out", str(report))
        self.assertEqual(code, 0, out)
        text = report.read_text()
        self.assertIn("passed: 1", text)
        self.assertIn("failed the checks: 1", text)
        self.assertIn("could not be read: 1", text)
        self.assertIn("time not in the recipe: 4 min", text)
        self.assertIn("Toast the bread for 4 minutes.", text)  # the failed text is in the report
        self.assertEqual(self.fake.count("PATCH"), 0)
        self.assertFalse(list((self.data).glob("suggestions/*.json")))


if __name__ == "__main__":
    unittest.main()
