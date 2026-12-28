"""Foods and units that may be the same, and merging two of them. **A merge can't be undone**: Mealie puts the second in every
recipe that uses the first, and deletes the first.

So Companion only does it for a person who said yes to a question about one pair, and never by itself:

    look (reads every recipe)  ->  question  ->  read everything again, still what the page showed?  ->  copies of the recipes on disk
        ->  the kept one gets the other names as aliases  ->  once more: did anything change?  ->  Mealie merges  ->  read everything again and compare

Mealie has no "only if nobody changed it", so some moments stay open. Someone who changes the kept one between the last look at it and the save
of its names loses that change (``_add_aliases``). A recipe that starts to use the first one between the last look at the recipes and the merge
is merged too, without a copy: it is counted and named afterwards (``_others_wrong``). And the first one may be renamed between the very last
answer and the merge: it is merged under its new name, and nobody can see that afterwards.

An answer that was lost, or a restart in between, is never a reason to ask Mealie again: Companion looks at what is there. As long as
one merge is not cleared up, or came out other than it should, there are no others (``open_record``), until a person has looked.

Files in the data folder:
    same-foods.json     the last look: {"rule", "at", "count", "unread", "items": {kind: [...]}, "uses": {id: [recipes]}, "elsewhere", "taken", "pairs"}
    not-the-same.json   {"pairs": [{"kind", "a", "b", "names"}]}, what a person said is not the same
                        Damaged: it stays where it is, and nothing is merged until a person has looked (``start_hidden_over``)
    merges/<time>-<kind>/merge.json    what was asked and what came of it ("status"). While that is not known also "compare": how all other
                                       recipes, foods and units were (``_compare``), so that they can be compared after a restart too
    merges/<time>-<kind>/before.json   every recipe that used the first one, whole, as it was
"""

from __future__ import annotations

import copy
import hashlib
import json
import re
import time
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Callable, Iterable

from . import actor, mealie_backup, server
from .as_is import content
from .config import Config
from .history import MERGED, note_change, when
from .httpclient import AUTH, NETWORK, NOT_FOUND, TIMEOUT, HttpError
from .log import get_logger
from .mealie import LeaveAlone, MealieClient
from .people import SEE
from .same_names import FOOD, KINDS, UNIT, aliases, pairs, size, sizes_differ, tidy, why_pair
from .state import iso, write_lock, writes_stopped
from .store import Busy, SnapshotStore, check_rows, file_lock, read_checked, read_json, write_json
from .writer import STABLE_FIELDS, _bare_name, _compare_ingredients, _compare_steps, _follow_own_write, left_alone_by

log = get_logger("merge")
wait = time.sleep  # tests replace this

LOOK_FILE, HIDDEN_FILE, FOLDER = "same-foods.json", "not-the-same.json", "merges"
RULE = 2  # one more when the rules for names change: then the last look does not count any more
LOCK_WAIT = 30
GIVE_UP = 5
LOOK_AGAIN = (2, 5, 10, 20)  # seconds, after an answer that did not come: Mealie may still be at it
STILL_AT_IT = timedelta(minutes=10)  # so long after it was asked, a merge that is not there may still come
SAVING, ASKED, DONE, NOTHING, PROBLEM, LOOKED = "saving", "asked", "done", "nothing", "problem", "looked"
OPEN = (SAVING, ASKED, PROBLEM)
WORD = {FOOD: "food", UNIT: "unit"}
CHANGED = "Nothing was merged: something is different now from what you saw. Please look again."
NO_BACKUP = "Nothing was merged: there is no backup of Mealie from the last 24 hours that Companion saw open. Make one first."
HIDDEN_DAMAGED = ("Nothing was merged or changed: Companion can't read its list of pairs that are not the same (not-the-same.json), so it does not know which ones "
                  "you took off. Someone has to look at that first, on the page Foods that may be the same.")
LAST_LOOKS = 5
_ID = re.compile(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}", re.I)


class MergeRefused(Exception):
    """Nothing was merged; the message is for the person."""


def quoted(item: dict) -> str:
    return f"“{tidy(item.get('name')) or '?'}”"


def _recipes(n: int) -> str:
    return f"{n} recipe{'' if n == 1 else 's'}"


# --- the last look ------------------------------------------------------------------------------------


def _check_look(data: dict) -> None:
    if data.get("rule") != RULE:
        return
    if not isinstance(data["at"], str) or not isinstance(data["count"], int) or not all(isinstance(n, str) for n in data["unread"]):
        raise ValueError("at")
    for kind in KINDS:
        check_rows(data["items"][kind])
        if not all(isinstance(i["id"], str) and isinstance(i["name"], str) for i in data["items"][kind]):
            raise ValueError("items")
    ids = {i["id"] for kind in KINDS for i in data["items"][kind]}
    for rows in data["uses"].values():
        check_rows(rows)
        if not all(isinstance(r[k], str) for r in rows for k in ("id", "name", "slug", "content")):
            raise ValueError("uses")
    check_rows(data["pairs"])
    if not all(p["kind"] in KINDS and {p["a"], p["b"]} <= ids and isinstance(p["why"], str) for p in data["pairs"]):
        raise ValueError("pairs")
    if not all(isinstance(data["taken"][kind], dict) for kind in KINDS) or not isinstance(data["elsewhere"], dict):
        raise ValueError("taken")


def load(data_dir: Path) -> dict | None:
    """The last look that was finished; None when nobody looked yet."""
    data = read_checked(Path(data_dir) / LOOK_FILE, _check_look)
    return data if data and data.get("rule") == RULE else None


def _uses(recipe: dict) -> set[str]:
    return {str(line[k]["id"]) for line in recipe.get("recipeIngredient") or [] for k in KINDS if (line.get(k) or {}).get("id")}


def _elsewhere(recipe: dict) -> set[str]:
    """Ids in the lines at any other place, such as a substitution: nobody knows what a merge does to those."""
    rest = [{k: v for k, v in line.items() if k not in (*KINDS, "referencedRecipe", "referenceId")} for line in recipe.get("recipeIngredient") or []]
    return set(_ID.findall(json.dumps(rest)))


def _use(recipe: dict, tags: LeaveAlone) -> dict:
    return {"content": content(recipe), "id": recipe["id"], "name": recipe.get("name") or recipe["slug"], "slug": recipe["slug"],
            "locked": bool((recipe.get("settings") or {}).get("locked")), "alone": bool(left_alone_by(recipe, tags))}


def _by_name(rows: Iterable[dict]) -> list[dict]:
    return sorted(rows, key=lambda r: (r["name"].casefold(), r["id"]))


def _taken(items: list[dict]) -> dict[str, list[str]]:
    """Every way to write a food (or a unit) -> the ones that have it."""
    out: dict[str, list[str]] = {}
    for u in items:
        for name in {_bare_name(x) for x in (u.get("name"), u.get("pluralName"), u.get("abbreviation"), u.get("pluralAbbreviation"), *aliases(u)) if x}:
            out.setdefault(name, []).append(u["id"])
    return out


def look(config: Config, client: MealieClient, job: Any, now: Callable[[], datetime]) -> dict:
    """The job: read all foods, units and recipes, and write down what may be the same. Changes nothing in Mealie."""
    if why := server.confirm(config.data_dir, client):
        raise MergeRefused(why)
    fresh = server.fresh_mark(config.data_dir)
    items = {FOOD: client.list_foods(), UNIT: client.list_units()}
    found = [{"kind": kind, "a": a["id"], "b": b["id"], "why": why} for kind in KINDS for a, b, why in pairs(kind, items[kind])]
    wanted = {p[k] for p in found for k in ("a", "b")}
    uses: dict[str, list[dict]] = {i: [] for i in wanted}
    elsewhere: dict[str, list[str]] = {}
    unread, in_a_row = [], 0
    recipes = {r["id"]: r for r in client.iter_recipes()}
    job.total = len(recipes) if found else 0
    for summary in recipes.values() if found else ():
        if job.about.get("stop"):
            return {"text": "Stopped, as you asked. What an earlier look found is still here.", "lines": [], "bad": False}
        began = time.monotonic()
        try:
            recipe = client.get_recipe(summary["id"])
            for i in _uses(recipe) & wanted:
                uses[i].append(_use(recipe, config.leave_alone_tags))
            for i in _elsewhere(recipe) & wanted:
                elsewhere.setdefault(i, []).append(recipe.get("name") or recipe["slug"])
            in_a_row = 0
        except HttpError as exc:
            if exc.kind != NOT_FOUND:  # else deleted since the list was made
                in_a_row += 1
                if exc.kind in (NETWORK, TIMEOUT, AUTH) or in_a_row >= GIVE_UP:
                    raise
                unread.append(summary["name"] or summary["slug"])
        job.done += 1
        time.sleep(min(time.monotonic() - began, 1.0))  # Mealie has at least half of its time for others
    if server.fresh_mark(config.data_dir) != fresh or server.question(config.data_dir):
        raise MergeRefused("Companion was connected to another Mealie in the meantime, so this look does not count.")
    write_json(Path(config.data_dir) / LOOK_FILE, {
        "rule": RULE, "at": iso(now()), "count": len(recipes), "unread": unread, "elsewhere": elsewhere, "pairs": found, "taken": {kind: _taken(items[kind]) for kind in KINDS},
        "items": {kind: [i for i in items[kind] if i["id"] in wanted] for kind in KINDS}, "uses": {i: _by_name(rows) for i, rows in uses.items()}})
    return {"text": ""}


# --- what a person said is not the same ------------------------------------------------------------------


def hidden(data_dir: Path) -> list[dict]:
    """Raises MergeRefused when the file can't be read: a pair that someone took off may not come back without a word."""
    path = Path(data_dir) / HIDDEN_FILE
    try:
        data = read_checked(path, _check_hidden, aside=False, strict=True)
    except OSError:
        raise MergeRefused(HIDDEN_DAMAGED) from None
    if data is None and path.exists():
        raise MergeRefused(HIDDEN_DAMAGED)
    return data["pairs"] if data else []


def _check_hidden(data: dict) -> None:
    check_rows(data["pairs"])
    if not all(isinstance(x, str) for p in data["pairs"] for x in (p["kind"], p["a"], p["b"], *p["names"])) or not all(len(p["names"]) == 2 for p in data["pairs"]):
        raise ValueError("pairs")


def hidden_damaged(data_dir: Path) -> bool:
    try:
        hidden(data_dir)
    except MergeRefused:
        return True
    return False


def start_hidden_over(data_dir: Path) -> str:
    """A person knows that the list is damaged: it starts empty, and the damaged file is put aside."""
    path = Path(data_dir) / HIDDEN_FILE
    with file_lock(path):
        if not hidden_damaged(data_dir):
            return "There is nothing to look at any more."
        target, n = path.with_name(f"{path.name}.damaged"), 1
        while target.exists():
            n += 1
            target = path.with_name(f"{path.name}.{n}.damaged")
        path.replace(target)
        write_json(path, {"pairs": []})
    _history(data_dir, "The list of pairs that are not the same could not be read, so it started empty again", [f"The old file is {target.name} in Companion's data folder."])
    return "The list starts empty. Pairs that you took off before can be shown again, so look well before you merge one."


def _is(pair: dict, a: str, b: str) -> bool:
    return {pair["a"], pair["b"]} == {a, b}


def _change_hidden(data_dir: Path, change: Callable[[list[dict]], list[dict]]) -> None:
    path = Path(data_dir) / HIDDEN_FILE
    with file_lock(path):
        write_json(path, {"pairs": change(hidden(data_dir))})


def _find(data_dir: Path, kind: str, a: str, b: str) -> tuple[dict, dict, dict]:
    """(the last look, both items). Raises MergeRefused when this pair is not in it."""
    data = load(data_dir)
    if data is None or kind not in KINDS or not any(p["kind"] == kind and _is(p, a, b) for p in data["pairs"]):
        raise MergeRefused(CHANGED)
    known = {i["id"]: i for i in data["items"][kind]}
    return data, known[a], known[b]


def hide(data_dir: Path, kind: str, a: str, b: str) -> str:
    _, one, two = _find(data_dir, kind, a, b)
    _change_hidden(data_dir, lambda rows: [p for p in rows if not _is(p, a, b)] + [{"kind": kind, "a": a, "b": b, "names": [one["name"], two["name"]]}])
    return f"{quoted(one)} and {quoted(two)} are not shown together any more. Nothing changed in Mealie."


def show_again(data_dir: Path, a: str, b: str) -> str:
    _change_hidden(data_dir, lambda rows: [p for p in rows if not _is(p, a, b)])
    return "This pair is shown again."


# --- groups, and which one is kept -------------------------------------------------------------------------


def groups(data_dir: Path, data: dict) -> list[dict]:
    """[{"kind", "items": [the one to keep first], "rows": [{"from", "to", "why"}]}]. Only pairs that match directly get a row, so a
    chain (A like B, B like C) never offers A and C."""
    gone = hidden(data_dir)
    out = []
    for kind in KINDS:
        links: dict[str, dict[str, str]] = {}
        for p in data["pairs"]:
            if p["kind"] == kind and not any(_is(h, p["a"], p["b"]) for h in gone):
                links.setdefault(p["a"], {})[p["b"]] = links.setdefault(p["b"], {})[p["a"]] = p["why"]
        place = {i["id"]: n for n, i in enumerate(data["items"][kind])}
        known = {i["id"]: i for i in data["items"][kind]}

        def rank(i: str) -> tuple:  # used most, then with a label or aliases, then the oldest
            return (-len(data["uses"].get(i, [])), not (known[i].get("labelId") or aliases(known[i])), str(known[i].get("createdAt") or "9"), place[i])

        left = sorted(links, key=lambda i: place[i])
        while left:
            members, new = {left[0]}, [left[0]]
            while new:
                more = [i for i in links[new.pop()] if i not in members]
                members.update(more)
                new += more
            left = [i for i in left if i not in members]
            best, *others = sorted(members, key=rank)
            rows, seen = [], set()
            for i in others:
                to = best if best in links[i] else min(links[i], key=rank)
                if frozenset((i, to)) not in seen:
                    seen.add(frozenset((i, to)))
                    rows.append({"from": i, "to": to, "why": links[i][to]})
            out.append({"kind": kind, "items": [known[i] for i in (best, *others)], "rows": rows})
    return out


# --- the question ----------------------------------------------------------------------------------------------


def _stable(item: dict) -> dict:
    """What says that nobody changed this food or unit."""
    keys = ("id", "name", "pluralName", "description", "labelId", "abbreviation", "pluralAbbreviation", "useAbbreviation", "fraction", "standardQuantity",
            "standardUnit", "extras")
    return {**{k: item.get(k) or None for k in keys}, "householdsWithIngredientFood": sorted(map(str, item.get("householdsWithIngredientFood") or [])), "aliases": sorted(aliases(item))}


def new_aliases(kind: str, gone: dict, kept: dict, taken: dict[str, list[str]]) -> tuple[list[str], list[str]]:
    """(the names that the kept one gets as aliases, those it does not get because another one has them: T and t)."""
    names = [gone.get("name"), gone.get("pluralName"), *aliases(gone)]
    if kind == UNIT:
        names += [x for x in (gone.get("abbreviation"), gone.get("pluralAbbreviation")) if len(tidy(x)) > 1]
    known = {_bare_name(x) for x in (kept.get("name"), kept.get("pluralName"), *aliases(kept)) if x}
    add, left = [], []
    for name in map(tidy, names):
        if name and _bare_name(name) not in known:
            known.add(_bare_name(name))
            others = set(taken.get(_bare_name(name), [])) - {gone["id"], kept["id"]}
            (left if others else add).append(name)
    return add, left


def _mark(kind: str, gone: dict, kept: dict, uses: list[dict], kept_uses: list[dict], add: list[str]) -> str:
    """Stands for everything the question said."""
    rows = [sorted((r["id"], r["name"], r["locked"], r["content"]) for r in uses), sorted((r["id"], r["name"]) for r in kept_uses)]
    return hashlib.sha256(json.dumps([kind, _stable(gone), _stable(kept), rows, add], sort_keys=True).encode()).hexdigest()[:24]


def _in_words(value: tuple[float, str]) -> str:
    return f"{value[0]:g} {value[1]}"


def _short_lost(gone: dict, kept: dict, add: list[str]) -> list[str]:
    """Abbreviations of one letter are never made an alias: T and t are two units, and Mealie does not look at capitals."""
    there = {tidy(x) for x in (kept.get("name"), kept.get("pluralName"), kept.get("abbreviation"), kept.get("pluralAbbreviation"), *aliases(kept), *add)}
    return list(dict.fromkeys(x for x in map(tidy, (gone.get("abbreviation"), gone.get("pluralAbbreviation"))) if len(x) == 1 and x not in there))


def _notes(kind: str, gone: dict, kept: dict, both: int, uses: list[dict], add: list[str]) -> list[str]:
    """What a person should know before they say yes."""
    out = []
    if kind == UNIT and (short := _short_lost(gone, kept, add)):
        out.append(f"The abbreviation {' and '.join(f'“{x}”' for x in short)} of {quoted(gone)} goes away with it. It is not added as an alias, because one letter can mean "
                   "two things (T and t). Mealie may not know it any more in new recipes.")
    if kind == UNIT and size(gone) and not size(kept):
        out.append(f"{quoted(gone)} has a standard size in Mealie ({_in_words(size(gone))}) and {quoted(kept)} has none. That size is lost. "
                   "Keep the other one, or fill in the size in Mealie first.")
    elif kind == UNIT and size(kept) and not size(gone):
        out.append(f"{quoted(gone)} has no standard size in Mealie. Its recipes get the size of {quoted(kept)}: {_in_words(size(kept))}.")
    if both:
        out.append(f"{_recipes(both)} use{'s' if both == 1 else ''} both. The lines stay apart, with the same {WORD[kind]}.")
    lost = [words for k, words in (("labelId", "label"), ("description", "description")) if gone.get(k) and gone.get(k) != kept.get(k)]
    if lost:
        out.append(f"The {' and the '.join(lost)} of {quoted(gone)} {'go' if len(lost) > 1 else 'goes'} away with it.")
    if set(gone.get("householdsWithIngredientFood") or []) - set(kept.get("householdsWithIngredientFood") or []):
        out.append(f"{quoted(gone)} is marked as on hand in Mealie and {quoted(kept)} is not. That mark goes away.")
    locked = sum(r["locked"] for r in uses)
    if locked:
        out.append(f"{_recipes(locked)} {'is' if locked == 1 else 'are'} locked in Mealie. A merge changes {'it' if locked == 1 else 'them'} too.")
    return out


def _why_not(kind: str, gone: dict, kept: dict, uses: list[dict], elsewhere: list[str]) -> str:
    """Why this pair can't be merged at all; "" if it can."""
    if gone["id"] == kept["id"]:
        return CHANGED
    if kind == UNIT and sizes_differ(gone, kept):
        return f"Nothing was merged: {quoted(gone)} is {_in_words(size(gone))} and {quoted(kept)} is {_in_words(size(kept))}, so the amounts would be wrong."
    if alone := [r["name"] for r in uses if r["alone"]]:
        return f"Nothing was merged: {alone[0]} uses {quoted(gone)} and has the tag that tells Companion to leave it alone. A merge would change it."
    if elsewhere:
        return f"Nothing was merged: {elsewhere[0]} uses {quoted(gone)} as a substitute, and Companion can't tell what Mealie does with that."
    return ""


def question(data_dir: Path, kind: str, from_id: str, to_id: str) -> dict:
    """For "Merge A into B?". From the last look: Mealie is read again before anything is merged. Raises MergeRefused."""
    data, gone, kept = _find(data_dir, kind, from_id, to_id)
    if any(_is(p, from_id, to_id) for p in hidden(data_dir)):
        raise MergeRefused(CHANGED)
    uses, kept_uses = data["uses"].get(from_id, []), data["uses"].get(to_id, [])
    add, left = new_aliases(kind, gone, kept, data["taken"][kind])
    both = len({r["id"] for r in uses} & {r["id"] for r in kept_uses})
    return {"kind": kind, "word": WORD[kind], "from": from_id, "to": to_id, "gone": tidy(gone["name"]), "kept": tidy(kept["name"]), "recipes": uses, "add": add,
            "not_added": left, "notes": _notes(kind, gone, kept, both, uses, add), "why": next(p["why"] for p in data["pairs"] if _is(p, from_id, to_id)),
            "refused": _why_not(kind, gone, kept, uses, data["elsewhere"].get(from_id, [])), "seen": _mark(kind, gone, kept, uses, kept_uses, add)}


# --- what was asked before --------------------------------------------------------------------------------------


def _records(data_dir: Path) -> list[Path]:
    """Newest first. A folder without merge.json: it was cut off before Mealie was asked anything."""
    return sorted((Path(data_dir) / FOLDER).glob("*/merge.json"), reverse=True)


def open_record(data_dir: Path) -> tuple[Path, dict] | None:
    """A merge that is not cleared up: cut off, no answer yet, or not as it should be. A damaged file counts as one."""
    for path in _records(data_dir):
        try:
            record = read_json(path)
            if record["status"] not in OPEN:
                continue
            _ = [record["gone"]["name"], record["kept"]["name"], record["kind"], record["at"], [str(p) for p in record["problems"]]]
        except (OSError, ValueError, KeyError, TypeError):
            return path, {"status": PROBLEM, "damaged": True, "problems": ["Companion's own note about this merge is damaged."], "gone": {"name": "?"}, "kept": {"name": "?"}}
        return path, record
    return None


def may_be_gone(data_dir: Path, lines: list[dict]) -> bool:
    """Do these ingredient lines name a food or unit that Companion once asked Mealie to merge away? Only a reason to look in Mealie."""
    ids = None
    for path in _records(data_dir):
        try:
            gone = read_json(path)["gone"]["id"]
        except (OSError, ValueError, KeyError, TypeError):
            return True  # not known which one it was
        ids = ids if ids is not None else set(_ID.findall(json.dumps(lines)))
        if gone in ids:
            return True
    return False


def looked(data_dir: Path) -> str:
    """A person looked at the merge that went wrong: others may be done again."""
    found = open_record(data_dir)
    if found is None:
        return "There is nothing to look at any more."
    path, record = found
    if record["status"] != PROBLEM:
        raise MergeRefused("Companion has to look at what happened first.")
    write_json(path, {**record, "status": LOOKED, "lookedBy": actor.current().name})
    text = f"Someone looked at the merge of {quoted(record['gone'])} into {quoted(record['kept'])}, so others can be done again"
    _history(data_dir, text, [])
    return "Thank you. You can merge again."


def _history(data_dir: Path, title: str, lines: list[str]) -> None:
    note_change(data_dir, MERGED, lines or ["Nothing changed in Mealie by this."], need=SEE, title=title)


def _names(names: list[str], width: int = 260) -> list[str]:
    """As few lines as fit in the history."""
    out: list[str] = []
    for name in (n if len(n) <= 100 else n[:99] + "…" for n in names):
        if out and len(out[-1]) + len(name) + 2 <= width:
            out[-1] += f", {name}"
        else:
            out.append(name)
    return out


def _listed(first: str, names: list[str], then: str = "") -> list[str]:
    """One line if it fits in the history, else more: no name may fall off."""
    line = f"{first}: {', '.join(names)}." + (f" {then}" if then else "")
    return [line] if len(line) <= 290 else [f"{first}:", *_names(names), *([then] if then else [])]


# --- comparing ---------------------------------------------------------------------------------------------------


def _merged_lines(recipe: dict, kind: str, from_id: str, to_id: str) -> list[dict]:
    lines = copy.deepcopy(recipe.get("recipeIngredient") or [])
    for line in lines:
        if (line.get(kind) or {}).get("id") == from_id:
            line[kind] = {"id": to_id}
    return lines


def _instead(line: dict) -> list:
    return [(x.get("substituteFoodId") or (x.get("substituteFood") or {}).get("id"), x.get("quantity"), x.get("note") or "") for x in line.get("substitutions") or []]


def differences(before: dict, after: dict, change: tuple[str, str, str] | None = None) -> list[str]:
    """Everything that differs, in words. ``change``: (kind, from, to), the one thing that should."""
    lines = _merged_lines(before, *change) if change else before.get("recipeIngredient") or []
    out = _compare_ingredients(lines, after.get("recipeIngredient") or [])
    out += [f"ingredient {n}: substitutions differ" for n, (a, b) in enumerate(zip(lines, after.get("recipeIngredient") or []), 1)
            if _instead(a) != _instead(b)]
    out += _compare_steps(before.get("recipeInstructions") or [], after.get("recipeInstructions") or [])
    return out + [f"{k} differs" for k in _WHOLE if before.get(k) != after.get(k)]


_WHOLE = (*(k for k in STABLE_FIELDS if k not in ("recipeIngredient", "recipeInstructions")), "rating", "image")


def _sum(value: Any) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()[:24]


def _recipe_sum(recipe: dict) -> str:
    """Stands for everything that ``differences`` compares."""
    of, refs = lambda line, k: (line.get(k) or {}).get("id"), lambda step, k: sorted(str(x.get("referenceId")) for x in step.get(k) or [])  # noqa: E731
    return _sum([
        [[line.get("referenceId"), line.get("title") or "", line.get("note") or "", round(float(line.get("quantity") or 0), 3), of(line, "unit"), of(line, "food"),
          line.get("originalText") or "", of(line, "referencedRecipe"), _instead(line)] for line in recipe.get("recipeIngredient") or []],
        [[*(step.get(k) or None for k in ("text", "title", "summary", "durationSeconds")), refs(step, "ingredientReferences"), refs(step, "noteReferences")]
         for step in recipe.get("recipeInstructions") or []],
        [recipe.get(k) for k in _WHOLE]])


def _compare(there: dict[str, dict[str, dict]], others: dict[str, dict], kept: str) -> dict:
    """What has to be the same after the merge: {"items": {kind: {id: [name, sum]}}, "recipes": {id: [name, time it was edited, sum, does
    it use the kept one?]}}, the last without the recipes that use the first one (before.json has those whole)."""
    return {"items": {kind: {i: [tidy(x["name"]), _sum(_stable(x))] for i, x in there[kind].items()} for kind in KINDS},
            "recipes": {rid: _compare_recipe(r, kept) for rid, r in others.items()}}


def _compare_recipe(recipe: dict, kept: str) -> list:
    return [recipe.get("name") or recipe["slug"], recipe["updatedAt"], _recipe_sum(recipe), kept in _uses(recipe)]


def _saved_compare(record: dict) -> dict | None:
    """``_compare`` as it was written down before Mealie was asked; None when it is not there or damaged."""
    try:
        data = record["compare"]
        rows = [(*row, 2) for kind in KINDS for row in data["items"][kind].values()] + [(*row, 4) for row in data["recipes"].values()]
        fits = all(len(row) == row[-1] + 1 and all(isinstance(x, str) for x in row[:min(row[-1], 3)]) for row in rows)
        return data if fits else None
    except (KeyError, TypeError, AttributeError):
        return None


def _judge(client: MealieClient, record: dict, before: dict[str, dict], compare: dict | None) -> tuple[str, list[str], dict[str, dict], dict | None]:
    """Look at what is in Mealie now: (DONE, NOTHING or PROBLEM, what is wrong, the recipes, the kept one). Raises HttpError when it
    can't be read."""
    kind, gone, kept = record["kind"], record["gone"], record["kept"]
    now_all = {k: _lists(client, k) for k in KINDS}
    now_there = now_all[kind]
    still, target, wrong = gone["id"] in now_there, now_there.get(kept["id"]), []
    change = (kind, gone["id"], kept["id"])
    if target is None:
        wrong.append(f"{quoted(kept)} is not in Mealie any more.")
    elif _stable({**target, "aliases": None}) != _stable({**kept, "aliases": None}) or not _all_known(
            target, [*aliases(kept), *(record["add"] if record["status"] != SAVING else ())]):  # cut off while saving: they may not be there
        wrong.append(f"{quoted(kept)} is not as it was.")
    if compare:
        wrong += _items_wrong(compare["items"], now_all, {gone["id"], kept["id"]})
    after: dict[str, dict] = {}

    changes = []
    for rid, was in before.items():
        if (recipe := _read_again(client, rid, was, wrong)) is not None:
            after[rid] = recipe
            changes.append((was, differences(was, recipe, None if still else change)))
    wrong += [f"{was.get('name') or was['slug']}: {', '.join(found[:5])}." for was, found in changes if found]
    return PROBLEM if wrong else NOTHING if still else DONE, wrong, after, target


def _items_wrong(items: dict[str, dict[str, list]], now_all: dict[str, dict[str, dict]], but: set[str]) -> list[str]:
    """All other foods and units must be there, exactly as they were."""
    out = []
    for kind in KINDS:
        rows = {i: row for i, row in items[kind].items() if i not in but}
        if missing := [name for i, (name, _) in rows.items() if i not in now_all[kind]]:
            out.append(f"{len(missing)} other {WORD[kind]}{'' if len(missing) == 1 else 's'} disappeared: {_some(missing)}.")
        for name, item in ((row[0], now_all[kind][i]) for i, row in rows.items() if i in now_all[kind] and _sum(_stable(now_all[kind][i])) != row[1]):
            renamed = tidy(item["name"]) != name
            out.append(f"The {WORD[kind]} “{name}” {f'is called {quoted(item)} now' if renamed else 'is not as it was'}.")
    return out


def _some(names: list[str], most: int = 10) -> str:
    return ", ".join(n if len(n) <= 100 else n[:99] + "…" for n in names[:most]) + (f" and {len(names) - most} more" if len(names) > most else "")


def _read_again(client: MealieClient, rid: str, was: dict, wrong: list[str]) -> dict | None:
    try:
        return client.get_recipe(rid)
    except HttpError as exc:
        if exc.kind != NOT_FOUND:
            raise
        wrong.append(f"{was.get('name') or was['slug']}: the recipe is not in Mealie any more.")
        return None


def _others_wrong(client: MealieClient, record: dict, status: str, before: dict[str, dict], compare: dict, others: dict[str, dict] | None,
                  step: Callable[[], None]) -> tuple[list[str], list[str]]:
    """(what is wrong, what a person should know). The recipes that did not use the first one must be exactly as they were. ``others``: those
    recipes whole, None after a restart: then only the sums are left, and a recipe that was edited since can't be compared any more."""
    wrong, late, edited, kept = [], [], [], record["kept"]["id"]
    for rid, (name, stamp, was, had) in compare["recipes"].items():
        recipe = _read_again(client, rid, {"name": name}, wrong)
        step()
        if recipe is None:
            continue
        found = differences(others[rid], recipe) if others is not None else ["something in it differs"] if _recipe_sum(recipe) != was else []
        if found and others is None and recipe["updatedAt"] != stamp:
            edited.append(name)
        elif found:
            wrong.append(f"{name}, which did not use {quoted(record['gone'])}: {', '.join(found[:5])}.")
        if kept in _uses(recipe) and not had:
            late.append(name)
    if status != NOTHING:
        for r in client.iter_recipes():  # made after Companion looked for the last time
            if r["id"] not in compare["recipes"] and r["id"] not in before and (recipe := _read_again(client, r["id"], r, [])) and kept in _uses(recipe):
                late.append(r["name"] or r["slug"])
    told = []
    if late:
        one = len(late) == 1
        told += _listed(f"{_recipes(len(late))} more {'has' if one else 'have'} {quoted(record['kept'])} now, and did not have it when Companion looked right before the merge", late,
                        f"If {'it' if one else 'they'} had {quoted(record['gone'])}, Mealie changed {'it' if one else 'them'} too. There is no copy of how {'it was' if one else 'they were'}.")
    if edited:
        told += _listed(f"{_recipes(len(edited))} that did not use {quoted(record['gone'])} {'was' if len(edited) == 1 else 'were'} edited since, so Companion can't compare "
                        f"{'it' if len(edited) == 1 else 'them'}", edited)
    return wrong, told


def _all_known(item: dict, names: Iterable[str]) -> bool:
    known = {_bare_name(x) for x in (item.get("name"), item.get("pluralName"), *aliases(item)) if x}
    return all(_bare_name(n) in known for n in names)


def _got(now: dict | None, kept: dict, add: list[str], saved: bool) -> list[str]:
    """In words: which of the names in ``add`` the kept one has now. ``now``: None if it is not in Mealie any more; ``saved``: it had them."""
    if now is None:
        return _listed(f"{quoted(kept)} is not in Mealie any more. It had just got these other names", add) if saved and add else []
    there = [n for n in add if _all_known(now, [n])]
    return _listed(f"{quoted(now)} has these other names now", there, "" if tidy(now["name"]) == tidy(kept["name"]) else f"It was called {quoted(kept)} before.") if there else []


# --- doing it --------------------------------------------------------------------------------------------------------


def _read_all(client: MealieClient, step: Callable[[], None] = lambda: None, expect: Callable[[int], None] = lambda n: None) -> dict[str, dict]:
    """Every recipe, whole. Raises HttpError: a merge needs all of them."""
    out, there = {}, [r["id"] for r in client.iter_recipes()]
    expect(len(there))
    for rid in there:
        try:
            out[rid] = client.get_recipe(rid)
        except HttpError as exc:
            if exc.kind != NOT_FOUND:
                raise
        step()
    return out


def _unclear(exc: HttpError) -> bool:
    """It may have been done all the same, or still be going on."""
    return exc.status is None or exc.status in (408, 429) or exc.status > 500 or 200 <= exc.status < 400


def merge(config: Config, client: MealieClient, job: Any, kind: str, from_id: str, to_id: str, seen: str, now: Callable[[], datetime],
          stop: Callable[[], str]) -> dict:
    """Merge the first into the second, after a person said yes to ``question``: {"text", "lines", "bad"}. ``stop``: why nothing may be
    changed now ("" = it may), asked again right before Mealie is. Raises MergeRefused or HttpError only when nothing was merged."""
    data_dir = Path(config.data_dir)
    if config.dry_run:
        raise MergeRefused("Nothing was merged: the dry run is on.")
    if why := stop():
        raise MergeRefused(why)
    if not server.check(data_dir, client.current_user(), now()):  # no answer: HttpError, and nothing is merged
        raise MergeRefused(server.question(data_dir) or server.ASKS)
    if question(data_dir, kind, from_id, to_id)["seen"] != seen:
        raise MergeRefused(CHANGED)
    try:
        with write_lock(data_dir, timeout=LOCK_WAIT):
            return _merge(config, client, job, kind, from_id, to_id, seen, now, stop)
    except Busy:
        raise MergeRefused("Nothing was merged: Companion is busy with a recipe. Try again in a minute.") from None


def _lists(client: MealieClient, kind: str) -> dict[str, dict]:
    return {i["id"]: i for i in (client.list_foods() if kind == FOOD else client.list_units())}


def _merge(config: Config, client: MealieClient, job: Any, kind: str, from_id: str, to_id: str, seen: str, now: Callable[[], datetime],
           stop: Callable[[], str]) -> dict:
    data_dir = Path(config.data_dir)
    if open_record(data_dir):
        raise MergeRefused("Nothing was merged: an earlier merge has to be looked at first.")
    if not mealie_backup.opened_backup_there(data_dir, client, now()):
        raise MergeRefused(NO_BACKUP)

    def step() -> None:
        job.done = min(job.done + 1, job.total)

    def expect(n: int) -> None:
        job.total = 2 * n  # before and after

    recipes = _read_all(client, step, expect)
    there = _lists(client, kind)
    gone, kept = there.get(from_id), there.get(to_id)
    if gone is None or kept is None:
        raise MergeRefused("Nothing was merged: one of the two is not in Mealie any more. Please look again.")
    before = {rid: r for rid, r in recipes.items() if from_id in _uses(r)}
    uses, kept_uses = ([_use(r, config.leave_alone_tags) for r in recipes.values() if i in _uses(r)] for i in (from_id, to_id))
    add, _ = new_aliases(kind, gone, kept, _taken(list(there.values())))
    if _mark(kind, gone, kept, uses, kept_uses, add) != seen or not why_pair(kind, gone, kept):
        raise MergeRefused(CHANGED)
    if why := _why_not(kind, gone, kept, uses, [r["name"] for r in recipes.values() if from_id in _elsewhere(r)]):
        raise MergeRefused(why)

    folder = data_dir / FOLDER / f"{now().strftime('%Y%m%dT%H%M%S.%fZ')}-{kind}"
    n = 1
    while folder.exists():
        n += 1
        folder = folder.with_name(f"{folder.name.split('_')[0]}_{n}")
    path = folder / "merge.json"
    record = {"kind": kind, "gone": gone, "kept": kept, "add": add, "at": iso(now()), "status": SAVING, "problems": [],
              "recipes": [{k: r[k] for k in ("id", "name", "slug")} for r in _by_name(uses)], **actor.current().stamp()}
    write_json(folder / "before.json", {"recipes": list(before.values())})
    write_json(path, record)

    def give_up(text: str) -> MergeRefused:
        """Before Mealie was asked to merge. The kept one may have its new names already: that is told, here and in the history."""
        told = []
        if "named" in record:  # the save was sent: see _add_aliases
            try:
                told = _got(_lists(client, kind).get(to_id), kept, add, record["named"])
                if not told and record.get("unsure"):
                    told = _listed(f"Mealie gave no clear answer, so {quoted(kept)} may still get these other names", add, "Look at it in Mealie in a few minutes.")
            except HttpError:
                told = _listed(f"{quoted(kept)} {'got' if record['named'] else 'may have got'} these other names before that", add, "Mealie gives no answer now, so look at it there.")
        write_json(path, {**record, "status": NOTHING, "problems": [text, *told]})
        if told:
            _history(data_dir, f"Did not merge {quoted(gone)} into {quoted(kept)}", [text, *told])
        return MergeRefused(" ".join([text, *told]))

    if add:
        _add_aliases(data_dir, client, kind, kept, add, give_up, path, record)
    aside = lambda item: _stable({**item, "aliases": None})  # noqa: E731

    def both_as_read(now_there: dict[str, dict]) -> None:
        if (there.keys() - now_there.keys() or _stable(now_there[from_id]) != _stable(gone) or aside(now_there[to_id]) != aside(kept)
                or not _all_known(now_there[to_id], [*aliases(kept), *add])):
            raise give_up(CHANGED)
    # That took a while: is everything still as it was read? The recipes take the longest, so after them only the two themselves once more: a
    # recipe that slips through is named afterwards, a new name of the first one could never be seen.
    try:
        all_now = {k: _lists(client, k) for k in sorted(KINDS, key=lambda k: k == kind)}
        both_as_read(all_now[kind])
        compare = _compare(all_now, {rid: r for rid, r in recipes.items() if rid not in before}, to_id)
        for _ in range(LAST_LOOKS):
            stamps = {r["id"]: r["updatedAt"] for r in client.iter_recipes()}
            if before.keys() - stamps.keys():
                raise give_up("Nothing was merged: a recipe that uses it was deleted in Mealie at the same moment. Please look again.")
            edited = [rid for rid, stamp in stamps.items() if rid not in recipes or recipes[rid]["updatedAt"] != stamp]
            for rid in edited:
                recipes[rid] = fresh = client.get_recipe(rid)
                if rid in before or from_id in _uses(fresh) | _elsewhere(fresh):
                    raise give_up("Nothing was merged: a recipe that uses it was edited in Mealie at the same moment. Please look again.")
                compare["recipes"][rid] = _compare_recipe(fresh, to_id)
            if not edited:
                break
        else:
            raise give_up("Nothing was merged: recipes are being edited in Mealie all the time now. Try again later.")
        both_as_read(_lists(client, kind))
    except HttpError as exc:
        raise give_up(f"Nothing was merged: Mealie could not be read any more ({exc.kind.replace('_', ' ')}). Try again later.") from None
    compare["recipes"] = {rid: row for rid, row in compare["recipes"].items() if rid in stamps}
    others = {rid: recipes[rid] for rid in compare["recipes"]}
    if why := stop():
        raise give_up(why)
    record.update(status=ASKED, compare=compare)
    write_json(path, record)  # from here on nobody merges anything until it is clear what came of this
    log.info("Asking Mealie to merge the %s %r into %r (%s)", kind, gone["name"], kept["name"], _recipes(len(before)))
    answer: HttpError | None = None
    try:
        client.merge_items(kind, from_id, to_id)
    except HttpError as exc:
        answer = exc
        log.warning("No clear yes from Mealie to the merge: %s", exc)
    return _after(data_dir, client, path, record, before, compare, others, answer, step)


def _add_aliases(data_dir: Path, client: MealieClient, kind: str, kept: dict, add: list[str], give_up: Callable[[str], MergeRefused], path: Path,
                 record: dict) -> None:
    """The kept one gets the names first: without them, Mealie would not know the old name any more. Raises MergeRefused if that failed.

    Mealie replaces all of it by what it is sent, so it is read once more right before. What stays open: someone who changes it between that
    answer and the save loses the change, and nobody can see that afterwards."""
    failed, saved = "", None
    try:
        there = _lists(client, kind)
    except HttpError as exc:
        raise give_up(f"Nothing was merged: Mealie could not be read any more ({exc.kind.replace('_', ' ')}). Try again later.") from None
    fresh = there.get(kept["id"])
    if fresh is None or record["gone"]["id"] not in there:
        raise give_up("Nothing was merged: one of the two is not in Mealie any more. Please look again.")
    if _stable(fresh) != _stable(kept) or _stable(there[record["gone"]["id"]]) != _stable(record["gone"]):
        raise give_up(CHANGED)
    record["named"] = False
    try:
        saved = client.update_item(kind, {**fresh, "aliases": [{"name": a} for a in (*aliases(fresh), *add)]})
    except HttpError as exc:
        failed, record["unsure"] = exc.kind.replace("_", " "), _unclear(exc)
        try:
            saved = _lists(client, kind).get(kept["id"])
        except HttpError:
            raise give_up(f"Nothing was merged: the other names could not be added to {quoted(kept)} ({failed}).") from None
    if saved is None:
        raise give_up(f"Nothing was merged: {quoted(kept)} is not in Mealie any more.")
    if _stable({**saved, "aliases": None}) != _stable({**kept, "aliases": None}) or not _all_known(saved, aliases(kept)):
        text = f"Mealie did not save {quoted(kept)} as it was sent. Look at it in Mealie."
        told = _got(saved, kept, add, True)
        write_json(path, {**record, "status": PROBLEM, "problems": [text, *told]})
        _history(data_dir, f"Did not merge {quoted(record['gone'])} into {quoted(kept)}", [f"Nothing was merged. {text}", *told])
        raise MergeRefused(" ".join([f"Nothing was merged. {text}", *told]))
    record["named"] = _all_known(saved, add)
    if record["named"]:
        _refresh_item(data_dir, kind, saved)
        if failed:
            raise give_up(f"Nothing was merged: Mealie gave no clear answer when the other names were added to {quoted(kept)} ({failed}).")
    else:
        raise give_up(f"Nothing was merged: the other names could not be added to {quoted(kept)}" + (f" ({failed})" if failed else "") + ".")


def _after(data_dir: Path, client: MealieClient, path: Path, record: dict, before: dict[str, dict], compare: dict | None,
           others: dict[str, dict] | None, answer: HttpError | None, step: Callable[[], None], *, late: bool = False, old: bool = False) -> dict:
    """Mealie was asked (or it was cut off around then): what is there now? Never raises for something that Mealie did."""
    unclear = late or answer is not None and _unclear(answer)
    try:
        for pause in (0, *(LOOK_AGAIN if unclear else ())):
            if pause:
                wait(pause)
            status, wrong, after, kept = _judge(client, record, before, compare)
            if status == DONE or status == NOTHING and late:  # a problem may only be that Mealie did it while Companion was reading
                break
        if status == NOTHING and unclear and record["status"] == ASKED and not old:
            return _still_open(data_dir, record, late)
        told = [] if compare or status == NOTHING else [
            "Companion could not compare the other recipes, foods and units, because its note of how they were is not there. Look at them in Mealie."]
        if compare:
            found, told = _others_wrong(client, record, status, before, compare, others, step)
            if found:
                status, wrong = PROBLEM, wrong + found
    except HttpError as exc:
        log.warning("Companion can't look at what came of the merge: %s", exc)
        return _still_open(data_dir, record, late)
    if status == DONE and record["status"] == SAVING:
        status, wrong = PROBLEM, [f"{quoted(record['gone'])} is gone, but Companion had not asked Mealie to merge yet. Someone else did that."]
    if status == NOTHING and answer is None and not late:  # it said it was done
        status, wrong = PROBLEM, ["Mealie said it was done, but nothing changed."]
    if status == DONE and answer is not None and answer.status is not None and 400 <= answer.status < 500 and not unclear and not before:
        status, wrong = PROBLEM, [f"Mealie refused to merge them, but {quoted(record['gone'])} is gone. Someone may have deleted it."]
    return _finish(data_dir, path, record, status, wrong, before, after, kept, told)


def _still_open(data_dir: Path, record: dict, late: bool) -> dict:
    title = f"Merging {quoted(record['gone'])} into {quoted(record['kept'])}: not clear yet"
    text = "Companion can't tell yet whether Mealie merged them. Nothing else is merged until that is clear. Look again in a few minutes."
    if not late:
        _history(data_dir, title, [text])
    return {"text": text, "lines": [], "bad": True}


def _finish(data_dir: Path, path: Path, record: dict, status: str, wrong: list[str], before: dict[str, dict], after: dict[str, dict], kept: dict | None,
            told: list[str]) -> dict:
    """``told``: what a person should know, although nothing is known to be wrong."""
    write_json(path, {**{k: v for k, v in record.items() if k != "compare"}, "status": status, "problems": [*wrong, *told] if status == PROBLEM else wrong})
    gone, into, kind = record["gone"], record["kept"], record["kind"]
    names, where = [r["name"] for r in record["recipes"]], f"{FOLDER}/{path.parent.name} in Companion's data folder"
    log.log(20 if status != PROBLEM else 40, "Merging the %s %r into %r: %s%s", kind, gone["name"], into["name"], status, f" ({'; '.join(wrong)})" if wrong else "")
    copies = [f"How {'that recipe was' if len(names) == 1 else 'those recipes were'} before is in {where}."] if names else []
    added = _got(kept, into, record["add"], bool(record.get("named")))
    if status == NOTHING:
        why = "Mealie did not do it" if record["status"] == ASKED else "Companion was stopped before it asked Mealie"
        _history(data_dir, f"Did not merge {quoted(gone)} into {quoted(into)}", [f"{why}. Both are still there, and no recipe that uses {quoted(gone)} changed.", *added, *told])
        return {"text": f"Nothing was merged: {why}. {quoted(gone)} is still there, and no recipe that uses it changed.", "lines": [*added, *told], "bad": True}
    if status == PROBLEM:
        def lines(most: int) -> list[str]:
            return [*wrong[:most], *([f"And {len(wrong) - most} more: merge.json in {FOLDER}/{path.parent.name} has them all."] if len(wrong) > most else []), *told, *added, *copies]
        _history(data_dir, f"Merging {quoted(gone)} into {quoted(into)} did not go as it should", [*lines(20), "This can't be undone: Mealie can't take a merge apart."])
        return {"text": f"Merging {quoted(gone)} into {quoted(into)} did not go as it should. Look at this in Mealie; nothing else is merged until then.",
                "lines": lines(12), "bad": True}
    shown = _names(names)
    if len(shown) > 25:
        shown[25:] = ["And more: merge.json in that folder has them all."]
    _history(data_dir, f"Merged the {WORD[kind]} {quoted(gone)} into {quoted(into)}",
             [*([f"{_recipes(len(names))} changed:", *shown] if names else ["No recipe used it."]), *told, *added, *copies, "This can't be undone: Mealie can't take a merge apart."])
    store = SnapshotStore(data_dir)
    for rid, was in before.items():
        _follow_own_write(store, was, after[rid], "merge")
    try:
        _follow(data_dir, kind, gone["id"], into["id"], kept, after)
    except Exception:  # the merge itself is done and written down
        log.exception("Could not bring the list up to date after a merge")
        (data_dir / LOOK_FILE).unlink(missing_ok=True)
    text = f"{quoted(gone)} is merged into {quoted(into)}. " + (
        f"{_recipes(len(names))} changed, and Companion checked {'it' if len(names) == 1 else 'them'}: only the {WORD[kind]} is different." if names else "No recipe used it.")
    return {"text": text + (" But not everything could be checked:" if told else ""), "lines": [*told, *added], "bad": bool(told)}


def _refresh_item(data_dir: Path, kind: str, item: dict) -> None:
    data = load(data_dir)
    if data:
        data["items"][kind] = [item if i["id"] == item["id"] else i for i in data["items"][kind]]
        write_json(Path(data_dir) / LOOK_FILE, data)


def _follow(data_dir: Path, kind: str, gone: str, kept: str, item: dict, after: dict[str, dict]) -> None:
    """The last look and the hidden pairs, as they are after this merge. What was not the same as the first is not the same as the second."""
    names = {i["id"]: i["name"] for i in (load(data_dir) or {"items": {kind: []}})["items"][kind]}

    def carried(rows: list[dict]) -> list[dict]:
        out: list[dict] = []
        for p in rows:
            if gone in (p["a"], p["b"]):
                other = p["b"] if p["a"] == gone else p["a"]
                p = {**p, "a": kept, "b": other, "names": [item["name"], names.get(other) or p["names"][p["b"] == other]]}
            if p["a"] != p["b"] and not any(_is(x, p["a"], p["b"]) for x in out):
                out.append(p)
        return out
    if hidden(data_dir):
        _change_hidden(data_dir, carried)
    data = load(data_dir)
    if data is None:
        return
    data["items"][kind] = [item if i["id"] == kept else i for i in data["items"][kind] if i["id"] != gone]
    moved = {r["id"]: r for r in data["uses"].pop(gone, [])}
    data["uses"][kept] = _by_name({**moved, **{r["id"]: r for r in data["uses"].get(kept, [])}}.values())
    data["uses"] = {i: [{**r, "content": content(after[r["id"]])} if r["id"] in after else r for r in rows] for i, rows in data["uses"].items()}
    taken = {k: [i for i in ids if i not in (gone, kept)] for k, ids in data["taken"][kind].items()}
    for name in _taken([item]):
        taken.setdefault(name, []).append(kept)
    data["taken"][kind] = {k: ids for k, ids in taken.items() if ids}
    data["pairs"] = [p for p in data["pairs"] if p["kind"] != kind] + [{"kind": kind, "a": a["id"], "b": b["id"], "why": why} for a, b, why in pairs(kind, data["items"][kind])]
    write_json(Path(data_dir) / LOOK_FILE, data)


def settle(config: Config, client: MealieClient, now: Callable[[], datetime]) -> dict:
    """Look at what came of a merge that was cut off or got no answer. Never asks Mealie to merge."""
    data_dir = Path(config.data_dir)
    if why := server.confirm(data_dir, client):
        raise MergeRefused(why)
    try:
        with write_lock(data_dir, timeout=LOCK_WAIT):
            found = open_record(data_dir)
            if found is None or found[1]["status"] == PROBLEM:
                return {"text": "There is nothing to look up any more." if found is None else "Look at this in Mealie, and then press the button below it.", "lines": [], "bad": False}
            path, record = found
            try:
                before = {r["id"]: r for r in read_json(path.parent / "before.json")["recipes"]}
            except (OSError, ValueError, KeyError, TypeError):
                write_json(path, {**record, "status": PROBLEM, "problems": ["Companion can't read how the recipes were before."]})
                return {"text": "Companion can't read how the recipes were before, so it can't compare them. Look at them in Mealie.", "lines": [], "bad": True}
            asked = when(record["at"])
            old = asked is None or not timedelta(0) <= now() - asked < STILL_AT_IT
            return _after(data_dir, client, path, record, before, _saved_compare(record), None, None, lambda: None, late=True, old=old)
    except Busy:
        raise MergeRefused("Companion is busy with a recipe. Try again in a minute.") from None


def dry_or_stopped(config: Config | None) -> str:
    """Why nothing may be merged now, apart from the pair itself."""
    if config is None or config.dry_run:
        return "Nothing was merged: the dry run is on."
    if stopped := writes_stopped(config.data_dir):
        return f"Nothing was merged: Companion has stopped changing recipes ({stopped.get('reason')})."
    return ""
