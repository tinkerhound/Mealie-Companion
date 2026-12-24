"""Does a backup of Mealie open? The file is fetched, looked into and deleted again (``MEALIE_BACKUP_CHECK``).

"Damaged" is only said on proof from a file that arrived whole. Whatever else goes wrong is "could not be checked": that
says nothing about the backup. That a restore will work is never claimed: only that the file opens and holds what Mealie needs.

The copy holds password hashes and secrets: it is readable by the service's user only, always deleted, and one that a kill
left behind goes at the next start or check. The token in the address of the download is in no log and no message.
"""

from __future__ import annotations

import errno
import json
import os
import shutil
import tempfile
import time
import zipfile
import zlib
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .httpclient import BAD_RESPONSE, FORBIDDEN, NETWORK, TIMEOUT, HttpError
from .log import get_logger

log = get_logger("backup")

FINE, DAMAGED, UNKNOWN = "fine", "damaged", "unknown"
PREFIX = ".mealie-backup-check-"  # the copy, in the data folder
MB = 1024 * 1024
MAX_BYTES = 20 * 1024 * MB
MAX_DATABASE = 50 * MB  # read as a whole, which takes several times as much memory
SPACE_LEFT = 500 * MB  # stays free on the disk of the data folder
TIME_LIMIT = 30 * 60  # seconds, for all of it
SPACE_EVERY = 16 * MB
CHUNK = 256 * 1024


@dataclass(frozen=True)
class Check:
    result: str  # FINE, DAMAGED or UNKNOWN
    text: str  # a sentence for the page


class _Unknown(Exception):
    """Why it could not be checked."""


class _Broken(Exception):
    """What is wrong with the file."""


NO_SPACE = "there is not enough free space in Companion's data folder"
TOO_LONG = "it took too long"


def reason(exc: HttpError) -> str:
    if exc.kind == TIMEOUT:
        return "Mealie did not answer in time"
    if exc.kind == NETWORK:
        return "Mealie could not be reached"
    if exc.kind == FORBIDDEN:
        return "Mealie says Companion's user may not do this"
    if exc.kind == BAD_RESPONSE:
        return "Mealie's answer was not understood"
    return f"Mealie answered with an error (HTTP {exc.status})"


def remove_leftovers(data_dir: Path) -> None:
    """Copies that a kill left behind. Only while holding the lock for backups: another one may be in use."""
    for path in leftovers(data_dir):
        _delete(path)


def leftovers(data_dir: Path) -> list[Path]:
    return list(Path(data_dir).glob(f"{PREFIX}*"))


def _delete(path: Path) -> None:
    try:
        path.unlink(missing_ok=True)
    except OSError as exc:
        log.error("The copy of a Mealie backup (%s in Companion's data folder) could not be deleted (%s). It holds private "
                  "data: please delete it", path.name, type(exc).__name__)


def check(data_dir: Path, client, name: str) -> Check:
    """Fetch this backup and look inside. Never raises for anything that can go wrong with it."""
    deadline = time.monotonic() + TIME_LIMIT
    path = None
    try:
        remove_leftovers(data_dir)
        fd, made = tempfile.mkstemp(prefix=PREFIX, dir=data_dir)  # mode 0600
        path = Path(made)
        with os.fdopen(fd, "w+b") as f:
            client.fetch_backup(name, lambda answer: _receive(answer, f, Path(data_dir), deadline))
            return Check(FINE, _look(f, deadline))
    except _Broken as exc:
        return Check(DAMAGED, f"Damaged: {exc}.")
    except _Unknown as exc:
        why = str(exc)
    except HttpError as exc:
        why = reason(exc)
    except MemoryError:
        why = "there is not enough memory"
    except OSError as exc:
        why = NO_SPACE if exc.errno in (errno.ENOSPC, errno.EDQUOT) else "the copy in Companion's data folder can't be written or read"
    except Exception as exc:  # only the kind: a message could hold something private
        log.warning("The check of a Mealie backup stopped unexpectedly (%s)", type(exc).__name__)
        why = "something unexpected went wrong"
    finally:
        if path:
            _delete(path)
    return Check(UNKNOWN, f"Could not be checked: {why}.")


def _in_time(deadline: float) -> None:
    if time.monotonic() > deadline:
        raise _Unknown(TOO_LONG)


def _room(folder: Path, needed: int) -> None:
    if shutil.disk_usage(folder).free < needed + SPACE_LEFT:
        raise _Unknown(NO_SPACE)


def _receive(answer: Any, f, folder: Path, deadline: float) -> None:
    """The whole file, or _Unknown."""
    try:
        total = answer.length  # None: not said
        kind = (answer.headers.get_content_type() or "").lower()
        # A sign-in page of a proxy also comes with "200 OK"; and without an end that is said, half a file looks like a whole one.
        if (answer.status != 200 or kind.startswith("text/") or kind == "application/json"
                or (answer.headers.get("Content-Encoding") or "identity").lower() != "identity" or (total is None and not answer.chunked)):
            raise _Unknown("Mealie's answer was not a file")
        if (total or 0) > MAX_BYTES:
            raise _Unknown("the file is too big")
        _room(folder, total or 0)
        got = looked = 0
        while chunk := answer.read1(CHUNK):
            got += len(chunk)
            if got > MAX_BYTES:
                raise _Unknown("the file is too big")
            if got - looked >= SPACE_EVERY:
                _room(folder, len(chunk))
                looked = got
            _write(f, chunk)
            _in_time(deadline)
        if got == 0 or (total is not None and got != total):
            raise _Unknown("the file did not arrive whole")
        _write(f, b"")
    except MemoryError:
        raise _Unknown("there is not enough memory") from None


def _write(f, chunk: bytes) -> None:
    """A full disk is not the network's fault, which is what an OSError means where this is called."""
    try:
        f.write(chunk) if chunk else f.flush()
    except OSError as exc:
        raise _Unknown(NO_SPACE if exc.errno in (errno.ENOSPC, errno.EDQUOT) else
                       "the copy in Companion's data folder can't be written") from None


def _look(f, deadline: float) -> str:
    """What to say about a good file. _Broken: proof that it is not."""
    f.seek(0)
    try:
        z = zipfile.ZipFile(f)
    except zipfile.BadZipFile:
        raise _Broken("it is not a whole zip file") from None
    with z:
        for item in z.infolist():
            try:
                with z.open(item) as part:
                    while part.read(CHUNK):  # to the end: that compares the checksum
                        _in_time(deadline)
            except (zipfile.BadZipFile, zlib.error, EOFError):
                raise _Broken("a part of it can't be read back") from None
            _in_time(deadline)
        names = z.namelist()
        if "database.json" not in names:
            raise _Broken("the database is not in it")
        if not any(n.startswith("data/") for n in names):
            raise _Broken("Mealie's data folder is not in it")
        if z.getinfo("database.json").file_size > MAX_DATABASE:
            return (f"Opens fine. Its database is over {MAX_DATABASE // MB} MB, so Companion did not look into that or count "
                    "the recipes.")
        raw = z.read("database.json")
    try:
        tables = json.loads(raw)
    except (json.JSONDecodeError, UnicodeDecodeError):
        raise _Broken("the database in it can't be read") from None
    if not isinstance(tables, dict):
        raise _Broken("the database in it can't be read")
    version = tables.get("alembic_version")
    if not (isinstance(version, list) and version and isinstance(version[0], dict) and version[0].get("version_num")):
        raise _Broken("the version of the database is not in it, and Mealie needs that")
    if not isinstance(tables.get("recipes"), list):
        raise _Broken("the list of recipes is not in it")
    count = len(tables["recipes"])
    if not count:
        return "Opens fine, but there are no recipes in it."
    return f"Opens fine, {count} recipe{'s' if count != 1 else ''} in it."
