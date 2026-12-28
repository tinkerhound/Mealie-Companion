"""The What's missing page: recipes in Mealie without servings, a photo or a category, or with ingredient lines that are only text.

It shows them, with a link to Mealie, and never asks the AI. Looking writes nothing, so it also works in a dry run and while writes
are stopped. Two things can be done here: when a recipe without servings, or without a prep or cook time, says it in its own words, a person can
fill it in (``fill``; in a dry run that takes "Do this one for real", with a question first: ``question``), and the photo that a recipe's own page has can be looked up (``photo_page.py``). Mealie is only read when a person asks. Mealie's list says everything but the ingredients; for
those each recipe is read once, and again when it was changed.

``<data>/whats-missing.json``: the last look that was finished, and what was read of each recipe (also by one that was not):

    {"rule", "at", "count": recipes looked at, "found": [{"id", "name", "slug", "no": [kinds], "lines", "says": [number, words]?, "times": {field: [time, words]}?, "author"?}], "unread": [names],
     "read": {id: {"updatedAt", "no": [kinds], "lines", "copy", "says", "times"?, "author"?}}}

Easy to follow copies are left out: their original is there already. Recipes with the leave-alone tag, or left as they are, do count:
that is about what Companion changes, and here a person does it. Archived recipes (ARCHIVE_TAG) do not: nobody wants to work on those.
"""

from __future__ import annotations

import hashlib
import json
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

from .. import author, own_times, server, servings
from ..config import Config
from ..easy import EasyStore
from ..httpclient import AUTH, NETWORK, NOT_FOUND, TIMEOUT, HttpError
from ..lines import select_lines
from ..log import get_logger
from ..mealie import MealieClient
from ..state import iso
from ..store import Renames, SnapshotStore, read_checked, write_json
from ..writer import LeftAlone, has_photo, has_tag, left_alone_by
from .author_page import _refuse_locked
from .jobs import Job
from .preview_page import DIFFERENT, STILL_ON, may_ask, writing
from .waiting_page import CantDo, _changing

log = get_logger("web")
JOB = "missing"
FILE = "whats-missing.json"
RULE = 3  # one more when something else counts as missing: then every recipe is read again
LINES = "lines"
TIMES = "times"  # only when the recipe says one itself: many have no cook time because nothing is cooked
KINDS = {"servings": "No servings", "photo": "No photo", "category": "No category", LINES: "Lines that are only text", TIMES: "Times to fill in"}
GIVE_UP = 5  # so many recipes in a row that Mealie can't give: then it is not about the recipe
LONGEST_REST = 1.0
SHOWN_NAMES = 10


def _says(x: Any) -> bool:
    return x is None or isinstance(x, list) and len(x) == 2 and isinstance(x[0], int) and isinstance(x[1], str)


def _times(x: Any) -> bool:
    return isinstance(x, dict) and x.keys() <= own_times.FIELDS.keys() and all(isinstance(v, list) and len(v) == 2 and all(isinstance(t, str) for t in v) for v in x.values())


def _check(data: dict) -> None:
    if not all(isinstance(x.get("author", ""), str) for x in [*data["read"].values(), *data.get("found", [])]):
        raise ValueError("author")
    if not isinstance(data["read"], dict) or not all(isinstance(x["no"], list) and isinstance(x["lines"], int) and _says(x.get("says")) and _times(x.get("times", {})) for x in data["read"].values()):
        raise ValueError("read")
    if "at" in data:
        if not isinstance(data["at"], str) or not isinstance(data["count"], int) or not all(isinstance(n, str) for n in data["unread"]):
            raise ValueError("at")
        for x in data["found"]:
            if not all(isinstance(x[k], str) for k in ("id", "name", "slug")) or not isinstance(x["lines"], int) or not set(x["no"]) <= set(KINDS) or not _says(x.get("says")) or not _times(x.get("times", {})):
                raise ValueError("found")


def load(data_dir: Path) -> dict:
    data = read_checked(Path(data_dir) / FILE, _check) or {"read": {}}
    return data if data.get("rule") == RULE else {**data, "rule": RULE, "read": {}}


def lacks(data: dict) -> dict[str, bool]:
    """What this recipe, or its line in Mealie's list, is without. Says nothing about a field that is not there."""
    out = {}
    if "recipeServings" in data and "recipeYieldQuantity" in data:  # "12 cookies" is as good: Mealie can scale it
        out["servings"] = not data["recipeServings"] and not data["recipeYieldQuantity"]
    if "image" in data:
        out["photo"] = not has_photo(data)
    if "recipeCategory" in data:
        out["category"] = not data["recipeCategory"]
    return out


def look(config: Config, client: MealieClient, job: Job, now: Callable[[], datetime]) -> dict:
    """The job. When it does not get to the end, the last result stays, and what was read counts for the next time."""
    if why := server.confirm(config.data_dir, client):
        raise CantDo(why)
    fresh, copies = server.fresh_mark(config.data_dir), EasyStore(config.data_dir)
    data = load(config.data_dir)
    read, unread, in_a_row = data["read"], [], 0

    def same() -> bool:
        return server.fresh_mark(config.data_dir) == fresh and not server.question(config.data_dir)

    try:
        easy = copies.copy_ids()
        recipes = {r["id"]: r for r in client.iter_recipes() if r["id"] not in easy and not has_tag(r, config.archive_tag)}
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
                read[rid] = {"updatedAt": recipe["updatedAt"], "no": [k for k, no in {**lacks(summary), **lacks(recipe)}.items() if no],
                             "lines": len(select_lines(recipe["recipeIngredient"])[0]), "copy": copies.is_copy(recipe),
                             "says": list(servings.stated(recipe) or ()) or None, "times": own_times.to_fill(recipe), "author": author.names(author.kept(recipe))}
                recipes[rid] = recipe  # newer than the list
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
        found = []
        for rid, r in recipes.items():
            known = read.get(rid) or {"no": [], "lines": 0}
            if known.get("copy"):
                continue
            no = {**dict.fromkeys(known["no"], True), **lacks(r)}
            item = {"id": rid, "name": r["name"] or r["slug"], "slug": r["slug"], "no": [k for k in KINDS if no.get(k)], "lines": known["lines"],
                    "says": known.get("says") if no.get("servings") else None, "times": known.get("times") or {}, "author": known.get("author") or ""}
            if item["no"] or item["lines"] or item["times"]:
                found.append(item)
        if not same():
            raise CantDo("Companion was connected to another Mealie in the meantime, so this look does not count.")
        data.update(at=iso(now()), found=sorted(found, key=lambda x: x["name"].casefold()), unread=unread,
                    count=sum(not (read.get(rid) or {}).get("copy") for rid in recipes))
        return {"text": ""}
    finally:
        if same():
            write_json(Path(config.data_dir) / FILE, data)


def _offers(item: dict) -> list[dict[str, str]]:
    """What can be filled in for this recipe: the field, the value, the recipe's words, and what the recipe then gets."""
    says = {**({"servings": item["says"]} if item.get("says") else {}), **{k: item["times"][k] for k in own_times.FIELDS if k in (item.get("times") or {})}}
    return [{"field": field, "value": str(value), "words": words, "gets": _gets(field, value)} for field, (value, words) in says.items()]


def _gets(field: str, value: int | str) -> str:
    return f"{value} serving{'' if value == 1 else 's'}" if field == "servings" else f"{own_times.FIELDS[field]} {value}"


def _to_fill(config: Config, client: MealieClient, recipe_id: str, field: str, value: str) -> tuple[dict, tuple[int | str, str]]:
    """(the recipe as it is now, what it says), when that is still the value the page showed. Raises CantDo or HttpError."""
    item = next((x for x in load(config.data_dir).get("found", []) if x["id"] == recipe_id), {})
    if not any((o["field"], o["value"]) == (field, value) for o in _offers(item)):
        raise CantDo(DIFFERENT)
    try:
        recipe = client.get_recipe(recipe_id)
    except HttpError as exc:
        if exc.kind == NOT_FOUND:
            raise CantDo("Nothing was changed: that recipe is not in Mealie any more.") from None
        raise
    if not (servings.missing(recipe) if field == "servings" else own_times.missing(recipe, field)):
        filled(config, recipe_id, field)
        raise CantDo(f"Nothing was changed: {recipe['name']} has {'servings' if field == 'servings' else 'a ' + own_times.FIELDS[field]} by now.")
    says = servings.stated(recipe) if field == "servings" else own_times.stated(recipe, field)
    if not says or str(says[0]) != value:
        raise CantDo(f"Nothing was changed: {recipe['name']} was edited in Mealie and does not say this any more. Please look again.")
    return recipe, says


def _left_alone(recipe: dict) -> CantDo:
    return CantDo(f"Nothing was changed: {recipe['name']} has the tag that tells Companion to leave it alone. You can fill it in in Mealie.")


def _mark(recipe: dict, field: str, says: tuple[int | str, str]) -> str:
    """Stands for what the question showed: the field, its value, and this version of the recipe."""
    return hashlib.sha256(json.dumps([recipe["id"], recipe["updatedAt"], field, *says]).encode()).hexdigest()[:16]


def question(config: Config, client: MealieClient, recipe_id: str, field: str, value: str) -> dict[str, Any]:
    """The card for "Do this one for real?" in a dry run. Raises CantDo or HttpError."""
    may_ask(config, client)
    recipe, says = _to_fill(config, client, recipe_id, field, value)
    if left_alone_by(recipe, config.leave_alone_tags):
        raise _left_alone(recipe)
    _refuse_locked(client, recipe)
    return {"id": recipe["id"], "name": recipe["name"] or recipe["slug"], "field": field, "number": str(says[0]), "gets": _gets(field, says[0]), "words": says[1],
            "seen": _mark(recipe, field, says)}


def fill(config: Config, client: MealieClient, recipe_id: str, field: str, value: str, seen: str = "", *, real: bool = False) -> dict:
    """Give the recipe the servings or the time it says itself: {"text", "lines", "bad"}. ``real``: someone said yes to ``question``,
    which gave ``seen``. Raises CantDo or HttpError."""
    dry, config = config.dry_run, writing(config, real)
    if why := server.confirm(config.data_dir, client):
        raise CantDo(why)
    with _changing(config):
        recipe, says = _to_fill(config, client, recipe_id, field, value)
        if real and _mark(recipe, field, says) != seen:
            raise CantDo(DIFFERENT)
        try:
            if field == "servings":
                servings.apply(client, SnapshotStore(config.data_dir), recipe, says[0])
            else:
                own_times.apply(client, SnapshotStore(config.data_dir), recipe, field, says[0])
        except LeftAlone:
            raise _left_alone(recipe) from None
        filled(config, recipe_id, field)
    return {"text": f"{recipe['name']} has {_gets(field, says[0])} now. Undo is on the History page.", "lines": [STILL_ON] if dry else [], "bad": False}


def filled(config: Config, recipe_id: str, kind: str) -> None:
    """Off the list, without looking at everything again."""
    data = load(config.data_dir)
    for x in data.get("found", []):
        if x["id"] == recipe_id:
            x["no"], x["says"] = [k for k in x["no"] if k != kind], None if kind == "servings" else x.get("says")
            x["times"] = {k: v for k, v in x.get("times", {}).items() if k != kind}
    data["found"] = [x for x in data.get("found", []) if x["no"] or x["lines"] or x.get("times")]
    write_json(Path(config.data_dir) / FILE, data)


def drop(config: Config, recipe_id: str) -> None:
    """It was archived: off the list, without looking at everything again."""
    data = load(config.data_dir)
    if any(x["id"] == recipe_id for x in data.get("found", [])):
        write_json(Path(config.data_dir) / FILE, {**data, "found": [x for x in data["found"] if x["id"] != recipe_id]})


def in_words(item: dict) -> str:
    """"No servings, no photo, 3 lines are only text"."""
    n = item["lines"]
    words = ", ".join([KINDS[k].lower() for k in item["no"]] + [f"no {own_times.FIELDS[k]}" for k in own_times.FIELDS if k in (item.get("times") or {})] + ([f"{n} line{' is' if n == 1 else 's are'} only text"] if n else []))
    return words[:1].upper() + words[1:]


def build(config: Config, *, kind: str, shown: int, at: Callable[[str], str], link: Callable[[str], str]) -> dict[str, Any] | None:
    """The last result for the template; None if nobody looked yet. Mealie is not asked."""
    data = load(config.data_dir)
    if "at" not in data:
        return None
    kinds = {x["id"]: {*x["no"], *([LINES] if x["lines"] else []), *([TIMES] if x.get("times") else [])} for x in data["found"]}
    wanted = [x for x in data["found"] if not kind or kind in kinds[x["id"]]]
    renamed, unread, when = Renames(config.data_dir).all(), data["unread"], at(data["at"])
    return {"at": when[:1].lower() + when[1:], "count": data["count"], "total": len(data["found"]), "left": max(0, len(wanted) - shown),
            "filters": [{"kind": "", "word": "All", "count": len(data["found"])},
                        *({"kind": k, "word": word, "count": sum(k in x for x in kinds.values())} for k, word in KINDS.items())],
            "unread": len(unread), "unread_names": ", ".join(unread[:SHOWN_NAMES]) + (f" and {len(unread) - SHOWN_NAMES} more" if len(unread) > SHOWN_NAMES else ""),
            "rows": [{"name": x["name"], "link": link(Renames.now_at(renamed, x["id"], x["slug"])), "what": in_words(x),
                      "id": x["id"], "offers": _offers(x), "author": x.get("author") or "", "photo": "photo" in x["no"]} for x in wanted[:shown]]}
