"""Which Mealie Companion works for, whatever its address: ``<data>/mealie-server.json``.

The identity is a short hash of the group id of Companion's Mealie user. Mealie makes that id at random when it is
installed, so a moved Mealie, or one restored from its backup on another machine, is the same Mealie. The address is
never part of it.

    {"id": hash, "since", "other": {"id": hash, "at"}, "fresh": mark}

``other`` is there while the Mealie that answers is not the known one: nothing is written then, until someone says
whether it is the same one (web page, or ``companion server same|new``). Companion never guesses. Without the file,
the Mealie that answers first is the known one. ``fresh`` changes each time Companion starts fresh.
"""

from __future__ import annotations

import hashlib
import secrets
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Any, Iterator, Mapping

from .history import ADMIN, MEALIE_SERVER, note_change
from .httpclient import HttpError
from .log import get_logger
from .people import NO_ACCESS, People, PeopleDamaged
from .state import STATE_FILE, STATE_VERSION, iso, write_lock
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

# What belongs to one Mealie. Settings, the tag list, people, access keys and sign-ins are not in here.
BELONGS = (STATE_FILE, "writes-stopped.json", "set-cutoff.json", "snapshots", "suggestions", "tag-suggestions",
           "name-suggestions", "title-suggestions", "waiting", "dry-run.json", "mealie-backups.json", "renames.json",
           "activity.jsonl", "my-outbox.json")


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
    other = data.get("other") if isinstance(data, dict) else None
    if (not isinstance(data, dict) or not isinstance(data.get("id"), str) or not data["id"]
            or not (other is None or isinstance(other, dict) and isinstance(other.get("id"), str))):
        raise Damaged()
    return data


def question(data_dir: Path) -> str:
    """The words for the open question; "" when there is none. Reads only the file."""
    try:
        data = read(data_dir)
    except Damaged:
        return DAMAGED
    return ASKS if data and data.get("other") else ""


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
        if data["id"] == present:
            if data.pop("other", None) is not None:
                write_json(path, data)
            return True
        if (data.get("other") or {}).get("id") != present:
            write_json(path, {**data, "other": {"id": present, "at": iso(now)}})
        return False


def confirm(data_dir: Path, client, now=utc_now) -> str:
    """For a person's own action, before it changes anything: "" to go on, else why not. The service may not have
    looked since the address was changed, so Mealie is asked. If it does not answer, the action itself says so."""
    try:
        user = client.current_user()
    except HttpError:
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
    """It is the same Mealie: everything stays."""
    path = Path(data_dir) / SERVER_FILE
    with file_lock(path):
        try:
            data = read(data_dir) or {}
        except Damaged:
            data = {}
        data.pop("other", None)
        if data.get("id") != present:
            data.update(id=present, since=iso(now))
        write_json(path, data)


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
        write_json(folder / people.path.name, data)
        for uid, person in data["people"].items():
            if uid != keep_user and person["lastAt"][:19] <= before[:19]:
                person.update(group=NO_ACCESS, own={}, admin=False)


def start_fresh(data_dir: Path, present: str, now: datetime, *, keep_user: str = "") -> Path:
    """It is another Mealie: move what belongs to the old one aside (nothing is deleted). Call inside ``still``.
    The next check chooses the start date, as on a first start."""
    data_dir = Path(data_dir)
    try:
        data = read(data_dir) or {}
    except Damaged:
        data = {}
    folder = _free(data_dir / FOLDER / f"{now:%Y-%m-%d}-{str(data.get('id') or 'unknown')[:8]}")
    folder.mkdir(parents=True, mode=0o750)
    try:
        old = read_json(data_dir / STATE_FILE)
        keep = {k: old[k] for k in ("alerted", "summary") if k in old}
    except (OSError, ValueError, TypeError):
        keep = {}
    if (data_dir / "users.json").exists():
        try:
            _people_start_again(data_dir, folder, keep_user, (data.get("other") or {}).get("at") or iso(now))
        except PeopleDamaged as exc:  # it gives nobody anything while it is damaged
            log.error("%s. It was left as it is", exc)
    for name in BELONGS:
        if (data_dir / name).exists():
            (data_dir / name).rename(folder / name)
    write_json(data_dir / STATE_FILE, {"version": STATE_VERSION, **keep})
    if (data_dir / SERVER_FILE).exists():
        (data_dir / SERVER_FILE).rename(folder / SERVER_FILE)
    write_json(data_dir / SERVER_FILE, {"id": present, "since": iso(now), "fresh": secrets.token_hex(8)})
    text = f"Started fresh with another Mealie. What belonged to the old one is in {FOLDER}/{folder.name}"
    log.warning("%s", text)
    note_change(data_dir, MEALIE_SERVER, [text], need=ADMIN)
    return folder
