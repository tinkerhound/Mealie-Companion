"""The History page: everything Companion did, and Undo.

Undo is the same function as the ``undo`` command. This module only shows the changes, checks that the
change someone clicked is still the one that can be undone, and puts the outcome in words.
"""

from __future__ import annotations

import csv
import io
import json
import re
import zlib
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterator

from .. import author, own_times, page_data, photo, server, step_times
from ..cleanup_feature import ingredient_line
from ..config import Config
from ..history import (OWN_KINDS, STATUS_WORDS, ActivityLog, Change, browse, browse_each, by_words, change_and_snapshot,
                       describe_event, feature_words, undoable, when)
from ..httpclient import NOT_FOUND, HttpError
from ..log import get_logger
from ..mealie import MealieClient
from ..measure_feature import as_read
from ..repair_copy import still_repaired
from ..report import describe_line
from ..state import stop_writes, write_lock, writes_stopped
from ..store import FAILED, PENDING, UNDONE, Busy, SnapshotStore, trimmed, utc_now
from ..tag_cleanup import deleted_names
from ..writer import REPAIR, EditedMeanwhile, EditedSince, NotNoted, NotTheLatest, UndoRefused, VerifyError, take_back_undo, undo
from .waiting_page import LOCK_WAIT, SHOWN, CantDo

log = get_logger("web")
OTHER, OWN = "other", "companion"  # OWN: changes to settings, the tag list and people
# in the address: (the word on the page, the features; none = everything)
FILTERS: dict[str, tuple[str, tuple[str, ...]]] = {
    "": ("All", ()), "ingredients": ("Ingredients", ("parse", "words")), "steps": ("Steps", ("cleanup", "names", "doubled", "easy", "easy-sync")),
    "measurements": ("Measurements and times", ("measure", "times")), "titles": ("Titles", ("titles",)),
    "tags": ("Tags", ("tags", "tidy", "archive", "unarchive")), "undone": ("Undone", ("undo",)), OWN: ("Settings", ()), OTHER: ("Other", ())}
FIND_MAX = 100
SHOWN_LINES = 5
DAMAGED = "Companion can't read what changed here: its file is damaged."
# what an undo puts back, in this order
PARTS = {"name": "title", "description": "description", "recipeServings": "servings", "prepTime": "prep time", "performTime": "cook time", "recipeIngredient": "ingredients", "recipeInstructions": "steps", "notes": "notes", "recipeCategory": "categories", "tags": "tags", "nutrition": "nutrition values"}


class NeedsForce(Exception):
    """The recipe was edited in Mealie since: ask once more."""


# --- what the page shows ------------------------------------------------------------------------


def _first_big(text: str) -> str:
    return text[:1].upper() + text[1:]


def what(c: Change) -> str:
    """"Steps made clearer", or "Undone: steps made clearer"."""
    words = feature_words(c, c.feature)
    if c.feature == "undo":
        words = "undo taken back" if c.undoes == "undo" else f"undone: {feature_words(c, c.undoes)}" if c.undoes else "undone"
    return _first_big(words)


def change_row(c: Change, link: Callable[[str], str], undo_ids: set[str], lines: int = SHOWN_LINES) -> dict[str, Any]:
    done = c.status != FAILED  # a failed change put nothing on and took nothing off
    return {"id": c.id, "title": c.name or c.slug or "?", "what": what(c), "added": c.added if done else (),
            "removed": c.removed if done else (), "link": link(c.slug),
            "state": _first_big(STATUS_WORDS.get(c.status, "")), "undo": c.id in undo_ids,
            "back": c.feature == "undo", "lines": _look(c, lines), "by": by_words(c.by, c.who)}


def _servings(snap: dict) -> list[str]:
    old, sent = snap.get("old") or {}, snap.get("sent") or {}
    return [f"Servings: {sent['recipeServings'] or 0:g} (was {old.get('recipeServings') or 0:g})"] if "recipeServings" in sent else []


def _own_times(snap: dict) -> list[str]:
    sent = (snap.get("sent") or {}) if snap.get("feature") == own_times.FEATURE else {}
    return [_first_big(f"{word}: {sent[field]} (was empty)") for field, word in own_times.FIELDS.items() if field in sent]


def _author(snap: dict) -> list[str]:
    now, was = author.kept(snap.get("sent") or {}), author.names(author.kept(snap.get("old") or {}))
    return [f"By {author.names(now)}" + (f" (was {was})" if was else ""), f"Read from: {now['source']}"] if now else []


def _photo(snap: dict) -> list[str]:
    url = photo.usable((snap.get("sent") or {}).get("image"))
    return [f"From: {photo.site(url)}"] if url else []


def _titles(snap: dict) -> list[str]:
    old, sent = snap.get("old") or {}, snap.get("sent") or {}
    return [f"Was: {old.get('name')}", f"Now: {sent['name']}"] if "name" in sent else []


def _ai_foods(snap: dict) -> list[str]:
    return [f"Food chosen by the AI: {x['food']}, for “{x['name']}”" for x in snap.get("aiFoods") or []]


def _learned(snap: dict) -> list[str]:
    return [f"Learned word: “{x['word']}” is {x['to']}" for x in snap.get("learned") or []]


def _look(c: Change, most: int = SHOWN_LINES) -> list[str]:
    """Which lines need a look, so nobody has to search for them."""
    if not c.look or c.status in (FAILED, UNDONE):
        return []
    more = len(c.look) - most
    return [f"Needs a look: {text}" for text in c.look[:most]] + ([f"And {more} more."] if more > 0 else [])


def event_row(e: dict) -> dict[str, Any]:
    return {"id": "", "title": describe_event(e, lines=False), "what": "", "lines": e.get("lines") or [], "added": (), "removed": (), "link": "", "state": "",
            "undo": False,
            "by": "" if e.get("byHand") else by_words(str(e.get("by") or ""), str(e.get("who") or ""))}


def newest_first(rows: list[tuple[str, dict]]) -> list[tuple[str, dict]]:
    """(stored time, row) pairs; those without a readable time go last."""
    oldest = datetime.min.replace(tzinfo=timezone.utc)
    return sorted(rows, key=lambda r: when(r[0]) or oldest, reverse=True)


def undo_ids(data_dir: Path, changes: list[Change]) -> set[str]:
    """Which changes get an Undo button, for the recipes of these changes."""
    return set().union(*(undoable(data_dir, rid) for rid in {c.id.partition("/")[0] for c in changes}))


def _full_row(c: Change, snap: dict, link: Callable[[str], str], buttons: set[str], lines: int = SHOWN_LINES) -> dict[str, Any]:
    """A change's row with everything that its snapshot says. One damaged file must not hide all the others."""
    try:
        return _whole_row(c, snap, change_row(c, link, buttons, lines))
    except (AttributeError, KeyError, TypeError, ValueError):
        log.warning("This file of the history is damaged: %s", c.id)
        words = what(c) if isinstance(c.feature, str) and isinstance(c.undoes, str) else ""
        return {"id": c.id, "title": str(c.name or c.slug or "?"), "what": words, "added": (), "removed": (), "link": "", "state": "", "undo": False,
                "back": False, "lines": [DAMAGED], "by": "", "parts": []}


def _whole_row(c: Change, snap: dict, row: dict[str, Any]) -> dict[str, Any]:
    return {**row, "lines": _titles(snap) + _servings(snap) + _own_times(snap) + (_author(snap) if c.feature == author.FEATURE else []) + (_photo(snap) if c.feature == photo.FEATURE else []) + (page_data.lines(snap) if c.feature == page_data.FEATURE else []) + _ai_foods(snap) + _learned(snap) + row["lines"],
            "parts": before_after(c, snap)}


def _events(data_dir: Path, kind: str, find: str, sees: Callable[[dict], bool], limit: int) -> list[dict]:
    if kind not in ("", OTHER, OWN):
        return []
    return ActivityLog(data_dir).recent(limit=limit, want=lambda e: (
        (not kind or (e.get("kind") in OWN_KINDS) == (kind == OWN)) and sees(e) and _event_has(e, find)))


def build(data_dir: Path, *, kind: str, find: str, shown: int, at: Callable[[str], str],
          link: Callable[[str], str], may_undo: bool = True, sees: Callable[[dict], bool] = lambda e: True) -> dict[str, Any]:
    """Everything the template needs. One more than ``shown`` is looked for, to know if there is more.
    ``sees``: whether this person may read an event."""
    changes = [] if kind in (OTHER, OWN) else browse(data_dir, features=FILTERS[kind][1], find=find, limit=shown + 1)
    events = _events(data_dir, kind, find, sees, shown + 1)
    buttons = undo_ids(data_dir, [c for c, _ in changes]) if may_undo else set()
    rows = newest_first([(c.at, _full_row(c, snap, link, buttons)) for c, snap in changes]
                        + [(e.get("at", ""), event_row(e)) for e in events])
    return {"filters": [{"kind": k, "word": word} for k, (word, _) in FILTERS.items()],
            "rows": [{**row, "at": at(t)} for t, row in rows[:shown]], "more": len(rows) > shown}


def _event_has(e: dict, find: str) -> bool:
    return find.casefold() in f"{describe_event(e)}\n{e.get('who') or ''}".casefold()


# --- as a file ------------------------------------------------------------------------------------

# the columns of the spreadsheet: (the heading, the name in the JSON file)
COLUMNS = (("When", "when"), ("Recipe", "recipe"), ("What", "what"), ("Details", "details"), ("Put on", "added"),
           ("Taken off", "removed"), ("State", "state"), ("By", "by"))
# A cell that starts with one of these can be run as a formula when a spreadsheet opens the file.
FORMULA = ("=", "+", "-", "@", "\t", "\r", "\n", "\uff1d", "\uff0b", "\uff0d", "\uff20")


def as_file(data_dir: Path, form: str, *, kind: str, find: str, at: Callable[[str], str],
            sees: Callable[[dict], bool]) -> tuple[int, Iterator[bytes]]:
    """Every row the page has for this filter and search, not only those on screen, as "csv" or "json": (how many bytes, the
    file in pieces). Only the JSON file has the lines before and after. Reads only. Every row is made before this returns, so
    a fault shows in time to say so, but each one is packed at once: a long history never stands whole in the memory."""
    pack = _json_row if form == "json" else _csv_row
    rows = []
    for c, snap in () if kind in (OTHER, OWN) else browse_each(data_dir, features=FILTERS[kind][1], find=find):
        row = _full_row(c, snap, lambda slug: "", set(), len(c.look))
        rows.append((c.at, _packed(pack({
            "when": at(c.at), "recipe": row["title"], "what": row["what"], "details": row["lines"], "added": list(row["added"]),
            "removed": list(row["removed"]), "state": row["state"], "by": row["by"], "before_after": row["parts"]}))))
    for e in _events(data_dir, kind, find, sees, 10 ** 9):
        row = event_row(e)
        rows.append((e.get("at", ""), _packed(pack({
            "when": at(e.get("at", "")), "recipe": "", "what": row["title"], "details": [str(x) for x in row["lines"]],
            "added": [], "removed": [], "state": "", "by": row["by"]}))))
    packed = [p for _, p in newest_first(rows)]
    if form == "json":
        start, between, end = (b"[\n", b",\n", b"\n]") if packed else (b"[", b"", b"]")
    else:  # (without the mark in front Excel reads accents wrong)
        start, between, end = "\ufeff".encode() + _csv_line([heading for heading, _ in COLUMNS]).encode(), b"", b""

    def pieces() -> Iterator[bytes]:
        yield start
        for n, (_, data) in enumerate(packed):
            yield (between if n else b"") + zlib.decompress(data)
        yield end

    size = len(start) + sum(length for length, _ in packed) + len(between) * max(len(packed) - 1, 0) + len(end)
    return size, pieces()


def _packed(text: str) -> tuple[int, bytes]:
    data = text.encode("utf-8", "replace")
    return len(data), zlib.compress(data)


def _json_row(row: dict[str, Any]) -> str:
    """As it stands in the list, without the brackets of the list."""
    return json.dumps([row], ensure_ascii=False, indent=1)[2:-2]


def _csv_row(row: dict[str, Any]) -> str:
    return _csv_line([_cell(row[name]) for _, name in COLUMNS])


def _csv_line(cells: list[str]) -> str:
    text = io.StringIO()
    csv.writer(text, quoting=csv.QUOTE_ALL).writerow(cells)
    return text.getvalue()


def _cell(value: str | list[str]) -> str:
    """With a ' in front, a spreadsheet shows the text and runs nothing."""
    text = " | ".join(value) if isinstance(value, list) else str(value)
    text = re.sub(r"([;\t\r\n] *)(?=[=+\-@\uff1d\uff0b\uff0d\uff20])", r"\1'", text)  # where a spreadsheet splits on ";", that is a new cell or row
    return f"'{text}" if text.startswith(FORMULA) else text


def before_after(c: Change, snap: dict) -> list[dict[str, Any]]:
    """The steps and ingredients before and after a change. (Tags and categories have their bubbles.)"""
    old, sent = snap.get("old") or {}, snap.get("sent") or {}
    if c.status == FAILED:
        return []
    out = []
    if "description" in sent:
        out.append({"name": "Description", "old": _description(old), "new": _description(sent)})
    if "recipeIngredient" in sent:
        was_parsed, is_parsed = c.feature == "undo" and c.undoes == "parse", c.feature == "parse"
        measures = "measure" in (c.feature, c.undoes)
        out.append({"name": "Ingredients", "old": _ingredients(old, was_parsed, measures), "new": _ingredients(sent, is_parsed, measures),
                    "old_split": was_parsed, "new_split": is_parsed})
    if "recipeInstructions" in sent:
        out.append({"name": "Steps", "old": _steps(old), "new": _steps(sent)})
    if "notes" in sent:
        out.append({"name": "Notes", "old": _notes(old), "new": _notes(sent)})
    return [part for part in out if part["old"] != part["new"]]


def _description(side: dict) -> list[dict[str, str]]:
    return [{"title": "", "text": t.strip()} for t in (side.get("description") or "").splitlines() if t.strip()]


def _notes(side: dict) -> list[dict[str, str]]:
    return [{"title": x.get("title") or "", "text": " · ".join(t.strip() for t in (x.get("text") or "").splitlines() if t.strip())}
            for x in side.get("notes") or []]


def _ingredients(side: dict, split: bool, plain: bool = False) -> list[dict[str, str]]:
    """``split``: parsed lines as amount | unit | food, so you can see where each part went."""
    return [{"title": x.get("title") or "", "text": describe_line(x) if split else as_read({**x, "title": ""}) if plain else
             ingredient_line({**x, "title": ""}, fractions=True)}
            for x in side.get("recipeIngredient") or []]


def _steps(side: dict) -> list[dict[str, str]]:
    return [{"title": x.get("title") or "", "summary": x.get("summary") or "", "text": x.get("text") or "",
             "links": len(x.get("ingredientReferences") or []),
             "time": step_times.words(x["durationSeconds"]) if isinstance(x.get("durationSeconds"), int) else ""}
            for x in side.get("recipeInstructions") or []]


# --- undo -------------------------------------------------------------------------------------------


def _look_up(data_dir: Path, change_id: str) -> tuple[Change, dict]:
    try:
        change, snap = change_and_snapshot(data_dir, change_id)
    except (KeyError, ValueError, OSError, AttributeError, TypeError):
        raise CantDo("Companion can't find that change any more.") from None
    if change.status == UNDONE:
        raise CantDo("That one was undone already.")
    if change.status == FAILED or (change.feature == "undo" and change_id not in undoable(data_dir, change.recipe_id)):
        raise CantDo("There is nothing to undo there.")
    if trimmed(snap):
        raise CantDo("That is too long ago: what is needed to undo it was thrown away. How long it is kept is under "
                     "Settings, General.")
    return change, snap


def _in_words(names: list[str]) -> str:
    return names[0] if len(names) == 1 else f"{', '.join(names[:-1])} and {names[-1]}"


def question(data_dir: Path, change_id: str, *, edited: bool = False) -> dict[str, Any]:
    """What to ask before an undo. Raises CantDo if there is nothing to undo."""
    change, snap = _look_up(data_dir, change_id)
    parts = [word for key, word in PARTS.items() if key in (snap.get("old") or {})] + (["serving size"] if page_data.changes_size(snap) else [])
    return {"id": change_id, "name": change.name or change.slug or "?", "what": what(change), "edited": edited,
            "removes": bool(snap.get("createdCopyOf")),
            "back": change.feature == "undo", "author": author.FEATURE in (change.feature, change.undoes), "photo": change.feature == photo.FEATURE,
            "parts": _in_words(parts) if parts else "", "added": change.added, "removed": change.removed,
            "foods": [str(f) for f in snap.get("createdFoods") or []]}


def undo_change(config: Config, client: MealieClient, change_id: str, *, force: bool = False) -> dict[str, Any]:
    """Undo exactly this change: {"text", "lines", "bad"}. Also works in a dry run and while writing is
    stopped, as the command does: it is the way back. Raises NeedsForce, CantDo or HttpError."""
    data_dir = config.data_dir
    if why := server.confirm(data_dir, client):
        raise CantDo(why)
    try:
        with write_lock(data_dir, timeout=LOCK_WAIT):
            change, _ = _look_up(data_dir, change_id)
            name = change.name or change.slug or "The recipe"
            recipe_id, _, file_name = change_id.partition("/")
            back, store = change.feature == "undo", SnapshotStore(data_dir)
            result = (take_back_undo(client, store, recipe_id, only=file_name) if back else
                      undo(client, store, recipe_id, force=force, deleted=deleted_names(data_dir), only=file_name))
    except Busy:
        raise CantDo("Companion is busy with another recipe. Try again in a minute.") from None
    except EditedSince:
        raise NeedsForce from None
    except NotTheLatest:
        raise CantDo("Nothing was changed: Mealie never got that change." if change.status == PENDING else
                     f"Nothing was changed: Companion changed {name} again after this. Undo the newest change "
                     "first.") from None
    except EditedMeanwhile:
        raise CantDo("Someone edited the recipe in Mealie at the same moment, so nothing was changed. Try again.") from None
    except UndoRefused as exc:
        raise CantDo(f"Nothing was changed. {exc}.") from None
    except VerifyError as exc:
        stop_writes(data_dir, str(exc), utc_now())
        raise CantDo(f"Something went wrong: {exc}. Companion has stopped changing recipes. Check the recipe in "
                     "Mealie.") from None
    except NotNoted as exc:
        raise CantDo(f"{exc}. Make room there, then press Undo once more: Companion looks at the recipe first.") from None
    except HttpError as exc:
        if exc.kind == NOT_FOUND:
            raise CantDo("The recipe is not in Mealie any more, so there is nothing to undo.") from None
        raise
    if result.removed:
        return {"text": f"Removed the copy {name}. The original recipe was not changed.", "lines": [], "bad": False}
    lines = []
    if result.foods_left:
        lines.append(f"These new foods stay in Mealie: {', '.join(result.foods_left)}.")
    if result.forgotten:
        lines.append(result.forgotten)
    if writes_stopped(data_dir):
        lines.append("Companion still does not change recipes by itself. When all is well, run “companion resume” in "
                     "the container.")
    if back:
        return {"text": f"Put back for {name}: it is as it was before the undo.", "lines": lines, "bad": False}
    more = {}
    if change.feature == REPAIR and (other := still_repaired(data_dir, recipe_id)):
        lines.append(f"{'Its Easy to follow copy' if other[0] == 'copy' else 'The original recipe'} is still repaired: {other[1]}.")
        more = {"find": other[1]}
    return {"text": f"Undone for {name}: {what(change)[:1].lower()}{what(change)[1:]}.", "lines": lines, "bad": False, **more}
