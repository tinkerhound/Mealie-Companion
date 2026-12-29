"""/api/v1/ with an access key: what it gives, what each switch opens, and every way around them we could think of."""

import json
import re
import threading
import time
import unittest
from datetime import timedelta, timezone
from unittest import mock

from companion import __version__, ai_pause, release, tagsettings as ts
from companion.access_keys import ASK_PER_DAY, CHECK, PAUSE, PER_MINUTE, PREFIX, SUGGEST, TASKS, TEST
from companion.ai import AiClient
from companion.cleanup_feature import SuggestionStore, suggest
from companion.config import load_saved, save_changes
from companion.history import ACCESS_KEYS, ADMIN, TAG_CREATED, ActivityLog, note_change
from companion.options import SECRET_KEYS
from companion.state import iso
from companion.store import write_json
from companion.waiting import list_waiting
from companion.web import api
from companion.web.api import CHECK_EVERY, KEY_TRIES, KEY_WAIT, LookingClient
from tests.fake_ai import FakeAI
from tests.fake_mealie import TOKEN
from tests.test_tagging import reply
from tests.test_web import NOW, PASSWORD, WebTest

STEPS = ["mix butter and sugar good until creamy", "add the flour then bake 12 minutes at 350°F",
         "Preheat nothing, grease the pan first."]
GOOD = {"steps": [{"text": "Grease the pan.", "from": [3]}, {"text": "Mix the butter and sugar until creamy.", "from": [1]},
                  {"text": "Add the flour. Bake at 350°F for 12 minutes.", "from": [2]}], "additions": []}
LOOK = ["/api/v1/", "/api/v1/status", "/api/v1/settings", "/api/v1/waiting", "/api/v1/history", "/api/v1/jobs", "/api/v1/openapi.json"]
START = {CHECK: ("/api/v1/check", None), SUGGEST: ("/api/v1/suggest", {"recipe": "cake", "what": "steps"}),
         TEST: ("/api/v1/tests", {"kind": "parse", "recipes": ["cake"]}), PAUSE: ("/api/v1/ai", {"state": "back"})}


class ApiTest(WebTest):
    def start(self, *can, outside=False, **env):
        self.ai = FakeAI()
        self.ai.__enter__()
        self.addCleanup(self.ai.__exit__)
        self.connected(**{"AI_BASE_URL": self.ai.url, "AI_MODEL": "m", "AI_API_KEY": "ai-secret-key",
                          "NOTIFY_URL": "ntfy://h/secret-topic", **env})
        self.key, self.text = self.page.keys.make("Script", can, outside)
        self.addCleanup(lambda text=self.text: self.assertNotIn(text, self.logs.getvalue()))  # whatever happens
        for name in ("Cake", "Bread", "Pie"):
            self.fake.add_recipe(name, ["1 cup butter", "1 cup sugar", "2 cups flour"], steps=STEPS)
        self.fake.requests.clear()
        return self.ask

    def ask(self, path, body=None, *, key=None, post=False, address="10.0.0.50", base="http://10.0.0.2:9926", **headers):
        key = self.text if key is None else key
        if key:
            headers = {"Authorization": f"Bearer {key}", **headers}
        more = {"base_url": base, "headers": headers, "environ_base": {"REMOTE_ADDR": address}}
        client = self.app.test_client()
        return client.post(path, json=body, **more) if post or body is not None else client.get(path, **more)

    def done(self, r):
        """The finished job of this answer."""
        self.assertEqual(r.status_code, 202, r.text)
        end = time.monotonic() + 15
        while time.monotonic() < end:
            job = self.ask(f"/api/v1/jobs/{r.json['id']}").json
            if job["state"] != "running":
                return job
            time.sleep(0.02)
        raise AssertionError("still running")

    def writes(self):
        return [(r["method"], r["path"]) for r in self.fake.requests
                if r["method"] != "GET" and r["path"] not in ("/api/parser/ingredients", "/api/auth/token")]

    def suggestion(self, slug="cake"):
        self.ai.replies.append(json.dumps(GOOD))
        config = load_saved(self.data)
        suggest(AiClient.from_config(config), SuggestionStore(self.data), self.page._client(self.fake.url, config.token).get_recipe(slug))


class LookTests(ApiTest):
    def test_status_is_flat_and_always_the_same_names(self):
        ask = self.start()
        starting = ask("/api/v1/status").json
        self.assertEqual((starting["state"], starting["healthy"], starting["last_check"]), ("starting", None, None))
        write_json(self.data / "status.json", {
            "lastGoodCycle": iso(NOW), "lastCycle": {"at": iso(NOW)}, "startedAt": iso(NOW), "staleSeconds": 1800,
            "mealieVersion": "v3.33.0", "ai": {"stage": "on", "answering": True}, "problems": []})
        self.suggestion()
        r = ask("/api/v1/status")
        good = r.json
        self.assertEqual((good["state"], good["healthy"], good["waiting"], good["waiting_steps"], good["mealie"], good["ai"],
                          good["last_check"], good["dry_run"]), ("ok", True, 1, 1, "connected", "ready", iso(NOW), False))
        self.assertEqual(set(good), set(starting))
        self.assertTrue(all(v is None or isinstance(v, (str, int, bool)) for k, v in good.items() if k != "ai_can"))  # that one is a list of words
        self.assertEqual(r.headers["Cache-Control"], "no-store")
        self.assertNotIn("Set-Cookie", r.headers)
        self.assertNotIn("Access-Control-Allow-Origin", r.headers)
        write_json(self.data / "status.json", {"lastGoodCycle": iso(NOW), "staleSeconds": 1800, "problems": [
            {"code": "x", "level": "warning", "message": "small"}, {"code": "token", "level": "hard", "message": "B" * 400}]})
        bad = ask("/api/v1/status")
        self.assertEqual((bad.status_code, bad.json["state"], bad.json["mealie"], len(bad.json["problem"])), (200, "problem", "refused", 250))
        self.assertTrue(bad.json["problem"].startswith("B"))  # the worst one first

    def test_status_survives_damaged_files(self):
        ask = self.start()
        (self.data / "status.json").write_text("{")
        (self.data / "suggestions").mkdir()
        (self.data / "suggestions" / "0a.json").write_text("{")
        r = ask("/api/v1/status")
        self.assertEqual((r.status_code, r.json["state"], r.json["waiting"]), (200, "starting", 0))
        self.assertTrue((self.data / "suggestions" / "0a.json.damaged").exists())

    def test_settings_without_secrets(self):
        ask = self.start(AI_BASE_URL="http://user:hidden-pass@ai.local:1/v1")
        r = ask("/api/v1/settings")
        self.assertEqual(r.json["settings"]["PARSER"], "nlp")
        self.assertEqual(r.json["settings"]["AI_BASE_URL"], "http://***@ai.local:1/v1")
        self.assertEqual(set(r.json["secrets_set"]), {"MEALIE_TOKEN", "AI_API_KEY", "NOTIFY_URL"})
        self.assertFalse(set(SECRET_KEYS) & set(r.json["settings"]))

    def test_no_secret_in_any_answer(self):
        ask = self.start(AI_BASE_URL="http://user:hidden-pass@ai.local:1/v1")
        for path in LOOK:
            for secret in (TOKEN, "ai-secret-key", "secret-topic", "hidden-pass", self.text, self.key.hash):
                self.assertNotIn(secret, ask(path).text, path)

    def test_waiting_has_the_whole_suggestion(self):
        ask = self.start()
        self.suggestion(), self.suggestion("bread")
        r = ask("/api/v1/waiting").json
        self.assertEqual((r["total"], [i["recipe"] for i in r["items"]]), (2, ["cake", "bread"]))
        s = r["items"][0]["suggestion"]
        self.assertEqual([x["text"] for x in s["old"]], STEPS)
        self.assertEqual([x["text"] for x in s["new"]], [x["text"] for x in GOOD["steps"]])
        self.assertEqual(len(ask("/api/v1/waiting?limit=1").json["items"]), 1)

    def test_waiting_of_one_kind(self):
        ask = self.start()
        self.suggestion()
        self.assertEqual([ask(f"/api/v1/waiting?kind={k}").json["total"] for k in ("steps", "tags", "")], [1, 0, 1])
        for kind in api.KINDS:
            self.assertEqual(ask(f"/api/v1/waiting?kind={kind}").status_code, 200)
        self.assertEqual(ask("/api/v1/waiting?kind=nope").json["error"], "bad_request")

    def test_history_since(self):
        ask = self.start()
        for hours in (3, 2, 1):
            ActivityLog(self.data).add(TAG_CREATED, now=NOW - timedelta(hours=hours), name=f"T{hours}")
        at = [i["at"] for i in ask("/api/v1/history").json["items"]]
        names = lambda since: [i["name"] for i in ask(f"/api/v1/history?since={since}").json["items"]]
        self.assertEqual((len(at), names(at[1]), names(at[0])), (3, ["T1"], []))  # with its own time, so + for the zone
        self.assertEqual(names(at[2].replace("+", "%2B")), ["T1", "T2"])
        self.assertEqual(names("2000-01-01T00:00:00Z"), ["T1", "T2", "T3"])
        self.assertEqual(ask("/api/v1/history?since=yesterday").json["error"], "bad_request")

    def test_limits_are_checked(self):
        ask = self.start()
        for bad in ("0", "-1", "x", "1.5", "", "9999999", "٣"):
            self.assertEqual(ask(f"/api/v1/history?limit={bad}").status_code, 400, bad)
        self.assertEqual(ask("/api/v1/history?limit=99999").status_code, 200)

    def test_history_without_names_and_admin_things(self):
        ask = self.start()
        log = ActivityLog(self.data)
        log.add(TAG_CREATED, name="Picnic", who="Robin", whoId="u1", by="web")
        note_change(self.data, "people-changed", ["Robin may approve"], need=ADMIN)
        note_change(self.data, "settings-changed", ["Dry run: on"], need="settings")
        folder = self.data / "snapshots" / "r-1"
        write_json(folder / "20261215T120000.000000Z-tags.json", {
            "recipeId": "r-1", "slug": "cake", "name": "Cake", "feature": "tags", "status": "written", "by": "web",
            "who": "Robin", "whoId": "u1", "old": {"tags": []}, "sent": {"tags": [{"name": "Easy"}]}})
        r = ask("/api/v1/history")
        self.assertEqual({i["name"] for i in r.json["items"]}, {"Picnic", "Cake"})
        self.assertNotIn("Robin", r.text)
        self.assertNotIn("u1", r.text)
        self.assertNotIn("Dry run", r.text)
        self.assertEqual(next(i for i in r.json["items"] if i["name"] == "Cake")["added"], ["Easy"])

    def test_first_use_once_in_history(self):
        ask = self.start()
        for _ in range(5):
            ask("/api/v1/status")
        events = ActivityLog(self.data).recent(kind=ACCESS_KEYS)
        self.assertEqual([(e["lines"], e["by"], e["who"], e["need"]) for e in events],
                         [(["First use of the key Script"], "key", "Script", ADMIN)])

    def test_looking_works_when_nothing_can_be_written(self):
        ask = self.start()
        with mock.patch("companion.access_keys.write_text", side_effect=OSError("full")):
            self.assertEqual(ask("/api/v1/status").status_code, 200)

    def test_looking_never_asks_mealie_or_the_ai(self):
        ask = self.start()
        for path in LOOK:
            self.assertEqual(ask(path).status_code, 200, path)
        self.assertEqual((self.fake.requests, self.ai.requests), ([], []))


class BreakInTests(ApiTest):
    def test_without_a_good_key_everything_is_closed(self):
        ask = self.start(*TASKS)
        gone, gone_text = self.page.keys.make("Gone", list(TASKS), True)
        self.page.keys.remove(gone.id)
        paths = [r.rule.replace("<job_id>", "x") for r in self.app.url_map.iter_rules() if r.endpoint.startswith("api_")]
        self.assertGreater(len(paths), 10)
        for path in (*paths, "/api", "/api/", "/api/v2/status", "/api/v1/approve"):
            for key in ("", "x", PREFIX, self.text[:-1], self.text.lower(), gone_text, self.key.hash, self.key.id, TOKEN):
                for post in (False, True):
                    r = ask(path, key=key, post=post)
                    self.assertIn(r.status_code, (401, 429), (path, key))
                    self.assertEqual(set(r.json), {"error", "message"})
        self.assertFalse(self.page.check_now.is_set())
        self.assertEqual((self.fake.requests, self.ai.requests), ([], []))

    def test_other_ways_to_send_a_key_do_not_count(self):
        self.start()
        for headers in ({"Authorization": self.text}, {"Authorization": f"Basic {self.text}"}, {"Authorization": f"Bearer {self.text} x"},
                        {"X-Api-Key": self.text}, {"Cookie": f"companion_session={self.text}"}, {"Authorization": "Bearer"}):
            self.assertEqual(self.ask("/api/v1/status", key="", **headers).status_code, 401, headers)

    def test_a_key_in_the_address_is_refused_even_with_a_good_header(self):
        ask = self.start()
        for path in (f"/api/v1/status?key={self.text}", f"/api/v1/status?{self.text}", f"/api/v1/jobs/{self.text}"):
            r = ask(path)
            self.assertEqual((r.status_code, r.json["error"]), (400, "key_in_address"))
            self.assertNotIn(self.text, r.text + self.logs.getvalue())

    def test_a_key_is_not_a_sign_in(self):
        self.start(*TASKS, outside=True)
        b = self.browser()
        for rule in self.app.url_map.iter_rules():
            if rule.endpoint in ("static", "sign_in", "sign_out") or rule.endpoint.startswith("api_"):
                continue
            path = re.sub(r"<[^>]+>", "x", rule.rule)
            r = b.get(path, Authorization=f"Bearer {self.text}")
            self.assertEqual((r.status_code, r.headers["Location"]), (302, "/sign-in"), path)
            if "POST" in rule.methods:
                r = b.raw_post(path, {"do": "approve"}, Authorization=f"Bearer {self.text}")
                self.assertIn(r.status_code, (302, 400), path)

    def test_a_sign_in_is_not_a_key(self):
        self.start()
        b = self.signed_in()
        sid = b.client.get_cookie("companion_session", "10.0.0.2").value
        for path in LOOK:
            self.assertEqual(b.get(path).status_code, 401, path)
            self.assertEqual(b.get(path, Authorization=f"Bearer {sid}").status_code, 401, path)
        self.assertEqual(b.raw_post("/api/v1/check", {}).status_code, 401)

    def test_strange_addresses_do_not_get_around_the_check(self):
        self.start()
        for path in ("//api/v1/status", "/api//v1/status", "/API/v1/status", "/api/v1/../v1/status", "/static/../api/v1/status",
                     "/api/v1/status/", "/%61pi/v1/status", "/sign-in/../api/v1/status", "/api/v1/status;x"):
            r = self.ask(path, key="")
            self.assertNotEqual(r.status_code, 200, path)
            self.assertNotIn("waiting_steps", r.text)

    def test_nothing_that_decides_exists(self):
        ask = self.start(*TASKS, outside=True)
        self.suggestion()
        item = list_waiting(self.data)[0].id
        for word in ("approve", "reject", "undo", "restore", "backup", "settings", "keys", "people", "waiting", "history", "status"):
            for path in (f"/api/v1/{word}", f"/api/v1/{word}/{item}", f"/api/v1/waiting/{item}/{word}"):
                self.assertEqual(ask(path, {"id": item, "do": "approve", "DRY_RUN": "false"}).status_code,
                                 405 if path in LOOK else 404, path)
        for method in ("put", "patch", "delete"):
            for path in LOOK:
                r = getattr(self.app.test_client(), method)(path, base_url="http://10.0.0.2:9926", headers={
                    "Authorization": f"Bearer {self.text}"}, environ_base={"REMOTE_ADDR": "10.0.0.50"})
                self.assertIn(r.status_code, (404, 405))
        self.assertEqual(len(list_waiting(self.data)), 1)
        self.assertEqual(self.writes(), [])

    def test_each_switch_opens_only_its_own_task(self):
        self.start()
        for on in (None, *TASKS):
            _, text = self.page.keys.make(f"only {on}", [on] if on else [], False)
            for task, (path, body) in START.items():
                if task != on:
                    r = self.ask(path, body, key=text, post=True)
                    self.assertEqual((r.status_code, r.json["error"]), (403, "switched_off"), (on, task))
            self.assertEqual([k for k, v in self.ask("/api/v1/", key=text).json["start"].items() if v], [START[on][0]] if on else [])
        self.assertEqual((self.fake.requests, self.ai.requests), ([], []))

    def test_switching_off_and_removing_count_at_once(self):
        ask = self.start(CHECK)
        self.page.keys.save(self.key.id, "Script", [], False, self.key.mark)
        self.assertEqual(ask("/api/v1/check", post=True).status_code, 403)
        self.assertEqual(ask("/api/v1/status").status_code, 200)
        self.page.keys.remove(self.key.id)
        self.assertEqual(ask("/api/v1/status").status_code, 401)

    def test_only_at_home_unless_allowed_and_then_with_https(self):
        public = "https://companion.example.test"
        self.start(PUBLIC_ADDRESS=public, TRUSTED_PROXY="172.18.0.5")
        _, out = self.page.keys.make("Out", [], True)
        proxy = {"address": "172.18.0.5", "base": public}
        far = {"X-Forwarded-For": "8.8.8.8", "X-Forwarded-Proto": "https"}
        self.assertEqual(self.ask("/api/v1/status", **proxy, **far).json["error"], "only_at_home")
        self.assertEqual(self.ask("/api/v1/status", key=out, **proxy, **far).status_code, 200)
        self.assertEqual(self.ask("/api/v1/status", **proxy).json["error"], "only_at_home")  # the proxy says nothing
        self.assertEqual(self.ask("/api/v1/status", address="8.8.8.8").json["error"], "only_at_home")
        self.assertEqual(self.ask("/api/v1/status", key=out, address="8.8.8.8").json["error"], "needs_https")
        for trick in ({"X-Forwarded-For": "10.0.0.9"}, {"X-Forwarded-For": "8.8.8.8, 10.0.0.9"}, {"Forwarded": "for=10.0.0.9"}):
            self.assertEqual(self.ask("/api/v1/status", address="8.8.8.8", **trick).json["error"], "only_at_home", trick)
        self.assertEqual(self.ask("/api/v1/status", base="http://evil.example").status_code, 421)

    def test_wrong_keys_are_limited_but_never_stop_a_good_one(self):
        ask = self.start()
        codes = [ask("/api/v1/status", key=f"{PREFIX}wrong{n}").status_code for n in range(KEY_TRIES + 3)]
        self.assertEqual(codes, [401] * KEY_TRIES + [429] * 3)
        self.assertEqual(int(ask("/api/v1/status", key="x").headers["Retry-After"]), KEY_WAIT)
        self.assertEqual(ask("/api/v1/status").status_code, 200)
        self.assertEqual(self.logs.getvalue().count("Refused a wrong access key from 10.0.0.50"), 1)
        self.assertNotIn("wrong1", self.logs.getvalue())
        self.assertEqual(self.browser().sign_in("alex").status_code, 303)  # nobody is kept from signing in
        self.clock.now += KEY_WAIT + 1
        self.assertEqual(ask("/api/v1/status", key="x").status_code, 401)

    def test_wrong_passwords_do_not_stop_a_key(self):
        ask = self.start()
        for _ in range(5):
            self.browser().sign_in("alex", "wrong")
        self.assertEqual(self.browser().sign_in("alex", PASSWORD).status_code, 429)
        self.assertEqual(ask("/api/v1/status").status_code, 200)

    def test_too_many_requests(self):
        ask = self.start()
        _, other = self.page.keys.make("Other", [], False)
        codes = [ask("/api/v1/").status_code for _ in range(PER_MINUTE + 1)]
        self.assertEqual((codes.count(200), codes[-1]), (PER_MINUTE, 429))
        self.assertEqual(ask("/api/v1/", key=other).status_code, 200)

    def test_damaged_file_closes_the_door(self):
        ask = self.start()
        (self.data / "access_keys.json").write_text('{"keys": {"x": {"hash": "", "can": []}}}')
        for _ in range(3):
            self.assertEqual(ask("/api/v1/status").status_code, 503)
        self.assertEqual(self.logs.getvalue().count("No access key works"), 1)

    def test_before_setup(self):
        self.site()
        r = self.app.test_client().get("/api/v1/status", base_url="http://10.0.0.2:9926", headers={"Authorization": f"Bearer {PREFIX}x"})
        self.assertEqual((r.status_code, r.json["error"]), (503, "not_set_up"))

    def test_mistakes_are_answered_in_json(self):
        ask = self.start()
        self.assertEqual((ask("/api/v1/nothing").status_code, ask("/api/v1/nothing").json["error"]), (404, "not_found"))
        with mock.patch("companion.web.api.status", side_effect=ValueError("secret detail")):
            r = ask("/api/v1/status")
        self.assertEqual((r.status_code, r.json["error"]), (500, "went_wrong"))
        self.assertNotIn("secret detail", r.text)

    def test_the_client_for_keys_can_only_look(self):
        self.start()
        client = LookingClient(self.fake.url, TOKEN)
        recipe = client.get_recipe("cake")
        client.parse_ingredients(["1 cup flour"], "nlp")
        for change in (lambda: client.patch_recipe("cake", {"name": "x"}), lambda: client.create_tag("x"), lambda: client.create_food("x"),
                       lambda: client.create_category("x"), lambda: client.delete_tag("x"), lambda: client.delete_category("x"),
                       lambda: client.create_api_token("x"), lambda: client.delete_api_token("1")):
            with self.assertRaises(RuntimeError):
                change()
        self.assertEqual(self.writes(), [])
        self.assertEqual(client.get_recipe("cake"), recipe)


class VersionTests(ApiTest):
    def test_the_status_says_which_build_and_whether_there_is_a_newer_one(self):
        ask = self.start()
        names = ("version", "build", "build_date", "update_available")
        self.page.updates.build = release.Build()  # built by hand
        s = ask("/api/v1/status").json
        self.assertEqual([s[n] for n in names], [__version__, None, None, None])
        self.page.updates.build = release.Build("someone/a-fork", "dev", "a" * 40, NOW, 7)
        self.assertEqual([ask("/api/v1/status").json[n] for n in names], [__version__, "aaaaaaa", iso(NOW), None])
        write_json(self.data / release.UPDATE_FILE, {"of": "a" * 40, "newer": True, "version": "", "commit": "b" * 40, "date": None,
                                                     "news": [], "answered": iso(NOW), "asked": iso(NOW), "failed": False})
        self.assertIs(ask("/api/v1/status").json["update_available"], True)
        save_changes(self.data, {"UPDATE_CHECK": "false"})
        self.assertIsNone(ask("/api/v1/status").json["update_available"])


class StartTests(ApiTest):
    def test_check_now(self):
        ask = self.start(CHECK)
        self.assertEqual(ask("/api/v1/check", post=True).status_code, 202)  # no body needed
        self.assertTrue(self.page.check_now.is_set())
        r = ask("/api/v1/check", post=True)
        self.assertEqual((r.status_code, r.headers["Retry-After"]), (429, str(CHECK_EVERY)))
        self.clock.now += CHECK_EVERY
        self.assertEqual(ask("/api/v1/check", post=True).status_code, 202)
        self.assertEqual(ask("/api/v1/check").status_code, 405)  # a link or a picture can't start it

    def test_pause_and_back(self):
        ask = self.start(PAUSE)
        write_json(self.data / "status.json", {"lastGoodCycle": iso(NOW), "lastCycle": {"at": iso(NOW)}, "staleSeconds": 1800,
                                               "ai": {"stage": "on", "answering": False}, "problems": []})
        self.assertEqual(ask("/api/v1/status").json["ai"], "not_answering")
        r = ask("/api/v1/ai", {"state": "paused", "reason": "updating", "note": " To <b>v2</b>\nand\u202e on "})
        self.assertEqual((r.status_code, r.json["state"], r.json["reason"], r.json["text"], r.json["until"]),
                         (200, "paused", "updating", "it is being updated (“To <b>v2</b> and on”)", iso(NOW + timedelta(minutes=15))))
        s = ask("/api/v1/status").json
        self.assertEqual((s["ai"], s["ai_paused_reason"], s["ai_paused_text"], s["ai_paused_until"], s["state"], s["problem"]),
                         ("paused", "updating", "it is being updated (“To <b>v2</b> and on”)", iso(NOW + timedelta(minutes=15)), "ok", ""))
        self.assertFalse(self.page.check_now.is_set())
        self.assertEqual(ask("/api/v1/ai", {"state": "paused", "minutes": 60}).json["until"], iso(NOW + timedelta(minutes=60)))
        self.assertEqual(ask("/api/v1/ai", {"state": "back"}).status_code, 200)
        self.assertTrue(self.page.check_now.is_set())  # the service tries the AI now
        s = ask("/api/v1/status").json
        self.assertEqual((s["ai"], s["ai_paused_reason"], s["ai_paused_text"], s["ai_paused_until"]), ("not_answering", None, None, None))
        self.page.check_now.clear()
        self.assertEqual(ask("/api/v1/ai", {"state": "back"}).status_code, 200)  # again: fine, but no storm of checks
        self.assertFalse(self.page.check_now.is_set())
        self.assertEqual((self.fake.requests, self.ai.requests), ([], []))  # the web side asks nobody

    def test_pause_mistakes_change_nothing(self):
        ask = self.start(PAUSE)
        for body in ({}, [], {"state": "sleeping"}, {"state": ["paused"]}, {"state": "paused", "minutes": 0},
                     {"state": "paused", "minutes": 1441}, {"state": "paused", "minutes": True}, {"state": "paused", "minutes": "15"},
                     {"state": "paused", "minutes": 1.5}, {"state": "paused", "reason": ["overloaded"]}, {"state": "paused", "reason": "my own words"},
                     {"state": "paused", "note": ["x"]}, {"state": "paused", "note": {"a": 1}},
                     {"state": "paused", "do": "approve"}, {"state": "paused", "note": f"{PREFIX}abc"}):
            r = ask("/api/v1/ai", body)
            self.assertEqual((r.status_code, r.json["error"]), (400, "bad_request"), body)
        self.assertFalse((self.data / ai_pause.PAUSE_FILE).exists())
        with mock.patch("companion.ai_pause.write_json", side_effect=OSError):
            self.assertEqual(ask("/api/v1/ai", {"state": "paused"}).json["error"], "not_now")

    def test_other_keys_do_not_use_a_paused_ai(self):
        ask = self.start(SUGGEST, TEST, PAUSE)
        ask("/api/v1/ai", {"state": "paused"})
        for path, body in (("suggest", {"recipe": "cake", "what": "steps"}), ("tests", {"kind": "tags", "recipes": ["cake"]})):
            self.assertEqual(ask(f"/api/v1/{path}", body).json["error"], "ai_paused")
        self.assertEqual(self.ai.requests, [])
        self.assertEqual(self.done(ask("/api/v1/tests", {"kind": "parse", "recipes": ["cake"]}))["state"], "done")  # needs no AI

    def test_suggest_waits_for_an_ok(self):
        ask = self.start(SUGGEST)
        self.ai.replies.append(json.dumps(GOOD))
        job = self.done(ask("/api/v1/suggest", {"recipe": f"{self.fake.url}/g/home/r/cake", "what": "steps"}))
        self.assertEqual((job["state"], job["results"][0]["result"]), ("done", "There is a new suggestion for Cake."))
        self.assertEqual([i.title for i in list_waiting(self.data)], ["Clearer steps for Cake"])
        ts.save(self.data, ts.parse({"new_names": "auto"}))
        self.ai.replies.append(json.dumps(reply(["Dessert"], ["Easy"], [("Picnic", "tag", "why")])))
        job = self.done(ask("/api/v1/suggest", {"recipe": "cake", "what": "tags"}))
        self.assertEqual(job["state"], "done", job)
        self.assertEqual(len(list_waiting(self.data)), 2)
        self.assertEqual(self.writes(), [])
        lines = [e["lines"][0] for e in ActivityLog(self.data).recent(kind=ACCESS_KEYS)]
        self.assertEqual(lines[:2], ["Asked the AI for new tags for cake", "Asked the AI for new steps for cake"])

    def test_tests_of_every_kind_change_nothing(self):
        ask = self.start(TEST, CREATE_FOODS="true", DRY_RUN="false")
        self.ai.replies += [json.dumps(GOOD), json.dumps(GOOD)]
        job = self.done(ask("/api/v1/tests", {"kind": "cleanup", "recipes": ["cake", "bread", "cake", "no-such"], "level": "light"}))
        self.assertEqual((job["state"], job["done"], job["total"], job["level"]), ("done", 3, 3, "light"))
        self.assertEqual([r["recipe"] for r in job["results"]], ["cake", "bread", "no-such"])
        self.assertEqual(job["results"][2]["result"], "could not be read")
        self.assertIn("## Cake", job["results"][0]["report"])
        self.ai.replies.append(json.dumps(reply(["Dessert"], ["Easy"])))
        job = self.done(ask("/api/v1/tests", {"kind": "tags", "recipes": ["pie"]}))
        self.assertEqual((job["state"], job["results"][0]["result"]), ("done", "would be tagged"))
        job = self.done(ask("/api/v1/tests", {"kind": "parse", "recipes": ["pie", "cake"], "parser": "brute"}))
        self.assertEqual((job["state"], len(job["results"])), ("done", 2), job)
        self.assertIn("| Line |", job["results"][0]["report"])
        self.assertEqual({r["body"]["parser"] for r in self.fake.requests if r["path"] == "/api/parser/ingredients"}, {"brute"})
        self.assertEqual((self.writes(), list_waiting(self.data)), ([], []))
        for made in ("snapshots", "eval", "suggestions"):
            self.assertFalse((self.data / made).exists(), made)
        self.assertEqual(load_saved(self.data).cleanup_level, "normal")

    def test_a_recipe_that_is_left_alone_does_not_stop_the_others(self):
        ask = self.start(TEST, LEAVE_ALONE_TAG="Hands off")
        self.fake.recipes["cake"]["tags"] = [self.fake.add_tag("Hands off")]
        job = self.done(ask("/api/v1/tests", {"kind": "parse", "recipes": ["cake", "pie"]}))
        self.assertEqual((job["state"], [r["result"] == "left alone" for r in job["results"]]), ("done", [True, False]))

    def test_bad_requests(self):
        ask = self.start(SUGGEST, TEST)
        for path, body in (
                ("suggest", {}), ("suggest", []), ("suggest", {"recipe": "cake"}), ("suggest", {"recipe": "cake", "what": "delete-tag"}),
                ("suggest", {"recipe": ["cake"], "what": "steps"}), ("suggest", {"recipe": "cake", "what": ["steps"]}),
                ("suggest", {"recipe": "../users/self", "what": "steps"}), ("suggest", {"recipe": "..", "what": "steps"}),
                ("suggest", {"recipe": "a?b=c", "what": "steps"}), ("suggest", {"recipe": "http://x/a%2Fb", "what": "steps"}),
                ("suggest", {"recipe": "cake", "what": "steps", "apply": True}),
                ("tests", {"kind": "x", "recipes": ["cake"]}), ("tests", {"kind": "parse", "recipes": "cake"}),
                ("tests", {"kind": "parse", "recipes": []}), ("tests", {"kind": "parse", "recipes": ["a"] * 11}),
                ("tests", {"kind": "parse", "recipes": [1]}), ("tests", {"kind": "parse", "recipes": ["cake"], "level": "light"}),
                ("tests", {"kind": "cleanup", "recipes": ["cake"], "level": "wild"}),
                ("tests", {"kind": "cleanup", "recipes": ["cake"], "parser": "nlp"}),
                ("tests", {"kind": "parse", "recipes": ["cake"], "parser": "x"}), ("tests", {"kind": "parse", "recipes": ["cake"], "dry_run": False})):
            r = ask(f"/api/v1/{path}", body)
            self.assertEqual((r.status_code, r.json["error"]), (400, "bad_request"), (path, body))
        self.assertEqual(ask("/api/v1/suggest", post=True).status_code, 400)
        self.assertEqual((self.fake.requests, self.ai.requests), ([], []))
        self.assertEqual(self.page.keys.load()[self.key.id].asked, 0)  # mistakes cost nothing

    def test_without_ai(self):
        ask = self.start(SUGGEST, TEST, AI_BASE_URL="", AI_MODEL="", AI_API_KEY="")
        self.assertEqual(ask("/api/v1/suggest", {"recipe": "cake", "what": "steps"}).json["error"], "ai_off")
        self.assertEqual(ask("/api/v1/tests", {"kind": "tags", "recipes": ["cake"]}).json["error"], "ai_off")
        self.assertEqual(self.done(ask("/api/v1/tests", {"kind": "parse", "recipes": ["cake"]}))["state"], "done")

    def test_trouble_is_said_and_the_next_job_works(self):
        ask = self.start(SUGGEST, TEST)
        self.ai.down = True
        job = self.done(ask("/api/v1/tests", {"kind": "cleanup", "recipes": ["cake", "pie"]}))
        self.assertEqual(job["state"], "failed")
        self.assertIn("The AI server answered with an error (HTTP 503): model not loaded.", job["problem"])
        self.ai.down = False
        self.fake.fail_next("GET", "/api/recipes/cake", 500, times=10)
        job = self.done(ask("/api/v1/suggest", {"recipe": "cake", "what": "steps"}))
        self.assertEqual(job["state"], "failed")
        self.fake.faults.clear()
        with mock.patch("companion.commands.process_recipe", side_effect=ValueError("inside")):
            job = self.done(ask("/api/v1/tests", {"kind": "parse", "recipes": ["cake"]}))
        self.assertEqual(job["state"], "failed")
        self.assertNotIn("inside", job["problem"])
        (self.data / "tags.yml").write_text("max_tags: [")
        job = self.done(ask("/api/v1/tests", {"kind": "tags", "recipes": ["cake"]}))
        self.assertEqual(job["state"], "failed")
        self.assertIn("tags.yml", job["problem"])
        self.assertEqual(self.done(ask("/api/v1/tests", {"kind": "parse", "recipes": ["cake"]}))["state"], "done")

    def hold(self):
        """The AI answers when told to; returns (it was asked, let it go on)."""
        asked, go = threading.Event(), threading.Event()
        real = self.page.make_ai

        def slow(config):
            ai = real(config)
            ask = ai.ask
            ai.ask = lambda *a, **kw: (asked.set(), go.wait(10), ask(*a, **kw))[2]
            return ai
        self.page.make_ai = slow
        self.addCleanup(go.set)
        return asked, go

    def test_one_at_a_time_and_only_your_own(self):
        ask = self.start(TEST, SUGGEST)
        _, other = self.page.keys.make("Other", [TEST], False)
        asked, go = self.hold()
        self.ai.replies.append(json.dumps(GOOD))
        r = ask("/api/v1/tests", {"kind": "cleanup", "recipes": ["cake"]})
        self.assertTrue(asked.wait(5))
        for key in (self.text, other):
            busy = ask("/api/v1/tests", {"kind": "parse", "recipes": ["pie"]}, key=key)
            self.assertEqual((busy.status_code, busy.json["error"]), (409, "busy"))
        self.assertEqual(self.page.keys.find(other).asked, 0)
        self.assertTrue(ask("/api/v1/status").json["job_running"])
        path = f"/api/v1/jobs/{r.json['id']}"
        self.assertEqual((ask(path, key=other).status_code, ask(path + "/stop", post=True, key=other).status_code), (404, 404))
        self.assertEqual(ask("/api/v1/jobs", key=other).json["items"], [])
        go.set()
        self.assertEqual(self.done(r)["state"], "done")
        self.assertEqual([j["id"] for j in ask("/api/v1/jobs").json["items"]], [r.json["id"]])

    def test_people_go_first(self):
        ask = self.start(TEST)
        go = threading.Event()
        self.addCleanup(go.set)
        self.page.jobs.start("try", lambda job: go.wait(10))
        self.assertEqual(ask("/api/v1/tests", {"kind": "parse", "recipes": ["cake"]}).json["error"], "busy")

    def test_a_job_stops_when_asked_or_when_the_key_is_gone(self):
        for how in ("stop", "remove", "switch off"):
            with self.subTest(how):
                ask = self.start(TEST) if how == "stop" else self.ask
                asked, go = self.hold()
                key, text = self.page.keys.make(how, [TEST], False)
                self.ai.replies[:] = [json.dumps(GOOD)] * 3
                before = len(self.ai.requests)
                r = ask("/api/v1/tests", {"kind": "cleanup", "recipes": ["cake", "bread", "pie"]}, key=text)
                self.assertTrue(asked.wait(5))
                if how == "stop":
                    self.assertEqual(ask(f"/api/v1/jobs/{r.json['id']}/stop", post=True, key=text).status_code, 202)
                elif how == "remove":
                    self.page.keys.remove(key.id)
                else:
                    self.page.keys.save(key.id, how, [], False, self.page.keys.load()[key.id].mark)
                go.set()
                for t in threading.enumerate():
                    if t.name == "key-test":
                        t.join(10)
                self.assertEqual(len(self.ai.requests) - before, 1)
                if how != "remove":
                    self.assertEqual(ask(f"/api/v1/jobs/{r.json['id']}", key=text).json["state"], "stopped")

    def test_recipes_per_day(self):
        ask = self.start(TEST)
        self.page.keys.ask(self.key.id, ASK_PER_DAY - 1)
        r = ask("/api/v1/tests", {"kind": "parse", "recipes": ["cake", "pie"]})
        self.assertEqual((r.status_code, r.json["error"]), (429, "enough_for_today"))
        now = self.page.now().astimezone(timezone.utc)
        self.assertEqual(int(r.headers["Retry-After"]), 86400 - (now.hour * 3600 + now.minute * 60 + now.second))  # until the next day
        self.assertEqual(ask("/api/v1/").json["recipes_left_today"], 1)
        self.assertEqual(self.done(ask("/api/v1/tests", {"kind": "parse", "recipes": ["cake"]}))["state"], "done")

    def test_not_started_when_the_count_cannot_be_saved(self):
        ask = self.start(TEST)
        ask("/api/v1/")
        with mock.patch("companion.access_keys.write_text", side_effect=OSError("full")):
            r = ask("/api/v1/tests", {"kind": "parse", "recipes": ["cake"]})
        self.assertEqual((r.status_code, r.json["error"]), (503, "not_now"))
        self.assertEqual(self.done(ask("/api/v1/tests", {"kind": "parse", "recipes": ["cake"]}))["state"], "done")

    def test_settings_changed_meanwhile_do_not_matter_to_a_started_test(self):
        ask = self.start(TEST)
        asked, go = self.hold()
        self.ai.replies.append(json.dumps(GOOD))
        r = ask("/api/v1/tests", {"kind": "cleanup", "recipes": ["cake"]})
        self.assertTrue(asked.wait(5))
        save_changes(self.data, {"CLEANUP_LEVEL": "thorough"})
        go.set()
        self.assertEqual((self.done(r)["state"], r.json["level"]), ("done", "normal"))


class OddBodyTests(ApiTest):
    def test_every_odd_body_gets_a_plain_no(self):
        self.start(SUGGEST, TEST, PAUSE, CHECK)
        half = "\ud800"
        suggest_, tests, ai = "/api/v1/suggest", "/api/v1/tests", "/api/v1/ai"
        for path, body in ((suggest_, {"recipe": "http://[x", "what": "tags"}), (suggest_, {"recipe": "http://[::1", "what": "tags"}),
                           (suggest_, {"recipe": ["cake"], "what": "tags"}), (suggest_, {"recipe": "cake", "what": ["tags"]}),
                           (suggest_, {"recipe": "cake", "what": {"a": 1}}), (suggest_, {"recipe": half, "what": "tags"}), (suggest_, [1]),
                           (tests, {"kind": "parse", "recipes": ["http://[x"]}), (tests, {"kind": "parse", "recipes": [["cake"]]}),
                           (tests, {"kind": "parse", "recipes": {"cake": 1}}), (tests, {"kind": "parse", "recipes": ["cake"], "parser": []}),
                           (ai, {"state": "paused", "note": half}), (ai, {"state": "paused", "note": ["x"]}), (ai, {"state": "paused", half: 1}),
                           (ai, {"state": "paused", "reason": ["x"]}), (ai, {"state": "paused", "minutes": "5"}), (ai, {"state": ["back"]})):
            with self.subTest(path=path, body=body):
                r = self.ask(path, body)
                self.assertEqual((r.status_code, r.json["error"]), (400, "bad_request"), r.text)
                self.assertTrue(r.json["message"])
        client = self.app.test_client()
        for path in (suggest_, tests, ai):
            for raw in (b"[" * 100_000, b'{"a":' * 30_000, b'{"recipe": ' + b"[" * 100 + b"]" * 100 + b"}", b"\xff\xfe", b"9" * 5000, b"", b"\x00"):
                with self.subTest(path=path, raw=raw[:12]):
                    r = client.post(path, data=raw, base_url="http://10.0.0.2:9926", headers={"Authorization": f"Bearer {self.text}"},
                                    environ_base={"REMOTE_ADDR": "10.0.0.50"})
                    self.assertEqual((r.status_code, r.json["error"]), (400, "bad_request"), r.text)
        self.assertEqual(self.writes(), [])


if __name__ == "__main__":
    unittest.main()
