"""Files in the data folder: written atomically, readable only by the service's user.

Layout (BRIEF "Shared core"):
    <data>/snapshots/<recipe id>/<UTC time>-<feature>.json
Later steps add the cutoff, skip list, lock file, status and suggestions here.
"""

from __future__ import annotations

import errno
import fcntl
import json
import os
import re
import tempfile
import threading
import time
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from itertools import groupby
from pathlib import Path
from typing import Any, Callable

from .log import get_logger

# snapshot states
PENDING = "pending"  # saved before the PATCH; the PATCH may or may not have happened
WRITTEN = "written"  # PATCH done and checked
FAILED = "failed"  # PATCH refused or not sent; nothing changed in Mealie
UNDONE = "undone"

_SAFE_ID = re.compile(r"^[A-Za-z0-9-]{1,64}$")


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


class Busy(Exception):
    """Another process or thread is using the file (or changing a recipe) right now."""


_OWN_TROUBLE = {errno.ENOSPC, errno.EDQUOT, errno.EROFS, errno.EACCES, errno.EPERM, errno.EIO, errno.EISDIR, errno.ENOTDIR,
                errno.EMFILE, errno.ENFILE}
ROOM = 1_000_000  # bytes that must fit, more than any one file here needs


def own_trouble(exc: BaseException) -> bool:
    """A full disk, or a file or folder that can't be used: Companion's own trouble, never that of the recipe in hand."""
    return isinstance(exc, OSError) and exc.errno in _OWN_TROUBLE


def cant_write(data_dir: Path) -> OSError | None:
    """Why the data folder can't be written now, by trying it. Without the folder of the snapshots nothing may be changed
    in Mealie, so that one counts too."""
    data_dir = Path(data_dir)
    if not data_dir.is_dir():  # nothing was ever started here
        return None
    try:
        with tempfile.NamedTemporaryFile(prefix=".tmp-", dir=data_dir) as f:
            f.write(os.urandom(ROOM))
            f.flush()
            os.fsync(f.fileno())
        snapshots = data_dir / "snapshots"
        if snapshots.is_dir() and not os.access(snapshots, os.W_OK | os.X_OK):
            raise PermissionError(errno.EACCES, os.strerror(errno.EACCES), str(snapshots))
    except OSError as exc:
        return exc
    return None


LOCK_WAIT = 10  # seconds; these locks are held for milliseconds
_held = threading.local()  # lock files this thread holds already


@contextmanager
def file_lock(path: Path, *, timeout: float | None = None, create: bool = True):
    """Only one process or thread reads, changes and writes ``path`` at a time.

    Uses a lock file beside it (``.<name>.lock``), because ``path`` itself is replaced on every
    write. A thread that holds the lock may take it again. ``create=False``: without a lock file
    there is nothing to wait for, and none is made.
    """
    lock = path.with_name(f".{path.name}.lock")
    held = _held.__dict__.setdefault("paths", set())
    key = os.path.abspath(lock)
    if key in held:
        yield
        return
    if create:
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o750)
    try:
        f = open(lock, "a+" if create else "r", encoding="utf-8")
    except FileNotFoundError:
        if create:
            raise
        yield
        return
    timeout = LOCK_WAIT if timeout is None else timeout
    with f:
        deadline = time.monotonic() + timeout
        while True:
            try:
                fcntl.flock(f.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except OSError:
                if time.monotonic() >= deadline:
                    raise Busy(f"{path.name} is being changed by something else (waited {timeout:g} s)") from None
                time.sleep(0.05)
        held.add(key)
        try:
            yield
        finally:
            held.discard(key)
            fcntl.flock(f.fileno(), fcntl.LOCK_UN)


def write_json(path: Path, data: Any) -> None:
    write_text(path, json.dumps(data, indent=2, ensure_ascii=False, sort_keys=True))


def write_text(path: Path, text: str, mode: int = 0o640) -> None:
    """Write via a temporary file and rename, so a crash never leaves half a file."""
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o750)
    fd, tmp = tempfile.mkstemp(prefix=".tmp-", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        os.chmod(tmp, mode)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except FileNotFoundError:
            pass
        raise


def read_json(path: Path) -> Any:
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def read_checked(path: Path, check: Callable[[dict], object] | None = None, *, aside: bool = True,
                 strict: bool = False) -> dict | None:
    """The JSON object in ``path``, or None if it is missing or damaged; ``check`` raises for the wrong shape.

    A damaged file is put aside as ``*.damaged`` (``aside``), never deleted, so that it stops nothing else.
    ``strict``: a file that can't be read at all raises OSError, so that nobody writes over it.
    """
    log = get_logger("files")
    try:
        data = read_json(path)
        if not isinstance(data, dict):
            raise ValueError("not an object")
        if check:
            check(data)
        return data
    except FileNotFoundError:
        pass
    except OSError as exc:
        if strict:
            raise
        log.warning("Cannot read %s (%s)", path.name, exc)
    except (ValueError, KeyError, TypeError, AttributeError, RecursionError) as exc:
        if not aside:
            log.warning("%s is damaged and skipped (%s: %s)", path.name, type(exc).__name__, exc)
            return None
        target, n = path.with_name(f"{path.name}.damaged"), 1
        while target.exists():
            n += 1
            target = path.with_name(f"{path.name}.{n}.damaged")
        try:
            path.replace(target)
        except FileNotFoundError:  # someone else was first
            return None
        except OSError as why:
            if strict:
                raise
            log.warning("%s is damaged (%s: %s) and can't be put aside (%s)", path.name, type(exc).__name__, exc, why)
            return None
        log.warning("%s is damaged (%s: %s): put aside as %s", path.name, type(exc).__name__, exc, target.name)
    return None


def damaged_copies(path: Path) -> list[Path]:
    """What was put aside for this file."""
    return sorted(path.parent.glob(f"{path.name}*.damaged"))


_HALF = re.compile("[\ud800-\udfff]")  # half a character: no file and no page can hold it
MAX_DEPTH = 40


def whole(data: Any) -> bool:
    """False for what came from outside and can't be kept or shown: text with half a character in it, or lists
    in lists in lists."""
    todo, seen = [(data, 0)], set()
    while todo:
        x, depth = todo.pop()
        if isinstance(x, str):
            if _HALF.search(x):
                return False
        elif isinstance(x, (dict, list)) and id(x) not in seen:
            if depth >= MAX_DEPTH:
                return False
            seen.add(id(x))  # YAML can point back at a list
            todo += [(y, depth + 1) for y in ((*x, *x.values()) if isinstance(x, dict) else x)]
    return True


def check_rows(value: object) -> None:
    """For ``read_checked``: a list of objects."""
    if not isinstance(value, list) or not all(isinstance(x, dict) for x in value):
        raise ValueError("not a list of objects")


TRIMMED = "trimmed"  # in a snapshot: when its undo data was thrown away (UNDO_DAYS)
_NAMES = ("tags", "recipeCategory")  # kept by name, so the history still says what went on and off


def trimmed(snap: dict) -> bool:
    return bool(snap.get(TRIMMED))


class Renames:
    """The addresses recipes had before Companion changed their names: ``<data>/renames.json``."""

    def __init__(self, data_dir: Path):
        self.path = Path(data_dir) / "renames.json"

    def all(self) -> dict:
        try:
            data = read_json(self.path) if self.path.exists() else {}
        except (OSError, ValueError):
            return {}
        if not isinstance(data, dict):
            return {}
        return {rid: x for rid, x in data.items() if isinstance(x, dict) and isinstance(x.get("slug"), str)
                and isinstance(x.get("old"), list)}

    def add(self, recipe_id: str, old_slug: str, new_slug: str) -> None:
        with file_lock(self.path):
            data = self.all()
            old = data.get(recipe_id, {}).get("old", [])
            old = dict.fromkeys(s for s in [*old, old_slug] if s and s != new_slug)
            data[recipe_id] = {"slug": new_slug, "old": list(old)}
            write_json(self.path, data)

    def current(self) -> dict[str, str]:
        """id -> the address now, for recipes that were renamed."""
        return {rid: x["slug"] for rid, x in self.all().items()}

    @staticmethod
    def now_at(renamed: dict, recipe_id: str, slug: str) -> str:
        """``slug`` as written down once, or the newer one if it is one of the recipe's old addresses. (A slug that
        is not: someone renamed the recipe in Mealie since, and that one is newer.) ``renamed``: ``all()``."""
        x = renamed.get(recipe_id)
        return x["slug"] if x and slug in x["old"] else slug

    def ids_for(self, slug: str) -> list[str]:
        """The recipes that had this address before."""
        return [rid for rid, x in self.all().items() if slug in x.get("old", [])]


_STAMP, _STAMPED = "%Y%m%dT%H%M%S.%fZ", re.compile(r"\d{8}T\d{6}\.\d{6}Z")  # how the name of a snapshot starts


def _moment(path: Path) -> str:
    return m[0] if (m := _STAMPED.match(path.name)) else path.name


def _as_made(rows: list[tuple[Path, dict]]) -> list[tuple[Path, dict]]:
    """Changes to one recipe that were saved in the same moment, in the order they were made. Before ``save`` took care of that, "measure" came
    before "parse". Only when all of them prove it: each found the recipe just as the one before had left it. Else they stay in the order of their names."""
    try:
        found = {snap["updatedAtBefore"]: (path, snap) for path, snap in rows if snap["status"] in (WRITTEN, UNDONE) and snap["updatedAtBefore"]}
        left = {snap["updatedAtAfter"] for _, snap in rows}
        first = [at for at in found if at not in left]
        if len(found) != len(rows) or len(left) != len(rows) or len(first) != 1:
            return rows
        out, at = [], first[0]
        while at in found:
            out.append(found.pop(at))
            at = out[-1][1]["updatedAtAfter"]
        return rows if found else out
    except (KeyError, TypeError):
        return rows


class SnapshotStore:
    def __init__(self, data_dir: Path):
        self.root = Path(data_dir) / "snapshots"

    def _dir(self, recipe_id: str) -> Path:
        if not _SAFE_ID.match(recipe_id or ""):
            raise ValueError(f"unexpected recipe id {recipe_id!r}")
        return self.root / recipe_id

    def save(self, snapshot: dict, now: datetime | None = None) -> Path:
        """Save a new snapshot; returns its path. The names of the files are the order of the changes, and undo goes by that. So a new one
        always comes after those that are there: also in the same moment ("measure" would be before "parse"), or when the clock was set back."""
        folder, stamp = self._dir(snapshot["recipeId"]), (now or utc_now()).strftime(_STAMP)
        newest = max((m[0] for p in folder.glob("*.json") if (m := _STAMPED.match(p.name))), default="")
        if newest >= stamp:
            stamp = (datetime.strptime(newest, _STAMP) + timedelta(microseconds=1)).strftime(_STAMP)
        feature = re.sub(r"[^a-z0-9]+", "-", snapshot["feature"].lower())
        path = folder / f"{stamp}-{feature}.json"
        n = 1
        while path.exists():  # same microsecond: keep both
            path = path.with_name(f"{stamp}-{n}-{feature}.json")
            n += 1
        write_json(path, snapshot)
        return path

    def update(self, path: Path, **changes: Any) -> dict:
        data = read_json(path)
        data.update(changes)
        write_json(path, data)
        return data

    def older_than(self, limit: datetime, now: datetime | None = None) -> list[Path]:
        """Snapshots from before ``limit`` that still have their undo data, oldest first. With ``now`` also those with a name from later
        than now, when they are certainly old: a clock that once ran ahead gave that name, and all names after it (see ``save``)."""
        paths = sorted(self.root.glob("*/*.json"), key=lambda p: p.name)
        stamp, ahead = limit.strftime(_STAMP), now.strftime(_STAMP) if now else "~"
        old = {p for folder in dict.fromkeys(p.parent for p in paths if _STAMPED.match(p.name) and p.name > ahead) for p in self._certainly_old(folder, limit, now)}
        out = []
        for path in paths:
            if path.name >= stamp and path not in old:
                continue
            try:
                snap = read_json(path)
            except (OSError, ValueError):  # damaged: not ours to throw away
                continue
            if isinstance(snap, dict) and not trimmed(snap):
                out.append(path)
        return out

    def _certainly_old(self, folder: Path, limit: datetime, now: datetime) -> list[Path]:
        """The changes to one recipe up to the last one that itself says it was made before ``limit``: what came before that is older still.
        ``takenAt`` is the clock at that moment. It only counts when nothing else says that this clock was wrong: a change before it, or
        Mealie's own times. In doubt nothing is old."""
        about = timedelta(minutes=1)  # what two clocks may differ, and two changes in the same moment
        from .history import when  # here: it imports this module
        try:
            rows = self.history(folder.name)
            last, newest = 0, None  # newest: the latest time up to there that can be right
            for n, (_, snap) in enumerate(rows, 1):
                taken, before, after = (when(snap.get(key) or "") for key in ("takenAt", "updatedAtBefore", "updatedAtAfter"))
                times = [t for t in (taken, before, after) if t and t <= now]
                if taken and taken + about < limit and (not newest or newest <= taken + about) and before and before <= taken + about and (not after or after < limit):
                    last = n
                newest = max([*times, *([newest] if newest else [])], default=None)
            return [path for path, _ in rows[:last]]
        except (OSError, ValueError, AttributeError, TypeError):  # damaged
            return []

    def trim(self, path: Path, now: datetime) -> None:
        """Throw the undo data away; what the history shows stays. Hold the write lock."""
        snap = read_json(path)
        for side in ("old", "sent"):
            snap[side] = {k: [{"name": x.get("name")} for x in v or [] if isinstance(x, dict)]
                          for k, v in (snap.get(side) or {}).items() if k in _NAMES}
        snap[TRIMMED] = now.isoformat()
        write_json(path, snap)

    def size(self) -> int:
        """Bytes of everything kept to undo changes."""
        return sum(p.stat().st_size for p in self.root.glob("*/*.json"))

    def recipes_with(self, feature: str) -> set[str]:
        """The ids of the recipes with a change of this kind. Only looks at the names of the files."""
        return {p.parent.name for p in self.root.glob(f"*/*-{feature}.json")}

    def history(self, recipe_id: str) -> list[tuple[Path, dict]]:
        """All snapshots for a recipe, oldest first. (The names alone are not always the order, see ``_as_made``.)"""
        folder = self._dir(recipe_id)
        if not folder.is_dir():
            return []
        rows = [(p, read_json(p)) for p in sorted(folder.glob("*.json"))]
        return [row for _, some in groupby(rows, key=lambda row: _moment(row[0])) for row in _as_made(list(some))]

    def since(self, recipe_id: str, first: Path) -> list[tuple[Path, dict]]:
        """That change and all later ones, oldest first."""
        rows = self.history(recipe_id)
        return rows[next((n for n, (path, _) in enumerate(rows) if path.name == first.name), 0):]

    def newest_first(self) -> list[Path]:
        """The snapshots of all recipes. Reads only those that were saved in the same moment as another one of that recipe."""
        paths = sorted(self.root.glob("*/*.json"), key=lambda p: p.name, reverse=True)
        same: dict[tuple[Path, str], list[int]] = {}
        for n, path in enumerate(paths):
            same.setdefault((path.parent, _moment(path)), []).append(n)
        for places in same.values():
            if len(places) > 1:
                try:
                    rows = _as_made([(paths[n], read_json(paths[n])) for n in reversed(places)])
                except (OSError, ValueError):
                    continue
                for n, (path, _) in zip(reversed(places), rows):
                    paths[n] = path
        return paths
