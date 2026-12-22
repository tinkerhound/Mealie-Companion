""""Remember me": sign-ins that outlive a restart of Companion, in ``remembered.json``.

What is kept is the person's Mealie session token, and that lets someone act as them in Mealie. So:

- It is encrypted (AES-256-GCM), and the key is made from the random id in the person's cookie. Companion never
  writes down that id or the key. The file alone, or a copy of the data folder, opens nothing.
- A sign-in is known by a hash of the id. The person and the start are sealed in: a changed file does not open.
- It ends after REMEMBER_DAYS at the latest, counted from the sign-in, also for the ones that exist already.
- Never in a backup made on the web page.
"""

from __future__ import annotations

import base64
import hashlib
import json
import secrets
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.hashes import SHA256
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from ..log import get_logger
from ..store import file_lock, read_json, write_text

log = get_logger("web")
REMEMBER_FILE = "remembered.json"
PER_PERSON = 20  # the oldest go first
_AHEAD = timedelta(minutes=5)  # a start later than this: the clock is wrong


def id_of(sid: str) -> str:
    """What a sign-in is known by. The cookie can't be made from it."""
    return hashlib.sha256(sid.encode("utf-8", "replace")).hexdigest()


def key_of(sid: str) -> bytes:
    return HKDF(algorithm=SHA256(), length=32, salt=None, info=b"mealie-companion remember v1").derive(
        sid.encode("utf-8", "replace"))


@dataclass(frozen=True)
class SignIn:
    id: str
    key: bytes = field(repr=False)
    person: str
    since: datetime
    token: str = field(repr=False)
    ends: datetime  # the token
    mealie_url: str


class Remembered:
    def __init__(self, data_dir: Path, now: Callable[[], datetime]):
        self.path, self.now = Path(data_dir) / REMEMBER_FILE, now

    # --- reading ------------------------------------------------------------------------------

    def _read(self) -> dict[str, dict]:
        """A damaged file remembers nobody: people sign in again."""
        try:
            data = read_json(self.path)
            return {str(k): {n: str(v[n]) for n in ("person", "since", "sealed")} for k, v in data["signIns"].items()}
        except FileNotFoundError:
            return {}
        except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
            log.warning("%s can't be read (%s): remembered sign-ins don't work", REMEMBER_FILE, type(exc).__name__)
            return {}

    def has(self, sid: str) -> bool:
        return id_of(sid) in self._read()

    def others(self, person: str, sid: str) -> int:
        """How many other devices remember this person."""
        mine = id_of(sid)
        return sum(r["person"] == person and k != mine for k, r in self._read().items())

    def open(self, sid: str, days: int) -> SignIn | None:
        rid, key = id_of(sid), key_of(sid)
        r = self._read().get(rid)
        if r is None or not self.current(_time(r["since"]), days):
            return None
        try:
            raw = base64.b64decode(r["sealed"], validate=True)
            told = json.loads(AESGCM(key).decrypt(raw[:12], raw[12:], _bound(rid, r)))
            return SignIn(rid, key, r["person"], _time(r["since"]), told["token"], _time(told["ends"]), told["url"])
        except (InvalidTag, ValueError, KeyError, TypeError):
            log.warning("A remembered sign-in was changed or damaged, so it is not used")
            return None

    def current(self, since: datetime, days: int) -> bool:
        return since - _AHEAD <= self.now() < since + timedelta(days=days)

    # --- changing (raises OSError and Busy) ---------------------------------------------------

    def save(self, s: SignIn, *, new: bool = False) -> bool:
        """Only a new one is added: someone who signed out in the meantime does not come back."""
        r = {"person": s.person, "since": s.since.isoformat()}
        nonce = secrets.token_bytes(12)
        told = json.dumps({"token": s.token, "ends": s.ends.isoformat(), "url": s.mealie_url}).encode()
        r["sealed"] = base64.b64encode(nonce + AESGCM(s.key).encrypt(nonce, told, _bound(s.id, r))).decode()
        done = []

        def change(all_: dict[str, dict]) -> None:
            if not new and s.id not in all_:
                return
            all_[s.id] = r
            done.append(True)
            mine = sorted((k for k, x in all_.items() if x["person"] == s.person), key=lambda k: _time(all_[k]["since"]))
            for k in mine[:-PER_PERSON]:
                del all_[k]

        self._change(change)
        return bool(done)

    def drop(self, rid: str) -> None:
        self._keep(lambda k, r: k != rid)

    def drop_person(self, person: str) -> None:
        self._keep(lambda k, r: r["person"] != person)

    def clean(self, days: int) -> None:
        """Throw away what is too old. (A start in the future stays: the clock may be wrong just now.)"""
        limit = self.now() - timedelta(days=days)
        self._keep(lambda k, r: _time(r["since"]) > limit)

    def _keep(self, wanted: Callable[[str, dict], bool]) -> None:
        if not self.path.exists():
            return

        def change(all_: dict[str, dict]) -> None:
            for k in [k for k, r in all_.items() if not wanted(k, r)]:
                del all_[k]

        self._change(change)

    def _change(self, change: Callable[[dict[str, dict]], Any]) -> None:
        with file_lock(self.path):
            before = self._read()
            after = dict(before)
            change(after)
            if after != before:
                write_text(self.path, json.dumps({"signIns": after}, indent=2, sort_keys=True), 0o600)


def _time(text: str) -> datetime:
    """Something unreadable is very old."""
    try:
        t = datetime.fromisoformat(text)
        return t if t.tzinfo else t.replace(tzinfo=timezone.utc)
    except (TypeError, ValueError):
        return datetime(2000, 1, 1, tzinfo=timezone.utc)


def _bound(rid: str, r: dict) -> bytes:
    """What can be read in the file but not changed."""
    return json.dumps([rid, r["person"], r["since"]]).encode()
