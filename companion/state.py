"""What the service remembers between cycles and restarts, kept in the data folder.

    <data>/state.json       cutoff, recipes already handled, skip list, alerts already sent
    <data>/writes-stopped.json   present while writing is stopped (any process may set it)
    <data>/write.lock       held while a recipe is being changed
    <data>/companion.lock   held while the service runs (one copy only)

The cutoff is chosen once, on the first start, and never moved. If the data folder was used
before but ``state.json`` is gone or unreadable, nothing is guessed: the problem is
reported and nothing is written until the owner sets a cutoff again (``set-cutoff``).
An unreadable file is left exactly as it is, for inspection.
"""

from __future__ import annotations

import fcntl
import os
import re
import time
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Iterable, TextIO

from .store import Busy, read_json, utc_now, write_json

STATE_FILE = "state.json"
STATUS_FILE = "status.json"
LOCK_FILE = "companion.lock"
WRITE_LOCK_FILE = "write.lock"  # held while a recipe is being changed (service or command)
CUTOFF_REQUEST_FILE = "set-cutoff.json"  # left by set-cutoff while the service runs
STOP_FILE = "writes-stopped.json"  # present while writing is stopped; resume deletes it
STATE_VERSION = 1
_DICT_KEYS = ("seen", "skip", "alerted", "aiWaiting", "aiCatchUp", "aiDone", "aiAlert", "aiFailed", "summary", "measure", "names", "titles", "easy", "older", "authors", "newest", "asked", "tidy")
SAID_FOR = timedelta(days=7)  # how long the pages say that a new idea was not used

# Files that show the data folder has been used before.
# (Not the lock file: it is created before the state is read.)
_USED_MARKERS = (STATUS_FILE, "snapshots")


_TIME = re.compile(r"\d{4}-\d\d-\d\d(?:[T ]\d\d:\d\d(?::\d\d(?:\.\d+)?)?(?:Z|[+-]\d\d:?\d\d)?)?", re.I)
CUTOFF_EXAMPLE = "for example 2026-12-01 or 2026-12-01T18:30:00 (UTC)"


def cutoff_time(value: object, now: datetime | None = None) -> str:
    """``value`` as Mealie compares it (UTC). ValueError when it is no real date or time, or later than ``now``: with such
    a cutoff every recipe could count as new, or none ever again."""
    text = value.strip() if isinstance(value, str) else ""
    try:
        if not _TIME.fullmatch(text):
            raise ValueError
        text = re.sub(r"(\.\d{6})\d+", r"\1", text)  # Python reads no more than that
        at = datetime.fromisoformat(text.upper().replace("Z", "+00:00"))
        utc = at.astimezone(timezone.utc) if at.tzinfo else at.replace(tzinfo=timezone.utc)
    except (ValueError, OverflowError):
        raise ValueError(f"{value!r} is not a date or time Companion can use. Write year-month-day, {CUTOFF_EXAMPLE}") from None
    if now and utc > now:
        raise ValueError(f"{text} is in the future, so no recipe would count as new. Give a time that has passed, "
                         f"{CUTOFF_EXAMPLE}")
    if at.utcoffset():
        return utc.replace(tzinfo=None).isoformat()
    return text.upper().replace(" ", "T")


def writes_stopped(data_dir: Path) -> dict | None:
    """Why writing is stopped, or None. Its own file, so any process can set or clear it."""
    path = Path(data_dir) / STOP_FILE
    if not path.exists():
        return None
    try:
        data = read_json(path)
    except (OSError, ValueError):
        return {"reason": f"{path} exists but cannot be read", "at": None}
    if not isinstance(data, dict):
        return {"reason": str(data), "at": None}
    return {"at": None, **data, "reason": str(data.get("reason") or f"{path} does not say why")}  # in doubt: stopped


def stop_writes(data_dir: Path, reason: str, now: datetime) -> None:
    write_json(Path(data_dir) / STOP_FILE, {"reason": reason, "at": iso(now)})


def resume_writes(data_dir: Path) -> bool:
    """Allow writing again. True if it was stopped."""
    path = Path(data_dir) / STOP_FILE
    if not path.exists():
        return False
    path.unlink()
    return True


class AlreadyRunning(Exception):
    pass


@contextmanager
def write_lock(data_dir: Path, timeout: float = 60):
    """Only one process changes recipes at a time: the service between recipes, or a
    command such as ``process`` or ``undo`` run with ``docker exec``."""
    path = Path(data_dir) / WRITE_LOCK_FILE
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o750)
    with open(path, "a+", encoding="utf-8") as f:
        deadline = time.monotonic() + timeout
        while True:
            try:
                fcntl.flock(f.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except OSError:
                if time.monotonic() >= deadline:
                    raise Busy(f"another process is changing a recipe (waited {timeout:g} s)") from None
                time.sleep(0.2)
        try:
            yield
        finally:
            fcntl.flock(f.fileno(), fcntl.LOCK_UN)


def service_running(data_dir: Path) -> bool:
    """True if the service holds its lock (it is running against this data folder)."""
    path = Path(data_dir) / LOCK_FILE
    if not path.exists():
        return False
    with open(path, "a+", encoding="utf-8") as f:
        try:
            fcntl.flock(f.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            return True
        fcntl.flock(f.fileno(), fcntl.LOCK_UN)
        return False


def iso(dt: datetime) -> str:
    """Our own times: UTC with a Z, to the second."""
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def data_dir_used(data_dir: Path) -> bool:
    return any((Path(data_dir) / name).exists() for name in _USED_MARKERS)


def acquire_lock(data_dir: Path) -> TextIO:
    """Hold an exclusive lock for as long as the returned file stays open.

    The kernel drops the lock when the process ends, even after a crash, so a stale lock
    file never blocks a restart.
    """
    path = Path(data_dir) / LOCK_FILE
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o750)
    f = open(path, "a+", encoding="utf-8")
    try:
        fcntl.flock(f.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        f.seek(0)
        holder = f.read().strip()
        f.close()
        raise AlreadyRunning(f"Another copy of Mealie Companion is using {path.parent}"
                             + (f" ({holder})" if holder else "")) from None
    try:  # only to say who has it: a full disk is no reason not to start
        os.ftruncate(f.fileno(), 0)
        os.write(f.fileno(), f"pid {os.getpid()} since {iso(utc_now())}\n".encode())
    except OSError:
        pass
    return f


class State:
    """``state.json``. Call ``save()`` after changes; it is skipped when the file is broken."""

    def __init__(self, data_dir: Path):
        self.path = Path(data_dir) / STATE_FILE
        self.data: dict[str, Any] = {}
        self.problem: str | None = None  # set when the file must not be trusted or replaced
        self._dirty = False
        self._only_cutoff = False  # the problem is the cutoff alone: the rest is kept when it is set again

    # --- loading ----------------------------------------------------------------------

    @classmethod
    def load(cls, data_dir: Path) -> "State":
        state = cls(data_dir)
        used_before = data_dir_used(data_dir)
        if state.path.exists():
            try:
                data = read_json(state.path)
                if not isinstance(data, dict) or not isinstance(data.get("version"), int):
                    raise ValueError("not a Companion state file")
                if data["version"] > STATE_VERSION:
                    raise ValueError(f"made by a newer version (state version {data['version']})")
            except (OSError, ValueError) as exc:  # json errors are ValueErrors
                state.problem = (f"{state.path} cannot be read ({exc}). It was left as it is. "
                                 "Fix or remove it, then run set-cutoff.")
            else:
                state.data = data
                try:
                    if data.get("cutoff") is not None:  # (the first one is Mealie's own time)
                        cutoff_time(data["cutoff"], None if data.get("cutoffReason") == "first start"
                                    else utc_now() + timedelta(days=1))
                except ValueError as exc:
                    state._only_cutoff = True
                    state.problem = (f"The cutoff (which recipes are new) in {state.path} can't be used: {exc}. "
                                     "Run set-cutoff.")
        elif not used_before:
            state._dirty = True  # first start: create the file at once (see Companion)
        else:
            state.problem = (f"{state.path} is missing, but {state.path.parent} was used before, so the "
                             "cutoff (which recipes are new) is lost. Companion will not guess a new one: "
                             "run set-cutoff.")
        # With a problem, these defaults live in memory only: save() never writes them.
        state.data.setdefault("version", STATE_VERSION)
        for key in _DICT_KEYS:
            if not isinstance(state.data.get(key), dict):
                state.data[key] = {}
        return state

    @property
    def usable(self) -> bool:
        return self.problem is None

    def save(self) -> None:
        if self.problem is None and self._dirty:
            write_json(self.path, self.data)
            self._dirty = False

    def _set(self, key: str, value: Any) -> None:
        if key not in self.data or self.data[key] != value:
            self.data[key] = value
            self._dirty = True

    # --- cutoff -----------------------------------------------------------------------

    @property
    def has_cutoff(self) -> bool:
        return "cutoff" in self.data

    @property
    def cutoff(self) -> str | None:
        """Mealie ``createdAt`` of the newest recipe at install time (None: include all)."""
        return self.data.get("cutoff")

    def set_cutoff(self, value: str | None, *, reason: str, now: datetime | None = None) -> None:
        """Set the cutoff, also repairing a missing or unreadable file."""
        if self.problem is not None:
            self.problem = None
            if not self._only_cutoff:
                self.data = {"version": STATE_VERSION, **{key: {} for key in _DICT_KEYS}}
            self._only_cutoff = False
        self._set("cutoff", value)
        self._set("cutoffSetAt", iso(now or utc_now()))
        self._set("cutoffReason", reason)
        self._dirty = True

    # --- recipes already handled ------------------------------------------------------

    def seen_at(self, recipe_id: str) -> str | None:
        """``updatedAt`` at which the recipe was last found done (marked or nothing to do)."""
        return self.data["seen"].get(recipe_id)

    def mark_seen(self, recipe_id: str, updated_at: str) -> None:
        if self.data["seen"].get(recipe_id) != updated_at:
            self.data["seen"][recipe_id] = updated_at
            self._dirty = True

    def forget_seen(self, recipe_id: str) -> None:
        if self.data["seen"].pop(recipe_id, None) is not None:
            self._dirty = True

    # --- the newest version Companion has read, for the "Outdated" mark ({id: updatedAt}) ---

    def note_versions(self, wanted: set[str], found: dict[str, str]) -> None:
        """``found``: what was just read. Only recipes in ``wanted`` (something waits that needs it) are kept."""
        self._set("newest", {rid: upd for rid, upd in {**self.data["newest"], **found}.items() if rid in wanted})

    def versions(self) -> dict[str, str]:
        """id -> the newest version known: the one last read, or the one last found done."""
        out: dict[str, str] = {}
        for known in (self.data["seen"], self.data["newest"]):
            for rid, upd in known.items():
                if isinstance(upd, str) and upd > out.get(rid, ""):
                    out[rid] = upd
        return out

    # --- skip list --------------------------------------------------------------------

    def skipped(self, recipe_id: str, updated_at: str) -> bool:
        """On the skip list, and not changed since (a change gives it another try)."""
        entry = self.data["skip"].get(recipe_id)
        return bool(entry) and entry.get("updatedAt") == updated_at

    def add_skip(self, recipe_id: str, *, name: str, updated_at: str, reason: str, now: datetime) -> None:
        self.data["skip"][recipe_id] = {"name": name, "updatedAt": updated_at, "reason": reason, "at": iso(now)}
        self._dirty = True

    def remove_skip(self, recipe_id: str) -> None:
        if self.data["skip"].pop(recipe_id, None) is not None:
            self._dirty = True

    def keep_skips(self, recipe_ids: set[str]) -> None:
        """Forget skipped recipes that are not in Mealie any more."""
        for rid in [r for r in self.data["skip"] if r not in recipe_ids]:
            self.remove_skip(rid)

    @property
    def skip_list(self) -> dict[str, dict]:
        return dict(self.data.get("skip") or {})

    # --- writes stopped (its own file, see stop_writes) --------------------------------

    @property
    def writes_stopped(self) -> dict | None:
        return writes_stopped(self.path.parent)

    def stop_writes(self, reason: str, now: datetime) -> None:
        stop_writes(self.path.parent, reason, now)

    # --- alerts already sent (so a restart does not send them again) -------------------

    @property
    def alerted(self) -> dict[str, str]:
        return self.data["alerted"]

    def set_alerted(self, alerted: dict[str, str]) -> None:
        self._set("alerted", dict(alerted))

    # --- the AI pass (clean-up; later AI tags and food matching) -----------------------
    #
    # aiWaiting: recipes waiting for the AI pass, oldest first ({id: {name, since}}, and passed: true while ONLY_TAG passes it over).
    # aiCatchUp: recipes done without the AI while it was down (AI_CATCH_UP), for later.
    # aiDone:    {id: updatedAt} the AI pass finished at, so it is not asked again.
    # aiAlert:   {"sentAt": ...} while the "recipes wait for the AI" alert is out.

    def ai_done_at(self, recipe_id: str) -> str | None:
        return self.data["aiDone"].get(recipe_id)

    def ai_queued(self, recipe_id: str) -> bool:
        return recipe_id in self.data["aiWaiting"] or recipe_id in self.data["aiCatchUp"]

    def ai_wait(self, recipe_id: str, *, name: str, now: datetime) -> None:
        if not self.ai_queued(recipe_id):
            self.data["aiWaiting"][recipe_id] = {"name": name, "since": iso(now)}
            self._dirty = True

    def ai_wait_from(self, now: datetime) -> None:
        """Companion was stopped by hand: count the waiting for the AI from here."""
        for rid, entry in self.data["aiWaiting"].items():
            self.data["aiWaiting"][rid] = {**entry, "since": iso(now)}
            self._dirty = True

    def ai_passed_over(self, is_passed: Callable[[str], bool], now: datetime) -> None:
        """ONLY_TAG: the time a recipe was passed over is not time the AI was away. Kept with the recipe, so it also counts right when
        the tag was added while Companion was stopped, and the other recipes keep their own waiting time."""
        for rid, entry in self.data["aiWaiting"].items():
            if is_passed(rid) != bool(entry.get("passed")):
                rest = {k: v for k, v in entry.items() if k != "passed"}
                self.data["aiWaiting"][rid] = {**rest, "passed": True} if is_passed(rid) else {**rest, "since": iso(now)}
                self._dirty = True

    def ai_to_catch_up(self, recipe_id: str) -> None:
        entry = self.data["aiWaiting"].pop(recipe_id, None)
        if entry is not None:
            self.data["aiCatchUp"][recipe_id] = entry
            self._dirty = True

    def ai_finish(self, recipe_id: str, updated_at: str | None) -> None:
        """The AI pass is over for this recipe (done, or given up without catch-up)."""
        self.data["aiWaiting"].pop(recipe_id, None)
        self.data["aiCatchUp"].pop(recipe_id, None)
        if updated_at:
            self.data["aiDone"][recipe_id] = updated_at
        self._dirty = True

    def ai_failed(self, recipe_id: str, *, name: str, slug: str, updated_at: str, reason: str, now: datetime,
                  said: dict[str, str] | None = None) -> None:
        """The AI answered, but nothing could be done with it. Home shows it until the recipe changes. ``said``: someone had pressed
        "Ask again", and this is what the pages tell them ({kind of idea: sentence}), for a week at most."""
        said = {**self.data["aiFailed"].get(recipe_id, {}).get("said", {}), **(said or {})}
        self.data["aiFailed"][recipe_id] = {"name": name, "slug": slug, "updatedAt": updated_at, "reason": reason,
                                            "at": iso(now), **({"said": said} if said else {})}
        self._dirty = True

    def ai_worked(self, recipe_id: str) -> None:
        if self.data["aiFailed"].pop(recipe_id, None) is not None:
            self._dirty = True

    def said_of(self, recipe_id: str) -> str | None:
        """updatedAt of the recipe that something is said about."""
        return (self.data["aiFailed"].get(recipe_id) or {}).get("updatedAt")

    def ai_failed_follow(self, recipe_id: str, after: str, kind: str | None = None) -> None:
        """Companion itself changed the recipe: what is said about it stays, but not about the ``kind`` of idea that was written."""
        entry = self.data["aiFailed"][recipe_id]
        entry["updatedAt"] = after
        if entry["said"].pop(kind, None) and not entry["said"]:
            del self.data["aiFailed"][recipe_id]
        self._dirty = True

    # --- recipes that someone pressed "Ask again" for: what comes of it is said on the pages ---

    def asked_again(self, recipe_id: str) -> None:
        self.data["asked"][recipe_id] = True
        self._dirty = True

    def was_asked_again(self, recipe_id: str) -> bool:
        return recipe_id in self.data["asked"]

    def asked_done(self, recipe_id: str) -> None:
        if self.data["asked"].pop(recipe_id, None) is not None:
            self._dirty = True

    def keep_ai_failed(self, versions: dict[str, str], now: datetime) -> None:
        """``versions``: id -> updatedAt of the recipes there are now. Forget the others and the edited ones."""
        for rid, entry in list(self.data["aiFailed"].items()):
            if versions.get(rid) != entry.get("updatedAt") or entry.get("said") and entry["at"] < iso(now - SAID_FOR):
                self.ai_worked(rid)

    @property
    def ai_failed_list(self) -> list[dict]:
        return [{**entry, "id": rid} for rid, entry in self.data["aiFailed"].items()]

    @property
    def ai_waiting(self) -> dict[str, dict]:
        return dict(self.data["aiWaiting"])

    @property
    def ai_catch_up(self) -> dict[str, dict]:
        return dict(self.data["aiCatchUp"])

    @property
    def ai_alert(self) -> dict:
        return self.data["aiAlert"]

    def set_ai_alert(self, value: dict) -> None:
        self._set("aiAlert", dict(value))

    # --- recipes that still get the other measurements, oldest first ({id: name}) ---------

    @property
    def to_measure(self) -> dict[str, str]:
        return dict(self.data["measure"])

    def measure_later(self, recipe_id: str, name: str) -> None:
        if recipe_id not in self.data["measure"]:
            self.data["measure"][recipe_id] = name
            self._dirty = True

    def measured(self, recipe_id: str) -> None:
        if self.data["measure"].pop(recipe_id, None) is not None:
            self._dirty = True

    # --- new recipes whose tags are still tidied while AI tags is off ({id: name}) ---------

    @property
    def to_tidy(self) -> dict[str, str]:
        return dict(self.data["tidy"])

    def tidy_later(self, recipe_id: str, name: str) -> None:
        if recipe_id not in self.data["tidy"]:
            self.data["tidy"][recipe_id] = name
            self._dirty = True

    def tidied(self, recipe_id: str) -> None:
        if self.data["tidy"].pop(recipe_id, None) is not None:
            self._dirty = True

    # --- older recipes with the other measurements: the version that was looked at last ({id: updatedAt}) ---

    def older_at(self, recipe_id: str) -> str | None:
        return self.data["older"].get(recipe_id)

    def older_looked(self, recipe_id: str, updated_at: str) -> None:
        if self.data["older"].get(recipe_id) != updated_at:
            self.data["older"][recipe_id] = updated_at
            self._dirty = True

    def keep_older(self, recipe_ids: Iterable[str]) -> None:
        self._set("older", {rid: upd for rid, upd in self.data["older"].items() if rid in recipe_ids})

    # --- recipes whose step names are asked for later, oldest first ({id: name}) ----------

    @property
    def to_name(self) -> dict[str, str]:
        return dict(self.data["names"])

    def name_later(self, recipe_id: str, name: str) -> None:
        if recipe_id not in self.data["names"]:
            self.data["names"][recipe_id] = name
            self._dirty = True

    def named(self, recipe_id: str) -> None:
        if self.data["names"].pop(recipe_id, None) is not None:
            self._dirty = True

    # --- recipes whose Easy to follow version is made later, oldest first ({id: name}) ----

    @property
    def to_ease(self) -> dict[str, str]:
        return dict(self.data["easy"])

    def ease_later(self, recipe_id: str, name: str) -> None:
        if recipe_id not in self.data["easy"]:
            self.data["easy"][recipe_id] = name
            self._dirty = True

    def eased(self, recipe_id: str) -> None:
        if self.data["easy"].pop(recipe_id, None) is not None:
            self._dirty = True

    # --- recipes whose name still has to be looked at, oldest first ({id: name}) -----------

    @property
    def to_title(self) -> dict[str, str]:
        return dict(self.data["titles"])

    def title_later(self, recipe_id: str, name: str) -> None:
        if recipe_id not in self.data["titles"]:
            self.data["titles"][recipe_id] = name
            self._dirty = True

    def titled(self, recipe_id: str) -> None:
        if self.data["titles"].pop(recipe_id, None) is not None:
            self._dirty = True

    # --- new recipes whose author is still to be looked up, oldest first ({id: name}) -----

    @property
    def to_author(self) -> dict[str, str]:
        return dict(self.data["authors"])

    def author_later(self, recipe_id: str, name: str) -> None:
        if recipe_id not in self.data["authors"]:
            self.data["authors"][recipe_id] = name
            self._dirty = True

    def authored(self, recipe_id: str) -> None:
        if self.data["authors"].pop(recipe_id, None) is not None:
            self._dirty = True

    # --- daily summary: counts since the last one, and the day it was sent --------------

    @property
    def summary(self) -> dict:
        return self.data["summary"]

    def count(self, what: str, n: int = 1) -> None:
        if n:
            counts = self.data["summary"].setdefault("counts", {})
            counts[what] = counts.get(what, 0) + n
            total = self.data["summary"].setdefault("total", {})  # never starts again: each person counts from their own last summary
            total[what] = total.get(what, 0) + n
            self._dirty = True

    def summary_sent(self, day: str, *, reset: bool) -> None:
        self.data["summary"]["lastOn"] = day
        if reset:
            self.data["summary"]["counts"] = {}
        self._dirty = True
