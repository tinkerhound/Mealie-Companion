"""Title clean-up: take the words the owner listed out of recipe names ("Recipe", "Easy"), and make a title in
CAPITALS or with odd leftovers a calm one (title_calm.py). Plain rules, no AI.

Mealie makes a new web address (slug) from a new name, so old links to the recipe stop working.

    check    ->  new_title(name)  ->  no other recipe has that name?  ->  saved suggestion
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
from .store import _SAFE_ID, Renames, SnapshotStore, read_checked, utc_now, write_json
from .title_calm import calm_title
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


# Next to one of these a listed word is part of a sentence, so it stays: "So Easy", "Better Than Homemade", "Easy as Pie".
_LEANS_ON_PREVIOUS = {
    "a", "an", "and", "are", "as", "be", "extra", "is", "it", "it's", "like", "made", "me", "not", "or", "over", "really",
    "simply", "so", "super", "take", "tastes", "than", "that", "that's", "the", "too", "very"}
_LEANS_ON_NEXT = {
    "and", "as", "bake", "damn", "dang", "darn", "does", "i", "i've", "is", "of", "or", "over", "part", "peasy", "than",
    "thing", "to", "way", "you", "you'll"}
_PREPOSITIONS = {"by", "for", "from", "in", "of", "on", "to", "with"}  # nothing may be left hanging after one
# "Secret Recipe", "Grandma's Recipe": without the word there is no name
_OWNERS = {"classic", "family", "favorite", "favourite", "master", "my", "new", "old", "original", "our",
           "secret", "base", "your"}
_AFTER_RECIPE = {"and", "by", "for", "from", "on", "or", "step", "using", "with"}  # "Chicken Recipe with Rice"
_IDIOMS = {"disaster", "happiness", "love", "success", "trouble"}  # "Recipe for Success Bars"
_SUPERLATIVES = {"best", "ultimate"}
_BOAST = {"ever", "i've", "town", "universe", "world", "you'll"}  # "The Best Pie in Town"
_GLUE = "_#@/\\=*~®™©"
_LONGEST = 500  # characters; a longer name is not a title, and going through it takes long


def _plain(word: str) -> str:
    return word.replace("’", "'")


def _owner(word: str) -> bool:
    return word in _OWNERS or word.endswith("'s")


def _part_of_the_name(text: str, words: list, i: int, size: int, recipe_word: bool) -> bool:
    """Taking these words out would leave half a sentence behind."""
    start, end = words[i][0], words[i + size - 1][1]
    if (start and text[start - 1] in _GLUE) or (end < len(text) and text[end] in _GLUE):
        return True
    left, right = text[:start].rstrip(), text[end:].lstrip()
    if left and right and unicodedata.category(left[-1]) == unicodedata.category(right[0]) == "So":
        return True  # "★ The Best ★ Cookies"
    previous = next_ = gap_before = gap_after = None
    if i:
        previous, gap_before = _plain(words[i - 1][2]), text[words[i - 1][1]:start].strip()
    if i + size < len(words):
        next_, gap_after = _plain(words[i + size][2]), text[end:words[i + size][0]].strip()
    if gap_before in ("&", "+", "/") or (gap_before == "" and previous in _LEANS_ON_PREVIOUS):
        return True
    if recipe_word:
        if previous is not None and (gap_before in ("'", "’") or (gap_before == "" and _owner(previous))):
            return True
        second = _plain(words[i - 2][2]) if i > 1 else ""  # "America's Best Recipe", "An Easy Recipe"
        if second and (second in ("a", "an") or (previous == "best" and _owner(second))):
            return True
        return bool(previous and gap_after == "" and next_ not in _AFTER_RECIPE and not next_.isdigit())
    if gap_after in ("&", "+", "/") or (gap_after == "" and next_ in _LEANS_ON_NEXT):
        return True
    if gap_after == "" and (gap_before == "," or (previous is None and next_ in ("for", "in"))):
        return True
    return next_ is None and gap_before == "" and previous in _PREPOSITIONS


def _find(text: str, words: list, phrase: list[str], where: str) -> tuple[int, int] | None:
    """The part of ``text`` to cut for this phrase, or None."""
    size = len(phrase)
    for i in range(len(words) - size, -1, -1):  # from the end: "Recipe" goes off the end before the start is looked at
        part = words[i:i + size]
        if [w for _, _, w in part] != phrase or any(text[a[1]:b[0]].strip() for a, b in zip(part, part[1:])):
            continue
        first, count = i, size
        if not _SUPERLATIVES.isdisjoint(phrase) and any(_plain(w) in _BOAST for _, _, w in words[i + size + 1:]):
            continue
        if phrase[0] in _SUPERLATIVES:
            if i and words[i - 1][2] == "the" and not text[words[i - 1][1]:part[0][0]].strip():
                first, count = i - 1, size + 1  # "The Best Ever Brownies": the article goes with it
        start, end = words[first][0], words[first + count - 1][1]
        at_start, at_end = first == 0, first + count == len(words)
        if where != "anywhere" and not (at_start or at_end):
            continue
        recipe_word = phrase[-1] in _RECIPE_WORDS
        if _part_of_the_name(text, words, first, count, recipe_word):
            continue
        if at_start and not at_end and recipe_word:
            # "Recipe Box Cookies" keeps its word; "Recipe: Pancakes" and "Recipe for Pancakes" lose it
            rest = text[end:].lstrip()
            after = words[first + count:]
            if after[0][2] in ("for", "of") and not text[end:after[0][0]].strip():
                if len(after) > 1 and _plain(after[1][2]) in _IDIOMS:
                    continue
                end = after[0][1]
            elif not rest or rest[0] not in _SEPARATORS or after[0][2] in ("for", "of"):
                continue
        return start, end
    return None


def _cut(text: str, start: int, end: int) -> str:
    """``text`` without that part, with what is left tidied."""
    before, after = text[:start], text[end:]
    mark = re.match(r"\s*[!?.…]+(?=\s|$|[)\]}])", after)
    if mark and (not before.rstrip() or before.rstrip()[-1] in _SEPARATORS + _OPEN + ".!?…"):
        after = after[mark.end():]  # "Easy! Pancakes": the mark belonged to the word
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


def _is_copy_name(name: str, keep: str) -> bool:
    names = [(name or "").rstrip().casefold(), (name or "").rstrip(" -–—|,.:;!").casefold()]
    return any(end and n.endswith(end.casefold()) for end in (keep.strip(), "(Easy to follow)") for n in names)


def new_title(name: str, config) -> str:
    """The one new name that all title settings together give; ``name`` itself if there is nothing to change."""
    if _is_copy_name(name, config.easy_name):
        return name
    text = name
    for _ in range(4):  # a word that goes can leave something odd, and the other way round
        before = text
        if config.title_tidy:
            text = calm_title(text)
        text = clean_title(text, config.title_phrases, config.title_remove_where, keep=config.easy_name)
        if text == before:
            break
    return text


def clean_title(name: str, phrases: list[str], where: str = "ends", keep: str = "") -> str:
    """``name`` without the listed words and phrases; ``name`` itself if nothing sensible would come of it.
    ``keep``: what a name may end with that is never cut (the words behind an Easy to follow copy's name)."""
    if _is_copy_name(name, keep):
        return name
    if len(name or "") > _LONGEST:
        return name
    wanted = [[w for _, _, w in _words(unicodedata.normalize("NFC", p))] for p in phrases]
    wanted = sorted((p for p in wanted if p), key=lambda p: (len(p), len(" ".join(p))), reverse=True)
    old = unicodedata.normalize("NFC", name or "")
    text, changed = old, True
    while changed:
        changed = False
        words = _words(text)
        there = {w for _, _, w in words}
        for phrase in wanted:
            found = _find(text, words, phrase, where) if there.issuperset(phrase) else None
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
        return self._read(p)

    @staticmethod
    def _read(p: Path) -> dict | None:
        """A damaged file is put aside, so that it stops nothing else."""
        def fits(data: dict) -> None:
            if data["recipeId"] != p.stem or not all(isinstance(data[k], str) for k in ("name", "newName")):
                raise ValueError("the names do not fit")
        return read_checked(p, fits)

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
        return [data for p in sorted(self.root.glob("*.json")) if (data := self._read(p))]

    def was_rejected(self, recipe_id: str, name: str) -> bool:
        """A person rejected a new title for this very name."""
        folder = self.root / "log"
        return folder.is_dir() and any((read_checked(p, aside=False) or {}).get("name") == name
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


def finish_lost(data_dir: Path, recipe: dict, saved: dict, now: datetime) -> None:
    """The new name was saved but Mealie's answer never came: do now what follows a rename."""
    follow_rename(data_dir, {"id": recipe["id"], "slug": saved.get("slug"), "updatedAt": saved.get("basedOnUpdatedAt")},
                  recipe)
    store = TitleStore(data_dir)
    store.log(saved, "applied", now)
    store.remove(recipe["id"])


def follow_rename(data_dir: Path, before: dict, after: dict) -> None:
    """Companion changed a recipe's name (or undid that): remember the old address, and let what waits for this
    recipe go on under the new name. Never a reason to call the write a failure."""
    from .easy import EasyStore
    from .step_names import NameSuggestionStore
    from .tagging import TagSuggestionStore
    from .food_words import FoodWords
    from .waiting import TagQueue
    rid, slug, name = before["id"], after.get("slug"), after.get("name")
    try:
        if isinstance(slug, str) and slug and slug != before.get("slug"):
            Renames(data_dir).add(rid, before.get("slug") or "", slug)
        steps, tags = SuggestionStore(data_dir), TagSuggestionStore(data_dir)
        steps.moved(rid, before["updatedAt"], after["updatedAt"])
        tags.moved(before, after)
        for store in (steps, tags, NameSuggestionStore(data_dir), EasyStore(data_dir)):
            saved = store.get(rid)
            if saved:
                store.save({**saved, "slug": slug, "name": name})
        TagQueue(data_dir).renamed(rid, name or "")
        FoodWords(data_dir).renamed(rid, name or "", slug or "")
    except (OSError, ValueError, KeyError) as exc:
        log.warning("Could not look at what waits for %r after its new name (%s)", name, exc)
