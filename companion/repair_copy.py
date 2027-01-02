"""The Easy to follow copy of a recipe whose bad import is repaired (``repair.py``): the same repair for the copy, by rules, without AI.

A repair only moves words, so the steps of the copy still fit and stay. The copy gets the lost ingredient, the lines that were split, the substitute, the
title (with what stands behind it in the copy) and the description. It gets each of these only where it still says what the original said before the repair;
where a person changed it, that is only told (``hand``) and never written. The links from its steps go to the new lines too, and the pair learns which new
line is which (``refs`` of ``pair["sync"]``), so that later edits are still handed on.

What was repaired in the original before, without the copy, is read from the snapshots (``repairs``): so the copy can also follow later. The copy has
its own snapshot, and so its own undo. Its note {"copyOf": the original, "repairs": [names of the snapshots of the original]} says what it has already.
"""

from __future__ import annotations

import copy
import hashlib
import json
import uuid
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

from . import easy, easy_sync
from .bad_import import _places
from .config import Config
from .httpclient import NOT_FOUND, HttpError
from .log import get_logger
from .mealie import MealieClient
from .parse_feature import is_locked_for
from .repair import FIELDS, Plan, line_words, refuse_taken
from .store import WRITTEN, SnapshotStore, trimmed, utc_now
from .writer import REPAIR, WriteResult, apply_change, left_alone_by, marker_value, with_marker

log = get_logger("repair")
WORDS = ("note", "display", "originalText", "substitutions")  # what a repair changes in a line


@dataclass
class CopyPlan:
    recipe: dict  # the copy as it is
    new: dict
    fields: dict[str, Any]  # what is sent to Mealie. Empty: nothing to write
    hand: list[str]  # what a person can change there, in words
    why: str  # why Companion does not write any of it. "" when it may
    repairs: list[str]  # the snapshots of the original that it follows
    dry: bool
    link: dict[str, str] = field(default_factory=dict)  # a new line of the original: the one of the copy
    foods: list[dict] = field(default_factory=list)  # of the substitutes, for their names
    seen: str = ""


def _plain(text: Any) -> str:
    return " ".join(str(text or "").split())


def _live(store: SnapshotStore, recipe_id: str) -> list[tuple[Path, dict]]:
    """The repairs that are in the recipe now, oldest first."""
    return [(path, snap) for path, snap in store.history(recipe_id) if snap["feature"] == REPAIR and snap["status"] == WRITTEN and not trimmed(snap)]


def _before(store: SnapshotStore, original_id: str, there: dict) -> list[tuple[str, dict, dict]]:
    """(snapshot, the fields before, and after) of each repair of the original that the copy does not have yet."""
    has = {name for _, snap in _live(store, there["id"]) for name in snap.get("repairs") or ()}
    made = easy._stamp(there.get("createdAt"))  # a copy made after a repair was made of the repaired recipe
    return [(path.name, {k: snap["old"][k] for k in FIELDS if k in snap["old"]}, {k: snap["sent"][k] for k in FIELDS if k in snap["sent"]})
            for path, snap in _live(store, original_id) if path.name not in has and not (made and (at := easy._stamp(snap["takenAt"])) and at < made)]


# --- one repair, for the copy -------------------------------------------------------------------------


def _partners(old: list[dict], there: list[dict]) -> dict[int, int] | None:
    """Which line of the copy is which line of the original; None unless all of them are, and the copy has no other."""
    if len(old) != len(there):
        return None
    key = [easy._line_key(x) for x in there]
    free, out = list(range(len(there))), {}
    for n, line in enumerate(old):
        same = [k for k in free if key[k] == easy._line_key(line)]
        if same:
            out[n] = n if n in same else same[0]
            free.remove(out[n])
    for n in range(len(old)):
        if n not in out:  # read since, in one of the two
            if n not in free or not easy_sync._same_line(easy_sync.line_facts(old[n]), easy_sync.line_facts(there[n])):
                return None
            out[n] = n
            free.remove(n)
    return out


def _lines(old: list[dict], new: list[dict], target: dict, foods: list[dict], link: dict[str, str], hand: list[str], write: bool) -> None:
    there = target.get("recipeIngredient") or []
    was = {x.get("referenceId"): n for n, x in enumerate(old)}
    changed = {x["referenceId"]: x for x in new if x.get("referenceId") in was and any((x.get(k) or None) != (old[was[x["referenceId"]]].get(k) or None) for k in WORDS)}
    added = [x for x in new if x.get("referenceId") not in was]
    if not changed and not added:
        return
    ids = all(x.get("referenceId") for x in [*new, *there])
    if ids and (at := _partners(new, there)) and all(bool(x.get("substitutions")) == bool(there[at[n]].get("substitutions")) for n, x in enumerate(new)):
        link.update({x["referenceId"]: there[at[n]]["referenceId"] for n, x in enumerate(new) if x in added})  # it has all of it already, such as when only the original was undone
        return
    at = _partners(old, there) if write and ids and all(was) else None
    exact = at is not None and all(easy._line_key(there[at[was[ref]]]) == easy._line_key(old[was[ref]]) and not there[at[was[ref]]].get("substitutions") for ref in changed)
    if not exact:
        have = {_plain(x.get(k)).casefold() for x in there for k in ("note", "originalText", "display")}
        hand += [f"A new ingredient line: {line_words(x, foods)}" if x in added else f"The ingredient line “{line_words(old[was[x['referenceId']]], foods)}” becomes “{line_words(x, foods)}”"
                 for x in new if (x in added or x.get("referenceId") in changed) and (_plain(x.get("note")).casefold() not in have or x.get("substitutions"))]
        return
    lines, behind, groups = [copy.deepcopy(x) for x in there], None, {}
    for x in new:
        ref = x["referenceId"]
        if ref in was:
            behind = there[at[was[ref]]]["referenceId"]
            if ref in changed:
                line = next(y for y in lines if y["referenceId"] == behind)
                line.update({k: copy.deepcopy(x.get(k)) for k in WORDS if k in x})
                groups[behind] = (x, [behind])
            continue
        mine = {**copy.deepcopy(x), "referenceId": str(uuid.uuid4())}
        link[ref] = mine["referenceId"]
        lines.insert(next((n for n, y in enumerate(lines) if y["referenceId"] == behind), -1) + 1, mine)
        if behind in groups and groups[behind][0].get("originalText") == x.get("originalText"):  # split off from that line
            groups[behind][1].append(mine["referenceId"])
        if behind in groups:
            groups[mine["referenceId"]] = groups[behind]
        behind = mine["referenceId"]
    target["recipeIngredient"] = lines
    for first, (_, refs) in groups.items():
        if first == refs[0] and len(refs) > 1:
            _relink(target, lines, refs)


def _relink(target: dict, lines: list[dict], refs: list[str]) -> None:
    """The steps that had the line that was split: each new line where a step names it. A step that surely names none of them
    ("Scatter the garnishes over it.") keeps them all, and a line that no step names stays in all."""
    steps = target.get("recipeInstructions") or []
    here = [n for n, s in enumerate(steps) if any(x.get("referenceId") == refs[0] for x in s.get("ingredientReferences") or [])]
    if not here:
        return
    where = _places(tuple(steps[n].get("text") or "" for n in here), lines, refs)
    names_one = {k for r in refs for k in where.get(r) or ()}
    for k, n in enumerate(here):
        own = [{"referenceId": r} for r in refs if not where.get(r) or k in where[r] or k not in names_one]
        links = steps[n]["ingredientReferences"]
        spot = next(m for m, x in enumerate(links) if x.get("referenceId") == refs[0])
        steps[n]["ingredientReferences"] = [*links[:spot], *own, *links[spot + 1:]]


def _follow(old: dict, new: dict, target: dict, foods: list[dict], link: dict[str, str], hand: list[str], write: bool) -> None:
    """Put what a repair changed from ``old`` to ``new`` into ``target`` (the copy), or say it in ``hand``."""
    a, b, name = _plain(old.get("name")), _plain(new.get("name")), _plain(target.get("name"))
    if "name" in new and a != b and not (name == b or name.startswith(f"{b} ")):
        if write and name.startswith(f"{a} "):
            target["name"] = b + name[len(a):]
        else:
            hand.append(f"The title: the original is called “{b}” now")
    a, b, text = (r.get("description") or "" for r in (old, new, target))
    if "description" in new and a.strip() != b.strip() and text.strip() != b.strip():
        if write and text.strip() == a.strip():
            target["description"] = b
        else:
            more = b[len(a.rstrip()):].strip() if b.startswith(a.rstrip()) else b
            if _plain(more) not in _plain(text):
                hand.append(f"The description: {more}")
    if "recipeIngredient" in new:
        _lines(old.get("recipeIngredient") or [], new["recipeIngredient"] or [], target, foods, link, hand, write)


# --- the plan, and writing it ---------------------------------------------------------------------------


def plan(config: Config, client: MealieClient, recipe: dict, p: Plan | None = None) -> CopyPlan | None:
    """For the copy of ``recipe``: what was repaired before and ``p``, which is not written yet. None: there is no copy. Nothing is written."""
    pair = easy.EasyStore(config.data_dir).pair(recipe["id"])
    if not pair or pair.get("unfinished"):
        return None
    try:
        there = client.get_recipe(pair["copyId"])
    except HttpError as exc:
        if exc.kind == NOT_FOUND:  # deleted in Mealie
            return None
        raise
    if there["id"] != pair["copyId"]:
        return None
    before = _before(SnapshotStore(config.data_dir), recipe["id"], there)
    ids = {s.get("substituteFoodId") for _, _, new in before for x in new.get("recipeIngredient") or [] for s in x.get("substitutions") or []}
    return _plan(config, there, before, p, _why_not(config, client, there), [f for f in client.list_foods() if f["id"] in ids] if ids else [])


def _why_not(config: Config, client: MealieClient, there: dict) -> str:
    if tag := left_alone_by(there, config.leave_alone_tags):
        return f"it has the tag “{tag}”, so Companion leaves it alone"
    if is_locked_for(None, there) and is_locked_for(client.current_user(), there):
        return "its owner locked it in Mealie"
    return ""


def _plan(config: Config, there: dict, before: list[tuple[str, dict, dict]], p: Plan | None, why: str, foods: list[dict]) -> CopyPlan:
    target, link, hand, foods = copy.deepcopy(there), {}, [], [*foods, *(p.foods.values() if p else ())]
    for old, new in [(old, new) for _, old, new in before] + ([({k: p.recipe.get(k) for k in p.fields}, p.fields)] if p else []):
        _follow(old, new, target, foods, link, hand, not why)
    fields = {k: target[k] for k in FIELDS if target.get(k) != there.get(k)}
    out = CopyPlan(there, target, fields, list(dict.fromkeys(hand)), why, [name for name, _, _ in before],
                   config.dry_run or bool(p and p.dry) or any(FIELDS[k] in config.dry_parts for k in fields), link, foods=foods)
    places = {x["referenceId"]: n for n, x in enumerate(target.get("recipeIngredient") or []) if x.get("referenceId")}
    mark = [there["id"], there["updatedAt"], target.get("name"), target.get("description"), [[line_words(x, foods), x.get("title")] for x in target.get("recipeIngredient") or []],
            [[s.get("text"), [places.get(x.get("referenceId")) for x in s.get("ingredientReferences") or []]] for s in target.get("recipeInstructions") or []], out.hand, why, out.dry]
    out.seen = hashlib.sha256(json.dumps(mark, sort_keys=True).encode()).hexdigest()[:24]
    return out


def apply(config: Config, client: MealieClient, recipe_id: str, c: CopyPlan, p: Plan | None = None, written: WriteResult | None = None,
          *, now: Callable[[], datetime] = utc_now) -> WriteResult:
    """Write the plan of the copy, under the write lock. ``p`` and ``written``: the repair of the original that was written just now, whose new foods have
    their ids by now."""
    repairs = list(c.repairs)
    if p:
        before = [x for x in _before(SnapshotStore(config.data_dir), recipe_id, c.recipe) if x[0] in repairs]
        again = _plan(config, c.recipe, before, p, c.why, c.foods)
        c = CopyPlan(**{**vars(again), "seen": c.seen})
        if written and written.snapshot:
            repairs.append(written.snapshot.name)
    refuse_taken(client, c)  # type: ignore[arg-type]
    extras = with_marker(c.recipe.get("extras"), REPAIR, marker_value("as the original", now()))
    result = apply_change(client, SnapshotStore(config.data_dir), c.recipe, {**c.fields, "extras": extras}, feature=REPAIR, dry_run=c.dry,
                          note={"seen": c.seen, "copyOf": recipe_id, "repairs": repairs}, now=now)
    if not c.dry:
        _tell_pair(config, recipe_id, result.recipe, c.link)
        log.info("%r, the Easy to follow copy, was repaired as the original was (undo with: undo %s)", result.recipe.get("name"), result.recipe["slug"])
    return result


def _tell_pair(config: Config, recipe_id: str, there: dict, link: dict[str, str]) -> None:
    """It is written already: never a reason to fail."""
    try:
        store = easy.EasyStore(config.data_dir)
        with easy_sync._lock(config.data_dir):
            pair = store.pair(recipe_id)
            if pair and pair.get("copyId") == there["id"]:
                sync = pair.get("sync")
                store.set_pair(recipe_id, {**pair, "copySlug": there["slug"], **({"sync": {**sync, "refs": {**(sync.get("refs") or {}), **link}}} if sync else {})})
    except Exception:
        log.exception("Could not note the new lines of a repaired copy")


def still_repaired(data_dir: Path, recipe_id: str) -> tuple[str, str] | None:
    """After the undo of a repair: ("copy" or "original", its name) when the other one of the two is still repaired."""
    store, pairs = SnapshotStore(data_dir), easy.EasyStore(data_dir).pairs()
    other = (pairs.get(recipe_id) or {}).get("copyId")
    which = "copy" if other else "original"
    other = other or next((rid for rid, pair in pairs.items() if pair.get("copyId") == recipe_id), None)
    live = [snap for _, snap in _live(store, other) if which == "original" or snap.get("copyOf") == recipe_id] if other else []
    return (which, (live[-1]["sent"].get("name") or live[-1].get("name") or "")) if live else None
