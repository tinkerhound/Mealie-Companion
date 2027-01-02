"""History: what Companion did, for the ``history`` command and the web page.

Two sources, read together:

* **Recipe changes** are the snapshots (``<data>/snapshots/<recipe id>/*.json``). Each holds
  the recipe before the change, so every one can be undone (the latest first). Nothing new
  is stored for them; this module only lists them across all recipes.
* **Other events** that are not a recipe change, such as a tag deleted from Mealie, a new tag
  name approved or rejected, or the AI sorting the existing tags, go to an append-only log:
  ``<data>/history/activity.jsonl`` (one JSON object per line; rotated at ``MAX_BYTES``).

Entries never hold secrets (no token, no notify topic).
"""

from __future__ import annotations

import errno
import json
import os
from dataclasses import dataclass
from datetime import datetime, timezone, tzinfo
from itertools import islice
from pathlib import Path
from typing import Any, Callable, Iterable, Iterator

from . import actor
from .log import get_logger
from .store import FAILED, PENDING, UNDONE, WRITTEN, Renames, SnapshotStore, read_json, trimmed, utc_now

ACTIVITY_FILE = "activity.jsonl"
MAX_BYTES = 2_000_000  # then activity.jsonl becomes activity.1.jsonl (one old file kept)

# Kinds of events in the activity log.
TAG_CREATED = "tag-created"
TAG_DELETED = "tag-deleted"
NAME_APPROVED = "name-approved"
NAME_REJECTED = "name-rejected"
DELETE_APPROVED = "delete-approved"
DELETE_REJECTED = "delete-rejected"
TAGS_SORTED = "tags-sorted"
# Changes to Companion itself. Each has "lines" (what changed, in words, never a secret) and "need": who may
# read it on the web page (a permission, or ADMIN).
SETTINGS_CHANGED = "settings-changed"
TAG_LIST_CHANGED = "tag-list-changed"
PEOPLE_CHANGED = "people-changed"
RESTORED = "restored"
ACCESS_KEYS = "access-keys"
EASY_PAIR = "easy-pair"
MEALIE_BACKUP = "mealie-backup"
MEALIE_SERVER = "mealie-server"
BACKGROUND = "background"
OWN_KINDS = {SETTINGS_CHANGED: "Settings changed", TAG_LIST_CHANGED: "Tag list changed", PEOPLE_CHANGED: "People changed",
             RESTORED: "Backup restored", ACCESS_KEYS: "Access keys",
             MEALIE_BACKUP: "Mealie backup", MEALIE_SERVER: "Mealie server", EASY_PAIR: "Easy to follow",
             BACKGROUND: "Work in the background"}
ADMIN = "admin"
MERGED = "foods-merged"  # two foods or units, or an attempt to: "title", "lines"
BLANKS = "blanks-filled"  # empty details of foods and units filled in, or that taken back: "title", "lines"
FOODS_RENAMED = "foods-renamed"  # the capitals in names of foods, or that taken back: "title", "lines"
FOODS_ADDED = "foods-added"  # a group of the food list put into Mealie: "title", "lines"
IMPORTED = "recipe-imported"  # a recipe that Mealie made from files, or maybe made: "title", "lines"
KINDS = (TAG_CREATED, TAG_DELETED, NAME_APPROVED, NAME_REJECTED, DELETE_APPROVED, DELETE_REJECTED,
         TAGS_SORTED, MERGED, BLANKS, FOODS_RENAMED, FOODS_ADDED, IMPORTED, *OWN_KINDS)
MAX_LINES, MAX_LINE = 40, 300
log = get_logger("history")
BY = (actor.SERVICE, actor.COMMAND, actor.WEB, actor.KEY)  # who did it; for a person on the web page also "who" (the name)


class ActivityLog:
    def __init__(self, data_dir: Path):
        self.folder = Path(data_dir) / "history"
        self.path = self.folder / ACTIVITY_FILE

    def add(self, kind: str, *, by: str = "service", now: datetime | None = None, **detail: Any) -> dict:
        """Append one event. ``detail`` is plain data (names, ids, counts)."""
        if kind not in KINDS:
            raise ValueError(f"unknown history kind {kind!r}")
        if by not in BY:
            raise ValueError(f"unknown 'by' {by!r}")
        entry = {"at": (now or utc_now()).isoformat(), "kind": kind, "by": by, **actor.current().person(), **detail}
        self.folder.mkdir(parents=True, exist_ok=True, mode=0o750)
        if self.path.exists() and self.path.stat().st_size > MAX_BYTES:
            os.replace(self.path, self.folder / ACTIVITY_FILE.replace(".jsonl", ".1.jsonl"))
        line = (json.dumps(entry, ensure_ascii=False, sort_keys=True) + "\n").encode("utf-8")
        fd = os.open(self.path, os.O_RDWR | os.O_APPEND | os.O_CREAT, 0o640)
        try:
            size = os.fstat(fd).st_size
            if size and os.pread(fd, 1, size - 1) != b"\n":
                line = b"\n" + line  # the last one was cut off (power, full disk): this one starts on its own line
            if os.write(fd, line) < len(line):  # one write per line: lines never interleave
                raise OSError(errno.ENOSPC, os.strerror(errno.ENOSPC), str(self.path))
            os.fsync(fd)
        finally:
            os.close(fd)
        return entry

    def recent(self, limit: int = 100, kind: str | None = None,
               want: Callable[[dict], bool] | None = None) -> list[dict]:
        """Newest first. A damaged line is skipped, not fatal."""
        out: list[dict] = []
        for path in (self.path, self.folder / ACTIVITY_FILE.replace(".jsonl", ".1.jsonl")):
            if not path.exists():
                continue
            for raw in reversed(path.read_bytes().split(b"\n")):  # bytes: a letter that was cut in two costs only its own line
                try:
                    entry = json.loads(raw.decode("utf-8"))
                except (ValueError, RecursionError):
                    continue
                if not isinstance(entry, dict) or not isinstance(entry.get("at"), str):
                    continue
                if (kind is None or entry.get("kind") == kind) and (want is None or want(entry)):
                    out.append(entry)
                    if len(out) >= limit:
                        return out
        return out


def note_change(data_dir: Path, kind: str, lines: Iterable[str], *, need: str, **detail: Any) -> None:
    """Remember a change to Companion itself, with who did it. That this works is never a condition for the
    change: a full disk is only logged."""
    lines = [line if len(line) <= MAX_LINE else line[:MAX_LINE - 1] + "…" for line in lines]
    if not lines:
        return
    if len(lines) > MAX_LINES:
        lines = lines[:MAX_LINES - 1] + [f"and {len(lines) - MAX_LINES + 1} more"]
    try:
        ActivityLog(data_dir).add(kind, by=actor.current().by, lines=lines, need=need, **detail)
    except OSError as exc:
        log.warning("The history could not be written (%s)", type(exc).__name__)


def may_read(entry: dict, can: Iterable[str], admin: bool) -> bool:
    """May this person see this event on the web page? What says nothing about it is for everyone."""
    need = entry.get("need")
    return admin or not need or need in can


@dataclass(frozen=True)
class Change:
    """One recipe change, from its snapshot."""

    id: str  # "<recipe id>/<snapshot file name>": stable, safe to use in a web address
    at: str
    recipe_id: str
    slug: str
    name: str
    feature: str  # parse, cleanup, undo ...
    status: str  # pending, written, failed, undone
    undo_next: bool  # True for the change ``undo <slug>`` would revert now
    detail: str = ""  # tags and categories put on or taken off: "+Main, -Coal"; what an easy copy sync carried over
    undoes: str = ""  # for an undo: the feature it took back
    added: tuple[str, ...] = ()  # the same names as in ``detail``, as lists for the web page
    removed: tuple[str, ...] = ()
    by: str = ""  # service, command or web; "" for changes from before this was stored
    who: str = ""  # the person on the web page
    measured: str = ""  # which measurements and times a recipe got, or lost again; "" for changes from before this was stored
    look: tuple[str, ...] = ()  # the lines the review tag is about, each with the reason

    def to_data(self) -> dict:
        return dict(self.__dict__)


def recipe_changes(data_dir: Path, limit: int | None = 100) -> list[Change]:
    """Recipe changes across all recipes, newest first (``limit`` None: all of them).

    ``undo_next`` marks, per recipe, the newest written change that is not itself an undo:
    the one the undo command takes back first. (A pending change whose result is unknown is
    not marked here; the undo command checks the recipe in Mealie for those.)
    """
    store = SnapshotStore(data_dir)
    if not store.root.is_dir():
        return []
    changes: list[Change] = []
    slugs = Renames(data_dir).all()
    for folder in store.root.iterdir():
        if not folder.is_dir():
            continue
        try:
            history = store.history(folder.name)
        except (ValueError, OSError):
            continue
        marked = False
        rows = []
        for path, snap in reversed(history):
            next_ = False
            if not marked and snap.get("feature") != "undo" and snap.get("status") == WRITTEN and "photoGone" not in snap:
                next_, marked = not trimmed(snap), True
            rows.append(_change(path, snap, next_, slugs))
        changes += rows
    changes.sort(key=lambda c: c.at, reverse=True)
    return changes[:limit]


def _change(path: Path, snap: dict, undo_next: bool = False, slugs: dict | None = None) -> Change:
    """``slugs``: the renamed recipes (Renames.all)."""
    folder = path.parent.name
    detail, added, removed = _tag_changes(snap)
    old, sent = snap.get("old") or {}, snap.get("sent") or {}
    if "name" in sent:
        detail = f"{old.get('name')} -> {sent['name']}"
    if "renewed" in snap:
        detail = "right again after an edit"
    if snap.get("syncChange"):  # several of these for one recipe: which one is this?
        detail = str(snap["syncChange"])
    return Change(id=f"{folder}/{path.name}", at=_stamp(path.name), recipe_id=snap.get("recipeId", folder),
                  slug=Renames.now_at(slugs or {}, folder, snap.get("slug", "")),
                  name=snap.get("name") or "", feature=snap.get("feature", ""),
                  status=snap.get("status", ""), undo_next=undo_next, detail=detail,
                  undoes=_feature_of(snap.get("undoes") or ""), added=added, removed=removed,
                  by=str(snap.get("by") or ""), who=str(snap.get("who") or ""), measured=str(snap.get("measured") or ""),
                  look=tuple(f"{x.get('text')} ({x.get('reason')})" for x in snap.get("needsLook") or []))


def latest_changes(data_dir: Path, limit: int, *, since: datetime | None = None) -> list[Change]:
    """The newest changes, or with ``since`` all changes from then on if that is more. Reads only
    those files (their names hold the time), so it stays quick with thousands of recipes.
    ``undo_next`` is not filled in."""
    out: list[Change] = []
    slugs = Renames(data_dir).all()
    for path in SnapshotStore(data_dir).newest_first():
        if len(out) >= limit:
            at = when(_stamp(path.name))
            if since is None or at is None or at < since:
                break
        try:
            snap = read_json(path)
        except (OSError, ValueError):
            continue
        if isinstance(snap, dict):
            out.append(_change(path, snap, slugs=slugs))
    return out


def browse(data_dir: Path, *, features: tuple[str, ...] = (), find: str = "",
           limit: int = 20) -> list[tuple[Change, dict]]:
    """The newest changes with their snapshots, for the History page. ``features``: only these;
    ``find``: only with this text in the recipe's name or address, in a tag put on or taken off, or in
    the name of who did it.
    The file names hold the time and the feature, so without ``find`` only what is shown is read."""
    return list(islice(browse_each(data_dir, features=features, find=find), limit))


def browse_each(data_dir: Path, *, features: tuple[str, ...] = (), find: str = "") -> Iterator[tuple[Change, dict]]:
    """The same, one at a time: going through all of them never holds every snapshot at once."""
    wanted = find.casefold()
    slugs = Renames(data_dir).all()
    for path in SnapshotStore(data_dir).newest_first():
        if features and _feature_of(path.name) not in features:
            continue
        try:
            snap = read_json(path)
            change = _change(path, snap, slugs=slugs) if isinstance(snap, dict) else None
        except (OSError, ValueError, AttributeError, TypeError):  # a damaged file: skip it
            continue
        if change and (not wanted or any(wanted in text.casefold() for text in (
                change.name, change.slug, change.who, *change.added, *change.removed))):
            yield change, snap


def undoable(data_dir: Path, recipe_id: str) -> set[str]:
    """Ids of the changes to a recipe that can have an Undo button now: the newest written one, and
    newer ones whose result is unknown (undo asks Mealie whether those arrived). Also an undo that can
    be taken back."""
    from .writer import undo_to_take_back  # it imports the store too
    out: set[str] = set()
    try:
        history = SnapshotStore(data_dir).history(recipe_id)
        last_undo = undo_to_take_back(history)
        if last_undo:
            out.add(f"{recipe_id}/{last_undo[0].name}")
        for path, snap in reversed(history):
            if snap.get("feature") == "undo" or "photoGone" in snap:  # that photo is not Companion's any more
                continue
            if trimmed(snap):
                break  # and everything before it too
            if snap.get("status") == WRITTEN or (snap.get("status") == PENDING and snap.get("markerValue")):
                out.add(f"{recipe_id}/{path.name}")
                if snap["status"] == WRITTEN:
                    break
    except (ValueError, OSError, AttributeError):  # a damaged file: undo could not read it either
        return set()
    return out


def _stamp(file_name: str) -> str:
    """The UTC time from a snapshot file name (20261214T231923.123456Z-cleanup.json)."""
    raw = file_name.split("-", 1)[0]
    try:
        return datetime.strptime(raw, "%Y%m%dT%H%M%S.%fZ").isoformat() + "Z"
    except ValueError:
        return raw


def _feature_of(file_name: str) -> str:
    """The feature in a snapshot file name (...Z-tidy.json, or ...Z-1-tidy.json)."""
    return file_name.removesuffix(".json").rsplit("-", 1)[-1] if file_name else ""


def _tag_changes(snap: dict) -> tuple[str, tuple[str, ...], tuple[str, ...]]:
    """Categories and tags a change put on or took off: ("+Main, -Coal", ("Main",), ("Coal",)).

    A name on both lists (a category that became a tag) says which is which in the lists."""
    old, sent = snap.get("old") or {}, snap.get("sent") or {}
    out, added, removed = [], [], []
    for key, kind in (("recipeCategory", "category"), ("tags", "tag")):
        if key not in sent:
            continue
        before, after = ([x.get("name") or "?" for x in side.get(key) or []] for side in (old, sent))
        on, off = [n for n in after if n not in before], [n for n in before if n not in after]
        out += [f"+{n}" for n in on] + [f"-{n}" for n in off]
        added += [(n, kind) for n in on]
        removed += [(n, kind) for n in off]
    both = {n for n, _ in added} & {n for n, _ in removed}
    on, off = (tuple(f"{n} ({kind})" if n in both else n for n, kind in side) for side in (added, removed))
    return ", ".join(out), on, off


# --- in words, for the history command ------------------------------------------------------

FEATURE_WORDS = {"parse": "ingredients parsed", "words": "a food that was not found, by your answer", "cleanup": "steps made clearer", "tags": "tagged",
                 "tidy": "tags tidied", "measure": "other measurements, step times or ingredient links added",
                 "names": "steps named", "doubled": "doubled step titles taken out", "servings": "servings filled in", "times": "prep or cook time filled in", "author": "author and source kept", "photo": "photo added", "page": "filled in from the recipe's page", "titles": "title cleaned up", "easy": "easy to follow version",
                 "repair": "a bad import repaired",
                 "archive": "put in the archive", "unarchive": "taken out of the archive",
                 "easy-sync": "synced between a recipe and its easy copy"}


def feature_words(c: Change, feature: str) -> str:
    """``feature``: that of the change, or for an undo the one it took back."""
    return f"{c.measured} added" if feature == "measure" and c.measured else FEATURE_WORDS.get(feature, feature)


STATUS_WORDS = {UNDONE: "undone since", FAILED: "failed, nothing changed", PENDING: "result unknown"}


def describe_change(c: Change) -> str:
    """One line. Ends with the undo command when that would take back exactly this change."""
    what = feature_words(c, c.feature)
    if c.feature == "undo":
        what = ("undo taken back" if c.undoes == "undo" else
                f"undo of: {feature_words(c, c.undoes)}" if c.undoes else "undo")
    line = f"{c.name or c.slug}: {what}"
    if c.detail:
        line += f" ({c.detail})"
    if c.status in STATUS_WORDS:
        line += f" [{STATUS_WORDS[c.status]}]"
    if c.who:
        line += f", by {c.who}"
    if c.undo_next:
        line += f"   undo {c.slug}"
    return line


def by_words(by: str, who: str = "") -> str:
    """Who did it, for the web page. "" when that was not stored."""
    if who:
        return f"by the access key {who}" if by == actor.KEY else f"by {who}"
    return {actor.SERVICE: "by Companion", actor.COMMAND: "with a command", actor.WEB: "on the web page"}.get(by, "")


def describe_event(e: dict, *, lines: bool = True) -> str:
    """One line. ``lines`` False: without the list of what changed (the web page shows that below it)."""
    if e.get("kind") in OWN_KINDS:
        words = OWN_KINDS[e["kind"]] + (" by hand, in the file" if e.get("byHand") else "")
        return words + (f": {'; '.join(map(str, e.get('lines') or []))}" if lines else "")
    if e.get("kind") in (MERGED, BLANKS, FOODS_RENAMED, FOODS_ADDED, IMPORTED):
        return str(e.get("title") or "Changed foods or units") + (f": {'; '.join(map(str, e.get('lines') or []))}" if lines else "")
    kind, item = e.get("kind", ""), f"{e.get('nameKind') or 'tag'} {e.get('name', '')}"
    if kind == TAG_CREATED:
        return f"Created the {item}" + (f" for {e['recipe']}" if e.get("recipe") else "")
    if kind == TAG_DELETED:
        return f"Deleted the unused {item} from Mealie" + (f" ({e['reason']})" if e.get("reason") else "")
    if kind == NAME_APPROVED:
        n = len(e.get("written") or [])
        return f"Approved the new {item}" + (f" (written to {n} recipe{'s' if n != 1 else ''})" if n else "")
    if kind == NAME_REJECTED:
        return f"Rejected the new {item}"
    if kind == DELETE_REJECTED:
        return f"Kept the unused {item}"
    if kind == TAGS_SORTED:
        return (f"Sorted the existing tags into tags.yml ({e.get('keep', 0)} keep, {e.get('merge', 0)} merge, "
                f"{e.get('remove', 0)} remove)")
    return f"{kind}: {e['name']}" if e.get("name") else kind


def when(at: str) -> datetime | None:
    """A stored time as a UTC-aware datetime; None if it can't be read."""
    try:
        t = datetime.fromisoformat(at.replace("Z", "+00:00"))
    except (ValueError, AttributeError):
        return None
    return t if t.tzinfo else t.replace(tzinfo=timezone.utc)


def show_time(at: str, tz: tzinfo = timezone.utc) -> str:
    t = when(at)
    return t.astimezone(tz).strftime("%Y-%m-%d %H:%M") if t else (at or "unknown time")


def timeline(data_dir: Path, *, slug: str | None = None, limit: int = 20) -> tuple[list[tuple[str, str]], int]:
    """Recipe changes and other events together, newest first: ([(time, text)], how many in all).

    With ``slug``: only that recipe's changes, also those from before it was renamed.
    """
    changes = recipe_changes(data_dir, limit=None)
    events: list[dict] = []
    if slug:
        ids = {c.recipe_id for c in changes if c.slug == slug} | set(Renames(data_dir).ids_for(slug))
        changes = [c for c in changes if c.recipe_id in ids]
    else:
        events = ActivityLog(data_dir).recent(limit=100_000)
    rows = [(c.at, describe_change(c)) for c in changes] + [
        (e.get("at", ""), describe_event(e) + (f", by {e['who']}" if e.get("who") else "")) for e in events]
    oldest = datetime.min.replace(tzinfo=timezone.utc)
    rows.sort(key=lambda r: when(r[0]) or oldest, reverse=True)
    return rows[:limit], len(rows)


def snapshot(data_dir: Path, change_id: str) -> dict:
    """The full snapshot behind a Change id (for a details view)."""
    recipe_id, _, name = change_id.partition("/")
    store = SnapshotStore(data_dir)
    path = store._dir(recipe_id) / name
    if "/" in name or not name.endswith(".json") or not path.is_file():
        raise KeyError(change_id)
    return read_json(path)


def change_and_snapshot(data_dir: Path, change_id: str) -> tuple[Change, dict]:
    snap = snapshot(data_dir, change_id)
    return _change(Path(change_id), snap, slugs=Renames(data_dir).all()), snap


__all__ = ["ActivityLog", "Change", "browse", "browse_each", "change_and_snapshot", "recipe_changes", "snapshot", "undoable", "timeline", "describe_change", "describe_event", "by_words",
           "show_time", "KINDS", "PENDING", "UNDONE", "WRITTEN"]
