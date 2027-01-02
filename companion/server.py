"""Which Mealie Companion works for, whatever its address: ``<data>/mealie-server.json``.

The identity is a short hash of the group id of Companion's Mealie user. Mealie makes that id at random when it is
installed, so a moved Mealie, or one restored from its backup on another machine, is the same Mealie. The address is
never part of it.

    {"id": hash, "since", "other": {"id": hash, "at"}, "fresh": mark, "moving": {...}}

``other`` is there while the Mealie that answers is not the known one: nothing is written then, until someone says
whether it is the same one (web page, or ``companion server same|new``). Companion never guesses. Without the file,
the Mealie that answers first is the known one. ``fresh`` changes each time Companion starts fresh.

``moving`` is written before anything is put aside and goes away with the last step. While it is there, a fresh
start was cut off (power, full disk): nothing is written, and whoever comes next finishes it.
"""

from __future__ import annotations

import hashlib
import secrets
from contextlib import contextmanager
from dataclasses import replace
from datetime import datetime
from pathlib import Path
from typing import Any, Iterator, Mapping

from . import tagsettings
from .config import ConfigError, load_saved, save_changes
from .history import ADMIN, MEALIE_SERVER, note_change
from .health import SERVER, read_status, write_status
from .httpclient import NETWORK, TIMEOUT, HttpError
from .log import get_logger
from .people import NO_ACCESS, People, PeopleDamaged
from .state import STATE_FILE, STATE_VERSION, STATUS_FILE, iso, write_lock
from .store import Busy, file_lock, read_json, utc_now, write_json

log = get_logger("server")

SERVER_FILE = "mealie-server.json"
FOLDER = "old-servers"
CYCLE_LOCK = "server-switch"  # held for each check of the service, and while the old Mealie's files are moved
SWITCH_WAIT = 15  # seconds a switch waits for the service to finish what it is doing

SAME, NEW = "same", "new"
ANSWER = "Answer the question on Companion's web page (an admin), or run “companion server” in the container " \
         "(docker exec <its name> companion server)."
ASKS = ("This looks like another Mealie than the one Companion worked for, so nothing is changed and no backups are "
        "made or deleted. " + ANSWER)
DAMAGED = (f"{SERVER_FILE} in Companion's data folder is damaged, so Companion can't tell which Mealie it worked for "
           "and changes nothing. " + ANSWER)
BUSY = "Companion is busy, so nothing was moved. Try again in a minute."
HALF = ("A fresh start with another Mealie was cut off half way. Nothing is changed until Companion has finished it, "
        "which it tries at each check. A full disk is one thing that can stop it; the log says more.")

# What belongs to one Mealie. Settings, the tag list, people, access keys and sign-ins are not in here.
BELONGS = (STATE_FILE, "writes-stopped.json", "set-cutoff.json", "snapshots", "suggestions", "tag-suggestions",
           "name-suggestions", "title-suggestions", "waiting", "dry-run.json", "older-recipes.json", "whats-missing.json", "source-links.json", "new-foods.json", "same-recipes.json", "not-the-same-recipes.json", "bad-imports.json", "fine-as-it-is.json", "mealie-backups.json", "renames.json",
           "easy-suggestions", "easy-pairs.json", "easy-making.json", "easy-sync", "recipe-times", "left-as-is.json", "authors.json", "photos.json", "same-foods.json", "not-the-same.json", "blanks.json", "food-names.json", "food-originals.json", "merges", "activity.jsonl", "my-outbox.json")


class Damaged(Exception):
    """The file can't be understood. It stays as it is until someone answers."""


def identity(user: Mapping[str, Any]) -> str:
    """"" if Mealie's answer does not say."""
    group = user.get("groupId")
    return hashlib.sha256(str(group).encode("utf-8")).hexdigest()[:16] if group else ""


def read(data_dir: Path) -> dict | None:
    """None without a file."""
    try:
        data = read_json(Path(data_dir) / SERVER_FILE)
    except FileNotFoundError:
        return None
    except (OSError, ValueError):
        raise Damaged() from None
    other, moving = (data.get("other"), data.get("moving")) if isinstance(data, dict) else (None, None)
    if (not isinstance(data, dict) or not isinstance(data.get("id"), str) or not data["id"]
            or not (other is None or isinstance(other, dict) and isinstance(other.get("id"), str))
            or not (moving is None or isinstance(moving, dict)
                    and all(isinstance(moving.get(k), str) for k in ("to", "folder", "keep", "before", "mark"))
                    and moving["to"] and moving["folder"] == Path(moving["folder"]).name not in ("", ".."))):
        raise Damaged()
    return data


def question(data_dir: Path) -> str:
    """The words for the open question; "" when there is none. Reads only the file."""
    try:
        data = read(data_dir)
    except Damaged:
        return DAMAGED
    if data and data.get("moving"):
        return HALF
    return ASKS if data and data.get("other") else ""


def unfinished(data_dir: Path) -> bool:
    """A fresh start was cut off."""
    try:
        return bool((read(data_dir) or {}).get("moving"))
    except Damaged:
        return False


def fresh_mark(data_dir: Path) -> str:
    try:
        return str((read(data_dir) or {}).get("fresh") or "")
    except Damaged:
        return ""


def check(data_dir: Path, user: Mapping[str, Any], now: datetime) -> bool:
    """Is the Mealie that just answered the known one? Writes down what it finds."""
    path, present = Path(data_dir) / SERVER_FILE, identity(user)
    with file_lock(path):
        try:
            data = read(data_dir)
        except Damaged:
            return False
        if data is None:
            if present:
                write_json(path, {"id": present, "since": iso(now)})
            return True
        if data.get("moving"):
            return False
        if data["id"] == present:
            if data.pop("other", None) is not None:
                write_json(path, data)
            return True
        if (data.get("other") or {}).get("id") != present:
            write_json(path, {**data, "other": {"id": present, "at": iso(now)}})
        return False


def confirm(data_dir: Path, client, now=utc_now) -> str:
    """For a person's own action, before it changes anything: "" to go on, else why not. The service may not have
    looked since the address was changed, so Mealie is asked. If it can't be reached, the action itself says so.
    Raises HttpError if it answers but not with who it is: then nobody knows which Mealie this is."""
    try:
        user = client.current_user()
    except HttpError as exc:
        if not question(data_dir) and exc.kind not in (NETWORK, TIMEOUT):
            raise
        return question(data_dir)
    return "" if check(data_dir, user, now()) else question(data_dir) or ASKS


@contextmanager
def cycle_lock(data_dir: Path, timeout: float = 30) -> Iterator[None]:
    with file_lock(Path(data_dir) / CYCLE_LOCK, timeout=timeout):
        yield


@contextmanager
def still(data_dir: Path, timeout: float | None = None) -> Iterator[None]:
    """Nobody else reads or writes the old Mealie's files: not the service, a backup, or a change to a recipe.
    Raises Busy."""
    from .mealie_backup import RUN_FILE
    timeout = SWITCH_WAIT if timeout is None else timeout
    with cycle_lock(data_dir, timeout), file_lock(Path(data_dir) / RUN_FILE, timeout=0), \
            write_lock(data_dir, timeout=timeout):
        yield


def accept(data_dir: Path, present: str, now: datetime) -> None:
    """It is the same Mealie: everything stays. Not once a fresh start has begun."""
    path = Path(data_dir) / SERVER_FILE
    with file_lock(path):
        try:
            data = read(data_dir) or {}
        except Damaged:
            data = {}
        if data.get("moving"):
            return
        data.pop("other", None)
        if data.get("id") != present:
            data.update(id=present, since=iso(now))
        write_json(path, data)
    _answered(data_dir)


def _answered(data_dir: Path) -> None:
    """The problem is over now, not only after the next check."""
    path = Path(data_dir) / STATUS_FILE
    status = read_status(path)
    if status and isinstance(status.get("problems"), list):
        left = [p for p in status["problems"] if not (isinstance(p, dict) and p.get("code") == SERVER)]
        if left != status["problems"]:
            write_status(path, {**status, "problems": left})


def _free(folder: Path) -> Path:
    path, n = folder, 2
    while path.exists():
        path, n = folder.with_name(f"{folder.name}-{n}"), n + 1
    return path


def _people_start_again(data_dir: Path, folder: Path, keep_user: str, before: str) -> None:
    """People of the old Mealie have other ids on the new one. So that nobody who is only on the old one keeps
    getting messages about recipes, everyone seen before the change loses their access. A copy of how it was goes
    along. Mealie's admins get theirs back by signing in."""
    people = People(data_dir)
    with people._change() as data:
        if not (folder / people.path.name).exists():  # done once before: keep how it was before that
            write_json(folder / people.path.name, data)
        for uid, person in data["people"].items():
            if uid != keep_user and person["lastAt"][:19] <= before[:19]:
                person.update(group=NO_ACCESS, own={}, admin=False)


def start_fresh(data_dir: Path, present: str, now: datetime, *, keep_user: str = "") -> Path | None:
    """It is another Mealie: move what belongs to the old one aside (nothing is deleted). Call inside ``still``.
    The next check chooses the start date, as on a first start. A fresh start that was cut off is finished instead.
    None: ``present`` is the known one already (answered twice, or "same" first), so nothing is moved."""
    data_dir = Path(data_dir)
    path = data_dir / SERVER_FILE
    with file_lock(path):
        try:
            data = read(data_dir) or {}
        except Damaged:
            data = None
        if data and not data.get("moving") and data["id"] == present:
            return None
        if not data or not data.get("moving"):
            damaged, data = data is None, data or {}
            folder = _free(data_dir / FOLDER / f"{now:%Y-%m-%d}-{str(data.get('id') or 'unknown')[:8]}")
            if damaged:  # the journal replaces it, so the copy comes first
                folder.mkdir(parents=True, mode=0o750)
                (folder / SERVER_FILE).write_bytes(path.read_bytes())
            data = {**data, "id": data.get("id") or "unknown", "moving": {
                "to": present, "folder": folder.name, "keep": keep_user, "mark": secrets.token_hex(8),
                "before": str((data.get("other") or {}).get("at") or iso(now))}}
            write_json(path, data)  # from here on it gets finished, whatever happens
        return _finish(data_dir, data["moving"], now)


def finish(data_dir: Path, now: datetime) -> None:
    """Finish a fresh start that was cut off, if there is one. Call inside ``still``."""
    with file_lock(Path(data_dir) / SERVER_FILE):
        if unfinished(data_dir):
            _finish(Path(data_dir), read(data_dir)["moving"], now)


def _finish(data_dir: Path, moving: Mapping[str, str], now: datetime) -> Path:
    """Every step can be done again: whatever was moved before stays where it is."""
    folder = data_dir / FOLDER / moving["folder"]
    folder.mkdir(parents=True, exist_ok=True, mode=0o750)
    if not (folder / SERVER_FILE).exists():
        write_json(folder / SERVER_FILE, {k: v for k, v in read(data_dir).items() if k != "moving"})
    if (data_dir / "users.json").exists():
        try:
            _people_start_again(data_dir, folder, moving["keep"], moving["before"])
        except PeopleDamaged as exc:  # it gives nobody anything while it is damaged
            log.error("%s. It was left as it is", exc)
    for name in BELONGS:
        if (data_dir / name).exists() and not (folder / name).exists():
            (data_dir / name).rename(folder / name)
    try:
        old = read_json(folder / STATE_FILE)
        keep = {k: old[k] for k in ("alerted", "summary") if k in old}
    except (OSError, ValueError, TypeError):
        keep = {}
    write_json(data_dir / STATE_FILE, {"version": STATE_VERSION, **keep})
    _older_recipes_wait(data_dir)
    write_json(data_dir / SERVER_FILE, {"id": moving["to"], "since": iso(now), "fresh": moving["mark"]})
    _answered(data_dir)
    text = f"Started fresh with another Mealie. What belonged to the old one is in {FOLDER}/{folder.name}"
    log.warning("%s", text)
    note_change(data_dir, MEALIE_SERVER, [text], need=ADMIN)
    return folder


def _older_recipes_wait(data_dir: Path) -> None:
    """Settings that change recipes which were there before, without asking, were chosen for the old Mealie."""
    try:
        config = load_saved(data_dir)
        changes: dict[str, str] = {}
        if config.backfill:
            changes["BACKFILL"] = "false"
        if config.tag_cleanup == "auto":
            changes["TAG_CLEANUP"] = "approve"
        if changes:
            save_changes(data_dir, changes)
    except ConfigError as exc:
        log.error("BACKFILL and TAG_CLEANUP could not be checked, look at them: %s", "; ".join(exc.problems))
    try:
        with tagsettings.locked(data_dir):
            tags = tagsettings.load(data_dir, create=False)
            if tags.existing_recipes == "auto":
                tagsettings.save(data_dir, replace(tags, existing_recipes="command"))
    except tagsettings.TagSettingsError as exc:  # nothing is tidied while it is damaged
        log.error("tags.yml was left as it is: %s", "; ".join(exc.problems))
