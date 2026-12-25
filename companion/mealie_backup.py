"""Backups of Mealie on a schedule: Companion asks Mealie to make one (only Mealie's admins may).

``mealie-backups.json`` keeps which backups Companion made, with a label of its own (Mealie names the
files itself), and how the last tries went. Only scheduled ones are ever deleted (``MEALIE_BACKUP_KEEP``). Nothing is restored or uploaded.

A new one that Companion can name as its own is fetched once to see whether it opens (``MEALIE_BACKUP_CHECK``, see
``backup_check``); that copy is deleted right after. A damaged one is a failed try: it is not relied on, does not count as
one that is kept, and no older one is deleted because of it. One that could not be checked counts like any other, but the last
one that was seen to open is only deleted once a newer one was. While a check runs, or when it was cut off, that one is not relied on.

Mealie does not say which file it made: the list is read before and after. A request that got no
answer may still be running, so the list is read again later before another one is asked for.
The dry run and "writing stopped" do not stop backups: a backup changes no recipe.
"""

from __future__ import annotations

import threading
import unicodedata
from dataclasses import dataclass
from datetime import datetime, time, timedelta, timezone, tzinfo
from pathlib import Path
from typing import Any, Callable

from . import backup_check, server
from .history import ADMIN, MEALIE_BACKUP, note_change
from .backup_check import reason as _reason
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
BUSY = "A backup of Mealie is being made right now, or checked. Try again in a few minutes."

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
        looked = entry.get("check")  # none: not checked
        if looked is not None and not (isinstance(looked, dict) and isinstance(looked.get("text"), str) and _time(looked.get("at"))
                                       and looked.get("result") in (backup_check.FINE, backup_check.DAMAGED, backup_check.UNKNOWN)):
            raise Damaged()
        entry.setdefault("by", SCHEDULE)  # written before there were labels
        entry.setdefault("label", SCHEDULED_LABEL if entry["by"] == SCHEDULE else HAND_LABEL)
    waiting = data.get("waiting")
    if waiting is not None and not (isinstance(waiting, dict) and isinstance(waiting.get("before"), list)
                                    and _time(waiting.get("since"))):
        raise Damaged()
    if not all(isinstance(data.get(k, ""), str) for k in ("lastSuccess", "lastName", "lastSize", "lastError", "damaged", "checking")):
        raise Damaged()
    if not all(isinstance(data.get(k, 0), int) for k in ("failures", "tries", "deleteFails")):
        raise Damaged()
    return {"made": [], **data}


def _change(data_dir: Path, change: Callable[[dict], None]) -> dict:
    path = Path(data_dir) / STATE_FILE
    with file_lock(path):
        state = load(data_dir)
        change(state)
        write_json(path, state)
    return state


def is_damaged(entry: dict) -> bool:
    return (entry.get("check") or {}).get("result") == backup_check.DAMAGED


def _run_lock(data_dir: Path):
    return file_lock(Path(data_dir) / RUN_FILE, timeout=0)


def fresh_backup_there(data_dir: Path, client, now: datetime, max_age: timedelta = timedelta(hours=24)) -> bool:
    """``fresh_backup``, and Mealie still has it: a backup Companion made and Mealie confirmed, at most ``max_age``
    old, is in Mealie's list with the same name and size. For whatever changes recipes without asking. Any error:
    False."""
    try:
        if server.confirm(data_dir, client):
            return False
        state = load(data_dir)
        recent = {(m["name"], m["size"]) for m in state["made"]
                  if not is_damaged(m) and m["name"] != state.get("checking") and (at := _time(m["at"])) and timedelta(0) <= now - at <= max_age}
        return bool(recent) and any((b["name"], b["size"]) in recent for b in client.list_backups())
    except Exception:
        return False


def opened_backup_there(data_dir: Path, client, now: datetime, max_age: timedelta = timedelta(hours=24)) -> bool:
    """``fresh_backup_there``, and Companion saw that this one opens. For what can't be undone. Any error: False."""
    try:
        if server.confirm(data_dir, client):
            return False
        state = load(data_dir)
        good = {(m["name"], m["size"]) for m in state["made"] if (m.get("check") or {}).get("result") == backup_check.FINE
                and m["name"] != state.get("checking") and (at := _time(m["at"])) and timedelta(0) <= now - at <= max_age}
        return bool(good) and any((b["name"], b["size"]) in good for b in client.list_backups())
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
    """True only if Companion made a backup of Mealie itself, and saw it, at most ``max_age`` ago. Not one it found damaged
    or is still checking."""
    try:
        state = load(data_dir)
        times = [_time(state.get("lastSeen"))]
        if state.get("checking") and state["checking"] == state.get("lastName"):
            times = [_time(m["at"]) for m in state["made"] if not is_damaged(m) and m["name"] != state["checking"]]
    except Damaged:
        return False
    return any(seen is not None and timedelta(0) <= now - seen <= max_age for seen in times)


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


def _not_tried(data_dir: Path, reason: str) -> Outcome:
    """It failed before a backup was asked for. Kept to show, but it does not count as a try of the schedule."""
    _change(data_dir, lambda s: s.update(lastError=reason.rstrip(".")))
    log.warning("No backup of Mealie was made: %s", reason)
    return Outcome(FAILED, reason if reason == NOT_ADMIN else f"No backup was made: {reason}.")


def _new_files(listed: list[dict], before: list[str]) -> list[dict]:
    return [b for b in listed if b["name"] not in before and b["name"].endswith(".zip")]


_LAST = ("lastSuccess", "lastName", "lastSize", "lastSeen", "failures")


def _succeeded(data_dir: Path, client, now: Callable[[], datetime], keep: int, new: list[dict], listed: list[dict], *,
               at: datetime, claim: bool, seen: bool, by: str = SCHEDULE, label: str = SCHEDULED_LABEL,
               check: bool = False) -> Outcome:
    ours = new[0] if claim and len(new) == 1 else None
    check = check and ours is not None
    before: dict = {}

    def change(state: dict) -> None:
        before.update({k: state[k] for k in _LAST if k in state})
        state.update(failures=0, lastError="", waiting=None, forbidden=False, damaged="", lastSuccess=_iso(at),
                     lastName=ours["name"] if ours else "", lastSize=ours["size"] if ours else "",
                     checking=ours["name"] if check else "")
        if seen:
            state["lastSeen"] = _iso(at)
        if ours:
            # one entry a name: an older one of the same name would get the new file deleted
            state["made"] = [m for m in state["made"] if m["name"] != ours["name"]]
            state["made"].append({"name": ours["name"], "at": _iso(at), "size": ours["size"], "by": by, "label": label})
    # Before the check: after a restart in the middle of that, the backup is known and no second one is made.
    _change(data_dir, change)
    if ours:
        text = f"Made the backup {ours['name']} ({ours['size']}), label: {label}"
    else:
        text = "A backup was made. Companion can't tell which file is its own, so it will not delete any of the new ones"
    log.info("Mealie: %s", text)
    note_change(data_dir, MEALIE_BACKUP, [text], need=ADMIN)
    if check:
        found = _check(data_dir, client, now, ours["name"], before)
        if found.result == backup_check.DAMAGED:  # and nothing older is deleted
            return Outcome(FAILED, f"The new backup {ours['name']} can't be relied on. {found.text}")
        text = f"{text}. {found.text.rstrip('.')}"
        try:  # that took a while: what is there now?
            listed = [] if server.question(data_dir) else client.list_backups()
        except HttpError:
            listed = []
        if not listed:  # another Mealie, or no answer: the next round deletes
            return Outcome(DONE, text + ".")
    _clean_up(data_dir, client, keep, listed)
    return Outcome(DONE, text + ".")


def _check(data_dir: Path, client, now: Callable[[], datetime], name: str, before: dict) -> backup_check.Check:
    """Look into this backup and write down what was found. ``before``: what counted as the last one without it."""
    found = backup_check.check(data_dir, client, name)

    def change(state: dict) -> None:
        state["checking"] = ""
        entry = next((m for m in state["made"] if m["name"] == name), None)
        if entry is None:
            return
        if found.result != backup_check.UNKNOWN or (entry.get("check") or {}).get("result") in (None, backup_check.UNKNOWN):
            entry["check"] = {"result": found.result, "text": found.text, "at": _iso(now())}  # else: what was proven stays
        if found.result == backup_check.DAMAGED and state.get("lastName") == name:
            for key in _LAST:
                state.pop(key, None)
            state.update(before, damaged=name, failures=before.get("failures", 0) + 1,
                         lastError=f"the new backup {name} can't be relied on. {found.text.rstrip('.')}")
        elif found.result == backup_check.FINE and state.get("damaged") == name:
            state.update(_as_last(entry), damaged="")
            if name in state.get("lastError", ""):  # else something else went wrong since
                state.update(failures=0, lastError="")
    _change(data_dir, change)
    (log.warning if found.result == backup_check.DAMAGED else log.info)("Checked the Mealie backup %s: %s", name, found.text)
    note_change(data_dir, MEALIE_BACKUP, [f"Checked the backup {name}. {found.text}"], need=ADMIN)
    return found


def _as_last(entry: dict) -> dict:
    return {"lastSuccess": entry["at"], "lastSeen": entry["at"], "lastName": entry["name"], "lastSize": entry["size"]}


def _clean_up(data_dir: Path, client, keep: int, listed: list[dict]) -> None:
    """Delete the oldest scheduled backups, so that ``keep`` of them stay. Never one made by hand, and never a
    file Companion did not make. Damaged ones don't count: they go once ``keep`` newer ones are there.
    The newest one that was seen to open stays, whatever ``keep`` says."""
    there = {b["name"]: b["size"] for b in listed}
    state = _change(data_dir, lambda s: s.update(made=[m for m in s["made"] if there.get(m["name"]) == m["size"]]))
    if keep <= 0:
        _change(data_dir, lambda s: s.update(deleteFails=0))
        return
    old_ones, newer, opens = [], 0, False
    for m in reversed(state["made"]):  # in the order they were made: the clock may jump
        if m["by"] != SCHEDULE:
            continue
        fine = (m.get("check") or {}).get("result") == backup_check.FINE
        if newer >= keep and (opens or not fine):
            old_ones.insert(0, m)
        newer += not is_damaged(m)
        opens = opens or fine
    deleted, failed = [], False
    for old in old_ones:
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
        return _succeeded(data_dir, client, now, keep, new, listed, at=since, claim=False, seen=False)
    return _failed(data_dir, "the backup did not show up in Mealie's list") if over else later


def _attempt(data_dir: Path, client, now: Callable[[], datetime], keep: int, *, slot: datetime | None = None,
             label: str = "", check: bool = True) -> Outcome:
    """``slot``: the set time it is for; None: a person asked."""
    started, by_hand = now(), slot is None

    def begin(state: dict) -> None:
        state.update(lastTry=_iso(started), checking="")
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
    return _succeeded(data_dir, client, now, keep, new, listed, at=now(), claim=True, seen=True, check=check,
                      by=HAND if by_hand else SCHEDULE,
                      label=(clean_label(label) or HAND_LABEL) if by_hand else SCHEDULED_LABEL)


def backup_now(data_dir: Path, client, *, keep: int, now: Callable[[], datetime] = utc_now,
               tz: tzinfo = timezone.utc, label: str = "", check: bool = True) -> Outcome:
    """One backup, asked for by a person (web page or command). Waits for Mealie."""
    try:
        with _run_lock(data_dir):
            try:
                user = client.current_user()
            except HttpError as exc:
                return _not_tried(data_dir, _reason(exc))
            if not server.check(data_dir, user, now()):
                return Outcome(FAILED, f"No backup was made. {server.question(data_dir)}")
            if not user.get("admin"):
                return _not_tried(data_dir, NOT_ADMIN)
            if load(data_dir).get("waiting"):
                outcome = _resolve(data_dir, client, now, keep)
                if outcome.result == PENDING:
                    return outcome
            return _attempt(data_dir, client, now, keep, label=label, check=check)
    except Busy:
        return Outcome(FAILED, BUSY)
    except Damaged:
        return Outcome(FAILED, DAMAGED)


def check_one(data_dir: Path, client, name: str, *, now: Callable[[], datetime] = utc_now) -> Outcome:
    """Look into a backup Companion made, asked for by a person. Deletes nothing in Mealie."""
    try:
        with _run_lock(data_dir):
            try:
                user = client.current_user()
                if not server.check(data_dir, user, now()):
                    return Outcome(FAILED, f"Nothing was checked. {server.question(data_dir)}")
                if not user.get("admin"):
                    return Outcome(FAILED, NOT_ADMIN)
                there = {b["name"]: b["size"] for b in client.list_backups()}
            except HttpError as exc:
                return Outcome(FAILED, f"The backup could not be checked: {_reason(exc)}.")
            made = load(data_dir)["made"]
            entry = next((m for m in made if m["name"] == name), None)
            if entry is None or there.get(name) != entry["size"]:
                return Outcome(FAILED, "Nothing was checked: that backup is not in Mealie any more, or it was changed.")
            good = [m for m in made if m["name"] != name and not is_damaged(m) and _time(m["at"])]
            before = _as_last(max(good, key=lambda m: _time(m["at"]))) if good else {}
            before["failures"] = _change(data_dir, lambda s: s.update(checking=name)).get("failures", 0)
            found = _check(data_dir, client, now, name, before)
            return Outcome(DONE if found.result == backup_check.FINE else FAILED, f"The backup {name}: {found.text}")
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


def _damaged_words(state: dict) -> str:
    """The warning when the last backup turned out damaged; "" if not, or when it is not in the list any more."""
    entry = next((m for m in state["made"] if m["name"] == state.get("damaged") and is_damaged(m)), None)
    return (f"The last backup of Mealie that Companion made ({entry['name']}) can't be relied on. {entry['check']['text']} "
            "Older backups stay.") if entry else ""


class Scheduler:
    """The service's side: at most one thread, started when a backup is due."""

    def __init__(self, data_dir: Path, now: Callable[[], datetime], tz: tzinfo, run: Callable | None = None):
        self.data_dir, self.now, self.tz = Path(data_dir), now, tz
        self.run = run or _in_thread
        self.thread: Any = None
        self.said = ("", "")  # the warnings of the last look
        if backup_check.leftovers(self.data_dir):
            try:
                with _run_lock(self.data_dir):  # else a check is running, and it is no leftover
                    backup_check.remove_leftovers(self.data_dir)
            except (Busy, OSError):
                pass

    def tick(self, mode: str, hhmm: str, keep: int, client, user: dict | None, *, check: bool = True) -> tuple[str, str]:
        """Start what is due. Returns the two warnings: (about rights, about failures); "" = none."""
        self.said = self._tick(mode, hhmm, keep, client, user, check)
        return self.said

    def _tick(self, mode: str, hhmm: str, keep: int, client, user: dict | None, check: bool) -> tuple[str, str]:
        try:
            if user and not server.check(self.data_dir, user, self.now()):
                return "", ""  # another Mealie: the service says so, and nothing is made or deleted
            state = load(self.data_dir)
            if mode == "off":
                if state.get("onSince"):  # switched on again, it waits for the next set time
                    _change(self.data_dir, lambda s: s.pop("onSince", None))
                return self.said if self._checking(state) else ("", _damaged_words(state))
            on = _time(state.get("onSince"))
            if on is None or on - self.now() > CLOCK_AHEAD:
                state = _change(self.data_dir, lambda s: s.update(onSince=_iso(self.now())))
            if not (user or {}).get("admin"):
                return NOT_ADMIN, ""
            busy = self.thread is not None and self.thread.is_alive()
            if not busy and (state.get("waiting") or is_due(state, mode, hhmm, self.now(), self.tz)):
                self.thread = self.run(lambda: self._work(mode, hhmm, keep, client, check))
                state = load(self.data_dir)
        except Damaged:
            return "", DAMAGED
        except (Busy, OSError) as exc:
            log.warning("Backups of Mealie wait for the next check: %s", exc)
            return "", ""
        if state.get("forbidden"):
            return NOT_ADMIN, ""
        if self._checking(state):  # not known yet: a warning must not go and come back
            return self.said
        if state.get("failures", 0) >= 2:
            return "", f"The backup of Mealie failed more than once: {state.get('lastError') or 'unknown reason'}."
        if damaged := _damaged_words(state):
            return "", damaged
        if keep > 0 and state.get("deleteFails", 0) >= TRIES:
            return "", NOT_DELETED
        return "", ""

    def _checking(self, state: dict) -> bool:
        return bool(state.get("checking")) and running(self.data_dir)

    def _work(self, mode: str, hhmm: str, keep: int, client, check: bool) -> None:
        try:
            with _run_lock(self.data_dir):
                if server.question(self.data_dir):
                    return
                state = load(self.data_dir)  # someone may just have made one
                if state.get("waiting"):
                    _resolve(self.data_dir, client, self.now, keep)
                elif is_due(state, mode, hhmm, self.now(), self.tz):
                    _attempt(self.data_dir, client, self.now, keep, slot=_slot(hhmm, self.now(), self.tz),
                             check=check)
        except (Busy, Damaged):
            pass  # the next check looks again
        except Exception:
            log.exception("The backup of Mealie failed unexpectedly")
