"""The page Same recipes: two recipes that are possibly the same. It only tells: nothing is changed in Mealie, so it also works in a dry run.

Only when a person presses the button, as a job: Mealie's list gives names and addresses, and each recipe is read once for its ingredients,
and again when it was changed (as on What's missing), or when a food or unit in it was merged or renamed: Mealie may not count that as a
change of the recipe. ``same_recipes.py`` says which ones are alike.

``<data>/same-recipes.json``: the last look that was finished, and what was read of each recipe (also by one that was not):

    {"rule", "at", "count": recipes compared, "more": [the levels with too many pairs], "unread": [names],
     "recipes": {id: {"name", "slug", "added", "site"}} of the pairs, "pairs": [{"a", "b", "level", "why", "copy"}],
     "read": {id: {"updatedAt", "copy", "foods", "names", "notes", "mark", "joined": see ``ingredients``, "uses": {id of a food or unit: its name}}}}

``<data>/not-the-same-recipes.json``: {"pairs": {"id|id": when a person said so}}. A file of its own, so that it can be written during a look.

Easy to follow copies are left out, so one is never a pair with its original. So are archived recipes (ARCHIVE_TAG).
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
from ..same_recipes import LIKELY, MOST, WEAK, compare, ingredients, page_key, pair_key
from ..source_links import address, site_of
from ..state import iso
from ..store import Busy, Renames, file_lock, read_checked, whole, write_json
from ..writer import has_tag
from .jobs import Job
from .missing_page import GIVE_UP, LONGEST_REST, SHOWN_NAMES
from .waiting_page import CantDo

log = get_logger("web")
JOB = "same-recipes"
FILE = "same-recipes.json"
AWAY_FILE = "not-the-same-recipes.json"
RULE = 4  # one more when ``ingredients`` or the reasons are not the same any more: then the last result is dropped and every recipe is read again
AWAY = "away"
NEEDED = ("id", "name", "slug", "orgURL", "createdAt", "updatedAt")  # of each recipe: thousands of whole ones take too much memory
NO_FILES = "Companion can't read or write its data folder{}. The log says why."
KINDS = {LIKELY: "Likely", WEAK: "Less likely", AWAY: "Not the same"}


def _texts(x: dict, *keys: str) -> bool:
    return all(isinstance(x[k], str) for k in keys)


class _Stopped(Exception):
    """The person pressed Stop."""


def _odd(r: dict) -> bool:
    """What can't be compared, kept or linked to."""
    return not all(isinstance(r[k], str) for k in ("id", "name", "slug", "updatedAt")) or not r["id"] or not r["slug"] or not whole(r)


def _called(r: dict) -> str:
    return next((x for x in (r["name"], r["slug"]) if x and isinstance(x, str) and whole(x)), "a recipe without a name")


def _uses(recipe: dict) -> dict[str, str]:
    """The foods and units of its lines."""
    return {x["id"]: x["name"] for line in recipe.get("recipeIngredient") or [] for x in (line.get("food"), line.get("unit")) if x and x.get("id") and isinstance(x.get("name"), str)}


def _check(data: dict) -> None:
    if data.get("rule") != RULE:  # not used
        return
    for x in data["read"].values():
        if "joined" in x and (not _texts(x["joined"], "mark") or not all(isinstance(v, str) for k in ("foods", "names", "notes") for v in x["joined"][k].values())):
            raise ValueError("joined")
        if not _texts(x, "updatedAt", "mark") or not isinstance(x["copy"], bool) or not all(isinstance(v, str) for k in ("foods", "names", "notes", "uses") for v in x[k].values()):
            raise ValueError("read")
    if "at" in data:
        if not _texts(data, "at") or not isinstance(data["count"], int) or not all(isinstance(n, str) for k in ("more", "unread") for n in data[k]):
            raise ValueError("at")
        if not all(_texts(x, "name", "slug", "added", "site") for x in data["recipes"].values()):
            raise ValueError("recipes")
        for x in data["pairs"]:
            if not _texts(x, "a", "b", "why") or x["level"] not in (LIKELY, WEAK) or not isinstance(x["copy"], bool) or not {x["a"], x["b"]} <= data["recipes"].keys():
                raise ValueError("pairs")


def load(data_dir: Path) -> dict:
    """Raises OSError, as ``away``, when the file is there and can't be read."""
    data = read_checked(Path(data_dir) / FILE, _check, strict=True) or {}
    return data if data.get("rule") == RULE else {"rule": RULE, "read": {}}


def _check_away(data: dict) -> None:
    if not all(isinstance(at, str) for at in data["pairs"].values()):
        raise ValueError("pairs")


def away(data_dir: Path) -> dict[str, str]:
    return (read_checked(Path(data_dir) / AWAY_FILE, _check_away, strict=True) or {"pairs": {}})["pairs"]


def put_away(config: Config, pair: str, hide: bool, now: datetime) -> dict:
    """"Not the same", or list it again. Only for a pair that is in the last result. Raises CantDo."""
    if why := server.question(config.data_dir):
        raise CantDo(why)
    try:
        return _put_away(config, pair, hide, now)
    except Busy:
        raise CantDo("Companion was busy, so nothing was saved. Try again in a minute.") from None
    except OSError as exc:
        log.error("Not the same: nothing was saved: %s", exc)
        raise CantDo(NO_FILES.format(", so nothing was saved")) from None


def _put_away(config: Config, pair: str, hide: bool, now: datetime) -> dict:
    data = load(config.data_dir)
    x = next((x for x in data.get("pairs", []) if pair_key(x["a"], x["b"]) == pair), None)
    if x is None:
        raise CantDo("Nothing was done: the list is different now from what you saw. Please look again.")
    with file_lock(Path(config.data_dir) / AWAY_FILE, timeout=10):
        pairs = away(config.data_dir)
        if hide:
            pairs[pair] = iso(now)
        else:
            pairs.pop(pair, None)
        write_json(Path(config.data_dir) / AWAY_FILE, {"pairs": pairs})
    a, b = (data["recipes"][x[k]]["name"] for k in "ab")
    return {"text": f"{a} and {b} are not listed as the same any more." if hide else f"{a} and {b} are listed again.", "lines": [], "bad": False}


def look(config: Config, client: MealieClient, job: Job, now: Callable[[], datetime]) -> dict:
    """The job. When it does not get to the end, the last result stays, and what was read counts for the next time."""
    try:
        return _look(config, client, job, now)
    except _Stopped:
        return {"text": "Stopped, as you asked. What was read already is kept, so the next look is shorter.", "lines": [], "bad": False}
    except OSError as exc:
        log.error("Same recipes: %s", exc)
        raise CantDo(NO_FILES.format("")) from None


def _look(config: Config, client: MealieClient, job: Job, now: Callable[[], datetime]) -> dict:
    if why := server.confirm(config.data_dir, client):
        raise CantDo(why)
    fresh, store = server.fresh_mark(config.data_dir), EasyStore(config.data_dir)
    data = load(config.data_dir)
    read, unread, in_a_row = data["read"], [], 0

    def same() -> bool:
        return server.fresh_mark(config.data_dir) == fresh and not server.question(config.data_dir)

    def stop() -> None:
        if job.about.get("stop"):
            raise _Stopped

    try:
        easy, recipes = store.copy_ids(), {}
        for r in ({k: r.get(k) for k in NEEDED} for r in client.iter_recipes() if not has_tag(r, config.archive_tag)):
            if _odd(r):
                unread.append(_called(r))
            elif r["id"] not in easy:
                recipes[r["id"]] = r
        for rid in read.keys() - recipes.keys():
            del read[rid]
        names = {i["id"]: i["name"] for i in (*client.list_foods(), *client.list_units())}
        todo = [r for rid, r in recipes.items() if (read.get(rid) or {}).get("updatedAt") != r["updatedAt"] or any(names.get(i) != name for i, name in read[rid]["uses"].items())]
        job.total = len(todo)
        for summary in todo:
            stop()
            rid, began = summary["id"], time.monotonic()
            read.pop(rid, None)
            try:
                recipe = client.get_recipe(rid)
                newer = {**summary, **{k: recipe[k] for k in NEEDED if k in recipe}, "id": rid}
                if _odd(newer):
                    raise ValueError("an odd name or address")
                read[rid] = {"updatedAt": recipe["updatedAt"], "copy": store.is_copy(recipe), **ingredients(recipe), "uses": _uses(recipe)}
                recipes[rid] = newer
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
        pairs, more = compare([{**(read.get(rid) or ingredients({})), "id": rid, "name": r["name"], "page": page_key(r)} for rid, r in recipes.items()],
                              away(config.data_dir), stop)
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


def drop(config: Config, recipe_id: str) -> None:
    """It was archived: its pairs go off the list, without looking at everything again."""
    data = load(config.data_dir)
    if any(recipe_id in (x["a"], x["b"]) for x in data.get("pairs", [])):
        write_json(Path(config.data_dir) / FILE, {**data, "pairs": [x for x in data["pairs"] if recipe_id not in (x["a"], x["b"])]})


def build(config: Config, *, kind: str, shown: int, at: Callable[[str], str], link: Callable[[str], str]) -> dict[str, Any] | None:
    """The last result for the template; None if nobody looked yet. Mealie is not asked. Raises CantDo."""
    try:
        data, hidden = load(config.data_dir), away(config.data_dir)
    except OSError as exc:
        log.error("Same recipes: %s", exc)
        raise CantDo(NO_FILES.format(", so this list can't be shown")) from None
    if "at" not in data:
        return None
    renamed, when = Renames(config.data_dir).all(), at(data["at"])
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
    return {"at": when[:1].lower() + when[1:], "count": data["count"], "likely": len(rows[LIKELY]), "over": LIKELY in data["more"], "most": MOST if data["more"] else 0,
            "filters": [{"kind": k, "word": word, "count": len(rows[k])} for k, word in KINDS.items()], "any": bool(data["pairs"]),
            "unread": len(unread), "unread_names": ", ".join(unread[:SHOWN_NAMES]) + (f" and {len(unread) - SHOWN_NAMES} more" if len(unread) > SHOWN_NAMES else ""),
            "rows": [{"key": key, "both": [recipe(x["a"]), recipe(x["b"])], "why": x["why"], "twin": x["copy"]} for key, x in rows[kind][:shown]],
            "left": max(0, len(rows[kind]) - shown)}
