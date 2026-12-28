"""docs/API.md names every address, field, state, reason and error code of /api/v1, so it can't fall behind."""

import dataclasses
import inspect
import json
import os
import queue
import re
import threading
from pathlib import Path
from unittest import mock

from companion import ai_helper, ai_pause
from companion.config import Config
from companion.web import api, app
from tests.test_api import ApiTest

DOC = (Path(__file__).parents[1] / "docs" / "API.md").read_text(encoding="utf-8")
EXAMPLES = re.findall(r"```python\n(.*?)```", DOC, re.S)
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
        for example in EXAMPLES:
            compile(example, "API.md", "exec")

    def test_the_receiver_works(self):
        """The one for AI_HELPER_URL, really called by Companion."""
        ran, names = queue.Queue(), {"__name__": "example"}
        with mock.patch.dict(os.environ, {"AI_HELPER_KEY": "good-key"}):
            exec(compile(next(e for e in EXAMPLES if "do_POST" in e), "API.md", "exec"), names)
        names["subprocess"] = mock.Mock(run=lambda command, timeout: ran.put(command))
        names["Helper"].log_message = lambda *a: None
        server = names["ThreadingHTTPServer"](("127.0.0.1", 0), names["Helper"])
        threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True).start()
        self.addCleanup(server.server_close), self.addCleanup(server.shutdown)
        config = Config(ai_helper_url=f"http://127.0.0.1:{server.server_address[1]}/", ai_helper_key="good-key", mealie_url="http://m", token="t")
        for event, wait, command in (("needed", 90, "START"), ("done", ai_helper.WAIT, "STOP")):
            self.assertEqual(ai_helper.call(config, {"event": event}), (wait, ""))
            self.assertEqual(ran.get(timeout=5), names[command])
        self.assertEqual(ai_helper.call(config, {"event": "test"})[1], "")
        self.assertIn("HTTP 400", ai_helper.call(config, {})[1])
        self.assertIn("HTTP 401", ai_helper.call(dataclasses.replace(config, ai_helper_key="bad"), {"event": "needed"})[1])
        self.assertTrue(ran.empty())

    def test_what_the_helper_gets_is_in_it(self):
        self.named({ai_helper.NEEDED, ai_helper.DONE, ai_helper.TEST, "wait_seconds", *ai_helper.AiHelper()._body("", "")})

    def test_links_inside_lead_somewhere(self):
        real = {re.sub(r"[^\w -]", "", h.lower()).replace(" ", "-") for h in re.findall(r"^#+ (.+)$", re.sub(r"```.*?```", "", DOC, flags=re.S), re.M)}
        self.assertEqual({a for a in re.findall(r"\]\(#([^)]+)\)", DOC) if a not in real}, set())
