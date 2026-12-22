"""A program of the owner's own says that the AI is paused, or back (``POST /api/v1/ai``, see ``web/api.py``).

For example a script that stops the AI while the computer is needed for something else, or that sees that it is
overloaded. ``<data>/ai_pause.json``:

    {"reason", "note", "since", "until", "ended"}

One pause for everyone: whoever speaks last counts. A pause ends when the program says "back", and else by itself
at ``until``, so a program that crashed can't leave the AI paused. The reason is one of ``REASONS``, the note is the
program's own words. Both are only ever shown, as plain text; nothing Companion does depends on them. A file that
can't be read is no pause.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path

from .log import get_logger
from .state import iso
from .store import file_lock, read_json, write_json

log = get_logger("ai")

PAUSE_FILE = "ai_pause.json"
PAUSED, BACK = "paused", "back"  # all a program can say
MINUTES, MAX_MINUTES = 15, 24 * 60  # how long a pause lasts unless it is renewed
MAX_NOTE = 80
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


@dataclass(frozen=True)
class Pause:
    reason: str  # of REASONS, or ""
    note: str
    since: datetime
    until: datetime
    ended: datetime | None = None  # when the program said "back" (the last time, it may say so often)

    def active(self, now: datetime) -> bool:
        # Longer than possible: the clock was set back. Then it does not count.
        return self.ended is None and timedelta(0) < self.until - now <= timedelta(minutes=MAX_MINUTES + 1)

    @property
    def over_at(self) -> datetime:
        """Changes with every "back". ``until`` does not: that is when the pause itself was over."""
        return self.ended or self.until

    @property
    def why(self) -> str:
        """The reason and the note in words, "" if the program gave neither."""
        words, note = REASONS.get(self.reason, ""), f"“{self.note}”" if self.note else ""
        return f"{words} ({note})" if words and note else words or note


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
        return Pause(d["reason"] if d["reason"] in REASONS else "", clean_note(d["note"]), *times)
    except FileNotFoundError:
        return None
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        log.debug("%s can't be read (%s): no pause", PAUSE_FILE, type(exc).__name__)
        return None


def current(data_dir: Path, now: datetime) -> Pause | None:
    pause = read(data_dir)
    return pause if pause and pause.active(now) else None


def start(data_dir: Path, reason: str, note: str, minutes: int, now: datetime) -> tuple[Pause, bool]:
    """Pause, or renew the pause. (the pause, whether it is a new one). Raises Busy and OSError."""
    path = Path(data_dir) / PAUSE_FILE
    with file_lock(path):
        old = current(data_dir, now)
        pause = Pause(reason, clean_note(note), old.since if old else now, now + timedelta(minutes=minutes))
        _write(path, pause)
    return pause, old is None


def end(data_dir: Path, now: datetime) -> bool:
    """The AI is back. True if it was paused. Raises Busy and OSError."""
    path = Path(data_dir) / PAUSE_FILE
    with file_lock(path):
        old = read(data_dir)
        paused = old is not None and old.active(now)
        since, until = (old.since, now if paused else min(old.until, now)) if old else (now, now)
        _write(path, Pause("", "", since, until, ended=now))
    return paused


def _write(path: Path, pause: Pause) -> None:
    write_json(path, {"reason": pause.reason, "note": pause.note, "since": iso(pause.since), "until": iso(pause.until),
                      "ended": iso(pause.ended) if pause.ended else None})
