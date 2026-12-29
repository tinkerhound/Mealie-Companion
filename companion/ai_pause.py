"""A program of the owner's own says that the AI is paused, can't be started, or is back (``POST /api/v1/ai``, see ``web/api.py``).

For example a script that stops the AI while the computer is needed for something else, or that sees that it is
overloaded. ``<data>/ai_pause.json``:

    {"state", "reason", "note", "since", "until", "ended"}

``failed`` (the AI can't be started) holds nothing up: Companion goes on trying. It ends with "back", or when Companion
sees the AI answer. Its ``until`` is its ``since``, so that a version from before it reads a pause that is over. A file without ``state`` is a pause.

A program can also say when it will speak again: ``<data>/ai_signs.json`` = {id of its access key: {"heard", "until"}}. After ``until`` Companion says
that it has not heard from it. Each program only speaks for itself, and a key that is gone does not count.

One pause for everyone: whoever speaks last counts. A pause ends when the program says "back", and else by itself
at ``until``, so a program that crashed can't leave the AI paused. The reason is one of ``REASONS``, the note is the
program's own words. Both are only ever shown, as plain text; nothing Companion does depends on them. A file that
can't be read says nothing.
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Callable

from .access_keys import PAUSE, AccessKeys
from .log import get_logger
from .state import iso
from .store import file_lock, read_json, write_json

log = get_logger("ai")

PAUSE_FILE, SIGNS_FILE = "ai_pause.json", "ai_signs.json"
PAUSED, FAILED, BACK, ALIVE = "paused", "failed", "back", "alive"  # all a program can say; alive: only that the program itself still runs
MINUTES, MAX_MINUTES = 15, 24 * 60  # how long a pause lasts unless it is renewed
MAX_NOTE = 80
SOON, LOOK = 5, 0.25  # so many seconds after a question failed, "paused" still explains it; how often that is looked at
CAN = ("failed", "alive", "again_within", "busy", "wait")  # what a program can count on here; older versions know less
# Why, as a program says it: how Home says it, after "The AI is paused: ".
REASONS = {
    "in_use": "its computer is being used for something else",
    "overloaded": "it has too much to do",
    "low_memory": "there is not enough free memory for it",
    "too_hot": "its computer is too hot",
    "starting": "it is starting up",
    "updating": "it is being updated",
    "maintenance": "someone is working on it",
    "asleep": "its computer is asleep or off",
    "no_connection": "there is no connection to it",
    "schedule": "it is not used at this time of day",
    "save_energy": "to save energy",
    "limit": "its limit is used up for now",
    "by_hand": "someone paused it",
}
# The same for "failed", after "The AI can't be started: ".
FAILED_REASONS = {
    "no_answer": "it was started but does not answer",
    "crashed": "it stops again right after it starts",
    "updating": "it is stuck in an update",
    "low_memory": "there is not enough free memory for it",
    "not_installed": "it is not installed, or can't be found",
    "no_connection": "there is no connection to its computer",
}


@dataclass(frozen=True)
class Pause:
    reason: str  # of REASONS, or ""
    note: str
    since: datetime
    until: datetime
    state: str = PAUSED  # or FAILED
    ended: datetime | None = None  # when the program said "back" (the last time, it may say so often)

    def active(self, now: datetime) -> bool:
        # Longer than possible: the clock was set back. Then it does not count.
        return self.state == PAUSED and self.ended is None and timedelta(0) < self.until - now <= timedelta(minutes=MAX_MINUTES + 1)

    @property
    def failed(self) -> bool:
        return self.state == FAILED and self.ended is None

    @property
    def over_at(self) -> datetime:
        """Changes with every "back". ``until`` does not: that is when the pause itself was over."""
        return self.ended or self.until

    @property
    def why(self) -> str:
        """The reason and the note in words, "" if the program gave neither."""
        words, note = _reasons(self.state).get(self.reason, ""), f"“{self.note}”" if self.note else ""
        return f"{words} ({note})" if words and note else words or note


def _reasons(state: str) -> dict[str, str]:
    return FAILED_REASONS if state == FAILED else REASONS


def clean_note(text: str) -> str:
    """One short line without anything that can't be printed."""
    text = " ".join("".join(c if c.isprintable() else " " for c in text).split())
    return text if len(text) <= MAX_NOTE else text[:MAX_NOTE - 1].rstrip() + "…"


def read(data_dir: Path) -> Pause | None:
    """The last thing a program said, also when that is over."""
    try:
        d = read_json(Path(data_dir) / PAUSE_FILE)
        times = [datetime.fromisoformat(d[k].replace("Z", "+00:00")) if d[k] else None for k in ("since", "until", "ended")]
        if times[0] is None or times[1] is None or any(t is not None and t.tzinfo is None for t in times):
            raise ValueError("a time is missing")
        state = d.get("state", PAUSED)
        if state not in (PAUSED, FAILED):
            raise ValueError("an unknown state")
        return Pause(d["reason"] if d["reason"] in _reasons(state) else "", clean_note(d["note"]), times[0], times[1], state, times[2])
    except FileNotFoundError:
        return None
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        log.debug("%s can't be read (%s): nothing said", PAUSE_FILE, type(exc).__name__)
        return None


def current(data_dir: Path, now: datetime) -> Pause | None:
    pause = read(data_dir)
    return pause if pause and pause.active(now) else None


def cut_off(data_dir: Path, now: Callable[[], datetime], wait: bool) -> Pause | None:
    """A question to the AI just failed: the pause that explains it. A program can stop the AI a moment before it says so. So with ``wait``
    this waits a few seconds for that, but only when there is a program that may say it."""
    end = time.monotonic() + SOON if wait and AccessKeys(data_dir).anyone_may(PAUSE) else 0
    while (pause := current(data_dir, now())) is None and time.monotonic() < end:
        time.sleep(LOOK)
    return pause


def failed(data_dir: Path) -> Pause | None:
    """A program said that the AI can't be started, and nobody saw it answer since."""
    said = read(data_dir)
    return said if said and said.failed else None


def start(data_dir: Path, reason: str, note: str, minutes: int, now: datetime) -> tuple[Pause, bool]:
    """Pause, or renew the pause. (the pause, whether it is a new one). Raises Busy and OSError."""
    path = Path(data_dir) / PAUSE_FILE
    with file_lock(path):
        old = current(data_dir, now)
        pause = Pause(reason, clean_note(note), old.since if old else now, now + timedelta(minutes=minutes))
        _write(path, pause)
    return pause, old is None


def fail(data_dir: Path, reason: str, note: str, now: datetime) -> tuple[Pause, bool]:
    """The AI can't be started. (what was noted, whether that is new). Raises Busy and OSError."""
    path = Path(data_dir) / PAUSE_FILE
    with file_lock(path):
        old = failed(data_dir)
        said = Pause(reason, clean_note(note), now, now, FAILED)
        _write(path, said)
    return said, old is None


def seen(data_dir: Path, at: datetime, now: datetime) -> datetime | None:
    """Companion saw the AI answer, ``at``: what a program said before that about not starting is over. When it ended it, else None.
    One from the future means that the clock was set back: over too. Raises Busy and OSError."""
    said = failed(data_dir)
    if said is None or at < said.since <= now:
        return None
    end(data_dir, now)
    last = read(data_dir)
    return last.over_at if last else None


def end(data_dir: Path, now: datetime) -> bool:
    """The AI is back. True if it was paused, or could not be started. Raises Busy and OSError."""
    path = Path(data_dir) / PAUSE_FILE
    with file_lock(path):
        old = read(data_dir)
        paused = old is not None and old.active(now)
        since, until = (old.since, now if paused else min(old.until, now)) if old else (now, now)
        _write(path, Pause("", "", since, until, old.state if old else PAUSED, ended=now))
    return paused or (old is not None and old.failed)


# --- a sign of life of the program itself ---------------------------------------------------------------


def _signs(data_dir: Path) -> dict[str, tuple[datetime, datetime]]:
    """{key: (last heard, expected before)}. Damaged = nothing said."""
    try:
        out = {str(who): tuple(datetime.fromisoformat(d[k].replace("Z", "+00:00")) for k in ("heard", "until"))
               for who, d in read_json(Path(data_dir) / SIGNS_FILE).items()}
        if any(t.tzinfo is None for times in out.values() for t in times):
            raise ValueError("a time without a zone")
        return out
    except FileNotFoundError:
        return {}
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        log.debug("%s can't be read (%s): nothing said", SIGNS_FILE, type(exc).__name__)
        return {}


def expect(data_dir: Path, who: str, minutes: int | None, now: datetime) -> datetime | None:
    """This program spoke, and will again within so many minutes. None: it does not say. Raises Busy and OSError."""
    path = Path(data_dir) / SIGNS_FILE
    if minutes is None and who not in _signs(data_dir):
        return None
    until = None if minutes is None else now + timedelta(minutes=minutes)
    with file_lock(path):
        keys = AccessKeys(data_dir)
        signs = {k: times for k, times in _signs(data_dir).items() if k != who and keys.may(k, PAUSE)}
        if until:
            signs[who] = (now, until)
        write_json(path, {k: {"heard": iso(heard), "until": iso(end)} for k, (heard, end) in signs.items()})
    return until


def silent(data_dir: Path, now: datetime) -> datetime | None:
    """When the program that should have spoken by now was last heard; None if there is none. The one that is silent longest."""
    late = {who: heard for who, (heard, until) in _signs(data_dir).items() if until <= now}
    keys = AccessKeys(data_dir)
    return min((heard for who, heard in late.items() if keys.may(who, PAUSE)), default=None)


def _write(path: Path, pause: Pause) -> None:
    write_json(path, {"state": pause.state, "reason": pause.reason, "note": pause.note, "since": iso(pause.since), "until": iso(pause.until),
                      "ended": iso(pause.ended) if pause.ended else None})
