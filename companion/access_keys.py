"""Access keys: for a home dashboard, Home Assistant or a script that reads Companion without signing in.

``<data>/access_keys.json``, readable only by the service's user:

    {"keys": {id: {"name", "hash", "can": [...], "outside", "madeAt", "madeBy", "lastAt", "day", "asked"}}}

Only the hash of a key is stored: the key itself is shown once, when it is made. There are no keys until an
admin makes one. Every key may look; each thing it may *start* is a switch of its own, off until an admin
switches it on. Nothing here can approve, undo or change settings, whatever a key may do: those addresses do
not exist for keys (see ``web/api.py``).

A damaged file means that no key works. It is never in a backup (see ``backup.py``).
"""

from __future__ import annotations

import hashlib
import hmac
import json
import re
import secrets
import threading
import time
from collections import deque
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Iterable, Iterator, Mapping

from .store import file_lock, read_json, utc_now, write_text

KEYS_FILE = "access_keys.json"
PREFIX = "mck_"  # so a key is recognised when it turns up where it should not
MAX_KEYS, MAX_NAME = 20, 40
ASK_PER_DAY = 100  # recipes one key may have the AI or the parser look at in a day
REMEMBER_USE = timedelta(hours=1)  # a dashboard asks every minute; don't write that often
PER_MINUTE = 120  # requests of one key

CHECK, SUGGEST, TEST, PAUSE = "check", "suggest", "test", "pause"
# What a key may start: (name, help). Looking needs no switch.
TASKS = {
    CHECK: ("Check for recipes now", "Start the normal check right away instead of waiting for the next one. Companion "
                                     "does exactly what it does by itself, with your settings."),
    SUGGEST: ("Ask for suggestions", "Let the AI make new steps or tags for a recipe. They wait for your OK under "
                                     "Waiting, as always. Uses your AI."),
    TEST: ("Run tests", "Try the clean-up, the tags or the parser on recipes and read the report. Saves nothing and "
                        "changes nothing. Uses your AI."),
    PAUSE: ("Say that the AI is paused", "For a program of your own that knows when the AI can't be used, for example because "
                                         "it is overloaded or its computer is needed for something else. It says when the AI "
                                         "is paused, can't be started or is back. During a pause, Companion asks the AI nothing "
                                         "and sends no alerts about it. What needs the AI waits."),
}


class KeyProblem(Exception):
    """Something for the person to read."""


class KeyChanged(KeyProblem):
    """Someone else was first."""


class KeysDamaged(Exception):
    """access_keys.json can't be used. No key works until it is repaired or removed."""


@dataclass(frozen=True)
class AccessKey:
    id: str
    name: str
    hash: str = field(repr=False)
    can: tuple[str, ...] = ()  # of TASKS
    outside: bool = False  # also works from outside the home network (then only with https)
    made_at: str = ""
    made_by: str = ""
    last_at: str = ""  # "" = never used
    day: str = ""  # the day ``asked`` is about
    asked: int = 0

    @property
    def mark(self) -> str:
        """Stands for what the person saw, to notice a change in between. Being used is not a change."""
        return hashlib.sha256(repr((self.id, self.name, self.can, self.outside)).encode()).hexdigest()[:24]

    def to_data(self) -> dict[str, Any]:
        return {"name": self.name, "hash": self.hash, "can": list(self.can), "outside": self.outside, "madeAt": self.made_at,
                "madeBy": self.made_by, "lastAt": self.last_at, "day": self.day, "asked": self.asked}


def _hash(key: str) -> str:
    # A plain hash is enough: a key is 256 random bits, not a password someone thought of.
    return hashlib.sha256(key.encode("utf-8", "replace")).hexdigest()


def _tasks(can: Iterable[str]) -> tuple[str, ...]:
    wanted = set(can)
    return tuple(t for t in TASKS if t in wanted)


def _read(key_id: str, d: Mapping[str, Any]) -> AccessKey:
    if not (isinstance(d["hash"], str) and re.fullmatch(r"[0-9a-f]{64}", d["hash"]) and isinstance(d["can"], list)):
        raise ValueError("not a key")
    return AccessKey(
        id=str(key_id), name=str(d["name"]), hash=d["hash"], can=_tasks(x for x in d["can"] if isinstance(x, str)),
        outside=d.get("outside") is True, made_at=str(d.get("madeAt") or ""), made_by=str(d.get("madeBy") or ""),
        last_at=str(d.get("lastAt") or ""), day=str(d.get("day") or ""), asked=int(d.get("asked") or 0))


class AccessKeys:
    def __init__(self, data_dir: Path, *, now=utc_now):
        self.path = Path(data_dir) / KEYS_FILE
        self.now = now

    # --- reading ------------------------------------------------------------------------------

    def load(self) -> dict[str, AccessKey]:
        """Raises KeysDamaged."""
        try:
            raw = read_json(self.path)
        except FileNotFoundError:
            return {}
        except (OSError, ValueError) as exc:
            raise KeysDamaged(f"{KEYS_FILE} can't be read ({type(exc).__name__})") from None
        try:
            return {str(i): _read(i, d) for i, d in raw["keys"].items()}
        except (AttributeError, KeyError, TypeError, ValueError) as exc:
            raise KeysDamaged(f"{KEYS_FILE} does not look as expected ({type(exc).__name__})") from None

    def find(self, key: str) -> AccessKey | None:
        """The key with this text. Looks at every one, so the time it takes says nothing. Raises KeysDamaged."""
        wanted, found = _hash(key), None
        for k in self.load().values():
            if hmac.compare_digest(k.hash, wanted):
                found = k
        return found

    def may(self, key_id: str, task: str) -> bool:
        """Is this still allowed? For work that takes long: the key may be gone by now."""
        try:
            key = self.load().get(key_id)
        except KeysDamaged:
            return False
        return key is not None and task in key.can

    def anyone_may(self, task: str) -> bool:
        try:
            return any(task in key.can for key in self.load().values())
        except KeysDamaged:
            return False

    # --- changing -----------------------------------------------------------------------------

    @contextmanager
    def _change(self) -> Iterator[dict[str, AccessKey]]:
        """Read, change and write without anyone in between. Raises Busy, OSError and KeysDamaged."""
        with file_lock(self.path):
            keys = self.load()
            before = dict(keys)
            yield keys
            if keys != before:
                write_text(self.path, json.dumps({"keys": {i: k.to_data() for i, k in keys.items()}}, indent=2,
                                                 ensure_ascii=False, sort_keys=True), mode=0o600)

    def make(self, name: str, can: Iterable[str], outside: bool, by: str = "") -> tuple[AccessKey, str]:
        """(the stored key, the text to show once)."""
        text = PREFIX + secrets.token_urlsafe(32)
        with self._change() as keys:
            name = self._name(name, keys)
            if len(keys) >= MAX_KEYS:
                raise KeyProblem(f"There are {MAX_KEYS} keys already. Remove one you don't use any more first.")
            key = AccessKey(id=secrets.token_hex(6), name=name, hash=_hash(text), can=_tasks(can), outside=bool(outside),
                            made_at=self.now().isoformat(), made_by=by)
            keys[key.id] = key
        return key, text

    def save(self, key_id: str, name: str, can: Iterable[str], outside: bool, seen: str) -> tuple[AccessKey, AccessKey]:
        """Returns (before, after)."""
        with self._change() as keys:
            old = self._known(keys, key_id)
            if old.mark != seen:
                raise KeyChanged("Not saved: this key was changed somewhere else in the meantime. Please look again.")
            new = AccessKey(**{**old.__dict__, "name": self._name(name, keys, key_id), "can": _tasks(can), "outside": bool(outside)})
            keys[key_id] = new
        return old, new

    def remove(self, key_id: str) -> AccessKey:
        """Always works, also when someone changed the key in between: stopping a key must never fail."""
        with self._change() as keys:
            old = self._known(keys, key_id)
            del keys[key_id]
        return old

    def used(self, key: AccessKey) -> bool:
        """Remember when a key was used, at most once an hour. True the first time ever."""
        now = self.now()
        if key.last_at:
            try:
                if timedelta(0) <= now - datetime.fromisoformat(key.last_at) < REMEMBER_USE:
                    return False
            except (TypeError, ValueError):
                pass  # not a time: write a good one
        with self._change() as keys:
            k = keys.get(key.id)
            if k is None:
                return False
            keys[key.id] = AccessKey(**{**k.__dict__, "last_at": now.isoformat()})
            return not k.last_at

    def ask(self, key_id: str, recipes: int) -> int:
        """Count these recipes for today, if they still fit. Returns how many are left, or -1: not counted."""
        today = self.now().date().isoformat()
        with self._change() as keys:
            k = self._known(keys, key_id)
            asked = (k.asked if k.day == today else 0) + recipes
            if asked > ASK_PER_DAY:
                return -1
            keys[key_id] = AccessKey(**{**k.__dict__, "day": today, "asked": asked})
            return ASK_PER_DAY - asked

    @staticmethod
    def _known(keys: Mapping[str, AccessKey], key_id: str) -> AccessKey:
        if key_id not in keys:
            raise KeyChanged("That key is not there any more.")
        return keys[key_id]

    @staticmethod
    def _name(name: str, keys: Mapping[str, AccessKey], own: str = "") -> str:
        name = " ".join("".join(c if c.isprintable() else " " for c in name or "").split())
        if not name:
            raise KeyProblem("Give the key a name, for example Home Assistant.")
        if len(name) > MAX_NAME:
            raise KeyProblem(f"The name can have at most {MAX_NAME} characters.")
        if any(k.name.casefold() == name.casefold() for k in keys.values() if k.id != own):
            raise KeyProblem(f"There is a key with the name {name} already.")
        if PREFIX in name:
            raise KeyProblem("That looks like a key, not a name.")
        return name


def describe(key: AccessKey) -> str:
    """What it may do, in words, for the history."""
    words = ["look", *(TASKS[t][0][0].lower() + TASKS[t][0][1:] for t in key.can)]
    return ", ".join(words) + ("; also from outside your home" if key.outside else "; only at home")


class Pace:
    """At most so many requests a minute per key, so one wild script can't keep the page busy."""

    def __init__(self, per_minute: int = PER_MINUTE, clock=time.monotonic):
        self.per_minute, self.clock = per_minute, clock
        self._lock = threading.Lock()
        self._seen: dict[str, deque[float]] = {}

    def wait(self, key_id: str) -> float:
        """0 = go ahead (counted), else the seconds to wait."""
        now = self.clock()
        with self._lock:
            times = self._seen.setdefault(key_id, deque())
            while times and now - times[0] >= 60:
                times.popleft()
            if len(times) >= self.per_minute:
                return 60 - (now - times[0])
            times.append(now)
            return 0
