"""One file with how Companion is set up: settings, the tag list, people and groups, and everyone's choices
for their own messages. And how the foods were called before Companion renamed any: nothing else knows that when its
data folder is gone. To keep somewhere safe, or to bring over to a new server.

    {"kind": "mealie-companion-backup", "format": 1, "version", "madeAt", "mealieGroup",
     "settings": {NAME: text}, "tags": {tags.yml}, "people": {users.json}, "messages": {user id: choices},
     "originals": {"mealie": which one (``server.identity``), "names": {food-originals.json}}}, only when there are any

**No secrets in it**: not the Mealie token, NOTIFY_URL, the AI key or anyone's own message address. A backup
ends up in downloads, mails and clouds; what is in it must not let anyone in. Recipes are not in it either
(Mealie makes its own backups), nor what waits, the history and the undo data.

Restoring: ``plan`` checks every part and says in words what would change; ``restore`` does it, part by part,
after saving how it was to ``<data>/backups/``. Nothing here trusts the file: each part goes through the
same checks as when it is typed.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Mapping

from . import __version__, server, tagsettings
from .config import Config, ConfigError, in_words, load_saved, save_changes
from .health import parse_time
from .history import ADMIN, PEOPLE_CHANGED, RESTORED, TAG_LIST_CHANGED, note_change
from .my_notify import MySettings
from .options import BY_KEY, OPTIONS, as_text
from .people import MAX_GROUPS, MAX_NAME, TAGS as CHANGE_TAGS, People, PeopleDamaged, describe_changes
from .store import utc_now, whole, write_text
from .tagsettings import TagSettings, TagSettingsError

KIND, FORMAT = "mealie-companion-backup", 1
FOLDER, KEEP = "backups", 10  # how many of our own "before-restore" files stay
PATH = "/backup"  # on the web page
MAX_BYTES = 8_000_000  # one food is about 230 bytes, and there can be thousands
MAX_BODY = MAX_BYTES + 100_000  # with the rest of the form
MAX_PEOPLE = 500

# ORIGINALS only adds what is not here. ORIGINALS_HERE, from the same part of the file, goes over other names that are here: only when someone asks for it.
SETTINGS, TAG_LIST, PEOPLE, MESSAGES, ORIGINALS, ORIGINALS_HERE = PARTS = ("settings", "tags", "people", "messages", "originals", "originals-here")
NAMES = {SETTINGS: "Settings", TAG_LIST: "Tag list", PEOPLE: "People and groups", MESSAGES: "Everyone's own messages",
         ORIGINALS: "Original names of foods", ORIGINALS_HERE: "Original names of foods, over those that are here"}
_ID = re.compile(r"[A-Za-z0-9_-]{1,64}")


class BadBackup(Exception):
    """The file can't be used; the message is for the reader."""


# --- making one ---------------------------------------------------------------------------------------


def make(data_dir: Path, config: Config, *, mealie_group: str = "", now: datetime | None = None) -> dict[str, Any]:
    """Raises TagSettingsError, PeopleDamaged, OSError or ValueError when a part can't be read: a backup
    that lacks something nobody noticed is worse than none. Only the original names are left out then, and the
    file, the page and the command say so: the settings must not depend on them."""
    return {
        "kind": KIND, "format": FORMAT, "version": __version__, "madeAt": (now or utc_now()).isoformat(),
        "mealieGroup": mealie_group,  # its id: people are known by their Mealie id
        "settings": {o.key: as_text(config.value(o.key)) for o in OPTIONS if not o.secret},
        "tags": tagsettings.load(data_dir, create=False).to_data(),
        "people": People(data_dir).load(),
        "messages": {uid: {k: v for k, v in mine.items() if k != "url"}
                     for uid, mine in MySettings(data_dir).load().items()},
        **originals_part(data_dir, mealie_group),
    }


def originals_part(data_dir: Path, mealie_group: str) -> dict[str, dict]:
    from .web import food_names_page  # here: the web part imports modules that import this one
    try:
        names = food_names_page.for_backup(data_dir)
        return {ORIGINALS: {"mealie": _our_mealie(data_dir) or server.identity({"groupId": mealie_group}), "names": names}} if names else {}
    except (food_names_page.FileBad, ValueError) as exc:
        return {ORIGINALS: {"leftOut": str(exc)}}


def left_out(data: Mapping[str, Any]) -> str:
    """Why the original names of foods are not in this backup, though there are some. "" = nothing is wrong."""
    part = data.get(ORIGINALS)
    return str(part.get("leftOut") or "") if isinstance(part, dict) else ""


def _our_mealie(data_dir: Path) -> str:
    """Which Mealie the data folder belongs to; "" when that is not known."""
    try:
        return (server.read(data_dir) or {}).get("id") or ""
    except server.Damaged:
        raise ValueError(server.DAMAGED) from None


def as_file(data: Mapping[str, Any]) -> str:
    return json.dumps(data, indent=1, ensure_ascii=False) + "\n"


def file_name(now: datetime) -> str:
    return f"companion-backup-{now:%Y-%m-%d}.json"


def save_here(data_dir: Path, data: Mapping[str, Any], name: str, now: datetime) -> Path:
    path = Path(data_dir) / FOLDER / f"{name}-{now:%Y%m%dT%H%M%S}.json"
    write_text(path, as_file(data), mode=0o600)  # names of people are in it
    return path


# --- reading one --------------------------------------------------------------------------------------


def read(raw: bytes) -> dict[str, Any]:
    if len(raw) > MAX_BYTES:
        raise BadBackup("This file is too big to be a Companion backup.")
    try:
        data = json.loads(raw.decode("utf-8-sig"))
    except (ValueError, RecursionError):
        raise BadBackup("This is not a Companion backup, or the file is damaged.") from None
    if not whole(data):
        raise BadBackup("This file has text in it that can't be read, so it can't be used.")
    if not isinstance(data, dict) or data.get("kind") != KIND:
        raise BadBackup("This is not a Companion backup.")
    if data.get("format") != FORMAT:
        raise BadBackup("This backup was made by a newer version of Companion. Update Companion first.")
    return data


@dataclass
class Plan:
    """What restoring a backup would do now. A part is in ``lines`` when it can be restored and differs."""

    made_at: str = ""
    version: str = ""
    lines: dict[str, list[str]] = field(default_factory=dict)  # part -> what changes, in words
    problems: dict[str, list[str]] = field(default_factory=dict)  # part -> why it can't be restored
    notes: list[str] = field(default_factory=list)
    other_mealie: bool = False
    dry_run_off: bool = False
    # ready to save
    settings: dict[str, str] = field(default_factory=dict)
    food_names: dict[str, str] = field(default_factory=dict)  # those of them that decide which foods Companion renames by itself
    tags: TagSettings | None = None
    people: dict[str, Any] | None = None
    messages: dict[str, dict] = field(default_factory=dict)
    originals: Any = None  # food_names_page.FromBackup


def plan(data_dir: Path, config: Config, data: Mapping[str, Any], *, mealie_group: str = "",
         address_ok: Callable[[str], bool] = lambda address: True) -> Plan:
    """Check every part of ``data`` (from ``read``). Changes nothing. ``address_ok``: whether a PUBLIC_ADDRESS
    would still let the reader in. Raises what ``make`` raises when the present files can't be read."""
    p = Plan(made_at=str(data.get("madeAt") or "")[:40], version=str(data.get("version") or "?")[:20])
    theirs = data.get("mealieGroup")
    p.other_mealie = bool(theirs and mealie_group and theirs != mealie_group)
    for part, check in ((SETTINGS, lambda v: _plan_settings(p, data_dir, config, v, address_ok)),
                        (TAG_LIST, lambda v: _plan_tags(p, data_dir, v)),
                        (PEOPLE, lambda v: _plan_people(p, data_dir, v)),
                        (MESSAGES, lambda v: _plan_messages(p, data_dir, v)),
                        (ORIGINALS, lambda v: _plan_originals(p, data_dir, v))):
        if part not in data:
            continue
        if not isinstance(data[part], dict):
            p.problems[part] = ["This part of the file is damaged."]
            continue
        check(data[part])
    return p


def _plan_settings(p: Plan, data_dir: Path, config: Config, saved: Mapping[str, Any],
                   address_ok: Callable[[str], bool]) -> None:
    changes, unknown = {}, []
    for key, value in saved.items():
        o = BY_KEY.get(key)
        if o is None or o.secret:
            unknown.append(str(key)[:40])
        elif isinstance(value, str) and value != as_text(config.value(key)):
            changes[key] = value
    if "MEALIE_URL" in changes:
        del changes["MEALIE_URL"]
        p.notes.append("The Mealie address stays as it is now: it belongs to the token, and that is not in a backup.")
    if "PUBLIC_ADDRESS" in changes and not address_ok(changes["PUBLIC_ADDRESS"]):
        del changes["PUBLIC_ADDRESS"]
        p.notes.append("The address for outside your home stays as it is now: with the one in the backup you could not "
                       "open this page any more the way you do now.")
    if unknown:
        p.notes.append(f"Left out, because this version of Companion does not have them: {', '.join(sorted(unknown)[:10])}.")
    if not changes:
        return
    if "AI_BASE_URL" in changes and config.ai_api_key:
        changes["AI_API_KEY"] = ""  # a key is only ever sent to the server it was entered for
        p.notes.append("The backup has another AI server, so the AI key is removed. Enter it again under Settings, AI.")
    try:
        new = save_changes(data_dir, changes, only_check=True)
    except ConfigError as exc:
        p.problems[SETTINGS] = list(exc.problems)
        return
    p.lines[SETTINGS] = [in_words(o, config.value(o.key), new.value(o.key)) for o in OPTIONS
                         if config.value(o.key) != new.value(o.key)]
    p.food_names = {k: as_text(new.value(k)) for k in ("RENAME_FOODS", "FOOD_NAMES", "MY_FOOD_NAMES") if config.value(k) != new.value(k)}
    p.settings, p.dry_run_off = changes, not set(config.dry_parts) <= set(new.dry_parts)


def _plan_tags(p: Plan, data_dir: Path, saved: Mapping[str, Any]) -> None:
    now = tagsettings.load(data_dir, create=False)
    try:
        new = tagsettings.parse(dict(saved), Path(data_dir) / tagsettings.TAGS_FILE)
        tagsettings.checked_text(new)
    except TagSettingsError as exc:
        p.problems[TAG_LIST] = list(exc.problems)
        return
    if new != now:
        p.tags = new
        p.lines[TAG_LIST] = tagsettings.describe_changes(now, new) or ["Small differences"]


def _plan_people(p: Plan, data_dir: Path, saved: Mapping[str, Any]) -> None:
    now = People(data_dir).load()
    try:
        theirs = People.checked(saved)
    except PeopleDamaged:
        theirs = None
    if (theirs is None or len(theirs["groups"]) > MAX_GROUPS or len(theirs["people"]) > MAX_PEOPLE
            or not all(_ID.fullmatch(i) for i in (*theirs["groups"], *theirs["people"]))
            or not all(0 < len(g["name"]) <= MAX_NAME for g in theirs["groups"].values())
            or any(len(x["name"]) > 200 for x in theirs["people"].values())):
        p.problems[PEOPLE] = ["This part of the file is damaged."]
        return
    new = People.merged(now, theirs)
    lines = describe_changes(now, new)
    if lines:
        p.people, p.lines[PEOPLE] = new, lines


def _plan_messages(p: Plan, data_dir: Path, saved: Mapping[str, Any]) -> None:
    known = {uid: person["name"] for uid, person in People(data_dir).load()["people"].items()}
    known.update({uid: person["name"] for uid, person in (p.people or {}).get("people", {}).items()})
    mine = MySettings(data_dir)
    now = mine.load()
    for uid, choices in saved.items():
        if uid in known and isinstance(choices, dict):
            new = mine.restored(now.get(uid), choices)
            if new != now.get(uid, mine.restored(None, {})):
                p.messages[uid] = choices
    if p.messages:
        names = sorted(known[uid] for uid in p.messages)
        p.lines[MESSAGES] = [f"Which messages, and when, for {', '.join(names[:20])}" + (" and others" if len(names) > 20 else "")
                             + ". Addresses are not in a backup: whoever has none now has to set one up."]


def _plan_originals(p: Plan, data_dir: Path, saved: Mapping[str, Any]) -> None:
    from .web import food_names_page as page
    if left_out({ORIGINALS: saved}):
        p.problems[ORIGINALS] = ["They are not in this backup: Companion could not read them when it was made."]
        return
    try:
        ours = "" if server.question(data_dir) else _our_mealie(data_dir)
        if not ours or saved.get("mealie") != ours:
            p.problems[ORIGINALS] = ["They belong to another Mealie: a food is known by its number there." if ours and saved.get("mealie") else
                                     "Companion can't tell whether they belong to this Mealie." + ("" if ours else " Connect it first, then look at the backup again.")]
            return
        found = page.from_backup(data_dir, saved["names"])
    except page.FileBad as exc:
        p.problems[ORIGINALS] = [str(exc)]
        return
    except (ValueError, KeyError, TypeError, AttributeError):
        p.problems[ORIGINALS] = ["This part of the file is damaged."]
        return

    def some(rows: list[str]) -> str:
        rows = sorted(rows, key=str.casefold)
        return ", ".join(rows[:page.SHOWN]) + (f" and {len(rows) - page.SHOWN} more" if len(rows) > page.SHOWN else "")
    if found.new:
        p.lines[ORIGINALS] = [f"{len(found.new)} that Companion does not have here: {some([page.tidy(x['name']) for x in found.new.values()])}",
                              "Nothing in Mealie is changed by this. The page Names of foods can then put them back." + (" Other names that are here stay." if found.other else "")]
    if found.other:
        later = sum(parse_time(was["at"]) > parse_time(x["at"]) for was, x in found.other.values())
        p.lines[ORIGINALS_HERE] = [f"{len(found.other)} with another original name here: {some([page.change_words(was, x) for was, x in found.other.values()])}",
                                   (f"{later} of those here {'is' if later == 1 else 'are'} newer than the backup. " if later else "") + "Choose this when Companion lost its files and saved the names again later."]
    if found.new or found.other:
        p.originals = found


# --- putting it back ----------------------------------------------------------------------------------


def restore(data_dir: Path, p: Plan, parts: set[str], *, mealie_group: str = "",
            now: Callable[[], datetime] = utc_now) -> Path:
    """Do these parts of the plan; returns the file with how it was before. Raises what saving each part
    raises; the parts before it are restored then, and each is in the history."""
    config = load_saved(data_dir)
    before = save_here(data_dir, make(data_dir, config, mealie_group=mealie_group, now=now()), "before-restore", now())
    for old in sorted(before.parent.glob("before-restore-*.json"))[:-KEEP]:
        old.unlink(missing_ok=True)
    done = [part for part in PARTS if part in parts and part in p.lines]
    if {ORIGINALS, ORIGINALS_HERE} & set(done):  # first: with the settings the service may start renaming
        from .web import food_names_page
        food_names_page.put_in(data_dir, p.originals, ORIGINALS in done, ORIGINALS_HERE in done)
    if SETTINGS in done:
        save_changes(data_dir, p.settings)
    if TAG_LIST in done and p.tags is not None:
        with tagsettings.locked(data_dir):
            was = tagsettings.load(data_dir, create=False)
            tagsettings.save(data_dir, p.tags)
        note_change(data_dir, TAG_LIST_CHANGED, tagsettings.describe_changes(was, p.tags), need=CHANGE_TAGS)
    if PEOPLE in done and p.people is not None:
        was, new = People(data_dir).replace(p.people)
        note_change(data_dir, PEOPLE_CHANGED, describe_changes(was, new), need=ADMIN)
    if MESSAGES in done:
        MySettings(data_dir).restore(p.messages)
    if done:
        note_change(data_dir, RESTORED, [f"{', '.join(NAMES[part] for part in done)}, from the backup of {p.made_at[:10]}",
                                         f"How it was before: {FOLDER}/{before.name} in the data folder"], need=ADMIN)
    return before
