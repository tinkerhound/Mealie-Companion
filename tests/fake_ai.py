"""A fake OpenAI-compatible AI server for offline tests.

Replies are queued: each is (status, body dict) or a plain content string, which is wrapped
in a normal chat answer. ``finish_reason`` can be set per reply. Every request is recorded,
and the most requests seen at the same time is kept in ``max_parallel``.
"""

from __future__ import annotations

import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

KEY = "fake-ai-key-123"


def chat(content: str, finish: str = "stop", model: str = "fake-model") -> dict:
    return {"id": "x", "object": "chat.completion", "model": model,
            "choices": [{"index": 0, "message": {"role": "assistant", "content": content},
                         "finish_reason": finish}]}


class FakeAI:
    def __init__(self, *, key: str | None = None, models: list[str] | None = None, delay: float = 0):
        self.key = key
        self.models = models if models is not None else ["fake-model"]
        self.model_list: tuple | None = None  # (status, body[, headers]) instead of the usual list of models
        self.looks: list[str | None] = []  # the Authorization of each request for the list
        self.delay = delay
        self.version: tuple | None = None  # (status, body) of /api/version: an Ollama, which also has its own /api/chat
        self.counts: dict = {}  # more in the answers of /api/chat, such as eval_count
        self.replies: list = []
        self.down = False  # True: every chat request gets 503, like an AI that is not up
        self.requests: list[dict] = []
        self.max_parallel = 0
        self._active = 0
        self._lock = threading.Lock()
        self._server = ThreadingHTTPServer(("127.0.0.1", 0), self._handler())
        self._server.daemon_threads = True
        self._thread = threading.Thread(target=self._server.serve_forever, kwargs={"poll_interval": 0.05},
                                        daemon=True)

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self._server.server_address[1]}/v1"

    def __enter__(self):
        self._thread.start()
        return self

    def __exit__(self, *exc):
        self._server.shutdown()
        self._server.server_close()

    def _handler(self):
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def send(self, status: int, body, headers: dict | None = None) -> None:
                raw = body if isinstance(body, bytes) else json.dumps(body).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                for name, value in (headers or {}).items():
                    self.send_header(name, value)
                self.end_headers()
                self.wfile.write(raw)

            def authorised(self) -> bool:
                if fake.key and self.headers.get("Authorization") != f"Bearer {fake.key}":
                    self.send(401, {"error": {"message": "bad key"}})
                    return False
                return True

            def do_GET(self):
                fake.looks.append(self.headers.get("Authorization"))
                if not self.authorised():
                    return
                if self.path == "/v1/models" and fake.model_list:
                    self.send(*fake.model_list)
                elif self.path == "/v1/models":
                    self.send(200, {"object": "list", "data": [{"id": m} for m in fake.models]})
                elif self.path == "/api/version" and fake.version:
                    self.send(*fake.version)
                else:
                    self.send(404, {"error": "not found"})

            def do_POST(self):
                length = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(length) or b"{}")
                with fake._lock:
                    fake.requests.append({"path": self.path, "body": body,
                                          "auth": self.headers.get("Authorization")})
                    fake._active += 1
                    fake.max_parallel = max(fake.max_parallel, fake._active)
                try:
                    if not self.authorised():
                        return
                    native = bool(fake.version) and self.path == "/api/chat"
                    if self.path != "/v1/chat/completions" and not native:
                        self.send(404, {"error": "not found"})
                        return
                    if fake.down:
                        self.send(503, {"error": {"message": "model not loaded"}})
                        return
                    if fake.delay:
                        time.sleep(fake.delay)
                    with fake._lock:
                        reply = fake.replies.pop(0) if fake.replies else chat("{}")
                    if isinstance(reply, str):
                        reply = (200, chat(reply))
                    elif isinstance(reply, dict):
                        reply = (200, reply)
                    if native and "choices" in reply[1]:
                        [choice] = reply[1]["choices"]
                        reply = (reply[0], {"model": reply[1]["model"], "message": choice["message"], "done": True, "done_reason": choice["finish_reason"], **fake.counts})
                    self.send(*reply)
                finally:
                    with fake._lock:
                        fake._active -= 1

        return Handler
