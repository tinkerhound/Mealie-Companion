"""Messages per person: everyone's own address and own choice, next to the admin's ``NOTIFY_URL``.

Two files in the data folder, both only readable by the service (an address is a secret):

    my-notifications.json   {"<Mealie user id>": {"url", "on", "events": {event: true|false}, "recipes",
                                                  "grouping", "quiet", "quietFrom", "quietTo",
                                                  "summary", "summaryTime"}}
    my-outbox.json          {"<Mealie user id>": {"queue": [message, ...], "alerted": {problem: text},
                                                  "summaryOn", "base", "fails", "retryAt", "lastOk", "lastError"}}

* What someone may hear follows what they may do (``people.py``), checked again for every message: who
  loses a permission stops getting its messages at once.
* Someone who can fix a problem gets the details. Everyone else gets one plain sentence without
  addresses or errors, and the advice to tell the admin.
* The server calls these addresses, so for people who are not admins only known services pass, by a
  strict pattern (``check_address``). Admins can add servers and types (``NOTIFY_SERVERS``). That is
  checked for every message too, so an address of a former admin does not keep working.
* Messages go through the outbox: nothing is lost in quiet hours, or while a service is down.
"""

from __future__ import annotations

import hashlib
import json
import re
import secrets
import time
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Iterable, Iterator, Mapping
from urllib.parse import parse_qs, unquote, urlsplit

from . import health
from .log import add_secrets, get_logger
from .notify import NotifyError, make_notifier
from .options import notify_servers
from .people import ALL, APPROVE, DELETE_TAGS, SEE, SETTINGS, People, PeopleDamaged
from .store import Busy, file_lock, read_json, write_text
from .waiting import count_waiting, kinds_for

log = get_logger("my-notify")

SETTINGS_FILE, OUTBOX_FILE = "my-notifications.json", "my-outbox.json"
ADMIN = "admin"  # not a permission: only what Mealie's admins get

PROBLEMS, AI, VERSION, SIGNIN = "problems", "ai", "version", "signin"
SKIPPED, REVIEW, SUGGESTION, TAGS, UNUSED = "skipped", "review", "suggestion", "tags", "unused"
PROCESSED, FOODS = "processed", "foods"


LATE_MINUTES = 120  # how long after its time a summary may still come, past midnight


@dataclass(frozen=True)
class Event:
    name: str
    about: str
    need: str  # the permission, or ADMIN
    first: bool  # on for someone who starts


# In the order of the page. What waits for someone and what is wrong is on at first.
EVENTS: dict[str, Event] = {
    SUGGESTION: Event("Clearer steps wait", "Steps for a recipe wait for your OK.", APPROVE, True),
    TAGS: Event("Tags wait", "Tags for a recipe, or a new tag name, wait for your OK.", APPROVE, True),
    UNUSED: Event("Unused tags", "Unused tags wait for your OK to delete them, or were deleted.", DELETE_TAGS, True),
    REVIEW: Event("Recipe needs a look", "Companion was not sure about a recipe's ingredients.", SEE, True),
    PROCESSED: Event("Recipe done", "Every recipe Companion worked on.", SEE, False),
    FOODS: Event("New foods", "Companion added new foods to Mealie.", SEE, False),
    SKIPPED: Event("Recipe skipped", "Companion gave up on a recipe after a few tries.", SEE, False),
    PROBLEMS: Event("Something is wrong", "Companion can't do its work, for example because Mealie can't be reached. "
                    "And when it is over.", SEE, True),
    AI: Event("AI not answering", "Recipes wait for the AI, and when it is back.", SEE, False),
    VERSION: Event("Untested Mealie version", "Mealie was updated to a version Companion was not tested with.", ADMIN, True),
    SIGNIN: Event("Wrong passwords", "Someone tried too many wrong passwords on this page.", ADMIN, True),
}
ALL_RECIPES, MY_RECIPES = "all", "mine"
TOGETHER, EACH = "per-check", "per-recipe"
NO_SUMMARY, NEWS, DAILY = "off", "news", "always"
CHOICES = {"recipes": (ALL_RECIPES, MY_RECIPES), "grouping": (TOGETHER, EACH), "summary": (NO_SUMMARY, NEWS, DAILY)}
START = {"url": "", "on": True, "events": {}, "recipes": ALL_RECIPES, "grouping": TOGETHER, "quiet": False,
         "quietFrom": "22:00", "quietTo": "07:00", "summary": NO_SUMMARY, "summaryTime": "08:00"}
TIMES = ("quietFrom", "quietTo", "summaryTime")

# Who can do something about a problem, and so gets its details. Not listed: admins.
CAN_FIX = {health.SETTINGS: SETTINGS, health.SELF_TEST: SETTINGS, AI: SETTINGS}
MEALIE_AWAY = {health.TOKEN, health.ADDRESS, health.UNREACHABLE}
# What the others hear: one plain sentence, the same for several problems of a kind.
PLAIN = {
    "mealie": ("Mealie can't be reached", "Companion can't reach Mealie right now, so new recipes have to wait. "
               "If it stays like this, please tell your household admin."),
    "companion": ("Companion has a problem", "Companion has a problem, so new recipes may have to wait. Please tell your "
                  "household admin."),
    AI: ("The AI is not answering", "The AI is not answering right now, so clearer steps and tags for new recipes have to "
         "wait. If it stays like this, please tell your household admin."),
}
PLAIN_OVER = {"mealie": "Companion can reach Mealie again.", "companion": "Companion is working again.",
              AI: "The AI is answering again."}

MAX_QUEUE, MAX_TEXT = 60, 3500  # messages per person; letters (ntfy takes 4096 bytes)
TOO_MANY = 10  # more than this at once becomes one message
KEEP = timedelta(days=2)  # a message nobody could deliver is dropped then
HELD = timedelta(minutes=15)  # older than this: it waited, so it is put together with the others
RETRY = (2, 10, 30, 60)  # minutes until the next try after a failure
SEND_SECONDS = 40  # per check, so a slow service can't hold up the recipes
TIMEOUT = 10


# --- addresses ----------------------------------------------------------------------------------

# What people who are not admins may use: services with a fixed address of their own, each by its whole
# pattern. Not just "starts with": Apprise reads several addresses out of one text, and options after a
# "?" can make it load files.
_KNOWN = {
    "ntfy": ("ntfy", re.compile(r"ntfys?://(?:[\w.~%-]+(?::[\w.~%-]+)?@)?ntfy\.sh/[\w-]{1,64}")),
    "discord": ("Discord", re.compile(r"discord://\d{10,25}/[\w-]{40,100}")),
    "tgram": ("Telegram", re.compile(r"tgram://\d{5,15}:[\w-]{30,50}/(?:-?\d{3,20}|@\w{4,40})")),
    "pover": ("Pushover", re.compile(r"pover://[A-Za-z0-9]{30}@[A-Za-z0-9]{30}(?:/[\w-]{1,25})?")),
    "pbul": ("Pushbullet", re.compile(r"pbul://[\w.]{20,60}")),
    "prowl": ("Prowl", re.compile(r"prowl://[0-9A-Za-z]{40}")),
    "slack": ("Slack", re.compile(r"slack://[A-Z0-9]{6,15}/[A-Z0-9]{6,15}/[A-Za-z0-9]{20,30}")),
    "gchat": ("Google Chat", re.compile(r"gchat://[\w-]{6,40}/[\w-]{20,60}/[\w%=-]{20,80}")),
}
SERVICES = tuple(name for name, _ in _KNOWN.values())
_NAMES = {scheme: name for scheme, (name, _) in _KNOWN.items()} | {
    "ntfys": "ntfy", "http": "Webhook", "https": "Webhook", "gotify": "Gotify", "gotifys": "Gotify", "mailto": "Email",
    "mailtos": "Email", "matrix": "Matrix", "matrixs": "Matrix", "hassio": "Home Assistant", "hassios": "Home Assistant"}
# On a server an admin added: types whose address is that server and nothing else.
_ON_A_SERVER = ("ntfy", "ntfys", "http", "https", "gotify", "gotifys")
_SECURE = ("ntfys", "https", "gotifys")
_TOPIC = re.compile(r"[A-Za-z0-9_-]{1,64}")
_ODD = re.compile(r"[\s,;\\\x00-\x1f\x7f]")


def service_name(url: str) -> str:
    """"ntfy", "Discord": safe to show, unlike the address."""
    scheme = urlsplit(url).scheme.lower() if url else ""
    return _NAMES.get(scheme, scheme)


def new_topic() -> str:
    """A name on ntfy that nobody guesses."""
    return "mealie-" + "".join(secrets.choice("abcdefghijkmnpqrstuvwxyz23456789") for _ in range(20))


def topic_of(url: str) -> str:
    """The name to subscribe to on ntfy.sh, or ""."""
    parts = urlsplit(url)
    return parts.path.strip("/") if parts.scheme in ("ntfy", "ntfys") and parts.hostname == "ntfy.sh" else ""


def tidy_address(typed: str) -> str:
    """What people copy out of an app, as an address Companion can use."""
    text = typed.strip().rstrip("/")
    if _TOPIC.fullmatch(text):
        return f"ntfys://ntfy.sh/{text}"
    if text.startswith("ntfy.sh/"):
        text = "https://" + text
    try:
        parts = urlsplit(text)
        path = [p for p in parts.path.split("/") if p]
        host = (parts.hostname or "").lower() if parts.scheme == "https" and parts.port is None else ""
    except ValueError:
        return text
    if host == "ntfy.sh" and len(path) == 1:
        return f"ntfys://ntfy.sh/{path[0]}"
    if host in ("discord.com", "discordapp.com") and path[:2] == ["api", "webhooks"] and len(path) == 4:
        return f"discord://{path[2]}/{path[3]}"
    if host == "hooks.slack.com" and path[:1] == ["services"] and len(path) == 4:
        return "slack://" + "/".join(path[1:])
    if host == "chat.googleapis.com" and path[:2] == ["v1", "spaces"] and path[3:] == ["messages"]:
        q = parse_qs(parts.query)
        return f"gchat://{path[2]}/{(q.get('key') or [''])[0]}/{(q.get('token') or [''])[0]}"
    return text


def check_address(url: str, admin: bool, servers: str) -> None:
    """Raises ValueError, in words for the person, if they may not use this address (``servers``:
    NOTIFY_SERVERS). Says nothing about whether it works."""
    if not url:
        raise ValueError("Fill in an address.")
    if len(url) > 500:
        raise ValueError("That address is too long.")
    if "://" not in url:
        raise ValueError("That does not look like an address. Example: ntfys://ntfy.sh/your-name")
    if admin:
        return  # an admin can set NOTIFY_URL to anything too
    scheme = url.partition("://")[0].lower()
    refused = ValueError(f"You can't use this address. These work: {_list(allowed_names(servers))}. An admin can add others.")
    if _ODD.search(url) or url.count("://") != 1 or not url.isascii():
        raise refused
    name, known = _KNOWN.get("ntfy" if scheme == "ntfys" else scheme, ("", None))
    if known and known.fullmatch(url):
        return
    hosts, types = notify_servers(servers)
    try:
        parts = urlsplit(url)
        host, port = (parts.hostname or "").lower(), parts.port or (443 if scheme in _SECURE else 80)
    except ValueError:
        raise refused from None
    if scheme in _ON_A_SERVER and host:
        if not (scheme.startswith("gotify") and "?" in url) and ((host, port) in hosts
                                                                or (host, None) in hosts and port in (80, 443)):
            return
    if scheme in types and "?" not in url:
        return
    if name and not scheme.startswith("ntfy"):
        raise ValueError(f"That is not a complete {name} address. Copy it once more, or ask an admin.")
    raise refused


def allowed_names(servers: str) -> list[str]:
    """For the page: the services, and what the admin added."""
    hosts, types = notify_servers(servers)
    return [*SERVICES, *sorted(h if p is None else f"{h}:{p}" for h, p in hosts), *sorted(f"{t}://" for t in types)]


def _list(names: list[str]) -> str:
    return ", ".join(names[:-1]) + " and " + names[-1] if len(names) > 1 else "".join(names)


def _mask(url: str) -> None:
    """Keep an address out of the log. Only long parts without spaces: a short name that someone
    chose must not be able to blank out words of the log."""
    parts = urlsplit(url)
    pieces = [url, *(unquote(p) for p in re.split(r"[/?&=@]", url.partition("://")[2])), parts.password or ""]
    add_secrets([p for p in pieces if len(p) >= 20])


# --- what someone wants ---------------------------------------------------------------------------


class Changed(Exception):
    """Someone else (an admin) changed this person's messages in the meantime."""


class MySettings:
    """my-notifications.json. A damaged file means no messages; it is never overwritten."""

    def __init__(self, data_dir: Path):
        self.path = Path(data_dir) / SETTINGS_FILE

    def load(self) -> dict[str, dict[str, Any]]:
        """Raises ValueError or OSError if the file can't be used."""
        try:
            raw = read_json(self.path)
        except FileNotFoundError:
            return {}
        if not isinstance(raw, dict):
            raise ValueError(f"{SETTINGS_FILE} does not look as expected")
        return {str(uid): _checked(p) for uid, p in raw.items() if isinstance(p, dict)}

    def of(self, user_id: str) -> dict[str, Any]:
        return self.load().get(user_id) or _checked({})

    @staticmethod
    def mark(mine: Mapping[str, Any]) -> str:
        return hashlib.sha256(json.dumps(mine, sort_keys=True).encode()).hexdigest()[:24]

    def save(self, user_id: str, changes: Mapping[str, Any], seen: str | None = None) -> dict[str, Any]:
        """``seen``: the mark of what the form was made from. Raises Changed, Busy, OSError, ValueError."""
        with file_lock(self.path):
            data = self.load()
            mine = data.get(user_id) or _checked({})
            if seen is not None and self.mark(mine) != seen:
                raise Changed()
            events = {**mine["events"], **changes.get("events", {})}
            data[user_id] = _checked({**mine, **changes, "events": events})
            _write(self.path, data)
        return data[user_id]

    @staticmethod
    def restored(mine: Mapping[str, Any] | None, choices: Mapping[str, Any]) -> dict[str, Any]:
        """Someone's choices from a backup. The address is never in there: theirs stays."""
        return _checked({**choices, "url": (mine or {}).get("url", "")})

    def restore(self, choices: Mapping[str, Mapping[str, Any]]) -> None:
        """Put these people's choices back. Raises Busy, OSError, ValueError."""
        with file_lock(self.path):
            data = self.load()
            data.update({uid: self.restored(data.get(uid), c) for uid, c in choices.items()})
            _write(self.path, data)

    def forget(self, user_id: str) -> None:
        with file_lock(self.path):
            data = self.load()
            if data.pop(user_id, None) is not None:
                _write(self.path, data)


def _write(path: Path, data: Any) -> None:
    write_text(path, json.dumps(data, indent=2, ensure_ascii=False, sort_keys=True), mode=0o600)


def _checked(p: Mapping[str, Any]) -> dict[str, Any]:
    """Every field, with the start value for what is missing or wrong."""
    out = {k: p[k] if isinstance(p.get(k), type(v)) else v for k, v in START.items()}
    out["events"] = {k: v for k, v in out["events"].items() if k in EVENTS and isinstance(v, bool)}
    for key, allowed in CHOICES.items():
        out[key] = out[key] if out[key] in allowed else START[key]
    for key in TIMES:
        out[key] = clock_time(out[key]) or START[key]
    return out


def clock_time(text: str) -> str:
    """"7:30" as "07:30"; "" if it is not a time."""
    m = re.fullmatch(r"(\d{1,2}):(\d{2})", text.strip())
    return f"{int(m[1]):02d}:{m[2]}" if m and int(m[1]) < 24 and int(m[2]) < 60 else ""


def may_hear(event: str, can: Iterable[str], admin: bool) -> bool:
    need = EVENTS[event].need
    return admin or (need != ADMIN and need in can)


def wants(mine: Mapping[str, Any], event: str) -> bool:
    return mine["events"].get(event, EVENTS[event].first)


def _days_ago(local: datetime, n: int) -> str:
    return (local - timedelta(days=n)).date().isoformat()


def first_summary_day(local: datetime, at: str) -> str:
    """The day to note when daily summaries are switched on: the first one comes at the next time ``at``."""
    return _days_ago(local, 0 if local.strftime("%H:%M") >= at else 1)


def summary_day(local: datetime, at: str, last: str) -> str:
    """The day whose summary is due now, or "". One set for just before midnight still goes out when the next look comes after it."""
    if local.strftime("%H:%M") >= at:
        day = _days_ago(local, 0)
    elif (local.hour + 24 - int(at[:2])) * 60 + local.minute - int(at[3:]) <= LATE_MINUTES:
        day = _days_ago(local, 1)
    else:
        return ""
    # After a clock that was wrong, ``last`` can lie ahead: tomorrow is left alone (that was today's), further away is nonsense.
    return day if last < day or last > _days_ago(local, -1) else ""


def in_quiet_hours(mine: Mapping[str, Any], local: datetime) -> bool:
    start, end, now = mine["quietFrom"], mine["quietTo"], local.strftime("%H:%M")
    if not mine["quiet"] or start == end:
        return False
    return start <= now < end if start < end else now >= start or now < end


# --- sending ----------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Note:
    """Something that happened, before it is clear who hears about it."""

    event: str
    text: str
    title: str = ""  # a message of its own; "" = may be put together with others
    recipe: str = ""
    owner: str = ""  # who added the recipe in Mealie
    level: str = "activity"
    details: str = ""  # added for admins


@dataclass(frozen=True)
class Person:
    uid: str
    can: frozenset[str]
    admin: bool
    mine: Mapping[str, Any]

    def hears(self, event: str) -> bool:
        return may_hear(event, self.can, self.admin) and wants(self.mine, event)

    def fixes(self, code: str) -> bool:
        return self.admin or CAN_FIX.get(code, ADMIN) in self.can


def _iso(t: datetime) -> str:
    return t.astimezone(timezone.utc).isoformat(timespec="seconds")


def _time(text: Any) -> datetime | None:
    try:
        return datetime.fromisoformat(text)
    except (TypeError, ValueError):
        return None


class Courier:
    """Puts messages in the outbox for everyone who wants them, and sends them.

    The service adds and sends; the web page only adds (``tell``) and tests (``test``). No method used by
    the service raises: a message must never stop the work on recipes.
    """

    def __init__(self, data_dir: Path, *, now: Callable[[], datetime], tz=None, make=None, clock=time.monotonic):
        self.data_dir = Path(data_dir)
        self.settings, self.people = MySettings(data_dir), People(data_dir)
        self.path = self.data_dir / OUTBOX_FILE
        self.now, self.tz, self.clock = now, tz or timezone.utc, clock
        self.make = make or (lambda url: make_notifier(url, timeout=TIMEOUT))
        self._notes: list[Note] = []
        self._said = ""  # the last trouble in the log, so it is there once

    # --- who ---

    def _everyone(self, config) -> dict[str, Person]:
        """Who gets messages right now: an address, switched on, and access."""
        if not config.notify_people:
            return {}
        wanted = {uid: m for uid, m in self.settings.load().items() if m["url"] and m["on"]}
        if not wanted:
            return {}
        data, out = self.people.load(), {}
        for uid, mine in wanted.items():
            p = data["people"].get(uid)
            can = (ALL if p["admin"] else People.can(data, p)) if p else frozenset()
            if can:
                out[uid] = Person(uid, can, p["admin"], mine)
        return out

    # --- the outbox ---

    def _load(self) -> dict[str, dict[str, Any]]:
        try:
            raw = read_json(self.path)
        except FileNotFoundError:
            return {}
        except ValueError:
            log.warning("%s was damaged; it starts again empty", OUTBOX_FILE)
            return {}
        return {uid: b for uid, b in raw.items() if isinstance(b, dict)} if isinstance(raw, dict) else {}

    @contextmanager
    def _change(self) -> Iterator[dict[str, dict[str, Any]]]:
        with file_lock(self.path):
            data = self._load()
            before = json.dumps(data, sort_keys=True)
            yield data
            if json.dumps(data, sort_keys=True) != before:
                _write(self.path, data)

    def _put(self, box: dict[str, Any], title: str, text: str, level: str, link: str = "") -> None:
        queue = box.setdefault("queue", [])
        queue.append({"id": secrets.token_hex(8), "title": title, "text": text[:MAX_TEXT], "level": level, "link": link,
                      "at": _iso(self.now())})
        del queue[:-MAX_QUEUE]

    def state_of(self, user_id: str) -> dict[str, Any]:
        """For the pages: {"waiting", "lastOk", "lastError"}."""
        try:
            box = self._load().get(user_id, {})
        except OSError:
            box = {}
        return {"waiting": len(box.get("queue") or ()), "lastOk": box.get("lastOk") or "",
                "lastError": box.get("lastError") or ""}

    def fresh_start(self, user_id: str) -> None:
        """Another address: nothing that waited goes there, and old failures don't count."""
        with self._change() as data:
            data.pop(user_id, None)

    # --- collecting ---

    def note(self, event: str, text: str, **more: Any) -> None:
        self._notes.append(Note(event, text, **more))

    def tell(self, config, note: Note) -> None:
        """Straight into the outbox (from the web page); the service sends it at its next check."""
        self._safely(lambda: self._deliver_notes(self._everyone(config), [note], config))

    def _link(self, config, path: str) -> str:
        return config.public_address + path if config.public_address else ""

    def _deliver_notes(self, everyone: Mapping[str, Person], notes: list[Note], config) -> None:
        if not notes or not everyone:
            return
        dry = " (dry run, nothing changed)" if config.dry_run else ""
        with self._change() as data:
            for uid, person in everyone.items():
                box = data.setdefault(uid, {})
                mine = [n for n in notes if person.hears(n.event)
                        and not (n.recipe and person.mine["recipes"] == MY_RECIPES and n.owner != uid)]
                groups: dict[str, list[Note]] = {}
                for n in mine:
                    if n.title:
                        text = n.text + (f" {n.details}" if n.details and person.admin else "")
                        self._put(box, f"Mealie Companion: {n.title}", text, n.level, self._link(config, _page(n.event)))
                    else:
                        groups.setdefault(n.recipe, []).append(n)
                if person.mine["grouping"] == EACH:
                    sets = [(recipe, some) for recipe, some in groups.items()]
                elif groups:
                    n = len(groups)
                    sets = [(f"{n} recipe{'s' if n != 1 else ''}", [x for some in groups.values() for x in some])]
                else:
                    sets = []
                for title, some in sets:
                    waits = any(_page(x.event) == "/waiting" for x in some)
                    level = "review" if waits or any(x.event == REVIEW for x in some) else "activity"
                    self._put(box, f"Mealie Companion: {title}{dry}", "\n".join(x.text for x in some), level,
                              self._link(config, "/waiting" if waits else "/"))

    # --- problems ---

    def _deliver_problems(self, everyone: Mapping[str, Person], problems: Mapping[str, health.Problem], due: set[str],
                          unsure: set[str], config) -> None:
        """Each problem once, and once when it is over. ``unsure``: after a restart it is not known yet
        whether these are over."""
        with self._change() as data:
            for uid, person in everyone.items():
                box = data.setdefault(uid, {})
                alerted: dict[str, str] = box.setdefault("alerted", {})
                here: set[str] = set()
                for code, problem in problems.items():
                    event = AI if code == AI else VERSION if code == health.VERSION else PROBLEMS
                    if not person.hears(event):
                        continue
                    if person.fixes(code):
                        key, title, text = code, "problem", problem.message
                    elif problem.level == health.WARNING and code != AI:
                        continue  # everything works; only who can fix it needs to know
                    else:
                        key = AI if code == AI else "mealie" if code in MEALIE_AWAY else "companion"
                        title, text = PLAIN[key]
                    here.add(key)
                    if key in alerted or code not in due:
                        continue
                    if problem.level == health.WARNING and person.fixes(code):
                        title = "AI not answering" if code == AI else "warning"
                    self._put(box, f"Mealie Companion: {title}", text, problem.level, self._link(config, "/"))
                    alerted[key] = text
                for key in list(alerted):
                    if key in here or key in unsure:
                        continue
                    text = alerted.pop(key)
                    event = AI if key == AI else VERSION if key == health.VERSION else PROBLEMS
                    if person.hears(event):  # switched off in the meantime: say nothing
                        self._put(box, "Mealie Companion: resolved", PLAIN_OVER.get(key) or f"Resolved: {text}", "resolved",
                                  self._link(config, "/"))

    # --- daily summary ---

    def _deliver_summaries(self, everyone: Mapping[str, Person], total: Mapping[str, int],
                           problems: Mapping[str, health.Problem], config) -> None:
        local = self.now().astimezone(self.tz)
        with self._change() as data:
            for uid, person in everyone.items():
                mine, box = person.mine, data.setdefault(uid, {})
                if mine["summary"] == NO_SUMMARY:
                    box.pop("summaryOn", None), box.pop("base", None)
                    continue
                last = box.get("summaryOn")
                if last is None:  # just switched on: the first one comes at the next due time
                    box["summaryOn"] = first_summary_day(local, mine["summaryTime"])
                    box["base"] = dict(total)
                    continue
                if not (day := summary_day(local, mine["summaryTime"], last)):
                    continue
                base = box.get("base") or {}
                new = {k: n - base.get(k, 0) if n >= base.get(k, 0) else n for k, n in total.items()}
                text = self._summary(person, new, problems)
                if text or mine["summary"] == DAILY:
                    waits = self._waiting(person)
                    self._put(box, "Mealie Companion: daily summary", text or "Nothing new, and nothing waits for you.",
                              "summary", self._link(config, "/waiting" if waits else "/"))
                box["summaryOn"], box["base"] = day, dict(total)

    def _waiting(self, person: Person) -> int:
        try:
            return count_waiting(self.data_dir, kinds_for(person.can))
        except Exception:  # a damaged file: the Waiting page says so
            return 0

    def _summary(self, person: Person, new: Mapping[str, int], problems: Mapping[str, health.Problem]) -> str:
        """"" when there is nothing to say."""
        words = (("parsed", "recipe done", "recipes done"), ("review", "needs a look", "need a look"),
                 ("suggestions", "suggestion for clearer steps", "suggestions for clearer steps"),
                 ("nameSuggestions", "suggestion for step names", "suggestions for step names"),
                 ("easySuggestions", "Easy to follow version waiting", "Easy to follow versions waiting"),
                 ("titleSuggestions", "new title to look at", "new titles to look at"),
                 ("titlesApplied", "recipe got a new title", "recipes got a new title"),
                 ("stepsApplied", "recipe got clearer steps", "recipes got clearer steps"),
                 ("measured", "recipe got other measurements, step times or links", "recipes got other measurements, step times or links"),
                 ("tagged", "recipe got tags", "recipes got tags"), ("tidied", "recipe with tidier tags", "recipes with tidier tags"),
                 ("foods", "new food", "new foods"), ("tagsDeleted", "unused tag deleted", "unused tags deleted"),
                 ("skipped", "recipe skipped", "recipes skipped"))
        done = [f"{new[k]} {one if new[k] == 1 else more}" for k, one, more in words if new.get(k)]
        lines = [f"Since the last summary: {', '.join(done)}."] if done else []
        waits = self._waiting(person)
        if waits:
            lines.append(f"Waiting for you: {waits} thing{'s' if waits != 1 else ''}.")
        for code, p in problems.items():
            text = (p.message if person.fixes(code) else "" if p.level == health.WARNING and code != AI
                    else PLAIN[AI if code == AI else "mealie" if code in MEALIE_AWAY else "companion"][1])
            if text and text not in lines:
                lines.append(text)
        return "\n".join(lines)

    # --- the service's one call per check ---

    def check(self, config, problems: Mapping[str, health.Problem], due: set[str], unsure: set[str],
              total: Mapping[str, int]) -> None:
        """After every check of Mealie: put everything in the outbox, then send what may go out."""
        notes, self._notes = self._notes, []

        def work() -> None:
            everyone = self._everyone(config)
            if not everyone:
                if self.path.exists():
                    with self._change() as data:
                        data.clear()
                return
            self._deliver_notes(everyone, notes, config)
            self._deliver_problems(everyone, problems, due, unsure, config)
            self._deliver_summaries(everyone, total, problems, config)
            with self._change() as data:
                for uid in set(data) - set(everyone):
                    del data[uid]  # no access, switched off or gone: nothing is kept for later
            self._send(everyone, config)

        self._safely(work)

    def _safely(self, work: Callable[[], None]) -> None:
        try:
            work()
            self._said = ""
        except (PeopleDamaged, Busy, OSError, ValueError) as exc:
            if str(exc) != self._said:
                self._said = str(exc)
                log.warning("Messages to people wait: %s", exc)
        except Exception:  # a bug: never stop the work on recipes
            log.exception("Messages to people failed")

    def _send(self, everyone: Mapping[str, Person], config) -> None:
        started, now = self.clock(), self.now()
        local = now.astimezone(self.tz)
        boxes = self._load()
        # Who waits longest comes first, so a slow service of one person can't keep others waiting forever.
        for uid in sorted(boxes, key=lambda u: min((m["at"] for m in boxes[u].get("queue") or ()), default="")):
            box, person = boxes[uid], everyone.get(uid)
            if person is None:  # added by the web page a moment ago: the next check knows them
                continue
            queue = [m for m in box.get("queue") or () if now - (_time(m["at"]) or now) < KEEP]
            retry = _time(box.get("retryAt"))
            if not box.get("queue") or in_quiet_hours(person.mine, local) or (retry and now < retry):
                continue
            if self.clock() - started > SEND_SECONDS:
                return  # the rest goes out after the next check
            sent, error = {m["id"] for m in box["queue"]} - {m["id"] for m in queue}, ""
            for message, ids in _together(queue, now):
                error = self._send_one(person.mine["url"], person.admin, config, message)
                if error or self.clock() - started > SEND_SECONDS:
                    sent |= set() if error else ids
                    break
                sent |= ids
            with self._change() as data:
                after = data.get(uid)
                if after is None or self.settings.of(uid)["url"] != person.mine["url"]:
                    continue  # changed while sending
                after["queue"] = [m for m in after.get("queue") or () if m["id"] not in sent]
                if error:
                    fails = after["fails"] = int(after.get("fails") or 0) + 1
                    after["retryAt"] = _iso(now + timedelta(minutes=RETRY[min(fails, len(RETRY)) - 1]))
                    after["lastError"] = error
                else:
                    after.update(fails=0, retryAt="", lastError="", lastOk=_iso(now))
            if error:
                log.warning("A message to someone's own address could not be sent (%s); it is tried again", error)

    def open(self, url: str):
        """What sends to this address. Raises ValueError if it can't be used."""
        _mask(url)
        return self.make(url)

    def _send_one(self, url: str, admin: bool, config, message: Mapping[str, str]) -> str:
        """"" if it was sent, else why not: in words, never with the address."""
        try:
            check_address(url, admin, config.notify_servers)
        except ValueError:
            return "this address is not allowed any more"
        try:
            self.open(url).send(message["title"], message["text"], message["level"], link=message.get("link") or "")
        except ValueError:
            return "this address can't be used"
        except NotifyError as exc:
            return _why(str(exc))
        except Exception as exc:
            return f"unexpected error, {type(exc).__name__}"
        return ""

    def test(self, url: str, admin: bool, config) -> str:
        """Send one message now. "" if it was sent, else why not."""
        return self._send_one(url, admin, config, {
            "title": "Mealie Companion: test message", "text": "It works. From now on you get your messages here.",
            "level": "review", "link": self._link(config, "/")})


def _page(event: str) -> str:
    return "/waiting" if event in (SUGGESTION, TAGS, UNUSED) else "/"


def _why(kind: str) -> str:
    """NotifyError's short text, in words."""
    if kind.startswith(("network", "timeout")):
        return "the service does not answer"
    if kind.startswith(("auth", "forbidden")):
        return "the service refuses it: is the address right?"
    if kind.startswith("rate_limited"):
        return "the service says: too many messages"
    if kind.startswith("Apprise"):
        return "the service did not take it: is the address right?"
    return "the service gave an error"


def _together(queue: list[dict[str, str]], now: datetime) -> Iterator[tuple[dict[str, str], set[str]]]:
    """The messages to send, each with the ids it stands for. What waited (quiet hours, a service that was
    down), or very many at once, becomes one message."""
    held = [m for m in queue if now - (_time(m["at"]) or now) > HELD]
    if len(queue) > TOO_MANY:
        held = queue
    if len(held) > 1:
        order = ("hard", "soft", "warning", "review", "resolved", "activity", "summary")
        text = "\n\n".join(f"{m['title'].removeprefix('Mealie Companion: ')}\n{m['text']}" for m in held)
        if len(text) > MAX_TEXT:
            text = text[:MAX_TEXT - 40].rsplit("\n", 1)[0] + "\n… and more: see the Companion page."
        links = [m["link"] for m in held if m.get("link")]
        yield ({"title": f"Mealie Companion: {len(held)} messages", "text": text,
                "level": min((m["level"] for m in held), key=lambda x: order.index(x) if x in order else 9),
                "link": next((x for x in links if x.endswith("/waiting")), links[0] if links else "")},
               {m["id"] for m in held})
    done = {m["id"] for m in held} if len(held) > 1 else set()
    for m in queue:
        if m["id"] not in done:
            yield m, {m["id"]}
