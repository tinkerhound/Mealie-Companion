"""Who may do what on the web page: ``<data>/users.json``.

    {"groups": {"<group id>": {"name", "can": [permission, ...]}},
     "newPeople": "<group id>",                     the group new people start in
     "people": {"<Mealie user id>": {"name", "username", "admin", "group", "own": {permission: true|false},
                                      "firstAt", "lastAt", "new"}}}

* A person is in one group and can differ from it per permission (``own``).
* Mealie's admins may always do everything; that is not stored here but asked from Mealie.
* These are Companion's groups. Mealie has "groups" and "households" of its own.
* When in doubt, no: an unknown person, an unknown group or a damaged file gives nothing.
"""

from __future__ import annotations

import hashlib
import json
import secrets
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Any, Iterable, Iterator, Mapping

from .store import file_lock, read_json, utc_now, write_json

USERS_FILE = "users.json"

SEE, APPROVE, UNDO, TAGS, DELETE_TAGS, IMPORT, SETTINGS = "see", "approve", "undo", "tags", "delete-tags", "import", "settings"
# permission: (the name on the page, what it means)
PERMISSIONS: dict[str, tuple[str, str]] = {
    SEE: ("See Home and History", "What Companion did, and whether all is well. Everything below needs this, so it comes "
          "with it."),
    APPROVE: ("Approve or reject", "Clearer steps, tags and new tag names on the Waiting page. Also making easy copies, and Repair an import."),
    UNDO: ("Undo changes", "Take back what Companion changed in a recipe."),
    TAGS: ("Change the tags", "All of the Tags pages. That includes whether the AI asks before it adds tags."),
    DELETE_TAGS: ("Delete unused tags", "Say yes or no to deleting them from Mealie. Also needed to change “Tidy tags”."),
    IMPORT: ("Import files", "Make new recipes from photos and PDFs, with the AI in Mealie. That can cost money."),
    SETTINGS: ("Change settings", "Settings, the dry run included. Not the Mealie connection, Notifications, Sign-in and "
               "People: those stay with admins."),
}
ALL = frozenset(PERMISSIONS)

NO_ACCESS = "none"  # always there, always empty
STARTERS: dict[str, dict[str, Any]] = {
    NO_ACCESS: {"name": "No access", "can": []},
    "look": {"name": "Look only", "can": [SEE]},
    "family": {"name": "Family", "can": [SEE, APPROVE, UNDO]},
}
MAX_NAME, MAX_GROUPS = 30, 20


class PeopleError(Exception):
    """Something for the admin to read; nothing was saved."""


class PeopleChanged(PeopleError):
    """Someone else changed the same thing after the page was made."""


class PeopleDamaged(PeopleError):
    """users.json can't be read. It is never overwritten then."""


def with_see(can: Iterable[str]) -> frozenset[str]:
    """Only permissions that exist; any of them brings SEE along."""
    known = ALL & set(can)
    return known | {SEE} if known else frozenset()


def mark(*parts: Any) -> str:
    """Stands for what a form was made from, to notice a change in between."""
    return hashlib.sha256(json.dumps(parts, sort_keys=True).encode()).hexdigest()[:24]


class People:
    def __init__(self, data_dir: Path):
        self.path = Path(data_dir) / USERS_FILE

    # --- reading ------------------------------------------------------------------------------

    def load(self) -> dict[str, Any]:
        """Everything, checked: every person's group exists and "No access" is there and empty."""
        try:
            raw = read_json(self.path)
        except FileNotFoundError:
            raw = {}
        except (OSError, ValueError) as exc:
            raise PeopleDamaged(f"{USERS_FILE} can't be read ({type(exc).__name__})") from None
        return self.checked(raw)

    @staticmethod
    def checked(raw: Mapping[str, Any]) -> dict[str, Any]:
        """What is in the file, or in a backup of it, in the shape of ``load``. Raises PeopleDamaged."""
        try:
            groups = {str(gid): {"name": str(g["name"]), "can": sorted(with_see(g.get("can") or ()))}
                      for gid, g in raw.get("groups", STARTERS).items()}
            groups[NO_ACCESS] = {"name": STARTERS[NO_ACCESS]["name"], "can": []}
            people = {}
            for uid, p in raw.get("people", {}).items():
                own = {k: v for k, v in (p.get("own") or {}).items() if k in ALL and isinstance(v, bool)}
                people[str(uid)] = {
                    "name": str(p.get("name") or "?"), "username": str(p.get("username") or ""),
                    "admin": p.get("admin") is True, "group": p["group"] if p.get("group") in groups else NO_ACCESS,
                    "own": own, "firstAt": str(p.get("firstAt") or ""), "lastAt": str(p.get("lastAt") or ""),
                    "new": p.get("new") is True}
            start = raw.get("newPeople")
            return {"groups": groups, "people": people, "newPeople": start if start in groups else NO_ACCESS}
        except (AttributeError, KeyError, TypeError) as exc:
            raise PeopleDamaged(f"{USERS_FILE} does not look as expected ({type(exc).__name__})") from None

    @staticmethod
    def merged(now: Mapping[str, Any], backup: Mapping[str, Any]) -> dict[str, Any]:
        """``now`` with the groups and people of a backup put back. Who came after the backup stays, without
        access if their group is not in it. Being an admin comes from Mealie, so that stays too."""
        people = {}
        for uid, p in now["people"].items():
            people[uid] = p if p["group"] in backup["groups"] else {**p, "group": NO_ACCESS, "own": {}}
        for uid, p in backup["people"].items():
            old = now["people"].get(uid)
            people[uid] = {**old, "group": p["group"], "own": p["own"], "new": p["new"]} if old else {**p, "admin": False}
        return {"groups": backup["groups"], "people": people, "newPeople": backup["newPeople"]}

    @staticmethod
    def can(data: Mapping[str, Any], person: Mapping[str, Any]) -> frozenset[str]:
        """What someone who is not an admin may do: the group, with the person's own differences."""
        can = set(data["groups"][person["group"]]["can"])
        for permission, yes in person["own"].items():
            (can.add if yes else can.discard)(permission)
        return with_see(can)

    def access(self, user_id: str, admin: bool) -> frozenset[str]:
        """What this person may do now. ``admin``: what Mealie says, never what is stored here."""
        if admin:
            return ALL
        try:
            data = self.load()
        except PeopleDamaged:
            return frozenset()
        person = data["people"].get(user_id)
        return self.can(data, person) if person else frozenset()

    def waiting_for_access(self) -> int:
        """How many new people an admin has not looked at yet."""
        data = self.load()
        return sum(is_waiting(data, p) for p in data["people"].values())

    # --- changing -----------------------------------------------------------------------------

    @contextmanager
    def _change(self) -> Iterator[dict[str, Any]]:
        """Read, change and write without anyone in between. Raises Busy, OSError and PeopleDamaged."""
        with file_lock(self.path):
            data = self.load()
            yield data
            write_json(self.path, data)

    def replace(self, new: Mapping[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
        """Everything as in ``new`` (see ``merged``); someone who came in between stays. Returns (before, after)."""
        with self._change() as data:
            before = {**data}
            after = self.merged(data, new)
            data.update(after)
        return before, after

    def signed_in(self, user_id: str, name: str, username: str, admin: bool, now: datetime | None = None) -> bool:
        """Remember who signed in; True for someone new. They start in the group the admin chose."""
        at = (now or utc_now()).isoformat()
        with self._change() as data:
            person = data["people"].get(user_id)
            fresh = person is None
            if person is None:
                person = data["people"][user_id] = {"group": data["newPeople"], "own": {}, "firstAt": at, "new": True}
            person.update(name=name, username=username, admin=admin, lastAt=at)
        return fresh

    def save_person(self, user_id: str, group: str, own: Mapping[str, bool], seen: str) -> dict[str, Any]:
        with self._change() as data:
            person = self._person(data, user_id, seen)
            if group not in data["groups"]:
                raise PeopleChanged("That group does not exist any more. Choose another one.")
            person.update(group=group, own={k: v for k, v in own.items() if k in ALL}, new=False)
        return person

    def forget(self, user_id: str, seen: str) -> dict[str, Any]:
        """Take someone off the list. If they sign in again, they count as new."""
        with self._change() as data:
            person = self._person(data, user_id, seen)
            del data["people"][user_id]
        return person

    def start_in(self, group: str) -> str:
        """The group for new people from now on; returns its name."""
        with self._change() as data:
            if group not in data["groups"]:
                raise PeopleChanged("That group does not exist any more. Choose another one.")
            data["newPeople"] = group
            return data["groups"][group]["name"]

    def save_group(self, group: str, name: str, can: Iterable[str], seen: str) -> None:
        """Change a group, or add one (``group`` "")."""
        name = " ".join(name.split())
        if not name:
            raise PeopleError("Give the group a name.")
        if len(name) > MAX_NAME:
            raise PeopleError(f"A name can have at most {MAX_NAME} letters.")
        with self._change() as data:
            if group:
                self._group(data, group, seen)
            if any(g["name"].casefold() == name.casefold() for gid, g in data["groups"].items() if gid != group):
                raise PeopleError(f"There is already a group called {name}.")
            if not group and len(data["groups"]) >= MAX_GROUPS:
                raise PeopleError(f"There can be at most {MAX_GROUPS} groups.")
            data["groups"][group or secrets.token_hex(4)] = {"name": name, "can": sorted(with_see(can))}

    def delete_group(self, group: str, seen: str) -> tuple[str, int]:
        """Its people go to "No access"; returns (its name, how many people)."""
        with self._change() as data:
            name = self._group(data, group, seen)["name"]
            moved = [p for p in data["people"].values() if p["group"] == group]
            for person in moved:
                # "No access" has to mean that: what only they could do goes too.
                person.update(group=NO_ACCESS, own={})
            del data["groups"][group]
            if data["newPeople"] == group:
                data["newPeople"] = NO_ACCESS
        return name, len(moved)

    @staticmethod
    def _person(data: dict[str, Any], user_id: str, seen: str) -> dict[str, Any]:
        person = data["people"].get(user_id)
        if person is None:
            raise PeopleChanged("That person is not on the list any more.")
        if person_mark(data, user_id) != seen:
            raise PeopleChanged("Not saved: this was changed somewhere else in the meantime. This is how it is now. "
                                "Make your change again.")
        return person

    @staticmethod
    def _group(data: dict[str, Any], group: str, seen: str) -> dict[str, Any]:
        if group == NO_ACCESS:
            raise PeopleError("The group No access always stays as it is.")
        if group not in data["groups"]:
            raise PeopleChanged("That group does not exist any more.")
        if group_mark(data, group) != seen:
            raise PeopleChanged("Not saved: this group was changed somewhere else in the meantime. This is how it is "
                                "now. Make your change again.")
        return data["groups"][group]


def describe_changes(old: Mapping[str, Any], new: Mapping[str, Any]) -> list[str]:
    """What differs between two versions of ``load``, in words, for the history. Not who signed in when."""
    def words(can: Iterable[str]) -> str:
        return ", ".join(PERMISSIONS[p][0] for p in PERMISSIONS if p in can) or "nothing"

    def group(data: Mapping[str, Any], gid: str) -> str:
        return data["groups"][gid]["name"]

    out = []
    for gid in {**old["groups"], **new["groups"]}:
        a, b = old["groups"].get(gid), new["groups"].get(gid)
        if a is None:
            out.append(f"Group {b['name']} added: {words(b['can'])}")
        elif b is None:
            out.append(f"Group {a['name']} deleted")
        else:
            if a["name"] != b["name"]:
                out.append(f"Group {a['name']} is now called {b['name']}")
            if a["can"] != b["can"]:
                out.append(f"Group {b['name']}: {words(a['can'])} → {words(b['can'])}")
    for uid in {**old["people"], **new["people"]}:
        a, b = old["people"].get(uid), new["people"].get(uid)
        if a is None:
            out.append(f"{b['name']} added, in {group(new, b['group'])}")
        elif b is None:
            out.append(f"{a['name']} taken off the list")
        else:
            was, now = People.can(old, a), People.can(new, b)
            if a["group"] != b["group"]:
                out.append(f"{b['name']}: {group(old, a['group'])} → {group(new, b['group'])}")
            if a["own"] != b["own"]:  # else the group says it all
                out.append(f"{b['name']} may now do: {words(now)}" if was != now else
                           f"{b['name']}: own rights changed")
    if old["newPeople"] != new["newPeople"]:
        out.append(f"New people start in {group(new, new['newPeople'])} (was {group(old, old['newPeople'])})")
    return out


def is_waiting(data: Mapping[str, Any], person: Mapping[str, Any]) -> bool:
    return person["new"] and not person["admin"] and not People.can(data, person)


def person_mark(data: Mapping[str, Any], user_id: str) -> str:
    person = data["people"][user_id]
    return mark(person["group"], person["own"], data["groups"][person["group"]]["can"])


def group_mark(data: Mapping[str, Any], group: str) -> str:
    """With the people in it: deleting a group is about them too."""
    return mark(data["groups"][group], sorted(uid for uid, p in data["people"].items() if p["group"] == group))
