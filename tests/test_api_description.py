"""companion/web/openapi.json says what the addresses under /api/v1 really are."""

import inspect
import json
import re
from datetime import timedelta

from companion import ai_pause, waiting
from companion.access_keys import CHECK, PAUSE, SUGGEST, TASKS, TEST
from companion.history import TAG_CREATED, ActivityLog
from companion.options import CLEANUP_LEVELS, PARSERS
from companion.web import api
from tests.test_api import ApiTest
from tests.test_web import NOW

DOC = json.loads(api.DESCRIPTION.read_text(encoding="utf-8"))
SCHEMAS = DOC["components"]["schemas"]


def fields(name, *path):
    schema = SCHEMAS[name]
    for key in path:
        schema = schema["properties"][key]["items"]
    return set(schema["properties"])


def sent(path, method="post"):
    return DOC["paths"][path][method]["requestBody"]["content"]["application/json"]["schema"]


class DescriptionTests(ApiTest):
    def test_every_address_is_in_it_and_no_other(self):
        self.start()
        real = {(re.sub(r"<(?:\w+:)?(\w+)>", r"{\1}", rule.rule), method.lower())
                for rule in self.app.url_map.iter_rules() if rule.rule.startswith("/api/")
                for method in rule.methods - {"HEAD", "OPTIONS"}}
        self.assertEqual({(path, method) for path, ways in DOC["paths"].items() for method in ways}, real)

    def test_every_reference_leads_somewhere(self):
        for ref in re.findall(r'"\$ref": "#/([^"]+)"', json.dumps(DOC)):
            at = DOC
            for key in ref.split("/"):
                self.assertIn(key, at, ref)
                at = at[key]

    def test_choices_and_limits_are_the_real_ones(self):
        pause, test = sent("/api/v1/ai")["properties"], sent("/api/v1/tests")["properties"]
        self.assertEqual(pause["reason"]["enum"], list(dict.fromkeys([*ai_pause.REASONS, *ai_pause.FAILED_REASONS])))
        self.assertEqual((pause["minutes"]["maximum"], pause["minutes"]["default"]), (ai_pause.MAX_MINUTES, ai_pause.MINUTES))
        self.assertEqual((test["level"]["enum"], test["parser"]["enum"]), (list(CLEANUP_LEVELS), list(PARSERS)))
        self.assertEqual(test["recipes"]["maxItems"], api.MAX_RECIPES)
        self.assertEqual(SCHEMAS["About"]["properties"]["may_start"]["items"]["enum"], list(TASKS))
        kinds = SCHEMAS["Waiting"]["properties"]["items"]["items"]["properties"]["kind"]["enum"]
        self.assertEqual(set(kinds), {waiting.STEPS, waiting.NAMES, waiting.EASY, waiting.EASY_SYNC, waiting.TITLES, waiting.TAGS,
                                      waiting.NEW_TAG, waiting.DELETE_TAG, waiting.FOOD_WORD})
        self.assertEqual(set(DOC["paths"]["/api/v1/waiting"]["get"]["parameters"][1]["schema"]["enum"]), set(api.KINDS))
        said = json.dumps(DOC["components"]["responses"])
        for code in re.findall(r'(?:ApiError\(|error\()\d\d\d, "(\w+)"', inspect.getsource(api)):
            self.assertIn(code, said)

    def test_it_is_served_to_keys_only(self):
        ask = self.start()
        r = ask("/api/v1/openapi.json")
        self.assertEqual((r.status_code, r.headers["Content-Type"], r.json), (200, "application/json", DOC))
        self.assertEqual(ask("/api/v1/openapi.json", key="").status_code, 401)
        self.assertLessEqual(set(ask("/api/v1/").json["look"]), set(DOC["paths"]))

    def test_the_answers_have_the_names_it_says(self):
        ask = self.start(CHECK, SUGGEST, TEST, PAUSE)
        self.suggestion()
        ActivityLog(self.data).add(TAG_CREATED, now=NOW - timedelta(hours=1), name="Summer")
        self.assertEqual(set(ask("/api/v1/").json), fields("About"))
        self.assertEqual(set(ask("/api/v1/status").json), fields("Status"))
        self.assertEqual(set(ask("/api/v1/settings").json), fields("Settings"))
        found = ask("/api/v1/waiting").json
        self.assertEqual((set(found), set(found["items"][0])), (fields("Waiting"), fields("Waiting", "items")))
        found = ask("/api/v1/history").json
        self.assertEqual((set(found), set(found["items"][0])), (fields("History"), fields("History", "items")))
        self.assertEqual(set(ask("/api/v1/check", post=True).json), fields("Check"))
        self.assertEqual(set(ask("/api/v1/ai", {"state": "back"}).json), fields("Pause"))
        self.assertEqual(set(ask("/api/v1/ai", {"state": "paused"}).json), fields("Pause"))
        self.assertEqual(set(ask("/api/v1/ai", {"state": "failed"}).json), fields("Pause"))
        ask("/api/v1/ai", {"state": "back"})
        job = self.done(ask("/api/v1/tests", {"kind": "parse", "recipes": ["cake"]}))
        self.assertLessEqual(set(job), fields("Job"))
        self.assertLessEqual(set(SCHEMAS["Job"]["required"]), set(job))
        self.assertEqual(set(job["results"][0]), fields("Job", "results"))
        self.assertEqual(set(ask("/api/v1/jobs").json), fields("Jobs"))
        self.assertLessEqual(set(sent("/api/v1/tests")["required"]), {"kind", "recipes"})
