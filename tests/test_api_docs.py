"""docs/API.md names every address, field, state, reason and error code of /api/v1, so it can't fall behind."""

import inspect
import json
import re
from pathlib import Path

from companion import ai_pause
from companion.web import api, app
from tests.test_api import ApiTest

DOC = (Path(__file__).parents[1] / "docs" / "API.md").read_text(encoding="utf-8")
SCHEMAS = json.loads(api.DESCRIPTION.read_text(encoding="utf-8"))["components"]["schemas"]


def walk(schema):
    """(field names, choices) anywhere in a schema of openapi.json."""
    names, choices = set(schema.get("properties", {})), set(schema.get("enum", []))
    for inner in [*schema.get("properties", {}).values(), schema.get("items", {})]:
        if inner:
            more, also = walk(inner)
            names, choices = names | more, choices | also
    return names, choices


class ApiDocsTests(ApiTest):
    def named(self, words):
        self.assertEqual([w for w in sorted(words) if f"`{w}`" not in DOC], [])

    def test_every_address_has_a_section(self):
        self.start()
        real = {f"{method} {re.sub(r'<(?:[a-z]+:)?job_id>', '<id>', rule.rule)}"
                for rule in self.app.url_map.iter_rules() if rule.rule.startswith("/api/")
                for method in rule.methods - {"HEAD", "OPTIONS"}}
        self.assertEqual({a for a in real if f"### `{a}`" not in DOC}, set())

    def test_every_field_and_choice(self):
        ask = self.start()
        self.named(ask("/api/v1/status").json)
        for schema in SCHEMAS.values():
            names, choices = walk(schema)
            self.named(names | choices)
        words = re.findall(r"ai_word = .*", inspect.getsource(api.status))
        self.named({w for line in words for w in re.findall(r'"([a-z_]+)"', line)} - {"stage", "answering", "on"})

    def test_every_state_and_reason(self):
        self.named({ai_pause.PAUSED, ai_pause.FAILED, ai_pause.BACK, ai_pause.ALIVE, api.RUNNING, api.DONE, api.FAILED, api.STOPPED})
        for reasons in (ai_pause.REASONS, ai_pause.FAILED_REASONS):
            for reason, words in reasons.items():
                self.assertIn(f"| `{reason}` | {words} |", DOC)

    def test_every_error_code(self):
        codes = set(re.findall(r'(?:ApiError\(|error\()\d\d\d, "(\w+)"', inspect.getsource(api)))
        shared = inspect.getsource(app).split("return api.error(status, ", 1)[1].split(", text)", 1)[0]
        codes |= set(re.findall(r'"(\w+)"', shared))
        self.assertGreater(len(codes), 15)
        self.assertEqual([c for c in sorted(codes) if f"| `{c}` |" not in DOC], [])

    def test_the_python_example_is_python(self):
        compile(DOC.split("```python\n", 1)[1].split("```", 1)[0], "API.md", "exec")
