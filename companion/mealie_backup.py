"""Backups of Mealie on a schedule: Companion asks Mealie to make one (only Mealie's admins may).

``mealie-backups.json`` keeps which backups Companion made, with a label of its own (Mealie names the
files itself), and how the last tries went. Only scheduled ones are ever deleted (``MEALIE_BACKUP_KEEP``). Nothing is restored, downloaded or uploaded.

Mealie does not say which file it made: the list is read before and after. A request that got no
answer may still be running, so the list is read again later before another one is asked for.
The dry run and "writing stopped" do not stop backups: a backup changes no recipe.
"""

from __future__ import annotations

import hashlib
import threading
import unicodedata
from dataclasses import dataclass
from datetime import datetime, time, timedelta, timezone, tzinfo
from pathlib import Path
from typing import Any, Callable

from .history import ADMIN, MEALIE_BACKUP, note_change
from .httpclient import BAD_RESPONSE, FORBIDDEN, NETWORK, TIMEOUT, HttpError
from .log import get_logger
from .store import Busy, file_lock, read_json, utc_now, write_json

log = get_logger("backup")

STATE_FILE = "mealie-backups.json"
RUN_FILE = "mealie-backup-run"  # its lock: one backup at a time, in the service, the web page and a command
RETRY_AFTER = timedelta(hours=1)  # after a failure, and how long a request without an answer is waited for
TRIES = 3  # for one set time
CLOCK_AHEAD = timedelta(days=2)  # a stored time further ahead than this is from a wrong clock

NOT_ADMIN = ("Companion's Mealie user is not an admin, so it can't make backups. Sign in to Companion as a Mealie "
             "admin and choose Connect again, or turn the backups off.")
DAMAGED = (f"{STATE_FILE} in Companion's data folder is damaged, so no backups of Mealie are made and none are "
           "deleted. Remove that file to start again; the backups in Mealie stay.")
NOT_DELETED = ("Companion could not delete old backups of Mealie after the last 3 backups, so they may be piling up. "
               "Look at the backups in Mealie.")
BUSY = "A backup of Mealie is being made right now. Try again in a few minutes."

DONE, PENDING, FAILED = "done", "pending", "failed"
SCHEDULE, HAND = "schedule", "hand"
SCHEDULED_LABEL, HAND_LABEL = "Scheduled", "Made by hand"
LABEL_MAX = 60


def clean_label(text: str) -> str:
    """A person's own label: one line, no control characters, at most ``LABEL_MAX``; "" if nothing is left."""
    text = " ".join(str(text).split())
    text = "".join(c for c in text if unicodedata.category(c)[0] != "C" or c == "\u200d")  # keeps joined emoji
    text = text.strip()[:LABEL_MAX].strip()
    return text if text.strip("\u200d ") else ""  # joiners alone show as nothing


@dataclass(frozen=True)
class Outcome:
    result: str  # DONE, PENDING or FAILED
    message: str


class Damaged(Exception):
    """The state file can't be understood. It is left as it is."""


def _iso(t: datetime) -> str:
    return t.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _time(value: Any) -> datetime | None:
    try:
        t = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except (ValueError, AttributeError):
        return None
    return t if t.tzinfo else t.replace(tzinfo=timezone.utc)


# --- the state file -------------------------------------------------------------------


def load(data_dir: Path) -> dict:
    """What is remembered; empty without a file. Damaged if it can't be understood."""
    try:
        data = read_json(Path(data_dir) / STATE_FILE)
    except FileNotFoundError:
        return {"made": []}
    except (OSError, ValueError):
        raise Damaged() from None
    if not isinstance(data, dict) or not isinstance(data.get("made", []), list):
        raise Damaged()
    for entry in data.get("made", []):
        if not isinstance(entry, dict) or not all(isinstance(entry.get(k), str) for k in ("name", "at", "size")):
            raise Damaged()
        if not all(isinstance(entry.get(k, ""), str) for k in ("label", "by")):
            raise Damaged()
        entry.setdefault("by", SCHEDULE)  # written before there were labels
        entry.setdefault("label", SCHEDULED_LABEL if entry["by"] == SCHEDULE else HAND_LABEL)
    waiting = data.get("waiting")
    if waiting is not None and not (isinstance(waiting, dict) and isinstance(waiting.get("before"), list)
                                    and _time(waiting.get("since"))):
        raise Damaged()
    if not all(isinstance(data.get(k, ""), str) for k in ("lastSuccess", "lastName", "lastSize", "lastError")):
        raise Damaged()
    if not all(isinstance(data.get(k, 0), int) for k in ("failures", "tries", "deleteFails")):
        raise Damaged()
    return {"made": [], **data}


def _server(client) -> str:
    """Which Mealie the state is about, without keeping its address."""
    return hashlib.sha256(client.http.base_url.encode("utf-8")).hexdigest()[:16]


def of_server(state: dict, client) -> dict:
    """What is remembered about this Mealie: nothing, if the state is about another one."""
    return state if state.get("server") in (None, _server(client)) else {"made": []}


def _adopt(data_dir: Path, client) -> None:
    """Hold the run lock. Another Mealie: forget everything about the old one, so nothing on the new one is deleted
    because of it, and count the schedule as just switched on. A file without a server is about this one."""
    server, state = _server(client), load(data_dir)
    if state.get("server") == server or not (Path(data_dir) / STATE_FILE).exists():
        return

    def change(s: dict) -> None:
        if s.get("server") not in (None, server):
            log.info("Another Mealie server: the backups made on the old one are forgotten")
            s.clear()
            s["made"] = []
        s["server"] = server
    _change(data_dir, change)


def _change(data_dir: Path, change: Callable[[dict], None]) -> dict:
    path = Path(data_dir) / STATE_FILE
    with file_lock(path):
        state = load(data_dir)
        change(state)
        write_json(path, state)
    return state


def _run_lock(data_dir: Path):
    return file_lock(Path(data_dir) / RUN_FILE, timeout=0)


def fresh_backup_there(data_dir: Path, client, now: datetime, max_age: timedelta = timedelta(hours=24)) -> bool:
    """``fresh_backup``, and Mealie still has it: a backup Companion made and Mealie confirmed, at most ``max_age``
    old, is in Mealie's list with the same name and size. For whatever changes recipes without asking. Any error:
    False."""
    try:
        made = of_server(load(data_dir), client)["made"]
        recent = {(m["name"], m["size"]) for m in made
                  if (at := _time(m["at"])) and timedelta(0) <= now - at <= max_age}
        return bool(recent) and any((b["name"], b["size"]) in recent for b in client.list_backups())
    except Exception:
        return False


def running(data_dir: Path) -> bool:
    """Is someone asking for a backup right now?"""
    try:
        with file_lock(Path(data_dir) / RUN_FILE, timeout=0, create=False):
            return False
    except (Busy, OSError):
        return True


def fresh_backup(data_dir: Path, now: datetime, max_age: timedelta = timedelta(hours=24)) -> bool:
    """True only if Companion made a backup of Mealie itself, and saw it, at most ``max_age`` ago."""
    try:
        seen = _time(load(data_dir).get("lastSeen"))
    except Damaged:
        return False
    return seen is not None and timedelta(0) <= now - seen <= max_age


# --- when -----------------------------------------------------------------------------


def _at(day, hhmm: str, tz: tzinfo) -> datetime:
    """That time of day on that date, as UTC. A time skipped by DST comes an hour later; one that happens
    twice counts the first time."""
    hh, mm = (int(x) for x in hhmm.split(":"))
    return datetime.combine(day, time(hh, mm), tzinfo=tz).astimezone(timezone.utc)


def _slot(hhmm: str, now: datetime, tz: tzinfo) -> datetime:
    """The latest set time that has come."""
    today = now.astimezone(tz).date()
    slot = _at(today, hhmm, tz)
    return slot if slot <= now else _at(today - timedelta(days=1), hhmm, tz)


def is_due(state: dict, mode: str, hhmm: str, now: datetime, tz: tzinfo) -> bool:
    since = _time(state.get("onSince"))
    if mode == "off" or since is None:
        return False
    slot = _slot(hhmm, now, tz)
    last = _time(state.get("lastSuccess"))
    if last and last - now > CLOCK_AHEAD:
        last = None
    if max(since, last or since) >= slot:
        return False
    if mode == "weekly" and last and (slot.astimezone(tz).date() - last.astimezone(tz).date()).days < 7:
        return False
    tried = _time(state.get("lastTry"))
    if state.get("failures") and tried and abs(now - tried) < RETRY_AFTER:
        return False
    return not (state.get("slot") == _iso(slot) and state.get("tries", 0) >= TRIES)


def next_due(state: dict, mode: str, hhmm: str, now: datetime, tz: tzinfo) -> datetime | None:
    """When the next scheduled one is asked for; None when off. ``now`` if it is due."""
    if mode == "off":
        return None
    state = {**state, "onSince": state.get("onSince") or _iso(now)}
    if is_due(state, mode, hhmm, now, tz):
        return now
    today = now.astimezone(tz).date()
    later = []
    for ahead in range(10):
        day = today + timedelta(days=ahead)
        later.append(_at(day, hhmm, tz) + timedelta(seconds=1))
    tried = _time(state.get("lastTry"))
    if tried:
        later.append(tried + RETRY_AFTER)
    return next((t for t in sorted(later) if t > now and is_due(state, mode, hhmm, t, tz)), None)


# --- making one -----------------------------------------------------------------------


def _reason(exc: HttpError) -> str:
    if exc.kind == TIMEOUT:
        return "Mealie did not answer in time"
    if exc.kind == NETWORK:
        return "Mealie could not be reached"
    if exc.kind == FORBIDDEN:
        return "Mealie says Companion's user may not do this"
    if exc.kind == BAD_RESPONSE:
        return "Mealie's answer was not understood"
    return f"Mealie answered with an error (HTTP {exc.status})"


def _maybe_made(exc: HttpError) -> bool:
    """The request may have reached Mealie, and the backup may still be coming."""
    # 502, 504, 520, 524: a proxy in front of Mealie gave up waiting (520 and 524 are Cloudflare's)
    return exc.kind in (TIMEOUT, NETWORK, BAD_RESPONSE) or exc.status in (502, 504, 520, 524)


def _failed(data_dir: Path, reason: str, *, forbidden: bool = False) -> Outcome:
    def change(state: dict) -> None:
        state.update(failures=state.get("failures", 0) + 1, lastError=reason, waiting=None, forbidden=forbidden)
    _change(data_dir, change)
    log.warning("No backup of Mealie was made: %s", reason)
    return Outcome(FAILED, f"No backup was made: {reason}.")


def _new_files(listed: list[dict], before: list[str]) -> list[dict]:
    return [b for b in listed if b["name"] not in before and b["name"].endswith(".zip")]


def _succeeded(data_dir: Path, client, now: datetime, keep: int, new: list[dict], listed: list[dict], *,
               claim: bool, seen: bool, by: str = SCHEDULE, label: str = SCHEDULED_LABEL) -> Outcome:
    ours = new[0] if claim and len(new) == 1 else None

    def change(state: dict) -> None:
        state.update(failures=0, lastError="", waiting=None, forbidden=False, lastSuccess=_iso(now),
                     lastName=ours["name"] if ours else "", lastSize=ours["size"] if ours else "")
        if seen:
            state["lastSeen"] = _iso(now)
        if ours:
            # one entry a name: an older one of the same name would get the new file deleted
            state["made"] = [m for m in state["made"] if m["name"] != ours["name"]]
            state["made"].append({"name": ours["name"], "at": _iso(now), "size": ours["size"], "by": by, "label": label})
    _change(data_dir, change)
    if ours:
        text = f"Made the backup {ours['name']} ({ours['size']}), label: {label}"
    else:
        text = "A backup was made. Companion can't tell which file is its own, so it will not delete any of the new ones"
    log.info("Mealie: %s", text)
    note_change(data_dir, MEALIE_BACKUP, [text], need=ADMIN)
    _clean_up(data_dir, client, keep, listed)
    return Outcome(DONE, text + ".")


def _clean_up(data_dir: Path, client, keep: int, listed: list[dict]) -> None:
    """Delete the oldest scheduled backups, so that ``keep`` of them stay. Never one made by hand, and never a
    file Companion did not make."""
    there = {b["name"]: b["size"] for b in listed}
    state = _change(data_dir, lambda s: s.update(made=[m for m in s["made"] if there.get(m["name"]) == m["size"]]))
    if keep <= 0:
        _change(data_dir, lambda s: s.update(deleteFails=0))
        return
    ours = [m for m in state["made"] if m["by"] == SCHEDULE]  # in the order they were made: the clock may jump
    deleted, failed = [], False
    for old in ours[:max(len(ours) - keep, 0)]:
        try:
            client.delete_backup(old["name"])
            deleted.append(f"Deleted the old backup {old['name']}")
        except HttpError as exc:
            if exc.status != 400:  # 400: it is gone already
                log.warning("The old backup %s was not deleted: %s", old["name"], _reason(exc))
                failed = True
                continue
        _change(data_dir, lambda s: s.update(made=[m for m in s["made"] if m["name"] != old["name"]]))
    _change(data_dir, lambda s: s.update(deleteFails=s.get("deleteFails", 0) + 1 if failed else 0))
    for text in deleted:
        log.info("Mealie: %s", text)
    note_change(data_dir, MEALIE_BACKUP, deleted, need=ADMIN)


def _resolve(data_dir: Path, client, now: Callable[[], datetime], keep: int) -> Outcome:
    """A request without an answer: has the backup shown up by now?"""
    waiting = load(data_dir)["waiting"]
    since = _time(waiting["since"])
    age = now() - since
    over = age >= RETRY_AFTER or age < -CLOCK_AHEAD
    later = Outcome(PENDING, "The last backup has not shown up yet. Companion looks again shortly.")
    try:
        listed = client.list_backups()
    except HttpError as exc:
        return _failed(data_dir, _reason(exc), forbidden=exc.kind == FORBIDDEN) if over else later
    new = _new_files(listed, waiting["before"])
    if new:
        # Mealie never said "done": it may be someone else's, or only half written. So it is never deleted by
        # Companion, and it does not count as a backup to rely on.
        # It counts for when it was asked for, not for today: it may be found weeks later.
        return _succeeded(data_dir, client, since, keep, new, listed, claim=False, seen=False)
    return _failed(data_dir, "the backup did not show up in Mealie's list") if over else later


def _attempt(data_dir: Path, client, now: Callable[[], datetime], keep: int, *, slot: datetime | None = None,
             label: str = "") -> Outcome:
    """``slot``: the set time it is for; None: a person asked."""
    started, by_hand = now(), slot is None

    def begin(state: dict) -> None:
        state["lastTry"] = _iso(started)
        if slot:
            state.update(slot=_iso(slot), tries=state.get("tries", 0) + 1 if state.get("slot") == _iso(slot) else 1)
    _change(data_dir, begin)
    try:
        before = [b["name"] for b in client.list_backups()]
    except HttpError as exc:
        return _failed(data_dir, _reason(exc), forbidden=exc.kind == FORBIDDEN)
    # Written before asking: after a restart in the middle, the list is read before another one is asked for.
    _change(data_dir, lambda s: s.update(waiting={"since": _iso(started), "before": before}))
    pending = Outcome(PENDING, "Mealie has not answered yet. Companion looks for the backup again shortly.")
    try:
        client.create_backup()
    except HttpError as exc:
        if _maybe_made(exc):
            log.info("No answer yet to the backup request (%s); Companion looks again", _reason(exc))
            return pending
        return _failed(data_dir, _reason(exc), forbidden=exc.kind == FORBIDDEN)
    try:
        listed = client.list_backups()
    except HttpError:
        return pending
    new = _new_files(listed, before)
    if not new:
        return _failed(data_dir, "Mealie said it made a backup, but no new file is in its list")
    return _succeeded(data_dir, client, now(), keep, new, listed, claim=True, seen=True, by=HAND if by_hand else SCHEDULE,
                      label=(clean_label(label) or HAND_LABEL) if by_hand else SCHEDULED_LABEL)


def backup_now(data_dir: Path, client, *, keep: int, now: Callable[[], datetime] = utc_now,
               tz: tzinfo = timezone.utc, label: str = "") -> Outcome:
    """One backup, asked for by a person (web page or command). Waits for Mealie."""
    try:
        with _run_lock(data_dir):
            try:
                if not client.current_user().get("admin"):
                    return Outcome(FAILED, NOT_ADMIN)
            except HttpError as exc:
                return Outcome(FAILED, f"No backup was made: {_reason(exc)}.")
            _adopt(data_dir, client)
            if load(data_dir).get("waiting"):
                outcome = _resolve(data_dir, client, now, keep)
                if outcome.result == PENDING:
                    return outcome
            return _attempt(data_dir, client, now, keep, label=label)
    except Busy:
        return Outcome(FAILED, BUSY)
    except Damaged:
        return Outcome(FAILED, DAMAGED)


# --- the service ----------------------------------------------------------------------


def _in_thread(work: Callable[[], None]) -> threading.Thread:
    # A daemon: a stop must not wait for minutes. What was asked is in the state file, so the next start looks.
    thread = threading.Thread(target=work, name="mealie-backup", daemon=True)
    thread.start()
    return thread


class Scheduler:
    """The service's side: at most one thread, started when a backup is due."""

    def __init__(self, data_dir: Path, now: Callable[[], datetime], tz: tzinfo, run: Callable | None = None):
        self.data_dir, self.now, self.tz = Path(data_dir), now, tz
        self.run = run or _in_thread
        self.thread: Any = None

    def tick(self, mode: str, hhmm: str, keep: int, client, user: dict | None) -> tuple[str, str]:
        """Start what is due. Returns the two warnings: (about rights, about failures); "" = none."""
        try:
            if load(self.data_dir).get("server") != _server(client):
                try:
                    with _run_lock(self.data_dir):  # never while a backup is being made
                        _adopt(self.data_dir, client)
                except Busy:
                    pass
            state = of_server(load(self.data_dir), client)
            if mode == "off":
                if state.get("onSince"):  # switched on again, it waits for the next set time
                    _change(self.data_dir, lambda s: s.pop("onSince", None))
                return "", ""
            on = _time(state.get("onSince"))
            if on is None or on - self.now() > CLOCK_AHEAD:
                state = _change(self.data_dir, lambda s: s.update(onSince=_iso(self.now()), server=_server(client)))
            if not (user or {}).get("admin"):
                return NOT_ADMIN, ""
            busy = self.thread is not None and self.thread.is_alive()
            if not busy and (state.get("waiting") or is_due(state, mode, hhmm, self.now(), self.tz)):
                self.thread = self.run(lambda: self._work(mode, hhmm, keep, client))
                state = load(self.data_dir)
        except Damaged:
            return "", DAMAGED
        except (Busy, OSError) as exc:
            log.warning("Backups of Mealie wait for the next check: %s", exc)
            return "", ""
        if state.get("forbidden"):
            return NOT_ADMIN, ""
        if state.get("failures", 0) >= 2:
            return "", f"The backup of Mealie failed more than once: {state.get('lastError') or 'unknown reason'}."
        if keep > 0 and state.get("deleteFails", 0) >= TRIES:
            return "", NOT_DELETED
        return "", ""

    def _work(self, mode: str, hhmm: str, keep: int, client) -> None:
        try:
            with _run_lock(self.data_dir):
                _adopt(self.data_dir, client)
                state = load(self.data_dir)  # someone may just have made one
                if state.get("waiting"):
                    _resolve(self.data_dir, client, self.now, keep)
                elif is_due(state, mode, hhmm, self.now(), self.tz):
                    _attempt(self.data_dir, client, self.now, keep, slot=_slot(hhmm, self.now(), self.tz))
        except (Busy, Damaged):
            pass  # the next check looks again
        except Exception:
            log.exception("The backup of Mealie failed unexpectedly")
