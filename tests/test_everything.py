"""Every feature switched on at once, with the fakes: rounds of the loop settle, nothing is done twice, no feature
undoes or re-triggers another, and every waiting card can be approved."""

import json
import re
import unittest
from datetime import timezone
from unittest import mock

from companion import easy, waiting
from companion.ai import AiClient
from companion.store import SnapshotStore, utc_now
from companion.writer import UndoRefused, undo
from companion.config import copy_docker_values, load_config
from companion.web import waiting_page
from companion.web.app import create_app
from companion.web.site import Site
from companion.web.waiting_page import saved_item
from tests import test_loop_ai
from tests.fake_ai import chat
from tests.test_web import HOME, PASSWORD, TOKEN, Browser

STEPS = ["Melt the butter in a pot. Stir in the sugar.",
         "Add the flour and mix until smooth. Do not overmix.",
         "Pour into a 9x13-inch pan. Bake at 350°F for 30 minutes."]


def sentences(text):
    return [s for s in re.split(r"(?<=[.!?])\s+", text.strip()) if s]


def smart(body):
    """An AI that answers every kind of question the way a careful one would."""
    schema = body["response_format"]["json_schema"]["name"]
    data = json.loads(body["messages"][1]["content"])["data"]
    if schema == "recipe_steps":
        out = [{"text": s, "from": [x["number"]]} for x in data["steps"] for s in sentences(x["text"])]
        return {"steps": out, "additions": []}
    if schema == "easy":
        return {"steps": [{"number": x["number"], "actions": sentences(x["text"])} for x in data["steps"]],
                "tools": [], "prepare": []}
    if schema == "step_names":
        words = {1: "Melt butter", 2: "Mix flour", 3: "Bake"}
        sections = "sections" in body["response_format"]["json_schema"]["schema"]["properties"]
        return {"names": [{"step": n, "name": words.get(n, "Cook")} for n in data["nameTheseSteps"]],
                **({"sections": []} if sections else {})}
    if schema == "recipe_tags":
        return {"time": {"prepMinutes": 0, "cookMinutes": 0, "totalMinutes": 0}, "categories": [],
                "tags": ["Baking"], "newNames": []}
    return {}


class Smart(list):
    """``FakeAI.replies``: whatever is asked, ``smart`` answers it."""

    def __init__(self, ai):
        super().__init__()
        self.ai = ai

    def __bool__(self):
        return True

    def pop(self, index=0):
        return chat(json.dumps(smart(self.ai.requests[-1]["body"])))


class AllOnTest(unittest.TestCase):
    companion, later, chats = (test_loop_ai.AiStageTest.companion, test_loop_ai.AiStageTest.later,
                               test_loop_ai.AiStageTest.chats)

    def setUp(self):
        test_loop_ai.AiStageTest.setUp(self)
        self.ai.replies = Smart(self.ai)
        self.fake.add_tag("Baking")
        self.fake.add_unit("tablespoon", "tablespoons")

    def all_on(self, **changes):
        return self.companion(**{
            "cleanup": True, "ai_tags": True, "step_names": "all", "step_sections": True, "measure_steps": True,
            "measure_lines": "amount", "measure_lines_always": True, "measure_note": True, "title_remove_words": "The Best", "title_apply": "auto",
            "easy": True, "easy_for": "new", "easy_sync": "auto", "easy_sync_where": "both", "mealie_backup": "daily",
            "tag_cleanup": "approve", **changes})

    def add(self, comp, name):
        comp.cycle()
        return self.fake.add_recipe(name, ["1 cup butter", "1 cup sugar", "2 cups flour"], steps=STEPS)

    def rounds(self, comp, n=8):
        for _ in range(n):
            self.later(comp, 3)

    def quiet(self, comp, n=4):
        """Nothing more is written, asked or said."""
        before = self.marks()
        self.rounds(comp, n)
        self.assertEqual(self.marks(), before)

    def marks(self):
        writes = [(r["method"], r["path"]) for r in self.fake.requests
                  if r["method"] in ("PATCH", "PUT", "DELETE") or "duplicate" in r["path"]]
        return len(writes), self.chats(), len(self.notes.sent)

    def approve_everything(self, comp, order=1):
        """Each waiting card, the way the Waiting page does it. {kind: what was said}"""
        said = {}
        for _ in range(30):
            items = [i for i in waiting.list_waiting(self.data) if i.id not in said][::order]
            if not items:
                break
            item = items[0]
            saved = saved_item(self.data, item.id)
            try:
                said[item.id] = waiting_page.approve(comp.config, comp.client, item.id, waiting_page.mark(saved))
            except waiting_page.CantDo as exc:
                said[item.id] = str(exc)
            self.rounds(comp, 2)
        return said

    def test_a_new_recipe_settles_and_every_card_can_be_approved_in_any_order(self):
        for order, name in ((1, "The Best Cake"), (-1, "The Best Pie")):
            comp = self.all_on()
            r = self.add(comp, name)
            self.rounds(comp, 12)
            self.quiet(comp)
            kinds = sorted(i.kind for i in waiting.list_waiting(self.data))
            self.assertTrue(kinds)
            said = self.approve_everything(comp, order)
            self.rounds(comp, 6)
            left = [(i.kind, i.id) for i in waiting.list_waiting(self.data)]
            self.assertEqual(left, [], said)
            self.assertIn("easy:" + r["id"], said, said)
            made = [x for x in self.fake.recipes.values() if x["name"] == f"{name[9:]} (Easy to follow)"]
            self.assertEqual(len(made), 1, said)
            self.quiet(comp)

    def test_companions_own_write_remakes_a_waiting_version_once(self):
        comp = self.all_on(cleanup=False, step_names="off", measure_steps=False, measure_lines="off",
                           measure_note=False, easy_for="chosen", ai_tags=False)
        r = self.add(comp, "Cake")
        self.rounds(comp, 3)
        store = easy.EasyStore(self.data)
        easy.suggest(AiClient(self.ai.url, 'fake-model'), store, comp.client.get_recipe(r["id"]))
        later = self.all_on(cleanup=False, step_names="off", ai_tags=False, easy_for="chosen")
        later.state.measure_later(r["id"], "Cake")
        later._measure_stage()
        saved = store.get(r["id"])
        self.assertTrue(saved["remake"])
        self.assertEqual(easy.card(saved)["remaking"], easy.REMAKING)
        with self.assertRaisesRegex(easy.CleanupRefused, "being made again"):
            easy.apply(later.client, SnapshotStore(self.data), store, later.client.get_recipe(r["id"]))
        asked = self.chats()
        self.rounds(later, 4)
        self.assertEqual(self.chats(), asked + 1)
        saved = store.get(r["id"])
        self.assertNotIn("remake", saved)
        self.assertIn("350°F (175°C)", " ".join(i["text"] for i in saved["items"]))
        easy.apply(later.client, SnapshotStore(self.data), store, later.client.get_recipe(r["id"]))

    def test_a_write_that_changes_nothing_it_uses_lets_the_version_follow(self):
        comp = self.all_on(cleanup=False, ai_tags=False, measure_steps=False, measure_lines="off",
                           measure_note=False, step_names="off", title_remove_words="", easy_for="chosen")
        r = self.add(comp, "The Best Cake")
        self.rounds(comp, 3)
        store = easy.EasyStore(self.data)
        easy.suggest(AiClient(self.ai.url, 'fake-model'), store, comp.client.get_recipe(r["id"]))
        later = self.all_on(cleanup=False, measure_steps=False, measure_lines="off", measure_note=False,
                            easy_for="chosen")
        later.state.ai_wait(r["id"], name="The Best Cake", now=later.now())
        later.state.title_later(r["id"], "The Best Cake")
        asked = sum(x["body"]["response_format"]["json_schema"]["name"] == "easy" for x in self.ai.requests)
        self.rounds(later, 4)
        waiting_page.approve(later.config, later.client, "names:" + r["id"],
                             waiting_page.mark(saved_item(self.data, "names:" + r["id"])))
        saved = store.get(r["id"])
        self.assertNotIn("remake", saved)
        self.assertEqual(saved["name"], "Cake")
        self.assertEqual(
            sum(x["body"]["response_format"]["json_schema"]["name"] == "easy" for x in self.ai.requests), asked)
        easy.apply(later.client, SnapshotStore(self.data), store, later.client.get_recipe(r["id"]))

    def test_step_names_still_fit_after_the_measurements_go_in(self):
        comp = self.all_on(cleanup=False, ai_tags=False, measure_steps=False, measure_lines="off",
                           measure_note=False, easy=False)
        r = self.add(comp, "Cake")
        self.rounds(comp, 3)
        key = "names:" + r["id"]
        self.assertIsNotNone(saved_item(self.data, key))
        later = self.all_on(cleanup=False, ai_tags=False, easy=False)
        later.state.measure_later(r["id"], "Cake")
        self.rounds(later, 2)
        self.assertIn("(23x33 cm)", json.dumps(self.fake.recipes["cake"], ensure_ascii=False))
        waiting_page.approve(later.config, later.client, key, waiting_page.mark(saved_item(self.data, key)))
        self.assertEqual(self.fake.recipes["cake"]["recipeInstructions"][0]["summary"], "Melt butter")

    def test_a_version_asked_while_companion_writes_follows_that_write(self):
        comp = self.all_on(cleanup=False, ai_tags=False, step_names="off", easy_for="chosen", measure_steps=False,
                           measure_lines="off", measure_note=False)
        r = self.add(comp, "Cake")
        self.rounds(comp, 3)
        store = easy.EasyStore(self.data)
        later = self.all_on(cleanup=False, ai_tags=False, step_names="off", easy_for="chosen")
        made = easy.make

        def while_writing(*args, **more):
            answer = made(*args, **more)
            later.state.measure_later(r["id"], "Cake")
            later._measure_stage()
            return answer

        with mock.patch.object(easy, "make", while_writing):
            easy.suggest(AiClient(self.ai.url, 'fake-model'), store, comp.client.get_recipe(r["id"]))
        self.assertTrue(store.get(r["id"])["remake"])

    def test_a_removed_copy_is_not_suggested_again_after_the_recipe_is_changed(self):
        comp = self.all_on(cleanup=False)
        r = self.add(comp, "Cake")
        self.rounds(comp, 8)
        self.approve_everything(comp)
        copy = [x for x in self.fake.recipes.values() if x["name"].endswith("(Easy to follow)")][0]
        undo(comp.client, SnapshotStore(self.data), copy["id"])
        live = self.fake.recipes["cake"]
        live["recipeInstructions"][0]["text"] += " Stir again."
        live["updatedAt"] = self.fake.now()
        self.rounds(comp, 6)
        comp.state.ai_wait(r["id"], name="Cake", now=self.clock())
        self.rounds(comp, 4)
        self.assertNotIn("easy:" + r["id"], [i.id for i in waiting.list_waiting(self.data)])

    def test_undoing_everything_keeps_what_was_undone_and_nothing_is_done_again(self):
        real = type("Now", (), {"__call__": lambda s: utc_now(), "advance": lambda s, n: None})()
        self.clock = real  # the pages write with the real time, and History sorts by it
        comp = self.all_on(tag_cleanup="off", easy=False)
        r = self.add(comp, "The Best Cake")
        for _ in range(3):
            self.rounds(comp, 4)
            self.approve_everything(comp)
        store = SnapshotStore(self.data)
        for _ in range(12):
            try:
                undo(comp.client, store, r["id"])
            except UndoRefused:
                break
        self.rounds(comp, 6)
        self.quiet(comp, 6)
        self.assertEqual(self.fake.recipes[r["slug"]]["name"] if r["slug"] in self.fake.recipes else
                         comp.client.get_recipe(r["id"])["name"], "The Best Cake")
        self.assertEqual(waiting.list_waiting(self.data), [])

    def test_the_pages_escape_recipe_text_and_count_the_same_everywhere(self):
        comp = self.all_on(cleanup=False, title_apply="ask", easy_for="chosen", measure_steps=False,
                           measure_lines="off", measure_note=False)
        evil = "<img src=x onerror=alert(1)>"
        comp.cycle()
        r = self.fake.add_recipe(f"The Best Cake {evil}", [f"1 cup butter {evil}"],
                                 steps=[f"Melt the butter in a pot {evil}.", "Add the flour and mix."])
        self.rounds(comp, 4)
        easy.suggest(AiClient(self.ai.url, "fake-model"), easy.EasyStore(self.data), comp.client.get_recipe(r["id"]))
        self.fake.add_person("alex", PASSWORD, admin=True)
        copy_docker_values(load_config({"DATA_DIR": str(self.data), "MEALIE_URL": self.fake.url, "MEALIE_TOKEN": TOKEN,
                                        "DRY_RUN": "false", "EASY": "true",
                                        "AI_BASE_URL": self.ai.url, "AI_MODEL": "fake-model"}))
        page = Browser(create_app(Site(self.data, tz=timezone.utc, now=self.clock)).test_client(),
                       "10.0.0.50", HOME)
        self.assertEqual(page.sign_in("alex").status_code, 303)
        items = waiting.list_waiting(self.data)
        kinds = {i.kind for i in items}
        self.assertTrue({"easy", "titles"} <= kinds, kinds)
        for path in ("/waiting", "/", "/easy", "/history"):
            text = page.get(path).get_data(as_text=True)
            self.assertNotIn(evil, text, path)
        text = page.get("/waiting").get_data(as_text=True)
        self.assertEqual(text.count('class="card wait"'), len(items))
        self.assertEqual(waiting.count_waiting(self.data), len(items))
        for path in ("/waiting", "/easy", "/server"):
            answer = page.raw_post(path, {"do": "approve", "id": items[0].id})
            self.assertEqual(answer.status_code, 400, path)  # no form token: nothing happens
        self.assertEqual(len(waiting.list_waiting(self.data)), len(items))

    def test_a_dry_run_writes_nothing_and_every_card_works_after_it_is_off(self):
        comp = self.all_on(dry_run=True, title_apply="ask", cleanup_auto=True)
        self.add(comp, "The Best Cake")
        self.rounds(comp, 8)
        self.assertEqual(self.marks()[0], 0)
        self.quiet(comp)
        comp = self.all_on(title_apply="ask")
        self.rounds(comp, 8)
        self.quiet(comp)
        ai = AiClient(self.ai.url, "fake-model")
        items = waiting.list_waiting(self.data)
        for item in items:  # two tabs: the second one still has the card as it was
            seen = waiting_page.mark(saved_item(self.data, item.id))
            if item.kind in ("steps", "names", "easy"):
                self.clock.advance(1)
                waiting_page.suggest_again(comp.config, ai, comp.client, item.id)
                if waiting_page.mark(saved_item(self.data, item.id)) != seen:
                    with self.assertRaises(waiting_page.CantDo):
                        waiting_page.approve(comp.config, comp.client, item.id, seen)
            seen = waiting_page.mark(saved_item(self.data, item.id))
            waiting_page.reject(comp.config, item.id, seen)
            with self.assertRaises(waiting_page.CantDo):
                waiting_page.approve(comp.config, comp.client, item.id, seen)
        self.rounds(comp, 8)  # the measurements waited for the clearer steps: they go in now
        self.quiet(comp)

    def test_approve_all_leaves_what_is_read_one_by_one(self):
        comp = self.all_on(cleanup=False, title_apply="ask", approve_all="everything", easy_for="new",
                           measure_steps=False, measure_lines="off", measure_note=False)
        self.add(comp, "The Best Cake")
        self.rounds(comp, 6)
        items = waiting.list_waiting(self.data)
        kinds = waiting_page.all_at_once(comp.config)
        chosen = [(i.id, waiting_page.mark(saved_item(self.data, i.id))) for i in items if i.kind in kinds]
        self.assertTrue(chosen)
        self.assertNotIn("easy", kinds)
        out = waiting_page.approve_all(comp.config, comp.client, chosen, lambda: None, str)
        self.assertFalse(out.get("bad"), out)
        self.assertEqual({i.kind for i in waiting.list_waiting(self.data)}, {"easy"})
