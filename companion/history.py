"""History: what Companion did, for the ``history`` command now and the web page later.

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

import json
import os
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from .store import PENDING, UNDONE, WRITTEN, SnapshotStore, read_json, utc_now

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
SETTINGS_CHANGED = "settings-changed"
KINDS = (TAG_CREATED, TAG_DELETED, NAME_APPROVED, NAME_REJECTED, DELETE_APPROVED, DELETE_REJECTED,
         TAGS_SORTED, SETTINGS_CHANGED)
BY = ("service", "command", "web")  # who did it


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
        entry = {"at": (now or utc_now()).isoformat(), "kind": kind, "by": by, **detail}
        self.folder.mkdir(parents=True, exist_ok=True, mode=0o750)
        if self.path.exists() and self.path.stat().st_size > MAX_BYTES:
            os.replace(self.path, self.folder / ACTIVITY_FILE.replace(".jsonl", ".1.jsonl"))
        line = json.dumps(entry, ensure_ascii=False, sort_keys=True) + "\n"
        fd = os.open(self.path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o640)
        try:
            os.write(fd, line.encode("utf-8"))  # one write per line: lines never interleave
            os.fsync(fd)
        finally:
            os.close(fd)
        return entry

    def recent(self, limit: int = 100, kind: str | None = None) -> list[dict]:
        """Newest first. A damaged line is skipped, not fatal."""
        out: list[dict] = []
        for path in (self.path, self.folder / ACTIVITY_FILE.replace(".jsonl", ".1.jsonl")):
            if not path.exists():
                continue
            with open(path, encoding="utf-8") as f:
                lines = f.readlines()
            for raw in reversed(lines):
                try:
                    entry = json.loads(raw)
                except ValueError:
                    continue
                if kind is None or entry.get("kind") == kind:
                    out.append(entry)
                    if len(out) >= limit:
                        return out
        return out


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

    def to_data(self) -> dict:
        return dict(self.__dict__)


def recipe_changes(data_dir: Path, limit: int = 100) -> list[Change]:
    """Recipe changes across all recipes, newest first.

    ``undo_next`` marks, per recipe, the newest written change that is not itself an undo:
    the one the undo command takes back first. (A pending change whose result is unknown is
    not marked here; the undo command checks the recipe in Mealie for those.)
    """
    store = SnapshotStore(data_dir)
    if not store.root.is_dir():
        return []
    changes: list[Change] = []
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
            if not marked and snap.get("feature") != "undo" and snap.get("status") == WRITTEN:
                next_ = marked = True
            rows.append(Change(
                id=f"{folder.name}/{path.name}",
                at=_stamp(path.name),
                recipe_id=snap.get("recipeId", folder.name),
                slug=snap.get("slug", ""),
                name=snap.get("name") or "",
                feature=snap.get("feature", ""),
                status=snap.get("status", ""),
                undo_next=next_,
            ))
        changes += rows
    changes.sort(key=lambda c: c.at, reverse=True)
    return changes[:limit]


def _stamp(file_name: str) -> str:
    """The UTC time from a snapshot file name (20261214T231923.123456Z-cleanup.json)."""
    raw = file_name.split("-", 1)[0]
    try:
        return datetime.strptime(raw, "%Y%m%dT%H%M%S.%fZ").isoformat() + "Z"
    except ValueError:
        return raw


def snapshot(data_dir: Path, change_id: str) -> dict:
    """The full snapshot behind a Change id (for a details view)."""
    recipe_id, _, name = change_id.partition("/")
    store = SnapshotStore(data_dir)
    path = store._dir(recipe_id) / name
    if "/" in name or not name.endswith(".json") or not path.is_file():
        raise KeyError(change_id)
    return read_json(path)


__all__ = ["ActivityLog", "Change", "recipe_changes", "snapshot", "KINDS", "PENDING", "UNDONE", "WRITTEN"]
