"""Files in the data folder: written atomically, readable only by the service's user.

Layout (BRIEF "Shared core"):
    <data>/snapshots/<recipe id>/<UTC time>-<feature>.json
Later steps add the cutoff, skip list, lock file, status and suggestions here.
"""

from __future__ import annotations

import json
import os
import re
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

# snapshot states
PENDING = "pending"  # saved before the PATCH; the PATCH may or may not have happened
WRITTEN = "written"  # PATCH done and checked
FAILED = "failed"  # PATCH refused or not sent; nothing changed in Mealie
UNDONE = "undone"

_SAFE_ID = re.compile(r"^[A-Za-z0-9-]{1,64}$")


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def write_json(path: Path, data: Any) -> None:
    """Write via a temporary file and rename, so a crash never leaves half a file."""
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o750)
    fd, tmp = tempfile.mkstemp(prefix=".tmp-", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2, ensure_ascii=False, sort_keys=True)
            f.flush()
            os.fsync(f.fileno())
        os.chmod(tmp, 0o640)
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


class SnapshotStore:
    def __init__(self, data_dir: Path):
        self.root = Path(data_dir) / "snapshots"

    def _dir(self, recipe_id: str) -> Path:
        if not _SAFE_ID.match(recipe_id or ""):
            raise ValueError(f"unexpected recipe id {recipe_id!r}")
        return self.root / recipe_id

    def save(self, snapshot: dict, now: datetime | None = None) -> Path:
        """Save a new snapshot; returns its path."""
        now = now or utc_now()
        stamp = now.strftime("%Y%m%dT%H%M%S.%fZ")
        feature = re.sub(r"[^a-z0-9]+", "-", snapshot["feature"].lower())
        path = self._dir(snapshot["recipeId"]) / f"{stamp}-{feature}.json"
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

    def history(self, recipe_id: str) -> list[tuple[Path, dict]]:
        """All snapshots for a recipe, oldest first."""
        folder = self._dir(recipe_id)
        if not folder.is_dir():
            return []
        return [(p, read_json(p)) for p in sorted(folder.glob("*.json"))]
