"""What Companion does by itself right now, what waits for it, and "Stop" on Home.

``Progress`` is in memory: the service writes it, the web page (in the same process) reads it. Stop is a file, so it is
still there after a restart: ``<data>/background-stopped.json`` = {"by", "since"}. While it is there the service starts
no recipe, deletes no tag and asks the AI nothing by itself. A file that can't be read counts as stopped too. What a
person or an access key asks for still works.

Not the same as ``writes-stopped.json`` (state.py): that one means something went wrong while writing.
"""

from __future__ import annotations

import threading
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Iterator

from .health import parse_time
from .state import iso
from .store import file_lock, read_json, write_json

FILE = "background-stopped.json"
LINES, AI, NAMES, EASY, MEASURES, TITLES, AUTHORS, SYNC, TAGS, FOODS = (
    "lines", "ai", "names", "easy", "measures", "titles", "authors", "sync", "tags", "foods")
# step -> (while it is busy with it, on the list of what waits)
WORDS = {
    LINES: ("Reading ingredient lines", "Ingredient lines"),
    AI: ("Asking the AI", "Questions for the AI: tags and clearer steps"),
    NAMES: ("Asking the AI for step names", "Step names"),
    EASY: ("Making easy versions", "Easy versions"),
    MEASURES: ("Adding the other measurements", "The other measurements"),
    TITLES: ("Looking at titles", "Titles"),
    AUTHORS: ("Looking up who wrote it", "Authors"),
    SYNC: ("Comparing recipes with their easy copies", "Edited recipes with an easy copy"),
    TAGS: ("Cleaning up tags", "Tag clean-up"),
    FOODS: ("Renaming foods", "Names of foods"),
}
NEED_AI = (AI, NAMES, EASY)
SHOWN = 10  # names on the list, for each step


def for_the_ai(waits: list[dict[str, Any]]) -> int:
    """How many recipes Companion will ask the AI about by itself."""
    return sum(row["count"] for row in waits if row.get("step") in NEED_AI)


class Progress:
    """Each value is replaced as a whole, never changed, so a page can read it at any moment."""

    def __init__(self):
        self._lock = threading.Lock()
        self._step = ""
        self._now: dict[str, Any] | None = None
        self.waits: list[dict[str, Any]] = []  # [{"step", "count", "names"}]
        self.recipes = 0  # how many different ones these are
        self.ai_down = False

    @contextmanager
    def step(self, code: str) -> Iterator[None]:
        """Around one step of a check. It shows once there is something to do (``at``), and is always cleared after it."""
        self._set(code, None)
        try:
            yield
        finally:
            self.clear()

    def at(self, recipe: str, done: int = 0, total: int = 0) -> None:
        """Busy with this recipe. ``done``: before this one; ``total`` 0: not known."""
        with self._lock:
            if self._step:
                self._now = {"step": self._step, "text": WORDS[self._step][0], "recipe": recipe, "done": done, "total": total}

    def clear(self) -> None:
        self._set("", None)

    def _set(self, step: str, now: dict | None) -> None:
        with self._lock:
            self._step, self._now = step, now

    @property
    def current_step(self) -> str:
        return self._step

    def now(self) -> dict[str, Any] | None:
        now = self._now
        return dict(now) if now else None


# --- Stop and Continue ------------------------------------------------------------------------------


@dataclass(frozen=True)
class Stopped:
    by: str = ""
    since: datetime | None = None
    damaged: bool = False

    def to_data(self) -> dict[str, Any]:
        return {"by": self.by, "since": iso(self.since) if self.since else None, "damaged": self.damaged}


def stopped(data_dir: Path) -> Stopped | None:
    try:
        data = read_json(Path(data_dir) / FILE)
        if not isinstance(data["by"], str) or (since := parse_time(data["since"])) is None:
            raise ValueError("not what Companion wrote")
        return Stopped(data["by"], since)
    except FileNotFoundError:
        return None
    except (OSError, ValueError, KeyError, TypeError, RecursionError):
        return Stopped(damaged=True)


def stop(data_dir: Path, by: str, now: datetime) -> tuple[Stopped, bool]:
    """(how it is now, whether this did it). The first one who pressed it stays the one. Raises Busy and OSError."""
    path = Path(data_dir) / FILE
    with file_lock(path):
        old = stopped(data_dir)
        if old:
            return old, False
        write_json(path, {"by": by, "since": iso(now)})
    return Stopped(by, now), True


def go_on(data_dir: Path) -> bool:
    """False if it was not stopped. Raises Busy and OSError."""
    path = Path(data_dir) / FILE
    with file_lock(path):
        try:
            path.unlink()
        except FileNotFoundError:
            return False
    return True
