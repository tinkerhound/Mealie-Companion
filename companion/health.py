"""Problems, the health verdict and ``status.json`` (BRIEF "Noticing when it breaks").

Three levels of problem:
- HARD: wrong token, failed self-test, writing stopped, cutoff lost. Health fails at once
  and an alert goes out at once.
- SOFT: Mealie unreachable or answering with errors. Expected now and then (a nightly
  backup, a restart), so health fails, and an alert goes out, only once the last good
  cycle is older than ``STALE_SECONDS``.
- WARNING: worth telling the owner once (an untested Mealie version, a recipe skipped
  after repeated failures), but the service is working: health is not affected.

``status.json`` is rewritten after every cycle. The ``healthcheck`` command (Docker's
HEALTHCHECK) only reads that file, so it works even if the service is stuck: a stuck loop
stops updating "lastGoodCycle" and health fails after ``STALE_SECONDS``.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .store import read_json, write_json

HARD = "hard"
SOFT = "soft"
WARNING = "warning"

# problem codes
TOKEN = "token"
SELF_TEST = "self_test"
WRITES_STOPPED = "writes_stopped"
STATE = "state"
ADDRESS = "mealie_address"
UNREACHABLE = "mealie_unreachable"
CYCLE_ERROR = "cycle_error"
VERSION = "untested_version"
SETTINGS = "settings_not_used"
RIGHTS = "mealie_rights"
BACKUP_RIGHTS = "mealie_backup_rights"
BACKUP = "mealie_backup"
TAG_QUEUE = "tag_queue_damaged"
SYNC_BACKUP = "easy_sync_backup"  # EASY_SYNC=auto without MEALIE_BACKUP
SERVER = "mealie_server"  # another Mealie than the known one: a question for the owner

# The notification event of a problem (see NOTIFY_EVENTS); all others are "errors".
PROBLEM_EVENTS = {VERSION: "version"}


@dataclass
class Problem:
    code: str
    level: str
    message: str
    since: str  # ISO UTC, ours

    def alertable(self, now: datetime, stale_seconds: int, last_good: datetime | None) -> bool:
        if self.level != SOFT:
            return True
        reference = last_good or parse_time(self.since)
        return reference is not None and (now - reference).total_seconds() >= stale_seconds


def parse_time(value: Any) -> datetime | None:
    """Read one of our own times (``...Z``). None if missing or malformed."""
    if not isinstance(value, str):
        return None
    try:
        return datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def evaluate(status: dict | None, now: datetime) -> tuple[bool, list[str]]:
    """Healthy or not, and why not. Uses only ``status.json``."""
    if not isinstance(status, dict):
        return False, ["no status yet (the service has not started, or cannot write its data folder)"]
    reasons = [p.get("message", p.get("code", "?")) for p in status.get("problems") or []
               if isinstance(p, dict) and p.get("level") == HARD]
    stale = status.get("staleSeconds")
    stale = stale if isinstance(stale, int) and stale > 0 else 1800
    last_good = parse_time(status.get("lastGoodCycle"))
    reference = last_good or parse_time(status.get("startedAt"))
    if reference is None:
        reasons.append("status.json has no usable times")
    else:
        age = (now - reference).total_seconds()
        if age > stale:
            what = "no good cycle" if last_good else "no good cycle since the start"
            reasons.append(f"{what} for {age / 60:.0f} min (limit {stale / 60:.0f} min); "
                           + _soft_hint(status))
    return not reasons, reasons


def _soft_hint(status: dict) -> str:
    soft = [p.get("message", "") for p in status.get("problems") or [] if isinstance(p, dict)
            and p.get("level") == SOFT]
    return soft[0] if soft else "the service may be stuck"


def read_status(path: Path) -> dict | None:
    try:
        data = read_json(path)
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def write_status(path: Path, status: dict) -> None:
    write_json(path, status)


def problems_to_json(problems: dict[str, Problem]) -> list[dict]:
    return [asdict(p) for p in sorted(problems.values(), key=lambda p: (p.level != HARD, p.code))]


class Alerts:
    """Decides what to send: each problem once when it becomes alertable, and a
    "resolved" message when it goes away. What was sent is kept in ``state.json``,
    so a restart does not send the same alert again.

    A failed send is retried on the next cycle.
    """

    def __init__(self, notifier, alerted: dict[str, str], log, allowed=None):
        self.notifier = notifier
        self.alerted = dict(alerted)  # code -> message sent
        self.log = log
        self.allowed = allowed or (lambda event: True)  # NOTIFY_LEVEL and the per-event switches

    def update(self, problems: dict[str, Problem], now: datetime, stale_seconds: int,
               last_good: datetime | None) -> bool:
        """Send what is due. Returns True if ``alerted`` changed."""
        changed = False
        for code, problem in problems.items():
            if code in self.alerted or not problem.alertable(now, stale_seconds, last_good):
                continue
            if not self.allowed(PROBLEM_EVENTS.get(code, "errors")):
                continue  # switched off: not sent, so no "resolved" either
            title = "Mealie Companion: " + ("warning" if problem.level == WARNING else "problem")
            if self._send(title, problem.message, problem.level):
                self.alerted[code] = problem.message
                changed = True
        for code in list(self.alerted):
            if code in problems:
                continue
            if self._send("Mealie Companion: resolved", f"Resolved: {self.alerted[code]}", "resolved"):
                del self.alerted[code]
                changed = True
        return changed

    def event(self, title: str, message: str, kind: str, level: str = WARNING) -> bool:
        """A one-off message (not a lasting problem), if ``kind`` is switched on.

        True if it was sent, or not wanted (nothing to retry); False if sending failed.
        """
        if not self.allowed(kind):
            return True
        return self._send(title, message, level)

    def send(self, title: str, message: str, level: str) -> bool:
        """Send without the event check (the caller decided). False if sending failed."""
        return self._send(title, message, level)

    def _send(self, title: str, message: str, level: str) -> bool:
        if self.notifier is None:
            return True  # nothing configured: the log line is the alert
        try:
            self.notifier.send(title, message, level)
        except Exception as exc:  # never let an alert failure stop the service
            self.log.warning("Could not send the alert %r: %s", title, exc)
            return False
        self.log.info("Alert sent: %s", title)
        return True
