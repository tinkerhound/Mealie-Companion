"""The page Same recipes: two recipes that are possibly the same. It only tells: nothing is changed in Mealie, so it also works in a dry run.

Only when a person presses the button, as a job: Mealie's list gives names and addresses, and each recipe is read once for its ingredients,
and again when it was changed (as on What's missing). ``same_recipes.py`` says which ones are alike.

``<data>/same-recipes.json``: the last look that was finished, and what was read of each recipe (also by one that was not):

    {"rule", "at", "count": recipes compared, "more": there were too many pairs, "unread": [names],
     "recipes": {id: {"name", "slug", "added", "site"}} of the pairs, "pairs": [{"a", "b", "level", "why", "copy"}],
     "read": {id: {"updatedAt", "copy", "foods": {ingredient: amount}}}}

``<data>/not-the-same-recipes.json``: {"pairs": {"id|id": when a person said so}}. A file of its own, so that it can be written during a look.

Easy to follow copies are left out, so one is never a pair with its original.
"""

from __future__ import annotations

import time
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

from .. import history, server
from ..config import Config
from ..easy import EasyStore
from ..httpclient import AUTH, NETWORK, NOT_FOUND, TIMEOUT, HttpError
from ..log import get_logger
from ..mealie import MealieClient
from ..same_recipes import LIKELY, MOST, WEAK, compare, foods, page_key, pair_key
from ..source_links import address, site_of
from ..state import iso
from ..store import Busy, Renames, file_lock, read_checked, write_json
from .jobs import Job
from .missing_page import GIVE_UP, LONGEST_REST, SHOWN_NAMES
from .waiting_page import CantDo

log = get_logger("web")
JOB = "same-recipes"
FILE = "same-recipes.json"
AWAY_FILE = "not-the-same-recipes.json"
RULE = 1  # one more when ``foods`` gives something else: then every recipe is read again
AWAY = "away"
NEEDED = ("id", "name", "slug", "orgURL", "createdAt", "updatedAt")  # of each recipe: thousands of whole ones take too much memory
KINDS = {LIKELY: "Likely", WEAK: "Less likely", AWAY: "Not the same"}


def _texts(x: dict, *keys: str) -> bool:
    return all(isinstance(x[k], str) for k in keys)


def _check(data: dict) -> None:
    for x in data["read"].values():
        if not _texts(x, "updatedAt") or not isinstance(x["copy"], bool) or not all(isinstance(v, str) for v in x["foods"].values()):
            raise ValueError("read")
    if "at" in data:
        if not _texts(data, "at") or not isinstance(data["count"], int) or not isinstance(data["more"], bool) or not all(isinstance(n, str) for n in data["unread"]):
            raise ValueError("at")
        if not all(_texts(x, "name", "slug", "added", "site") for x in data["recipes"].values()):
            raise ValueError("recipes")
        for x in data["pairs"]:
            if not _texts(x, "a", "b", "why") or x["level"] not in (LIKELY, WEAK) or not isinstance(x["copy"], bool) or not {x["a"], x["b"]} <= data["recipes"].keys():
                raise ValueError("pairs")


def load(data_dir: Path) -> dict:
    data = read_checked(Path(data_dir) / FILE, _check) or {"read": {}}
    return data if data.get("rule") == RULE else {**data, "rule": RULE, "read": {}}


def _check_away(data: dict) -> None:
    if not all(isinstance(at, str) for at in data["pairs"].values()):
        raise ValueError("pairs")


def away(data_dir: Path) -> dict[str, str]:
    return (read_checked(Path(data_dir) / AWAY_FILE, _check_away, strict=True) or {"pairs": {}})["pairs"]


def put_away(config: Config, pair: str, hide: bool, now: datetime) -> dict:
    """"Not the same", or list it again. Only for a pair that is in the last result. Raises CantDo."""
    if why := server.question(config.data_dir):
        raise CantDo(why)
    data = load(config.data_dir)
    x = next((x for x in data.get("pairs", []) if pair_key(x["a"], x["b"]) == pair), None)
    if x is None:
        raise CantDo("Nothing was done: the list is different now from what you saw. Please look again.")
    try:
        with file_lock(Path(config.data_dir) / AWAY_FILE, timeout=10):
            pairs = away(config.data_dir)
            if hide:
                pairs[pair] = iso(now)
            else:
                pairs.pop(pair, None)
            write_json(Path(config.data_dir) / AWAY_FILE, {"pairs": pairs})
    except Busy:
        raise CantDo("Companion was busy, so nothing was saved. Try again in a minute.") from None
    a, b = (data["recipes"][x[k]]["name"] for k in "ab")
    return {"text": f"{a} and {b} are not listed as the same any more." if hide else f"{a} and {b} are listed again.", "lines": [], "bad": False}


def look(config: Config, client: MealieClient, job: Job, now: Callable[[], datetime]) -> dict:
    """The job. When it does not get to the end, the last result stays, and what was read counts for the next time."""
    if why := server.confirm(config.data_dir, client):
        raise CantDo(why)
    fresh, store = server.fresh_mark(config.data_dir), EasyStore(config.data_dir)
    data = load(config.data_dir)
    read, unread, in_a_row = data["read"], [], 0

    def same() -> bool:
        return server.fresh_mark(config.data_dir) == fresh and not server.question(config.data_dir)

    try:
        easy = store.copy_ids()
        recipes = {r["id"]: {k: r.get(k) for k in NEEDED} for r in client.iter_recipes() if r["id"] not in easy}
        for rid in read.keys() - recipes.keys():
            del read[rid]
        todo = [r for rid, r in recipes.items() if (read.get(rid) or {}).get("updatedAt") != r["updatedAt"]]
        job.total = len(todo)
        for summary in todo:
            if job.about.get("stop"):
                return {"text": "Stopped, as you asked. What was read already is kept, so the next look is shorter.", "lines": [], "bad": False}
            rid, began = summary["id"], time.monotonic()
            read.pop(rid, None)
            try:
                recipe = client.get_recipe(rid)
                read[rid] = {"updatedAt": recipe["updatedAt"], "copy": store.is_copy(recipe), "foods": foods(recipe)}
                recipes[rid] = {**summary, **{k: recipe[k] for k in NEEDED if k in recipe}}  # newer than the list
                in_a_row = 0
            except HttpError as exc:
                if exc.kind == NOT_FOUND:  # deleted since the list was made
                    del recipes[rid]
                else:
                    in_a_row += 1
                    if exc.kind in (NETWORK, TIMEOUT, AUTH) or in_a_row >= GIVE_UP:
                        raise
                    unread.append(summary["name"] or summary["slug"])
            except Exception:  # an unexpected recipe: the others still count
                log.exception("Looking at the recipe %r failed", summary["name"])
                unread.append(summary["name"] or summary["slug"])
            job.done += 1
            time.sleep(min(time.monotonic() - began, LONGEST_REST))  # Mealie has at least half of its time for others
        easy = store.copy_ids()  # one can have been made meanwhile
        recipes = {rid: r for rid, r in recipes.items() if rid not in easy and not (read.get(rid) or {}).get("copy")}
        pairs, more = compare([{"id": rid, "name": r["name"] or "", "page": page_key(r), "foods": (read.get(rid) or {}).get("foods") or {}}
                               for rid, r in recipes.items()], away(config.data_dir))
        if not same():
            raise CantDo("Companion was connected to another Mealie in the meantime, so this look does not count.")
        shown = {rid: {"name": r["name"] or r["slug"], "slug": r["slug"], "added": str(r.get("createdAt") or ""), "site": site_of(address(r))}
                 for rid in {x[k] for x in pairs for k in "ab"} for r in [recipes[rid]]}
        data.update(at=iso(now()), count=len(recipes), more=more, unread=unread, recipes=shown,
                    pairs=sorted(pairs, key=lambda x: (not x["copy"], shown[x["a"]]["name"].casefold())))
        return {"text": ""}
    finally:
        if same():
            write_json(Path(config.data_dir) / FILE, data)


def build(config: Config, *, kind: str, shown: int, at: Callable[[str], str], link: Callable[[str], str]) -> dict[str, Any] | None:
    """The last result for the template; None if nobody looked yet. Mealie is not asked."""
    data = load(config.data_dir)
    if "at" not in data:
        return None
    hidden, renamed, when = away(config.data_dir), Renames(config.data_dir).all(), at(data["at"])
    rows: dict[str, list] = {k: [] for k in KINDS}
    for x in data["pairs"]:
        key = pair_key(x["a"], x["b"])
        rows[AWAY if key in hidden else x["level"]].append((key, x))

    def recipe(rid: str) -> dict:
        r = data["recipes"][rid]
        day = at(r["added"]).split(",")[0] if history.when(r["added"]) else ""
        return {"name": r["name"], "link": link(Renames.now_at(renamed, rid, r["slug"])),
                "about": ", ".join(t for t in (f"added {day[:1].lower()}{day[1:]}" if day else "", r["site"]) if t)}

    unread = data["unread"]
    return {"at": when[:1].lower() + when[1:], "count": data["count"], "likely": len(rows[LIKELY]), "most": MOST if data["more"] else 0,
            "filters": [{"kind": k, "word": word, "count": len(rows[k])} for k, word in KINDS.items()], "any": bool(data["pairs"]),
            "unread": len(unread), "unread_names": ", ".join(unread[:SHOWN_NAMES]) + (f" and {len(unread) - SHOWN_NAMES} more" if len(unread) > SHOWN_NAMES else ""),
            "rows": [{"key": key, "both": [recipe(x["a"]), recipe(x["b"])], "why": x["why"], "twin": x["copy"]} for key, x in rows[kind][:shown]],
            "left": max(0, len(rows[kind]) - shown)}
