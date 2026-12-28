"""Tells a program of the owner's own that Companion needs the AI, or is done with it (``AI_HELPER_URL``).

The other way round than ``ai_pause.py``: there a program tells Companion how the AI is. This program can wake a computer,
start the AI, rent a GPU, and stop all that again. One POST, with ``AI_HELPER_KEY`` as ``Authorization: Bearer`` if there is one:

    {"event": "needed" | "done" | "test", "ai_waiting": 3, "ai": "ready|not_answering|paused|failed", "at", "version"}

- ``needed``: work waits, or someone asks for something on a page or with a key, and the AI is away or not known to be there
  (also the first time after ``done``: the helper has probably stopped the AI since the last look).
  Again every ``REPEAT`` seconds while that goes on. Never while a program says that the AI is paused.
- ``done``: nothing waits and nothing was asked for ``AI_HELPER_DONE_MINUTES``. Once, until the AI is needed or used again. Also
  once after a start of Companion: what it knew before is gone, and a rented GPU must not run for ever.
  With the AI off in Companion only when the helper was told ``needed`` before.

Any 2xx is "heard". ``{"wait_seconds": 90}`` in the answer: so long Companion looks every ``LOOK_AGAIN`` seconds whether the AI is
there. The service calls ``tick`` in a thread of its own, so a helper that is slow or down holds up nothing. The address can
hold a secret: only what kind of failure it was is ever logged or shown. All waiting goes by a clock that never jumps.
"""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Callable
from urllib.parse import urlsplit

from . import __version__, ai
from .ai_pause import FAILED, PAUSED
from .config import Config
from .httpclient import BAD_RESPONSE, NOT_SENT, REDIRECT, TIMEOUT, TOO_BIG, HttpError, JsonClient
from .log import get_logger
from .state import iso
from .store import utc_now

log = get_logger("helper")

NEEDED, DONE, TEST = "needed", "done", "test"
READY, NOT_ANSWERING = "ready", "not_answering"  # and PAUSED and FAILED: the words of ``ai`` in the status
TICK = 5  # seconds between two looks whether there is something to tell
REPEAT = 5 * 60  # the same thing is not told again before this, also when it did not arrive
LOOK_AGAIN = 10  # seconds between two looks for the AI while the helper starts it
WAIT, MAX_WAIT = 120, 600  # how long that goes on: when the helper does not say, and at most
SECONDS, ANSWER_BYTES = 10, 64 * 1024  # for one call
_WHY = {TIMEOUT: "it took too long", REDIRECT: "it sends Companion on to another address", NOT_SENT: "the address or key can't be sent"}


@dataclass(frozen=True)
class Facts:
    waiting: int = 0  # recipes
    ai: str = NOT_ANSWERING
    first_look: bool = False  # nobody looked for the AI yet: recipes can wait for that


class AiHelper:
    def __init__(self, now: Callable[[], datetime] = utc_now, clock: Callable[[], float] = time.monotonic):
        self.now, self.clock = now, clock
        self.wake = threading.Event()  # someone wants something: don't wait for the next tick
        self.facts = Facts()
        self.trouble: tuple[str, datetime] | None = None  # why the last call did not arrive, and when
        self._lock, self._testing = threading.Lock(), threading.Lock()
        self._wanted = self._gone = self._told = False
        self._for: tuple[str, str] | None = None
        self._start_over()

    def _start_over(self) -> None:
        self.trouble = None
        self._done, self._active, self._questions = False, self.clock(), ai.questions()
        self._next_needed = self._next_done = self._until = float("-inf")

    # --- what others say ---

    def want(self, gone: bool = False) -> None:
        """Someone started something that needs the AI. ``gone``: and it did not answer. Never waits for anything."""
        with self._lock:
            self._wanted, self._gone = True, self._gone or gone
        self.wake.set()

    def arrived(self) -> None:
        """The AI is there: no need to look so often any more."""
        self._until = float("-inf")

    @property
    def starting(self) -> bool:
        """The helper heard that the AI is needed, and may be starting it."""
        return self.clock() < self._until

    # --- the service ---

    def tick(self, config: Config, facts: Facts) -> bool:
        """Tell what there is to tell. True: the helper just heard that the AI is needed."""
        self.facts = facts
        with self._lock:
            wanted, gone, self._wanted, self._gone = self._wanted, self._gone, False, False
        if self._for != (config.ai_helper_url, config.ai_helper_key):
            self._for = (config.ai_helper_url, config.ai_helper_key)
            self._start_over()
        if not config.ai_helper_url:
            return False
        if not config.ai_on and not self._told:
            return False
        asked, at, after_done = ai.questions(), self.clock(), self._done
        if facts.waiting or wanted or ai.busy() or asked != self._questions or self.starting:
            self._active, self._questions, self._done = at, asked, False
        away = facts.ai in (NOT_ANSWERING, FAILED)
        if config.ai_on and facts.ai != PAUSED and (wanted and (away or gone or after_done) or facts.waiting and (away and not facts.first_look or after_done)):
            if at < self._next_needed:
                return False
            self._next_needed = at + REPEAT
            wait = self._tell(config, NEEDED, NOT_ANSWERING if facts.ai == READY else facts.ai)
            if wait is None:
                return False
            self._until, self._told = self.clock() + wait, True
            self._next_needed = max(self._next_needed, self._until)
            return True
        if not self._done and at - self._active >= config.ai_helper_done_minutes * 60 and at >= self._next_done:
            self._next_done = at + REPEAT
            if self._tell(config, DONE, facts.ai) is not None:
                self._done, self._told, self._next_needed, self._next_done = True, False, float("-inf"), float("-inf")
        return False

    def _tell(self, config: Config, event: str, word: str) -> float | None:
        """How long the helper asks to wait, or None if it did not hear it."""
        before = self.trouble
        wait, why = call(config, self._body(event, word))
        self.trouble = (why, self.now()) if why else None
        if why:  # said once: it can go on for days
            (log.debug if before else log.warning)("Could not tell the AI helper “%s”: %s", event, why)
            return None
        log.info("Told the AI helper: %s%s", event, " (it answers again)" if before else "")
        return wait

    def _body(self, event: str, word: str) -> dict[str, Any]:
        return {"event": event, "ai_waiting": self.facts.waiting, "ai": word, "at": iso(self.now()), "version": __version__}

    def test(self, config: Config) -> str:
        """For the button. "" if it was heard, else why not."""
        if not self._testing.acquire(blocking=False):  # a slow helper never keeps more than one of the web page's threads
            return "another test is still running"
        try:
            _, why = call(config, self._body(TEST, self.facts.ai))
        finally:
            self._testing.release()
        if self._for in (None, (config.ai_helper_url, config.ai_helper_key)):  # not when another address was saved meanwhile
            self.trouble = (why, self.now()) if why else None
        return why


def call(config: Config, body: dict[str, Any]) -> tuple[float, str]:
    """(the seconds to wait, why it did not arrive or ""). Never raises: an error could hold the address."""
    try:
        parts = urlsplit(config.ai_helper_url)
        client = JsonClient(f"{parts.scheme}://{parts.netloc}", {"Authorization": f"Bearer {config.ai_helper_key}"} if config.ai_helper_key else {},
                            timeout=SECONDS, retries=0)
        answer = client.request("POST", (parts.path or "/") + (f"?{parts.query}" if parts.query else ""), body=body, retry=False,
                                total=SECONDS, limit=ANSWER_BYTES)
    except HttpError as exc:
        if exc.kind in (BAD_RESPONSE, TOO_BIG) and exc.status is None and not exc.detail:  # (detail: a broken redirect, for example)
            return WAIT, ""  # heard (2xx): the answer just is no JSON, or very long
        return 0, _WHY.get(exc.kind) or (f"it answered with an error (HTTP {exc.status})" if exc.status else "it can't be reached")
    except Exception as exc:
        return 0, f"something went wrong ({type(exc).__name__})"
    wait = answer.get("wait_seconds") if isinstance(answer, dict) else None
    if isinstance(wait, bool) or not isinstance(wait, (int, float)) or not wait >= 0:  # (not >=: also "not a number")
        return WAIT, ""
    return min(wait, MAX_WAIT), ""
