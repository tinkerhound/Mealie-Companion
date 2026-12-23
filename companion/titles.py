"""Title clean-up: take the words the owner listed out of recipe names ("Recipe", "Easy"). Plain rules, no AI.

Mealie makes a new web address (slug) from a new name, so old links to the recipe stop working.

    check    ->  clean_title(name)  ->  no other recipe has that name?  ->  saved suggestion
    apply    ->  name unchanged since?  ->  still free?  ->  shared write path (snapshot, undo works)
    reject   ->  suggestion removed; not asked again until the name changes

Suggestions live in ``<data>/title-suggestions/<recipe id>.json``, the handled ones in ``log/`` under it.
"""

from __future__ import annotations

import re
import unicodedata
from datetime import datetime
from pathlib import Path
from typing import Callable

from .cleanup_feature import CleanupRefused, Outdated, SuggestionStore
from .httpclient import NETWORK, NOT_FOUND, TIMEOUT, HttpError
from .log import get_logger
from .mealie import MealieClient
from .store import _SAFE_ID, Renames, SnapshotStore, read_json, utc_now, write_json
from .writer import MARKERS, WriteResult, apply_change, marker_value, name_taken, with_marker

log = get_logger("titles")
FEATURE = "titles"
TAKEN = "There is already a recipe with that name"

# --- the rules ----------------------------------------------------------------------------------

_JOINERS = "'’‘‐‑-"  # "Easy-Peel" and "Mom's" are one word
_RECIPE_WORDS = {"recipe", "recipes", "rezept", "recette", "receta", "ricetta", "recept"}
# A title of only these says nothing about the dish.
_SMALL = _RECIPE_WORDS | {
    "a", "an", "and", "best", "easy", "ever", "favorite", "favourite", "for", "good", "great", "homemade", "in", "most",
    "my", "new", "of", "on", "or", "our", "perfect", "quick", "simple", "the", "to", "ultimate", "very", "with", "your",
    "das", "der", "die", "und", "mit", "le", "la", "les", "de", "des", "et", "el", "los", "il", "con", "het", "een"}
_SEPARATORS = ":-|–—"
_OPEN, _CLOSE = "([{", ")]}"
_QUOTES = {('"', '"'), ("'", "'"), ("“", "”"), ("‘", "’"), ("«", "»"), ("„", "“"), ("„", "”")}
_QUOTE_CHARS = {c for pair in _QUOTES for c in pair}


def _word_char(c: str) -> bool:
    return c.isalnum() or unicodedata.category(c).startswith("M")


def _words(text: str) -> list[tuple[int, int, str]]:
    """(start, end, casefolded word) for every word."""
    out, i, n = [], 0, len(text)
    while i < n:
        if not _word_char(text[i]):
            i += 1
            continue
        j = i + 1
        while j < n and (_word_char(text[j]) or (text[j] in _JOINERS and j + 1 < n and _word_char(text[j + 1]))):
            j += 1
        out.append((i, j, text[i:j].casefold()))
        i = j
    return out


def _find(text: str, phrase: list[str], where: str) -> tuple[int, int] | None:
    """The part of ``text`` to cut for this phrase, or None."""
    words, size = _words(text), len(phrase)
    for i in range(len(words) - size, -1, -1):  # from the end: "Recipe" goes off the end before the start is looked at
        part = words[i:i + size]
        if [w for _, _, w in part] != phrase or any(text[a[1]:b[0]].strip() for a, b in zip(part, part[1:])):
            continue
        start, end = part[0][0], part[-1][1]
        at_start, at_end = i == 0, i + size == len(words)
        if where != "anywhere" and not (at_start or at_end):
            continue
        if at_start and not at_end and phrase[-1] in _RECIPE_WORDS:
            # "Recipe Box Cookies" keeps its word; "Recipe: Pancakes" and "Recipe for Pancakes" lose it
            rest = text[end:].lstrip()
            if len(words) > i + size and words[i + size][2] in ("for", "of") and not text[end:words[i + size][0]].strip():
                end = words[i + size][1]
            elif not rest or rest[0] not in _SEPARATORS:
                continue
        return start, end
    return None


def _cut(text: str, start: int, end: int) -> str:
    """``text`` without that part, with what is left tidied."""
    before, after = text[:start], text[end:]
    left, right = before.rstrip(), after.lstrip()
    while left and right and ((left[-1] in _OPEN and right[0] == _CLOSE[_OPEN.index(left[-1])])
                              or (left[-1], right[0]) in _QUOTES):  # nothing left inside
        left, right = left[:-1].rstrip(), right[1:].lstrip()
        before, after = left + " ", " " + right
    glue = " " if left and right else ""
    if glue and (left[-1] in _OPEN or right[0] in _CLOSE + ".,;!?…"
                 or (right[0] == ":" and not right.startswith(": -"))
                 or (left[-1] in _QUOTE_CHARS and not before[-1:].isspace())
                 or (right[0] in _QUOTE_CHARS and not after[:1].isspace())):
        glue = ""
    out = left + glue + right
    out = re.sub(r"\(\s*[-–—|:,;.!?&+/\s]*\)|\[\s*[-–—|:,;.!?&+/\s]*\]|\{\s*[-–—|:,;.!?&+/\s]*\}", " ", out)
    out = re.sub(r"(\s[|\-–—/])(?:\s+[|\-–—/])+(?=\s)", r"\1", out)  # "a | | b"
    out = re.sub(r",(?:\s*,)+", ",", out)
    out = re.sub(r"^[\s\-–—|:,;./&+]+|[\s\-–—|:,;/&+]+$", "", out)
    return " ".join(out.split())


def clean_title(name: str, phrases: list[str], where: str = "ends") -> str:
    """``name`` without the listed words and phrases; ``name`` itself if nothing sensible would come of it."""
    wanted = [[w for _, _, w in _words(unicodedata.normalize("NFC", p))] for p in phrases]
    wanted = sorted((p for p in wanted if p), key=lambda p: (len(p), len(" ".join(p))), reverse=True)
    old = unicodedata.normalize("NFC", name or "")
    text, changed = old, True
    while changed:
        changed = False
        for phrase in wanted:
            found = _find(text, phrase, where)
            if found:
                text, changed = _cut(text, *found), True
                break
    before, left = [w for _, _, w in _words(old)], _words(text)
    if [w for _, _, w in left] == before:
        return name
    if sum(c.isalpha() for c in text) < 3 or all(w in _SMALL for _, _, w in left):
        return name
    first_old, (start, end, word) = old[_words(old)[0][0]], left[0]
    new_word = text[start:end]
    if first_old.isupper() and word != before[0] and new_word == new_word.lower():
        text = text[:start] + text[start].upper() + text[start + 1:]
    return text


# --- suggestions on disk ------------------------------------------------------------------------


class TitleStore:
    def __init__(self, data_dir: Path):
        self.root = Path(data_dir) / "title-suggestions"

    def path(self, recipe_id: str) -> Path:
        if not _SAFE_ID.match(recipe_id or ""):
            raise ValueError(f"unexpected recipe id {recipe_id!r}")
        return self.root / f"{recipe_id}.json"

    def get(self, recipe_id: str) -> dict | None:
        p = self.path(recipe_id)
        return read_json(p) if p.exists() else None

    def save(self, data: dict) -> Path:
        p = self.path(data["recipeId"])
        write_json(p, data)
        return p

    def remove(self, recipe_id: str) -> None:
        self.path(recipe_id).unlink(missing_ok=True)

    def log(self, record: dict, kind: str, now: datetime) -> Path:
        p = self.root / "log" / f"{now.strftime('%Y%m%dT%H%M%S.%fZ')}-{record['recipeId']}-{kind}.json"
        write_json(p, {**record, "outcome": kind})
        return p

    def waiting(self) -> list[dict]:
        if not self.root.is_dir():
            return []
        return [read_json(p) for p in sorted(self.root.glob("*.json"))]

    def was_rejected(self, recipe_id: str, name: str) -> bool:
        """A person rejected a new title for this very name."""
        folder = self.root / "log"
        return folder.is_dir() and any(read_json(p).get("name") == name
                                       for p in folder.glob(f"*-{recipe_id}-rejected.json"))


# --- the actions --------------------------------------------------------------------------------


def is_cleaned(recipe: dict) -> bool:
    return MARKERS[FEATURE] in (recipe.get("extras") or {})


def suggestion(recipe: dict, new: str, now: datetime) -> dict:
    return {"recipeId": recipe["id"], "slug": recipe["slug"], "name": recipe.get("name") or "", "newName": new,
            "basedOnUpdatedAt": recipe["updatedAt"], "createdAt": now.isoformat()}


def apply(client: MealieClient, store: SnapshotStore, titles: TitleStore, recipe: dict, saved: dict, *,
          dry_run: bool = False, unasked: bool = False, now: Callable[[], datetime] = utc_now) -> WriteResult:
    """Give the recipe the name in ``saved``. Only the name changes (and with it the address); undo works."""
    if (recipe.get("name") or "") != saved["name"]:
        raise Outdated(f"{recipe.get('name')!r} has another name than the new title was made for")
    if name_taken(client, recipe, saved["newName"]):
        raise CleanupRefused(TAKEN)
    changes = {"name": saved["newName"],
               "extras": with_marker(recipe.get("extras"), FEATURE, marker_value("title", now()))}
    try:
        result = apply_change(client, store, recipe, changes, feature=FEATURE, dry_run=dry_run,
                              note={"unasked": True} if unasked else None, now=now)
    except HttpError as exc:
        if exc.status is None or exc.status in (401, 404) or exc.kind in (NETWORK, TIMEOUT):
            raise
        raise CleanupRefused(f"Mealie did not save the new name ({exc})") from None
    if not dry_run:
        titles.log(saved, "applied", now())
        titles.remove(recipe["id"])
        log.info("%r is now called %r", saved["name"], saved["newName"])
    return result


def reject(titles: TitleStore, recipe: dict, *, now: Callable[[], datetime] = utc_now) -> dict:
    saved = titles.get(recipe["id"])
    if not saved:
        raise CleanupRefused(f"No new title waiting for {recipe.get('name')!r}")
    titles.log(saved, "rejected", now())
    titles.remove(recipe["id"])
    return saved


def follow_rename(data_dir: Path, before: dict, after: dict) -> None:
    """Companion changed a recipe's name (or undid that): remember the old address, and let what waits for this
    recipe go on under the new name. Never a reason to call the write a failure."""
    from .step_names import NameSuggestionStore
    from .tagging import TagSuggestionStore
    from .waiting import TagQueue
    rid, slug, name = before["id"], after.get("slug"), after.get("name")
    try:
        if isinstance(slug, str) and slug and slug != before.get("slug"):
            Renames(data_dir).add(rid, before.get("slug") or "", slug)
        steps, tags = SuggestionStore(data_dir), TagSuggestionStore(data_dir)
        steps.moved(rid, before["updatedAt"], after["updatedAt"])
        tags.moved(before, after)
        for store in (steps, tags, NameSuggestionStore(data_dir)):
            saved = store.get(rid)
            if saved:
                store.save({**saved, "slug": slug, "name": name})
        TagQueue(data_dir).renamed(rid, name or "")
    except (OSError, ValueError, KeyError) as exc:
        log.warning("Could not look at what waits for %r after its new name (%s)", name, exc)
