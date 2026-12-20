"""The People pages: who may do what. Only for Mealie's admins.

Turns ``people.People`` into what the templates show, and a sent form into a change. Checking and
saving is in ``people.py``.
"""

from __future__ import annotations

from typing import Any, Callable, Mapping

from ..people import NO_ACCESS, PERMISSIONS, People, group_mark, is_waiting, person_mark

MENU = [
    {"page": "people", "name": "Everyone", "about": "Who signed in, and what they can do."},
    {"page": "people_groups", "name": "Groups", "about": "A group says what its people can do."},
]
SAME, YES, NO = "same", "yes", "no"


def everyone(data: Mapping[str, Any], at: Callable[[str], str], me: str) -> list[dict[str, Any]]:
    """New people who wait for access first, then by name."""
    rows = []
    for uid, p in data["people"].items():
        rows.append({"id": uid, "name": p["name"], "username": p["username"], "admin": p["admin"], "me": uid == me,
                     "new": is_waiting(data, p), "group": data["groups"][p["group"]]["name"],
                     "differs": bool(differences(data, p)), "last": at(p["lastAt"])})
    return sorted(rows, key=lambda r: (not r["new"], r["name"].casefold(), r["id"]))


def differences(data: Mapping[str, Any], person: Mapping[str, Any]) -> list[str]:
    """What is really different from the group, in words."""
    group = data["groups"][person["group"]]["can"]
    return [PERMISSIONS[k][0] for k in PERMISSIONS if k in person["own"] and person["own"][k] != (k in group)]


def groups(data: Mapping[str, Any]) -> list[dict[str, Any]]:
    """For the choices: "No access" first, the others by name."""
    ids = sorted(data["groups"], key=lambda gid: (gid != NO_ACCESS, data["groups"][gid]["name"].casefold()))
    return [{"id": gid, "name": data["groups"][gid]["name"], "can": data["groups"][gid]["can"],
             "people": sorted(p["name"] for p in data["people"].values() if p["group"] == gid and not p["admin"]),
             "seen": group_mark(data, gid), "fixed": gid == NO_ACCESS} for gid in ids]


def permissions() -> list[dict[str, str]]:
    return [{"key": k, "name": name, "help": text} for k, (name, text) in PERMISSIONS.items()]


def one_person(data: Mapping[str, Any], user_id: str) -> dict[str, Any]:
    p = data["people"][user_id]
    can = People.can(data, p)
    return {**p, "id": user_id, "seen": person_mark(data, user_id), "new": is_waiting(data, p),
            "group_name": data["groups"][p["group"]]["name"], "differs": differences(data, p),
            "rows": [{**row, "value": {True: YES, False: NO}.get(p["own"].get(row["key"]), SAME),
                      "group": row["key"] in data["groups"][p["group"]]["can"], "can": row["key"] in can}
                     for row in permissions()]}


def read_own(form: Mapping[str, str]) -> dict[str, bool]:
    """The permissions set only for this person; anything else is as the group."""
    return {k: form[f"can-{k}"] == YES for k in PERMISSIONS if form.get(f"can-{k}") in (YES, NO)}
