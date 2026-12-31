"""Easy to follow: when the original or its copy is edited in Mealie, offer the same change for the other one.

Only facts count: an ingredient added, removed or with another amount or unit; a step added, removed or moved; another
amount, time or temperature. Wording, names, tags, pictures and Companion's own writes don't.

    look     the facts of both now, against the facts saved in the pair  ->  edits  ->  one item for each change
    approve  worked out again from the recipes as they are; still what the person saw?  ->  write the other recipe
             (shared write path)  ->  that change is settled
    leave    that change is settled, nothing written

Each change is an item of its own: one value or one ingredient, with the places that clearly say the same; steps added,
removed, moved or rewritten together; or the same thing changed in both recipes. To settle one, the saved facts become
the facts as they are now **without the changes that still wait** (``revert``), so those are found again just as before,
in any order of answers, after a restart and after another edit.

To the copy, a changed value is put into the copy's own step; only new, moved or rewritten steps, or a value without a
clear place there, are made again by the AI. To the original there is no AI: a changed value is replaced in the step it
came from, only when it is there exactly once.

Each value has its place: two that changed places are a change, and one is only written where it is certain that it is about
the same thing (``easy_values.placed``, ``astray``, ``unplaced``); else a person does it by hand. A pair where they changed places
already, from before this was looked at, waits as ``apart``.

The lines that Companion put above steps of the copy (``easy_notes``) are no facts. A change that is written to the copy brings them along, and its
card shows it. When an edit makes one of them wrong and nothing would be written to the copy for it, taking that line off is an item
of its own (``_own_lines``), with the same yes, the same write and the same "auto".

The saved facts are ``pair["sync"]`` in ``easy-pairs.json``; what waits is ``<data>/easy-sync/<original id>.json``.
"""

from __future__ import annotations

import copy
import difflib
import hashlib
import json
import re
import uuid
from collections import Counter
from datetime import datetime
from pathlib import Path
from typing import Callable

from . import cleanup_checks as checks
from . import easy, easy_notes, easy_prep, easy_words, nots, same_recipes, step_times
from .ai import AiBadReply, AiClient, AiUnavailable
from .cleanup_feature import CleanupRefused, Outdated, SuggestionRejected, ingredient_line
from .easy_values import (UNIT_WORDS, UNITS, Value, amounts_said, astray, beside, clause, differ, in_order, is_size, left, mismatch, of_another, other_thing, placed, same_thing, same, shuffled, subject, things,
                          unit_of, unplaced, values)
from .log import get_logger
from .mealie import MealieClient
from .mixed_numbers import spoken, unmarked
from .store import _SAFE_ID, SnapshotStore, file_lock, read_checked, utc_now, write_json
from .step_names import _words
from .writer import WORDS, apply_change, has_tag, refuse_left_alone

log = get_logger("easy")
FEATURE = "easy-sync"
TO_COPY, TO_ORIGINAL = "to-copy", "to-original"
MODES = ("ask", "off", "auto")
WHERE = (TO_COPY, TO_ORIGINAL, "both")
TARGET = {TO_COPY: "copy", TO_ORIGINAL: "original"}
SOURCE = {TO_COPY: "original", TO_ORIGINAL: "copy"}
WAY_WORDS = {TO_COPY: "the copy", TO_ORIGINAL: "the original"}
BY_HAND = "Please make this change by hand in Mealie."
SIMILAR = 0.35  # of the words, for two steps to be the same step
CLEAR = 0.6  # below this it may be another step: auto asks
OWN_LOST = "A step of the copy with your own words in it would be written anew, and your words would be lost."
NEARLY = 0.12  # as good a fit as another one
PART_OF = 0.6  # of a step's words are in another one: it was split off or joined to it
_PREHEAT_KINDS = ("preheat", "oven")
KINDS = ("amounts", "times", "temps")
OWN_LINES = "copy|own-lines"  # the key of the item about Companion's own lines
MOST_KEPT = 100  # of those that someone left as they are


class Later(Exception):
    """The AI is needed and can't be asked right now."""


# --- the facts of one ingredient line -------------------------------------------------------------

_NOT_FOOD = {"of", "a", "an", "the", "large", "medium", "small", "big", "fresh", "ripe", "about", "approximately", "von"}
_LEADING = re.compile(r"^\s*(?:(?:about|approximately|roughly|etwa|ca\.?)\s+)?"
                      r"((?:\d+(?:[.,]\d+)?(?:\s*/\s*\d+)?(?:\s*(?:-|–|to\b)\s*|\s+)?)+|(?:a|an|one)\s+)?", re.I)


def _amounts(text: str) -> list[float]:
    return sorted(round(float(v), 2) for v in checks.numbers(text))


def _food_words(text: str) -> list[str]:
    return sorted({_one(w) for w in _words(text) if w not in _NOT_FOOD and not w.isdigit()})


def _one(word: str) -> str:
    """"tomatoes" -> "tomato", "berries" -> "berry", "eggs" -> "egg"."""
    if word.endswith("ies") and len(word) > 4:
        return word[:-3] + "y"
    if word.endswith("oes") and len(word) > 4:
        return word[:-2]
    return word.rstrip("s") or word


def line_facts(ing: dict) -> dict:
    """What a line says, the same whether it is still text or parsed: amounts, unit and the words of the food."""
    food = ((ing.get("food") or {}).get("name") or "").strip()
    food = food or ((ing.get("referencedRecipe") or {}).get("name") or "").strip()  # a sub-recipe
    unit = ((ing.get("unit") or {}).get("name") or "").strip()
    unit = unit if unit.rstrip(".") in ("T", "t") else unit.casefold()
    quantity = round(float(ing.get("quantity") or 0), 2)
    note = " ".join(str(ing.get("note") or "").split())
    parsed = bool(food or unit or quantity)
    if parsed:
        amount = [quantity] if quantity else []
        sizes = _amounts(note)
        name = food or easy_prep._food_of(note.split(",")[0]) or note
        plural = ((ing.get("unit") or {}).get("pluralName") or "").strip().casefold() if quantity > 1 else ""
        said = f"{quantity:g} {plural or unit}".strip() if quantity else unit
        raw = " ".join(x for x in (said, food, note) if x)
    else:
        raw = note or " ".join(str(ing.get("originalText") or ing.get("display") or "").split())
        clean = " ".join(checks._clean(spoken(unmarked(raw))).split())
        sizes = _amounts(" ".join(a or b for a, b in re.findall(  # "2 pounds (905 g)", "2 lb/905 g"
            r"\(([^)]*)\)|[^\W\d_]\s*/\s*(?=\d)([^,(]*)", clean)))
        head = re.sub(r"\([^)]*\)", " ", clean).split(",")[0]
        found = _LEADING.match(head)
        lead = " ".join((found.group(1) or "").split())
        amount = [1.0] if lead.lower() in ("a", "an", "one") else _amounts(lead)
        name = head[found.end():].strip()
        said = lead
    words = name.split()
    for k, word in enumerate(words):  # "3 garlic cloves", "2 cups flour"
        if not unit or (unit_of(unit) or unit) == unit_of(word):
            known = unit_of(word)
            if known and len(words) > 1:
                unit, said = unit or known, f"{said} {word}".strip() if not parsed else said
                words = words[:k] + words[k + 1:]
                break
    if words and words[0].casefold() == "of":
        words = words[1:]
    name = " ".join(words)
    return {"ref": ing.get("referenceId") or "", "amount": amount, "unit": unit_of(unit) or unit.rstrip("s"),
            "food": _food_words(name), "name": name, "said": said, "sizes": sizes, "raw": raw,
            "parsed": parsed, "note": note, "from": " ".join(str(ing.get("originalText") or "").split())}


def _same_line(old: dict, new: dict) -> bool:
    if old["unit"] == "t" and new["unit"] in ("tsp", "tbsp"):  # saved before "T" and "t" were told apart
        old = {**old, "unit": new["unit"]}
    if old["sizes"] and new["sizes"] and not (set(old["sizes"]) <= set(new["sizes"])
                                              or set(new["sizes"]) <= set(old["sizes"])):
        return False
    if not old["parsed"] and not new["parsed"]:  # "2 pounds or 905 g", "9x13-inch pan"
        rows = [[v.row for v in values(line["raw"])["amounts"] if v.size or v.second] for line in (old, new)]
        if not same(*rows):
            return False
    # parsed since: Mealie may call the food or the unit by another name
    since = next(((a, b) for a, b in ((old, new), (new, old))
                  if not a["parsed"] and b["parsed"] and b["from"] == a["raw"]), None)
    if old["amount"] != new["amount"]:
        text, line = since or (None, None)
        # "2-3 cloves" becomes one of the two, "a pinch" no number
        if not since or not (len(text["amount"]) == 2 and line["amount"] and set(line["amount"]) <= set(text["amount"])
                             or text["amount"] == [1.0] and not line["amount"]
                             and text["said"].split()[:1] in (["a"], ["an"])):
            return False
    if old["unit"] != new["unit"] and {old["unit"], new["unit"]} <= set(UNIT_WORDS):  # two units we know
        return False
    return bool(since) or old["unit"] == new["unit"] and old["food"] == new["food"]


def match_lines(old: list[dict], new: list[dict]) -> dict[int, int]:
    """new position -> old position: by reference id, else by what the line says."""
    found: dict[int, int] = {}
    free = set(range(len(old)))
    for test in (lambda a, b: a["ref"] and a["ref"] == b["ref"], _same_line, lambda a, b: a["food"] == b["food"]):
        for n, line in enumerate(new):
            if n in found:
                continue
            k = next((k for k in sorted(free) if test(old[k], line)), None)
            if k is not None:
                found[n] = k
                free.remove(k)
    return found


# --- warnings -------------------------------------------------------------------------------------

# A sentence of a step with one of these words is a warning: any change to it goes to a person.
_WARN = re.compile(r"\b(?:do not|don[’']t|never|careful\w*|caution|warning|hot|burn(?:s|t|ed|ing)?|gloves?|allerg\w*|"
                   r"contains?|at least|must|safe(?:ly|ty)?|raw|nicht|nie|niemals|vorsicht(?:ig)?|achtung|hei(?:ß|ss)\w*|"
                   r"verbrenn\w*|anbrenn\w*|handschuh\w*|enthält|mindestens|muss|müssen|keinesfalls|kerntemperatur)\b",
                   re.I)
# Here the number is the warning itself. Elsewhere a changed number is an amount or a time, not the warning.
_LIMIT = re.compile(r"\b(?:at least|must|safe|mindestens|muss|müssen|kerntemperatur)\b", re.I)


def warnings_of(text: str, *, numbers: bool = False) -> list[tuple[str, str]]:
    """(what is compared, the sentence) for each warning. ``numbers``: every number counts."""
    out = []
    for sentence in re.split(r"(?<=[.!?;])\s+|\n+", text or ""):
        if not _WARN.search(sentence):
            continue
        key = sentence if numbers else re.sub(r"\([^()]*\d[^()]*\)", " ", sentence)  # "(240 ml)"
        key = key.casefold().replace("’", "'")
        if not (numbers or _LIMIT.search(sentence)):
            key = re.sub(r"(?:\d+(?:[.,/]\d+)*|[¼½¾⅓⅔⅛])(?:\s*(?:\d+/\d+|[¼½¾⅓⅔⅛]))?", "#", key)
            key = re.sub(r"(#\s*[^\W\d_]+?)s\b", r"\1", key)  # "1 cup", "2 cups"
        out.append((" ".join(re.findall(r"[\w#°']+", key)), sentence.strip()))
    return out


def _warning_change(old: str, new: str) -> str:
    """"“before” -> “after”" for the warnings that are not the same, or ""."""
    a, b = warnings_of(old), warnings_of(new)
    if sorted(k for k, _ in a) == sorted(k for k, _ in b):
        return ""

    def said(these: list, those: list) -> str:
        left, out = [k for k, _ in those], []
        for key, sentence in these:
            if key in left:
                left.remove(key)
            else:
                out.append(f"“{sentence}”")
        return " ".join(out) or "none"

    return f"{said(a, b)} -> {said(b, a)}"


# --- the facts of one step ------------------------------------------------------------------------


def step_facts(step: dict) -> dict:
    text = easy.plain_step(step.get("text") or "")[0]
    return {"text": text, "raw": step.get("text") or "",
            **{kind: [v.row for v in rows] for kind, rows in values(text).items()}}


def _same_facts(a: dict, b: dict) -> bool:
    return all(_same_kind(a, b, kind) for kind in KINDS)


def _same_kind(a: dict, b: dict, kind: str) -> bool:
    """The same values, each about the same thing: "2 minutes, then 20 minutes" is not "20 minutes, then 2 minutes"."""
    if not same(a[kind], b[kind]):
        return False
    if not a[kind] or a["text"] == b["text"]:
        return True
    rows = [[x for x in _rows([s["text"]]) if x[0] == kind] for s in (a, b)]
    alone = [[x for x in these if things(x[2]) and not any(x[1] == y[1] and same_thing(x[2], y[2]) for y in those)] for these, those in (rows, rows[::-1])]
    if any(x[1] == y[1] for x in alone[0] for y in alone[1]):
        return False  # of another food now
    if len(a[kind]) < 2:
        return True
    ordered = in_order(a[kind], b[kind])
    return (ordered or [x[0] for x in a[kind]] != [x[0] for x in b[kind]]) and not astray(*_both_placed(a, b, kind))


def _both_placed(a: dict, b: dict, kind: str) -> list[list[tuple]]:
    return [placed([x["text"]], kind, near=False) for x in (a, b)]


def _other_things(a: dict, b: dict, kind: str) -> bool:
    """The values stand beside other words now: "2 cups milk and 1 cup cream" -> "4 cups cream and 3 cups milk", or
    "2 cups milk" -> "3 cups cream". Then a value alone does not say what was changed."""
    before, after = _both_placed(a, b, kind)
    if len(before) == len(after) and any(differ(x[0], y[0]) and other_thing(clause(a["text"], x[0]), clause(b["text"], y[0])) for x, y in zip(before, after)):
        return True
    return shuffled(before, after) or kind == "amounts" and len(before) == len(after) and any(
        differ(x[0], y[0]) and x[1] and y[1] and not x[1] & y[1] for x, y in zip(before, after))


def _alike(a: dict, b: dict) -> float:
    return difflib.SequenceMatcher(None, _words(a["text"]), _words(b["text"]), autojunk=False).ratio()


def _fit(a: dict, b: dict) -> float:
    """How well two steps fit as one that was edited. 0: they are about something else. All of a step in a longer one counts
    nearly as much as the same words, so that a sentence more does not make it another step; the same values count too."""
    if other_thing(a["text"], b["text"], nothing_shared=not any(s[kind] for s in (a, b) for kind in KINDS)):
        return 0
    words = [_words(s["text"]) for s in (a, b)]
    shared = sum(m.size for m in difflib.SequenceMatcher(None, *words, autojunk=False).get_matching_blocks())
    like = max(2 * shared / max(sum(map(len, words)), 1), 0.9 * shared / min(map(len, words)) if shared > 2 else 0)
    said = [Counter((kind, str(row[0])) for kind in KINDS for row in s[kind]) for s in (a, b)]
    few = min(sum(x.values()) for x in said)
    return like + (0.3 * sum((said[0] & said[1]).values()) / few if few else 0) + (0.05 if _same_facts(a, b) else 0) if like >= SIMILAR else 0


def match_steps(old: list[dict], new: list[dict]) -> dict[int, int]:
    """new position -> old position. All steps together: the pairs that fit best. When another step fits about as well, it is
    not certain which one was changed, and neither is it (``two_fits``). Then, between the same neighbours, a step that was
    only put in other words."""
    fits = {(n, k): _fit(a, b) for n, b in enumerate(new) for k, a in enumerate(old)}

    def worth(n: int | None, k: int | None) -> float:
        fit = 0 if n is None or k is None else fits[n, k]
        return fit and fit - 0.001 * abs(n - k)

    found: dict[int, int] = {}
    for n, k in sorted(fits, key=lambda at: -worth(*at)):
        if fits[n, k] and n not in found and k not in found.values():
            found[n] = k
    better = True
    while better:  # two pairs that are worth more the other way round
        better = False
        at: list[tuple] = [*found.items(), *((n, None) for n in range(len(new)) if n not in found),
                           *((None, k) for k in range(len(old)) if k not in found.values())]
        for x, (n, k) in enumerate(at):
            for m, j in at[:x]:
                if worth(n, j) + worth(m, k) > worth(n, k) + worth(m, j) + 1e-6:
                    for one in {n, m} - {None}:
                        found.pop(one, None)
                    found.update({a: b for a, b in ((n, j), (m, k)) if worth(a, b)})
                    better = True
                    break
            if better:
                break
    free = [n for n in range(len(new)) if n not in found], [k for k in range(len(old)) if k not in found.values()]
    for n, k in list(found.items()):
        if not _same_facts(old[k], new[n]) and any(
                fits[pair] > fits[n, k] - NEARLY and _alike(this, other) >= 0.5 and not other_thing(this["text"], other["text"])
                for pair, this, other in [*(((m, k), new[n], new[m]) for m in free[0]), *(((n, j), old[k], old[j]) for j in free[1])]):
            del found[n]
        elif not _same_facts(old[k], new[n]) and any(
                _rows([part["text"]]) and _holds(whole, part)
                for part, others in ((old[k], [s for m, s in enumerate(new) if m != n]), (new[n], [s for j, s in enumerate(old) if j != k])) for whole in others):
            del found[n]  # another step still says all of it
    for n, step in enumerate(new):
        if n in found:
            continue
        low = max((found[m] for m in found if m < n), default=-1)
        high = min((found[m] for m in found if m > n), default=len(old))
        k = next((k for k in range(low + 1, high) if k not in found.values() and _same_facts(old[k], step)
                  and not other_thing(old[k]["text"], step["text"])), None)
        if k is not None:
            found[n] = k
    return found


def two_fits(old: list[dict], new: list[dict], found: dict[int, int]) -> str:
    """Why it can't be told which step was changed, or "": a step that was left without a partner could well have one."""
    for n, step in enumerate(new):
        if n not in found and any(k not in found.values() and _fit(was, step) for k, was in enumerate(old)):
            return f"More than one step could be the one that is step {step.get('at', n) + 1} now, so it is not certain what was changed"
    return ""


def _said_words(step: dict) -> set[str]:
    return {w for w in _words(step["text"]) if len(w) >= 3 and w not in easy._STOP | easy._ARTICLES}


def _in(part: dict, whole: dict) -> bool:
    """Most of what ``part`` says is in ``whole``."""
    words = _said_words(part)
    return len(words) > 1 and len(words & _said_words(whole)) / len(words) >= PART_OF


def _holds(whole: dict, part: dict) -> bool:
    """``whole`` says all of ``part``: its words, and the same values about the same thing."""
    theirs, words = _rows([whole["text"]]), _said_words(part)
    return len(words & _said_words(whole)) >= PART_OF * len(words) and all(_says(theirs, row) for row in _rows([part["text"]]))


def _tells(whole: dict, part: dict) -> bool:
    """As ``_holds``, but each sentence within one sentence, not with its verb from here and its number from there."""
    said = _parts([whole])
    return _holds(whole, part) and all(any(_holds(x, s) for x in said) for s in _parts([part]))


def _same_values(whole: dict, part: dict) -> bool:
    """``whole`` still says every value of ``part`` (which has one), maybe in other words."""
    rows, theirs = _rows([part["text"]]), _rows([whole["text"]])
    return bool(rows) and all(_says(theirs, row) for row in rows)


def _rows(texts: list[str]) -> list[tuple[str, str, str]]:
    """Every value in these steps: (kind, value, the words it belongs to)."""
    return [(kind, str(v.row[0]), clause(text, v)) for text in texts for kind, some in values(text).items() for v in some]


def _says(rows: list[tuple], row: tuple) -> bool:
    return any(x[:2] == row[:2] and not other_thing(x[2], row[2]) for x in rows)


def reshaped(old: list[dict], new: list[dict], found: dict[int, int]) -> set[int]:
    """The new positions that a step was split into, or that two were joined to."""
    out: set[int] = set()
    for n, step in enumerate(new):  # split off a step that goes on as another one
        if n not in found:
            for m, k in found.items():
                if _in(step, old[k]) and not _in(step, new[m]):
                    out |= {n, m}
    for k, step in enumerate(old):  # joined to another one
        if k not in found.values():
            out |= {n for n, s in enumerate(new) if _in(step, s) and not (n in found and _in(step, old[found[n]]))}
    return out


def _stayed(found: dict[int, int]) -> set[int]:
    """The new positions that keep their order (the longest rising run of old positions); the others moved."""
    best: list[list[int]] = []
    for n in sorted(found):
        chain = max((c for c in best if found[c[-1]] < found[n]), key=len, default=[])
        best.append(chain + [n])
    return set(max(best, key=len, default=[]))


# --- a snapshot and what differs ------------------------------------------------------------------


def snap(recipe: dict) -> dict:
    """``at``: the place in the recipe as it is now (not saved)."""
    lines = [{**line_facts(i), "at": n} for n, i in enumerate(recipe.get("recipeIngredient") or [])]
    return {"lines": [f for f in lines if f["raw"]],
            "steps": [{**step_facts(s), "at": n} for n, s in enumerate(recipe.get("recipeInstructions") or [])]}


def _uid() -> str:
    return uuid.uuid4().hex[:10]


def _found(old: list[dict], new: list[dict]) -> dict[int, int]:
    """new position -> old position: by the ``uid`` when it is known already which step is which (``carried``)."""
    if new and all(s.get("uid") for s in old + new):
        at = {s["uid"]: k for k, s in enumerate(old)}
        return {n: at[s["uid"]] for n, s in enumerate(new) if s["uid"] in at}
    return match_steps(old, new)


def _said(line: dict) -> str:
    return line["said"] or "no amount"


def _sizes_said(line: dict) -> str:
    """The amount of a line with its second size: "2 pounds (905 g)"."""
    first = next(iter(values(_line_text(line))["amounts"]), None)
    return first.said if first and first.second and first.said.startswith(line["said"]) else _said(line)


def _restep(step: dict, text: str) -> dict:
    return {**step, **step_facts({"text": text})}


def _without(step: dict, was: dict, spots: list[tuple[str, int]]) -> dict | None:
    """``step`` with these values (kind, which one) as they were in ``was``. None: that can't be done."""
    for kind, i in spots:
        rows, before = values(step["raw"])[kind], values(was["raw"])[kind]
        if i >= len(rows) or i >= len(before):
            return None
        made, _ = _put_in(step["raw"], rows[i], rows[i], before[i])
        if made is None:
            return None
        step = _restep(step, _edited(step["raw"], made))
    return step


def _edited(text: str, made: list[tuple[int, int, str]]) -> str:
    for start, end, said in sorted(made, reverse=True):
        text = text[:start] + said + text[end:]
    return text


def _split(was: dict, step: dict, moved: bool = False) -> list[tuple[str, int]] | None:
    """The values (kind, which one) that are other ones now, when each is a change of its own. None: only the step as
    a whole can be taken, for example with a value more or less, or a warning in other words. ``moved``: also values that changed places."""
    old, new = values(was["raw"]), values(step["raw"])
    spots: list[tuple[str, int]] = []
    for kind in KINDS:
        if [v.row for v in old[kind]] != was[kind] or [v.row for v in new[kind]] != step[kind]:
            return None  # markup or a picture is in the way
        if _same_kind(was, step, kind):
            continue
        if len(old[kind]) != len(new[kind]) or not moved and _moved(was, step, kind) or _other_things(was, step, kind):
            return None
        spots += [(kind, i) for i, (a, b) in enumerate(zip(old[kind], new[kind])) if differ(a, b)]
    if not spots:
        return None
    for spot in spots:  # each one on its own changes nothing else
        alone = _without(step, was, [spot])
        if alone is None or any(len(alone[kind]) != len(step[kind]) or any(
                a != b for i, (a, b) in enumerate(zip(alone[kind], step[kind])) if (kind, i) != spot) for kind in KINDS):
            return None
    rest = _without(step, was, spots)
    if rest is None or not _same_facts(was, rest) or _warning_change(was["text"], rest["text"]) \
            or _alike(was, rest) < CLEAR:
        return None
    return spots


def _moved(was: dict, step: dict, kind: str) -> bool:
    return not _same_kind(was, step, kind) and len(was[kind]) == len(step[kind]) and (
        _changed_places([x[0] for x in was[kind]], [x[0] for x in step[kind]]) or same(was[kind], step[kind]))


def _step_lines(n: int, was: dict, step: dict) -> list[str]:
    out = []
    for kind in KINDS:
        if not _same_kind(was, step, kind):
            before, after = left(was[kind], step[kind]), left(step[kind], was[kind])
            if _moved(was, step, kind):
                before, after = [x[1] for x in was[kind]], [x[1] for x in step[kind]]
                if before == after:  # the words around them did
                    before, after = [f"“{was['text']}”"], [f"“{step['text']}”"]
            elif kind == "temps" and any(easy._is_preheat(x["text"]) and not easy.only_preheat(x["text"]) for x in (was, step)) \
                    and easy._is_preheat(was["text"]) != easy._is_preheat(step["text"]):  # it heats the oven and does something else: a temperature alone does not say that
                before, after = [f"“{was['text']}”"], [f"“{step['text']}”"]
            out.append(f"Step {n + 1}: {', '.join(before) or 'nothing'} -> {', '.join(after) or 'nothing'}")
    if change := _warning_change(was["text"], step["text"]):
        out.append(f"Step {n + 1}: the warning changed: {change}")
    return out


LINE, NEW_LINE, GONE_LINE, VALUE, STEP, ORDER = "line", "new line", "gone line", "value", "step", "steps"
APART = "apart"  # the two said the same values in another order before this was looked at


def _alike_words(a: set, b: set) -> bool:
    return bool(a and b) and (a <= b or b <= a)


def _came_and_went(old: list[dict], new: list[dict], e: dict) -> tuple[list, list]:
    """(what the steps of this edit say now and did not say, what they said and don't now): (kind, the words beside it)."""
    before, after = ([old[e["k"]]], [new[e["n"]]]) if e["what"] == STEP else (
        [old[k] for k in e["gone"]] + [old[e["was_at"][n]] for n in e["loose"] if n in e["was_at"]], [new[n] for n in e["loose"]])
    sides = [[(kind, x[0].key, x[1]) for kind in KINDS for x in placed([s["raw"] for s in steps], kind, near=False) if x[1]]
             for steps in (after, before)]
    def many(rows: list, row: tuple) -> int:
        return sum(x[:2] == row[:2] and _alike_words(x[2], row[2]) for x in rows)

    return tuple([(row[0], row[2]) for row in one if many(one, row) > many(other, row)]
                 for one, other in (sides, sides[::-1]))


def _misses(rows: list[tuple], row: tuple, others: list[tuple]) -> bool:
    """``others`` say this value, and ``rows`` don't, or not as often without a word about what it is of."""
    fits = [[x[2] for x in some if x[:2] == row[:2] and not other_thing(x[2], row[2])] for some in (rows, others)]
    return len(fits[0]) < (len(fits[1]) if things(row[2]) else min(len(fits[1]), 1)) and not any(same_thing(x, row[2]) for x in fits[0])


def _new_and_gone(old: list[dict], new: list[dict], e: dict) -> list[list[tuple]]:
    """[what the steps of this edit say now and did not say, what they said and don't now], as ``_rows``."""
    now, was = ([new[e["n"]]], [old[e["k"]]]) if e["what"] == STEP else (
        [new[n] for n in e["loose"]], [old[k] for k in e["gone"]] + [old[e["was_at"][n]] for n in e["loose"] if n in e["was_at"]])
    now, was = (_rows([s["text"] for s in steps]) for steps in (now, was))
    return [[x for x in these if not _says(those, x)] for these, those in ((now, was), (was, now))]


def _taken_over(old: list[dict], new: list[dict], some: list[dict]) -> set[int]:
    """The steps with another value that say now what another step said before: "Bake for 2 minutes" -> "Bake the cake for 30
    minutes", and the cake is gone from the step before it. Then the values are not other ones, they are of something else."""
    went = [x for e in some if e["what"] in (STEP, ORDER) for x in _came_and_went(old, new, e)[1]]
    out = set()
    for e in some if went else ():
        if e["what"] == VALUE:
            was, now = (beside(s["raw"], values(s["raw"])[e["kind"]][e["i"]], e["kind"]) for s in (old[e["k"]], new[e["n"]]))
            if any(kind == e["kind"] and about & (now - was) for kind, about in went):
                out.add(e["n"])
    return out


def edits(old: dict, new: dict, side: str = "") -> list[dict]:
    """What another cook would notice, each change on its own, in plain words (``lines``). ``n`` and ``k``: the place in
    ``new`` and in ``old``. The ``key`` stays the same while other changes are answered."""
    out: list[dict] = []

    def add(key: str, what: str, lines: list[str], says: object = None, **more) -> None:
        out.append({"key": f"{side}|{key}", "side": side, "what": what, "lines": lines,
                    "says": lines if says is None else says, **more})

    found = match_lines(old["lines"], new["lines"])
    for n, line in enumerate(new["lines"]):
        if n not in found:
            add(f"new:{line['ref'] or line['raw']}", NEW_LINE, [f"New ingredient: {line['raw']}"], n=n, ref=line["ref"])
            continue
        was = old["lines"][found[n]]
        if _same_line(was, line):
            continue
        name = line["name"][:1].upper() + line["name"][1:]
        said = (f"{name}: {_sizes_said(was)} -> {_sizes_said(line)}"
                if was["food"] == line["food"] and _said(was) != _said(line) else
                f"Ingredient changed: “{was['raw']}” -> “{line['raw']}”")
        add(f"line:{was['ref'] or was['raw']}", LINE, [said], n=n, k=found[n], ref=line["ref"], was=was["ref"])
    for k, line in enumerate(old["lines"]):
        if k not in found.values():
            add(f"line:{line['ref'] or line['raw']}", GONE_LINE, [f"Ingredient removed: {line['raw']}"], k=k,
                was=line["ref"])

    before, after = old["steps"], new["steps"]
    found = _found(before, after)
    stayed = _stayed(found)
    gone = [k for k in range(len(before)) if k not in found.values()]
    loose = reshaped(before, after, found) | {n for n in range(len(after)) if n not in found}
    order: list[str] = []
    for n, step in enumerate(after):
        if n not in found:
            order.append(f"New step after step {n}" if n else "New first step")
            if change := _warning_change("", step["text"]):
                order.append(f"Step {n + 1}: the warning changed: {change}")
            continue
        was = before[found[n]]
        if was.get("apart"):
            add(f"apart:{was.get('uid') or found[n]}", APART, [f"Step {n + 1}: here “{ours}”, in the copy “{theirs}”"
                                                              for ours, theirs, _ in was["apart"]], n=n, k=found[n])
        if n not in stayed:
            order.append(f"Step {found[n] + 1} moved to place {n + 1}")
        if n in loose:
            order += _step_lines(n, was, step)
            continue
        if _same_facts(was, step) and not _warning_change(was["text"], step["text"]):
            continue
        uid, spots = was.get("uid") or found[n], _split(was, step)
        if spots is None:
            add(f"step:{uid}", STEP, _step_lines(n, was, step), [was["text"], step["text"]], n=n, k=found[n])
        for kind, i in spots or []:
            a, b = was[kind][i], step[kind][i]
            lines = [f"Step {n + 1}: {a[1]} -> {b[1]}"]
            if change := _warning_change(_without(step, was, [(kind, i)])["text"], step["text"]):
                lines.append(f"Step {n + 1}: the warning changed: {change}")
            add(f"step:{uid}:{kind}:{i}", VALUE, lines, [a[1], b[1]], n=n, k=found[n], kind=kind, i=i, a=a, b=b)
    for k in gone:
        order.append(f"Step {k + 1} removed")
        if change := _warning_change(before[k]["text"], ""):
            order.append(f"Step {k + 1}: the warning changed: {change}")
    if order:
        add("steps", ORDER, order, [[after[n]["text"] for n in sorted(loose)], [before[k]["text"] for k in gone],
                                    [before[found[n]]["text"] for n in found if n not in stayed]],
            loose=sorted(loose), gone=gone, was_at=dict(found),
            plain=not any(n in loose or n not in stayed for n in found))
    for n in sorted(_taken_over(before, after, out)):
        out = [e for e in out if not (e["what"] == VALUE and e["n"] == n)]
        was, step = before[found[n]], after[n]
        add(f"step:{was.get('uid') or found[n]}", STEP, _step_lines(n, was, step), [was["text"], step["text"]], n=n, k=found[n])
    return out


def differences(old: dict, new: dict) -> list[str]:
    """All of it in plain words. Empty: only wording."""
    return [line for e in edits(old, new) for line in e["lines"]]


def revert(new: dict, old: dict, rest: list[dict]) -> dict | None:
    """``new`` as it was before the edits ``rest`` (from ``old`` to ``new``), and everything else of it as it is."""
    steps, lines = list(new["steps"]), list(new["lines"])
    for e in rest:
        if e["what"] == VALUE:
            made = _without(steps[e["n"]], old["steps"][e["k"]], [(e["kind"], e["i"])])
            if made is None:
                return None
            steps[e["n"]] = made
        elif e["what"] == STEP:
            was = old["steps"][e["k"]]
            steps[e["n"]] = {**steps[e["n"]], **{x: was[x] for x in ("text", "raw", *KINDS)}}
        elif e["what"] == APART:
            steps[e["n"]] = {**steps[e["n"]], "apart": old["steps"][e["k"]]["apart"]}
        elif e["what"] == LINE:
            lines[e["n"]] = old["lines"][e["k"]]
    order = next((e for e in rest if e["what"] == ORDER), None)
    if order:
        there = {s["uid"]: s for n, s in enumerate(steps) if n not in order["loose"]}
        back = [there.get(was["uid"], was) for was in old["steps"] if was["uid"] not in order.get("dropped", ())]
        for n in order.get("ours", ()):  # put there by Companion since: behind the step it stands behind
            before = next((m for m in range(n - 1, -1, -1) if any(s is steps[m] for s in back)), None)
            at = 0 if before is None else next(k for k, s in enumerate(back) if s is steps[before]) + 1
            back.insert(at, steps[n])
        steps = back
    new_ones = {e["n"] for e in rest if e["what"] == NEW_LINE}
    kept = [line for n, line in enumerate(lines) if n not in new_ones]
    for e in sorted((e for e in rest if e["what"] == GONE_LINE), key=lambda e: e["k"]):
        refs = [x["ref"] for x in kept]
        before = next((refs.index(x["ref"]) for x in reversed(old["lines"][:e["k"]]) if x["ref"] in refs), -1)
        kept.insert(before + 1, old["lines"][e["k"]])
    return {**new, "steps": steps, "lines": kept}


# --- the saved facts of a pair --------------------------------------------------------------------

VERSION = 2  # of pair["sync"]: each step has a "uid", and "from" of a step of the copy is one
READS = 3  # how amounts and times are read (3: "1 and a half hours", "1 T"): what an earlier build saved is read again from its text


def _stripped(side: dict) -> dict:
    return {**side, **{part: [{k: v for k, v in x.items() if k != "at"} for x in side[part]]
                       for part in ("lines", "steps")}}


def first_baseline(original: dict, copy_recipe: dict, items: list[dict]) -> dict:
    base = {"original": snap(original), "copy": snap(copy_recipe)}
    for step, i in zip(base["copy"]["steps"], items):
        step["from"], step["kind"] = i["from"], i["kind"] if i["kind"] in _PREHEAT_KINDS else ""
    made = easy_notes.made_for(items, original, copy_recipe)
    return _numbered_steps({**base, "refs": {a: b for a, (b, _) in easy.line_pairs(original, copy_recipe).items()}, **({"lines": made} if made else {})})


def is_current(sync: dict | None) -> bool:
    return bool(sync) and sync.get("v") == VERSION and sync.get("reads") == READS


def _read_again(side: dict) -> dict:
    """A saved snapshot with its texts read as they are read now."""
    def unit(saved: str) -> str:  # "tbsp." is "tbsp" now. A "t." was either spoon: see ``_same_line``
        plain = saved.rstrip(".")
        return plain if plain == "t" else saved if plain == saved else unit_of(plain) or saved

    return {**side, "steps": [{**s, **step_facts({"text": s["raw"]})} for s in side["steps"]],
            "lines": [{**x, "unit": unit(x["unit"])} if x["parsed"] else {**line_facts({"note": x["raw"]}), **{k: x[k] for k in x if k in ("ref", "at", "note", "from")}}
                      for x in side["lines"]]}


def _flat(steps: list[dict], uid: str, kind: str, near: bool = True, oven: bool = False) -> list[tuple]:
    """What the copy's steps that came from this one say, in order (``placed``), without the lines about the oven."""
    return placed([s["raw"] for s in steps if s.get("from") == uid and (oven or s.get("kind") not in _PREHEAT_KINDS)], kind, near)


def _apart(step: dict, steps: list[dict], oven: str = "") -> list[list[str]]:
    """[what this step of the original says, what the copy says, the kind] when the values clearly changed places in one of them."""
    out = []
    for kind in KINDS:
        ours, theirs = placed([step["raw"]], kind), _flat(steps, step["uid"], kind)
        wrong = True in astray(ours, theirs).values()
        if kind == "temps" and oven and not wrong:  # the oven is heated for another part of the step
            lines = [x for s in steps if s.get("from") == step["uid"] and s.get("kind") in _PREHEAT_KINDS for x in placed([s["raw"]], kind)]
            keys = [str(x[0].row[0]) for x in ours]
            first = {str(v.row[0]) for v in values(oven)["temps"]}
            wrong = len(lines) == 1 and str(lines[0][0].row[0]) in keys and bool(first) and first <= set(keys) \
                and str(lines[0][0].row[0]) not in first
            theirs = lines + theirs if wrong else theirs
        if wrong:
            said = [", ".join(x[0].said for x in rows) for rows in (ours, theirs)]
            if said[0] == said[1]:  # the words beside them are the difference
                said = [step["raw"], " ".join(s["raw"] for s in steps if s.get("from") == step["uid"])]
            out.append([*said, kind])
    return out


def _upgraded(base: dict) -> dict:
    """Also what an earlier version saved: there ``from`` was the number of the step."""
    if is_current(base):
        return base
    if base.get("v") != VERSION:
        base = _numbered_steps(base)
    base = {**base, "reads": READS, "original": _read_again(base["original"]), "copy": _read_again(base["copy"])}
    ours = base["original"]["steps"]
    oven, at = easy.oven_temperature(ours)
    for n, step in enumerate(ours, 1):  # an earlier version did not see values that changed places
        if apart := _apart(step, base["copy"]["steps"], oven if n == at else ""):
            step["apart"] = apart
    return base


def _numbered_steps(base: dict) -> dict:
    base = {**base, "v": VERSION, "reads": READS, "original": _stripped(base["original"]), "copy": _stripped(base["copy"])}
    for step in base["original"]["steps"] + base["copy"]["steps"]:
        step["uid"] = _uid()
    ours = base["original"]["steps"]
    for step in base["copy"]["steps"]:
        number = step.get("from")
        step["from"] = ours[number - 1]["uid"] if number and number <= len(ours) else number if number == 0 else None
        step["kind"] = step.get("kind") or ""
    return base


def _moved_to(old: list[dict], new: list[dict]) -> dict[int, int]:
    """old position -> new position of the original's steps. Two may go to one that was made of both."""
    found = {k: n for n, k in _found(old, new).items()}
    for k, step in enumerate(old):
        words = set(_words(step["text"]))
        if k in found or not words:
            continue
        shared, n = max(((len(words & set(_words(s["text"]))) / len(words), n) for n, s in enumerate(new)
                         if not other_thing(step["text"], s["text"])), default=(0, 0))
        if shared >= 0.6:
            found[k] = n
    return found


def _known(was: dict, now: dict, *, is_copy: bool, theirs: bool = True) -> dict:
    """``now`` (a snapshot) with what is known about its steps: which one it is (``uid``) and, in the copy, which step
    of the original it came from (``from``: its uid, 0 = Prepare, None = the person's own) and whether the words are
    a person's (``own``)."""
    found = match_steps(was["steps"], now["steps"])
    for n, step in enumerate(now["steps"]):
        old = was["steps"][found[n]] if n in found else {}
        step["uid"] = old.get("uid") or _uid()
        if is_copy:
            step["from"], step["kind"] = old.get("from"), old.get("kind") or ""
            if old.get("own") or (theirs and old.get("raw") != step["raw"]):
                step["own"] = True
    if is_copy and (was.get("lost") or theirs and len(found) < min(len(was["steps"]), len(now["steps"]))):
        now["lost"] = True  # a step of the copy was rewritten: where it belongs is not known
    return now


def carried(base: dict, original_snap: dict, copy_snap: dict) -> dict:
    """The pair's facts for these two snapshots, keeping which step of the copy came from which."""
    return {"original": _known(base["original"], original_snap, is_copy=False),
            "copy": _known(base["copy"], copy_snap, is_copy=True), "refs": dict(base.get("refs") or {})}


def _saved(base: dict, sides: dict, refs: dict) -> dict:
    """To save: every step of the copy points to a step the original has."""
    ours, here = base["original"]["steps"], sides["original"]["steps"]
    uids = {s["uid"] for s in here}
    moved = {ours[k]["uid"]: here[n]["uid"] for k, n in _moved_to(ours, here).items()}
    theirs = [{**s, "from": moved.get(s["from"])} if isinstance(s.get("from"), str) and s["from"] not in uids else s
              for s in sides["copy"]["steps"]]
    home = {s["uid"]: s for s in here}
    for n, s in enumerate(theirs):  # a step of the original was cut in two: this one goes with the part that says it
        if s.get("from") in home and s.get("kind") not in _PREHEAT_KINDS and not _holds(home[s["from"]], s) \
                and not _same_values(home[s["from"]], s) and len(others := [x["uid"] for x in here if _tells(x, s)]) == 1:
            theirs[n] = {**s, "from": others[0]}
    return {"v": VERSION, "reads": READS, "original": _stripped(sides["original"]), "copy": _stripped({**sides["copy"], "steps": theirs}),
            "refs": refs, **({"lines": base["lines"]} if base.get("lines") else {})}


def _by_text(old: list[dict], new: list[dict]) -> list[int | None]:
    """For each new step the old one it was: the same text first, then the most alike."""
    out: list[int | None] = [None] * len(new)
    free = list(range(len(old)))
    for n, step in enumerate(new):
        k = next((k for k in sorted(free, key=lambda k: abs(k - n)) if old[k]["raw"] == step["raw"]), None)
        if k is not None:
            out[n] = k
            free.remove(k)
    rest = [n for n in range(len(new)) if out[n] is None]
    for a, b in match_steps([old[k] for k in free], [new[n] for n in rest]).items():
        out[rest[a]] = free[b]
    return out


def _onward(base: dict, was: dict, after: dict, rest: list[dict], came: list[int | None] | None = None,
            origin: list | None = None) -> dict | None:
    """Companion wrote ``after`` over ``was`` (both one side, ``was`` with its uids), while the edits ``rest`` still
    wait: the facts to save for this side, so that exactly those still wait. None: that can't be told."""
    came = _by_text(was["steps"], after["steps"]) if came is None else came
    if len(came) != len(after["steps"]):
        return None
    for n, step in enumerate(after["steps"]):
        old = was["steps"][came[n]] if came[n] is not None else {}
        step["uid"] = old.get("uid") or _uid()
        step.update({k: old[k] for k in ("from", "kind", "own") if k in old})
        if origin:
            step["from"], step["kind"] = origin[n]
    if was.get("lost"):
        after["lost"] = True
    place = {k: n for n, k in enumerate(came) if k is not None}
    refs = [x["ref"] or x["raw"] for x in after["lines"]]
    moved = []
    for e in rest:
        e = dict(e)
        if e["what"] in (VALUE, STEP, APART):
            if e["n"] not in place:
                return None
            old, e["n"] = e["n"], place[e["n"]]
            if e["what"] == VALUE and len(was["steps"][old][e["kind"]]) != len(after["steps"][e["n"]][e["kind"]]):
                return None
        elif e["what"] == ORDER:
            if any(n not in place for n in e["loose"]):
                return None
            e["loose"] = [place[n] for n in e["loose"]]
            e["ours"] = [n for n, k in enumerate(came) if k is None]
            e["dropped"] = [s["uid"] for k, s in enumerate(was["steps"]) if k not in place]
        elif e["what"] in (LINE, NEW_LINE):
            line = was["lines"][e["n"]]
            if (line["ref"] or line["raw"]) not in refs:
                return None
            e["n"] = refs.index(line["ref"] or line["raw"])
        moved.append(e)
    return _sure(revert(after, base, moved), after, rest)


def _sure(made: dict | None, now: dict, rest: list[dict]) -> dict | None:
    """``made`` only if exactly the edits ``rest`` are found from there to ``now``, as the next look will see it."""
    if made is None:
        return None
    seen = _known(made, copy.deepcopy(_stripped(now)), is_copy=False)
    return made if {e["key"].split("|")[1] for e in edits(made, seen)} == {e["key"].split("|")[1] for e in rest} else None


def _lock(data_dir: Path):
    """Around reading and writing the pair and what waits about it."""
    return file_lock(Path(data_dir) / "easy-pairs.lock", timeout=10)


def _named(side: dict, before: dict, after: dict) -> dict:
    """The saved facts of the original when a person said which food a word is (``food_words``), or took that back: that is an edit to hand on. A line
    that was only text must not count as the same line, parsed since. ``word``: the food it got, so the steps may go on saying the word (``doubt``)."""
    foods = [{x.get("referenceId"): (x.get("food") or {}).get("id") for x in r.get("recipeIngredient") or []} for r in (before, after)]
    now = {x["ref"]: x["food"] for x in snap(after)["lines"]}
    return {**side, "lines": [{**x, "parsed": True, "from": "", "word": now.get(x["ref"])} if foods[0].get(x["ref"]) != foods[1].get(x["ref"]) else x for x in side["lines"]]}


def own_write(data_dir: Path, before: dict, after: dict, feature: str = "") -> None:
    """Companion changed a recipe itself (parsing, clearer steps, undo ...): that is no edit to hand on, but for a person's answer about a word.
    A person's edits that were not handled yet stay what they are. Never a reason for the write to fail."""
    if feature == FEATURE:
        return  # ``approve`` does this itself
    try:
        store = easy.EasyStore(data_dir)
        if not store.pairs_file.exists():
            return
        with _lock(data_dir):
            for rid, pair in store.pairs().items():
                side = "original" if rid == before["id"] else "copy" if pair.get("copyId") == before["id"] else ""
                if not side or not pair.get("sync"):
                    continue
                base = _upgraded(pair["sync"])
                if feature == WORDS and side == "original":
                    store.set_pair(rid, {**pair, "sync": {**base, side: _named(base[side], before, after)}})
                    continue
                was = _known(base[side], snap(before), is_copy=side == "copy")
                made = _onward(base[side], was, snap(after), edits(base[side], was, side))
                if side == "copy" and base.get("lines") and [s["raw"] for s in was["steps"]] == [s["raw"] for s in snap(after)["steps"]] and (
                        marks := _line_marks(after["recipeInstructions"], before["recipeInstructions"], was["steps"], base["original"]["steps"], base["lines"].get("now", base["lines"]["total"]))):
                    base = {**base, "lines": _kept(base, marks)}  # a person undid that: not again
                if made:
                    sync = _saved(base, {**base, side: made}, base.get("refs") or {})
                    pair["sync"] = {**sync, **({"mixed": True} if base.get("mixed") else {})}
                elif differences(was, snap(after)):
                    pair["sync"] = {**base, "mixed": True}  # both in one: never by itself
                else:
                    continue
                store.set_pair(rid, pair)
    except Exception:
        log.exception("Could not note Companion's own change for Easy to follow")


# --- what waits -----------------------------------------------------------------------------------


class SyncStore:
    """One file for each pair, with every change that waits as an item of its own. An item is found by its key,
    ``<original id>.<number>``; the id alone finds the only one, or the first."""

    def __init__(self, data_dir: Path):
        self.data_dir = Path(data_dir)
        self.root = self.data_dir / "easy-sync"

    def path(self, recipe_id: str) -> Path:
        if not _SAFE_ID.match(recipe_id or ""):
            raise ValueError(f"unexpected recipe id {recipe_id!r}")
        return self.root / f"{recipe_id}.json"

    @staticmethod
    def _read(p: Path) -> dict | None:
        def fits(data: dict) -> None:
            if data["recipeId"] != p.stem or not isinstance(data["snaps"], dict):
                raise ValueError("not a change to hand on")
            if "items" in data and not all(isinstance(x["no"], int) and isinstance(x["ways"], dict) and x["keys"]
                                           for x in data["items"]):
                raise ValueError("not a list of changes")
        data = read_checked(p, fits)
        return data if data and "items" in data else None  # (an earlier version had one for all: looked at again)

    def load(self, recipe_id: str) -> dict | None:
        return self._read(self.path(recipe_id))

    @staticmethod
    def _views(data: dict | None) -> list[dict]:
        shared = {k: v for k, v in (data or {}).items() if k not in ("items", "snaps", "made")}
        return [{**shared, **x, "key": f"{shared['recipeId']}.{x['no']}"} for x in (data or {}).get("items", ())]

    def of(self, recipe_id: str) -> list[dict]:
        return self._views(self.load(recipe_id))

    def get(self, key: str) -> dict | None:
        recipe_id, _, number = key.partition(".")
        return next((x for x in self.of(recipe_id) if number in ("", str(x["no"]))), None)

    def save(self, data: dict) -> None:
        if data["items"]:
            write_json(self.path(data["recipeId"]), data)
        else:
            self.remove(data["recipeId"])

    def change(self, key: str, drop: bool = False, **what) -> None:
        recipe_id, _, number = key.partition(".")
        with _lock(self.data_dir):
            data = self.load(recipe_id)
            if data:
                data["items"] = [{**x, **what} if str(x["no"]) == number else x for x in data["items"]
                                 if not (drop and str(x["no"]) == number)]
                self.save(data)

    def remove(self, recipe_id: str) -> None:
        self.path(recipe_id).unlink(missing_ok=True)

    def waiting(self) -> list[dict]:
        if not self.root.is_dir():
            return []
        return [x for p in sorted(self.root.glob("*.json")) for x in self._views(self._read(p))]


def ready_ways(item: dict) -> list[str]:
    """The ways there is something to write for."""
    return [way for way, plan in item["ways"].items() if "changes" in plan]


# --- to the copy ----------------------------------------------------------------------------------


def _full(recipe: dict, line: dict) -> dict:
    """The recipe's ingredient for a line of a snapshot. One that is not in it now (its change still waits, or is
    refused): as text."""
    if "at" in line:
        return recipe["recipeIngredient"][line["at"]]
    return {"quantity": 0, "unit": None, "food": None, "referencedRecipe": None, "note": line["raw"],
            "display": line["raw"], "title": None, "originalText": None, "substitutions": [], "referenceId": line["ref"]}


def recipe_of(recipe: dict, side: dict) -> dict:
    """``recipe`` as the snapshot ``side`` says it: without the changes that are not in there."""
    blank = {"title": "", "summary": "", "ingredientReferences": [], "noteReferences": [], "durationSeconds": None}
    steps = recipe.get("recipeInstructions") or []
    return {**recipe, "recipeIngredient": [_full(recipe, x) for x in side["lines"]],
            "recipeInstructions": [{**(steps[s["at"]] if "at" in s else blank), "text": s["raw"]} for s in side["steps"]]}


def _behind(lines: list[dict], ref: str | None) -> int:
    return next((n + 1 for n, i in enumerate(lines) if ref and i.get("referenceId") == ref), len(lines))


def _second_half(lines: list[dict], at: int, linked: set) -> list[dict] | None:
    """The line at ``at`` and the one behind it, when Companion made them of one ("salt and pepper to taste") and the original has one line again."""
    two = lines[at:at + 2]
    if len(two) < 2 or two[1].get("referenceId") in linked or not two[0].get("originalText") or two[0]["originalText"] != two[1].get("originalText"):
        return None
    return two


def _lines_for_copy(base: dict, now: dict, original: dict, target: dict) -> tuple[list, dict, list, list, str]:
    """(the copy's new ingredient lines, what belongs to which now: the original's line -> the copy's or None, the
    original's lines that are new or changed, those that went, a doubt)."""
    old, new = base["original"]["lines"], now["original"]["lines"]
    refs = dict(base.get("refs") or {})
    out = copy.deepcopy(target.get("recipeIngredient") or [])
    found = match_lines(old, new)
    link: dict[str, str | None] = {}
    changed, replaced, unsure = [], [], ""

    def place(ref: str | None) -> int | None:
        return next((n for n, i in enumerate(out) if ref and i.get("referenceId") == ref), None)

    for n, line in enumerate(new):
        was = old[found[n]] if n in found else None
        if was and _same_line(was, line):
            if was["ref"] != line["ref"] and was["ref"] in refs:
                link.update({was["ref"]: None, line["ref"]: refs[was["ref"]]})
            continue
        full = _full(original, line)
        there = refs.get(was["ref"]) if was else None
        if was and not there:  # a second line beside the old one would be wrong
            raise CleanupRefused("Companion can't tell which ingredient of the copy belongs to a changed one")
        if not was:  # the copy may have a line of its own for it
            linked = set(refs.values())
            there = next((i.get("referenceId") for i in out if i.get("referenceId") not in linked
                          and line["food"] and line_facts(i)["food"] == line["food"]), None)
        at = place(there)
        if was and was["ref"] != line["ref"]:
            link[was["ref"]] = None
        made = {**copy.deepcopy(full), "referenceId": there or str(uuid.uuid4())}
        link[line["ref"]] = made["referenceId"]
        if was and at is not None and (second := _second_half(out, at, {refs.get(x["ref"]) for x in new})):
            if same_recipes.is_split(*second):
                del out[at + 1]
            else:
                unsure = f"The copy has a line of its own for {ingredient_line(second[1])}."
        here = line_facts(out[at]) if at is not None else None
        still_text = here and was and was["parsed"] and not here["parsed"] and here["food"] != line["food"]  # read from the same words, but another food since
        if here and _same_line(here, line) and not still_text:
            continue  # it says so already
        if at is None:
            if was:
                unsure = f"The copy has no line for {line['name'] or line['raw']} any more."
            before = next((refs.get(x["ref"]) for x in reversed(new[:n]) if place(refs.get(x["ref"])) is not None), None)
            out.insert(_behind(out, before), made)
        else:
            if not was:
                unsure = f"The copy has a line of its own for {line['name'] or line['raw']}."
            out[at] = made
        if was and _food_of(was) != _food_of(line):
            replaced.append(was)
        changed.append(full)
        refs[line["ref"]] = made["referenceId"]
    gone = [old[k] for k in range(len(old)) if k not in found.values()]
    for was in gone:
        link[was["ref"]] = None
        at = place(refs.get(was["ref"]))
        if at is not None:
            second = _second_half(out, at, {refs.get(x["ref"]) for x in new})
            del out[at:at + 2 if second and same_recipes.is_split(*second) else at + 1]
    return out, link, changed, gone + replaced, unsure


def _new_items(ai: AiClient | None, original: dict, numbers: list[int], style: str) -> tuple[dict, list, str]:
    """(step number -> items, tools, model) for the changed steps, made as for a new version."""
    plain = easy._plain_recipe(original)
    steps = plain["recipeInstructions"]
    asked = easy.parts([s if n in numbers else {"text": ""} for n, s in enumerate(steps, 1)])
    per_step, tools, model = {}, [], ""
    if asked:
        if ai is None:
            raise CleanupRefused("The AI is off, so the changed steps can't be made")
        per_step, tools, _, model, failed = easy.step_actions(ai, plain, asked, style)
        if failed:  # in a copy that is there already, a person decides
            raise SuggestionRejected("The AI's new steps failed the checks", [f"step {n}: {w}" for n, w in failed.items()])
    return ({n: [{"text": a, "from": n, "kind": "action", "title": ""} for a in per_step.get(n, [])] for n in numbers},
            tools, model)


class Answers:
    """What the AI made of steps, by their text: it is asked once, also when other changes are answered meanwhile."""

    def __init__(self, ai: AiClient | None, style: str, known: dict | None = None, wait: bool = False):
        self.ai, self.style, self.known, self.wait, self.used = ai, style, dict(known or {}), wait, {}

    def items(self, original: dict, numbers: list[int]) -> tuple[dict, list, str]:
        if not numbers:
            return {}, [], ""
        steps = [original["recipeInstructions"][n - 1].get("text") or "" for n in numbers]
        key = hashlib.sha256(json.dumps([steps, self.style]).encode()).hexdigest()[:32]
        said = self.used.get(key) or self.known.get(key)
        if said is None:
            if self.wait and any(easy.plain_step(t)[0].strip() for t in steps):
                raise Later()
            try:
                made, tools, model = _new_items(self.ai, original, numbers, self.style)
                said = {"made": [[i["text"] for i in made[n]] for n in numbers], "tools": tools, "model": model}
            except SuggestionRejected:
                said = {"failed": "The AI's new steps did not pass Companion's checks"}
            except AiBadReply:
                said = {"failed": "The AI gave an answer Companion can't use"}
        self.used[key] = said
        if "failed" in said:
            raise CleanupRefused(said["failed"])
        return ({n: [{"text": t, "from": n, "kind": "action", "title": ""} for t in texts]
                 for n, texts in zip(numbers, said["made"])}, said["tools"], said["model"])


def _touched(before: list[dict], after: list[dict]) -> dict[int, set | None]:
    """Which steps of ``before`` are not as they were: position -> the values that are others now, None = all of it.
    (``_m`` in a step of ``after``: the one it was.)"""
    out: dict[int, set | None] = {}
    for m, old in enumerate(before):
        new = [s for s in after if s.get("_m") == m]
        if any(s["text"] == (old.get("text") or "") for s in new):
            continue
        a, b = values(old.get("text") or ""), values(new[0]["text"]) if len(new) == 1 else {}
        if b and all(len(a[k]) == len(b[k]) for k in KINDS):
            out[m] = {(k, i) for k in KINDS for i, (x, y) in enumerate(zip(a[k], b[k])) if x.row != y.row} or None
        else:
            out[m] = None
    return out


def _put_all(text: str, made: list[tuple[int, int, str]], where: str) -> str:
    after = _edited(text, made)
    if wrong := mismatch(text, after):
        raise CleanupRefused(_no_match(wrong, where).removesuffix(f". {BY_HAND}"))
    return after


def _often(rows: list[tuple], row: tuple) -> int:
    """How often this value is said about the same thing (both as ``placed``)."""
    return sum(x[0].key == row[0].key and (_alike_words(x[1], row[1]) or not x[1] and not row[1]) for x in rows)


def _without_line(head: list[tuple], body: list[tuple], line: tuple, texts: dict, steps: list[dict]) -> tuple[list[tuple], list[tuple]]:
    """The two parts of a copy without this line about the oven. Its title goes to the next one."""
    title, first = line[0].get("title") or "", head and head[0] is line
    head, body = [e for e in head if e is not line], [e for e in body if e is not line]
    if title:
        line[0]["title"] = ""
        if first and head:
            head[0][0]["title"] = head[0][0].get("title") or title
    if not head and body and first and body[0][0].get("title") == texts["cook"] and not any((s.get("title") or "").strip() == texts["cook"] for s in steps):
        body[0][0]["title"] = ""
    return head, body


def _oven_place(lines: list[tuple], steps: list[str]) -> tuple[int, int, int, str] | None:
    """How many actions of a copy (text, number of its step in the original, kind) stand before its line about the oven, how many should,
    how many stand before the first one that uses the oven, and what the line should say."""
    temp, step = easy.oven_temperature([{"text": x} for x in steps])
    at = next((k for k, x in enumerate(lines) if x[2] in _PREHEAT_KINDS), None)
    if not temp or at is None:
        return None
    rest = [{"text": text, "from": number} for text, number, kind in lines if number != 0 and kind not in _PREHEAT_KINDS]
    placed_ = easy.place_preheat(rest, temp, step, easy.TEXTS["en"], steps)
    should = next((k for k, i in enumerate(placed_) if i.get("kind") in _PREHEAT_KINDS), None)
    if should is None:
        return None
    use = next((k for k, i in enumerate(rest) if easy._oven_use(i["text"])), len(rest))
    return sum(x[1] != 0 and x[2] not in _PREHEAT_KINDS for x in lines[:at]), should, use, placed_[should]["text"]


def _twice_or_lost(ours: list[str], before: list[str], after: list[str]) -> str:
    """What steps made again would say twice in the copy, or no longer, although the original (``ours``) says it: when someone
    joined or split steps, one with the same amount can stay beside the new one, or go with the old one."""
    for kind in KINDS:
        original, was, now = (placed(texts, kind, near=False) for texts in (ours, before, after))
        for row in now + original:  # without a word beside it ("then at 375°F") the number has to do
            many = [sum(_alike_words(x[1], row[1]) or not x[1] and not row[1] and x[0].key == row[0].key for x in rows)
                    for rows in (original, was, now)]
            if many[2] > max(many[:2]):
                return f"The copy would say “{row[0].said}” more often than the original"
            if many[2] < min(many[:2]):
                return f"The copy would no longer say “{row[0].said}”, which the original does say"
    return ""


def _other_order(ours: list[str], before: list[str], after: list[str]) -> str:
    """A step that would stand behind another one while the original (``ours``) has them the other way round, or "". Not what the
    copy had like that ``before``."""
    parts = [(_said_words({"text": x}), x) for text in ours for x in easy_words.sentences(text)]

    def place(text: str) -> int | None:
        words = _said_words({"text": text})
        fits = [len(words & some) / len(words) if words and not other_thing(text, x) else 0 for some, x in parts]
        return fits.index(max(fits)) if fits and max(fits) >= PART_OF and fits.count(max(fits)) == 1 else None

    at = [(text, n) for text in after if (n := place(text)) is not None]
    for y, (text, n) in enumerate(at):
        for earlier, m in at[:y]:
            if m > n and not (earlier in before and text in before[before.index(earlier):]):
                return text
    return ""


def _still_moved(was: list[dict], now: list[dict], after: list[str]) -> str:
    """A step of the copy that was moved there (``was`` -> ``now``), and would stay before the same other step, or ""."""
    first, where = {s["uid"]: k for k, s in enumerate(was)}, {s["raw"]: s["uid"] for s in now}
    here = {s["uid"]: n for n, s in enumerate(now)}
    left = [(where[text], text) for text in after if where.get(text) in first]
    return next((text for y, (uid, _) in enumerate(left) for other, text in left[:y] if first[other] > first[uid] and here[other] < here[uid]), "")


def _same_said(a: dict, b: dict) -> bool:
    """The same step, maybe in other words: the same values about the same things. Without a value only the same words will do, in any order."""
    words = [[w for w in _words(s["text"]) if w not in easy._ARTICLES] for s in (a, b)]
    if words[0] == words[1]:
        return _same_facts(a, b)
    rows = [_rows([s["text"]]) for s in (a, b)]
    if not any(rows):
        return sorted(words[0]) == sorted(words[1])  # "To the bowl, add the eggs."
    return bool(rows[0]) and len(rows[0]) == len(rows[1]) and _fit(a, b) > 0 and all(_says(those, x) for these, those in (rows, rows[::-1]) for x in these)


def _parts(steps: list[dict]) -> list[dict]:
    """The sentences of these steps, each with the facts it says and the ``uid`` of the original's step it belongs to."""
    return [{**step_facts({"text": x}), "of": s["from"] if "from" in s else s.get("uid")} for s in steps if s.get("kind") not in _PREHEAT_KINDS
            for x in easy_words.sentences(easy.plain_step(s["raw"])[0])]


def _without_those(these: list[dict], those: list[dict]) -> list[dict]:
    left = Counter(s["text"] for s in those)
    out = []
    for s in these:
        left[s["text"]] -= 1
        if left[s["text"]] < 0:
            out.append(s)
    return out


def _only_here(base: dict, now: dict, way: str, card: list[dict], source: dict, after: list[str]) -> str:
    """A sentence that would leave the two apart after a yes, or "": one with another food that this card's edit brought into the
    recipe that is written to and the other one does not say, an old one that would stay beside what became of it, or one that would be there twice."""
    side = TARGET[way]
    said, made = _parts(source["steps"]), _parts([{"raw": text} for text in after])

    def another(old: list[dict], new: list[dict]) -> list[tuple[dict | None, dict]]:
        """(what it was, a sentence that names something else now)"""
        came, went = _without_those(new, old), _without_those(old, new)
        pairs = match_sentences(went, came)
        out = [(went[pairs[n]] if n in pairs else None, s) for n, s in enumerate(came)]
        return [(was, s) for was, s in out if {w for x in things(s["text"]) for w in x} - {w for x in things(was["text"] if was else "") for w in x}]

    def says(some: list[dict], s: dict) -> bool:
        return any(_same_said(x, s) for x in some)

    names = {w for s in said for w in _food_words(s["text"])}
    for e in card:
        if e["side"] == side and e["what"] in (VALUE, STEP):
            for was, s in another(_parts([base[side]["steps"][e["k"]]]), _parts([now[side]["steps"][e["n"]]])):
                if says(made, s) and not says(said, s) and (was and says(said, was) or set(_food_words(s["text"])) - names):
                    return s["text"]
    for was, s in another(_parts(base[SOURCE[way]]["steps"]), said):
        if was and says(made, was) and not says(said, was) and says(made, s):
            return was["text"]
    has = _parts(now[side]["steps"])
    for s in made:  # said twice, by a step that stays and by a new one
        if sum(_same_said(x, s) for x in made) > max(sum(_same_said(x, s) for x in some) for some in (has, said, [s])):
            return s["text"]
    return ""


def _given_up(base: dict, now: dict, way: str, source: dict, after: list[str]) -> str:
    """What someone changed in the recipe that is written to, and that a yes would take away again although the other recipe
    (``source``: as this card has it) did not change the same thing, or "". Seen on the result, however it was made."""
    mine, other = TARGET[way], SOURCE[way]
    was, has, theirs, said = (_parts(s) for s in (base[mine]["steps"], now[mine]["steps"], base[other]["steps"], source["steps"]))
    made = _parts([{"raw": text} for text in after])
    if [s["text"] for s in was] == [s["text"] for s in has]:
        return ""
    came, went, new_there = _without_those(has, was), _without_those(was, has), _without_those(said, theirs)
    rows = {name: _rows([s["text"] for s in some]) for name, some in (("has", has), ("made", made))}
    words = {w for s in made for w in _food_words(s["text"])}
    pairs = match_sentences(went, came)

    def still(old: dict) -> bool:
        """The other recipe says this sentence as it was."""
        fits = [s for s in theirs if s["of"] == old["of"]] or theirs
        there = max(fits, key=lambda s: _alike(s, old), default=None)
        return bool(there) and any(s["text"] == there["text"] for s in said)

    for n, s in enumerate(came):
        old = went[pairs[n]] if n in pairs else None
        before = _rows([old["text"]]) if old else []
        for row in _rows([s["text"]]):
            if _says(before, row) or _count(rows["made"], row) >= _count(rows["has"], row):
                continue
            instead = [x for x in before if x[0] == row[0] and not any(x[:2] == y[:2] for y in _rows([s["text"]]))]
            if not instead or still(old) or any(x[:2] == y[:2] for x in instead for y in _rows([z["text"] for z in new_there])):
                return s["text"]
        foods = {w for x in things(s["text"]) for w in x} - ({w for x in things(old["text"]) for w in x} if old else set())
        if {_one(w) for w in foods} & set(_food_words(s["text"])) - words and (not old or still(old)):
            return s["text"]
    for s in went:  # it would come back
        if still(s) and any(_same_said(x, s) for x in _without_those(made, has)):
            return s["text"]
    return ""


def _count(rows: list[tuple], row: tuple) -> int:
    return sum(x[:2] == row[:2] and not other_thing(x[2], row[2]) for x in rows)


def match_sentences(old: list[dict], new: list[dict]) -> dict[int, int]:
    """new -> old: the most alike of the same step first."""
    out: dict[int, int] = {}
    for like, n, k in sorted(((_alike(a, b) + (a["of"] == b["of"]), n, k) for n, b in enumerate(new) for k, a in enumerate(old)), reverse=True):
        if like % 1 >= 0.3 or like in (1, 2):
            if n not in out and k not in out.values():
                out[n] = k
    return out


def _moved_back(base: dict, now: dict, way: str, source: dict, after: list[str]) -> str:
    """A step someone moved in the recipe that is written to, and that a yes would put back although the other recipe did not
    move it, or "". Also when it can't be told where that step would be."""
    mine, other = TARGET[way], SOURCE[way]
    was, has = ([s for s in some[mine]["steps"] if s.get("kind") not in _PREHEAT_KINDS] for some in (base, now))
    first, home = {s["uid"]: n for n, s in enumerate(was)}, {s["uid"]: s.get("from") if mine == "copy" else s["uid"] for s in was}
    there, then = ({(s["uid"] if other == "original" else s.get("from")): n for n, s in enumerate(steps)} for steps in (base[other]["steps"], source["steps"]))
    made = _parts([{"raw": text} for text in after])

    def place(step: dict) -> int | None:
        for s in _parts([step]):
            if found := [n for n, x in enumerate(made) if x["text"] == s["text"]] or [n for n, x in enumerate(made) if _same_said(x, s)]:
                return found[0]
        near = max(range(len(made)), key=lambda n: _alike(made[n], step), default=None)  # its number was changed
        return near if near is not None and _alike(made[near], step) >= CLEAR and not other_thing(made[near]["text"], step["text"]) else None

    at = {s["uid"]: place(s) for s in has}
    for n, b in enumerate(has):
        for a in has[:n]:
            if a["uid"] not in first or b["uid"] not in first or first[a["uid"]] < first[b["uid"]]:
                continue
            x, z = home[a["uid"]], home[b["uid"]]
            if x != z and all(k in some for k in (x, z) for some in (there, then)) and (there[x] < there[z]) != (then[x] < then[z]):
                continue  # moved in the other one too
            if None in (at[a["uid"]], at[b["uid"]]) or at[a["uid"]] > at[b["uid"]]:
                return a["text"]
    return ""


def plan_to_copy(ai: AiClient | None, base: dict, now: dict, original: dict, target: dict, style: str,
                 answers: Answers | None = None) -> dict:
    """``now``: the pair's facts for both recipes as they are (``carried``); the original's may leave out changes that
    are items of their own, and ``original`` is the recipe without them too. A changed value is put into the copy's own
    step; only a step it has no clear place in is made again by the AI."""
    if why := _own_mismatch(base["original"], now["original"], "original"):
        raise CleanupRefused(why.removesuffix(f". {BY_HAND}"))
    answers = answers or Answers(ai, style)
    steps = original.get("recipeInstructions") or []
    old, new = base["original"]["steps"], now["original"]["steps"]
    lines, link, changed_lines, gone_lines, unsure = _lines_for_copy(base, now, original, target)
    refs = {**(base.get("refs") or {}), **link}
    refs = {a: b for a, b in refs.items() if b}
    found = _found(old, new)
    if why := two_fits(old, new, found):
        raise CleanupRefused(why)
    split = reshaped(old, new, found)
    order = bool(split) or len(found) != len(old) or len(found) != len(new) or len(_stayed(found)) != len(found)
    changed = {n + 1 for n in range(len(new)) if n not in found or n in split}
    wanted: list[tuple[int, str, int, Value, Value, bool]] = []
    for n, k in found.items():
        if n + 1 in changed or _same_facts(old[k], new[n]) and not _warning_change(old[k]["text"], new[n]["text"]):
            continue
        spots = _split(old[k], new[n], moved=True)
        moved = {kind for kind in KINDS if _moved(old[k], new[n], kind)}
        if spots is None:
            changed.add(n + 1)
            if moved:
                unsure = unsure or f"Values changed places in step {n + 1}."
            continue
        a, b = values(old[k]["raw"]), values(new[n]["raw"])
        wanted += [(n + 1, kind, i, a[kind][i], b[kind][i], kind in moved) for kind, i in spots]
    # the same facts, but a step names another of the ingredients that changed ("the butter" -> "the oil")
    have = {w for w in map(_food_of, base["original"]["lines"]) if w}
    went = {_food_of(x) for x in gone_lines}
    swapped = {w for w in map(_food_of, gone_lines + [line_facts(i) for i in changed_lines]) if w
               if w not in have or w in went}
    changed |= {n + 1 for n, k in found.items()
                if swapped & set(_food_words(old[k]["text"])) != swapped & set(_food_words(new[n]["text"]))}

    # the copy's steps, each with the number of the original's step it stands for (0 = Prepare, None = no step's)
    number_now = {s["uid"]: n + 1 for n, s in enumerate(new)}
    theirs, current = now["copy"]["steps"], target.get("recipeInstructions") or []
    numbers = [number_now.get(s["from"], -1) if isinstance(s.get("from"), str) else s.get("from") for s in theirs]
    before = {s["uid"]: s for s in base["copy"]["steps"]}
    if (changed or wanted) and not any(isinstance(s.get("from"), str) for s in base["copy"]["steps"]):
        raise CleanupRefused("Companion can't tell which steps of the copy belong to which of the original")

    old_temp = easy.oven_temperature(base["original"]["steps"])[0]
    temp, oven_step = easy.oven_temperature(steps)
    other_oven = checks.numbers(temp) != checks.numbers(old_temp)
    preheats = [m for m, s in enumerate(theirs) if s["kind"] in _PREHEAT_KINDS]
    made_in: dict[int, list] = {}

    def in_place(n: int, kind: str, step: dict) -> list | None:
        """Where the copy says each value of this step (step of the copy, value), when it says exactly those in that order."""
        mine = [m for m in range(len(theirs)) if numbers[m] == n]
        there = [(m, v) for oven in (True, False) for m in mine if (theirs[m]["kind"] in _PREHEAT_KINDS) == oven
                 for v in values(theirs[m]["raw"])[kind]]
        body = [(m, v) for m, v in there if theirs[m]["kind"] not in _PREHEAT_KINDS]
        keys = [str(row[0]) for row in step[kind]]
        if len(set(keys)) < len(keys) or astray(placed([step["raw"]], kind), placed([theirs[m]["raw"] for m in mine if theirs[m]["kind"] not in _PREHEAT_KINDS], kind)):
            return None
        return next((x for x in (body, there) if [str(v.row[0]) for _, v in x] == keys), None)

    for n, kind, i, a, b, moved in wanted:
        if n in changed:
            continue
        was, step = old[found[n - 1]], new[n - 1]
        if moved:
            here = _flat(theirs, step["uid"], kind)
            if in_place(n, kind, step) or in_order(step[kind], [x[0].row for x in here]) and not astray(placed([step["raw"]], kind), here):
                continue  # it says so already
            there = in_place(n, kind, was)
            if there and theirs[there[i][0]]["kind"] in _PREHEAT_KINDS and i == 0 and other_oven and oven_step == n:
                continue  # the oven line, below
            put = None
            if there and theirs[there[i][0]]["kind"] not in _PREHEAT_KINDS:
                put, doubt_about = _put_in(theirs[there[i][0]]["raw"], there[i][1], a, b, "copy")
            if put is None:
                raise CleanupRefused(f"Values changed places in step {n}, and it is not certain where each belongs in the copy")
            unsure = unsure or doubt_about
            made_in.setdefault(n, []).append((there[i][0], put))
            continue
        near = not any(x[0] == n and x[5] for x in wanted)  # a time that moved does not tell which temperature it is
        if i in unplaced(placed([was["raw"]], kind, near), _flat(base["copy"]["steps"], was["uid"], kind, near)):
            raise CleanupRefused(f"The copy says the values of step {n} otherwise, so it is not certain where “{b.said}” belongs")
        spots = [(m, here) for m, s in enumerate(theirs) if numbers[m] == n and s["kind"] not in _PREHEAT_KINDS
                 if (here := _place_of(str(a.row[0]), values(s["raw"])[kind], before.get(s["uid"], s)[kind]))]
        others = [row[0] for m, s in enumerate(theirs) if numbers[m] == n and s["kind"] not in _PREHEAT_KINDS
                  for row in s["temps"]]
        if not spots and kind == "temps" and other_oven and any(numbers[m] == n for m in preheats) \
                and all(x in [row[0] for row in old[found[n - 1]]["temps"]] for x in others):
            continue  # only the preheat line says it
        several = sum(str(row[0]) == str(a.row[0]) for m, s in enumerate(theirs)
                      if numbers[m] == n and s["kind"] not in _PREHEAT_KINDS for row in s[kind]) > 1 \
            or sum(str(row[0]) == str(a.row[0]) for row in old[found[n - 1]][kind]) > 1
        if len(spots) == 1 and _about_another(theirs[spots[0][0]]["raw"], spots[0][1], was["raw"], a, kind):
            raise CleanupRefused(f"“{a.said}” is about something else in the copy")
        put, doubt_about = _put_in(theirs[spots[0][0]]["raw"], spots[0][1], a, b, "copy") if len(spots) == 1 \
            and not several else (None, "")
        if put is None:
            changed.add(n)
            if not spots:
                unsure = unsure or f"The copy does not say “{a.said}”, so a step of it would be written anew."
            continue
        unsure = unsure or doubt_about
        made_in.setdefault(n, []).append((spots[0][0], put))
    entries = []
    for m, step in enumerate(current):
        text = step.get("text") or ""
        put = [x for n, some in made_in.items() if n not in changed for at, made in some if at == m for x in made]
        if put:
            text = _put_all(text, put, f"step {m + 1} of the copy")
        kind = theirs[m]["kind"]
        number = oven_step or None if numbers[m] == -1 and kind in _PREHEAT_KINDS else numbers[m]
        entries.append(({**copy.deepcopy(step), "text": text, "_m": m}, number, kind))
    for n in [n for n in sorted(changed) if n - 1 not in found]:  # the copy may have that new step already
        m = next((m for m, s in enumerate(theirs) if numbers[m] is None and s["raw"].strip()
                  and _words(s["raw"]) == _words(new[n - 1]["raw"])), None)
        if m is not None and not _same_facts(theirs[m], new[n - 1]):
            raise CleanupRefused(f"The copy has a step of its own like step {n}, with other values")
        if m is not None:
            changed.remove(n)
            numbers[m] = n
            entries[m] = (entries[m][0], n, entries[m][2])
    remade = sorted(changed)
    for n in remade:  # someone wanted another value in the copy
        if n - 1 in found:
            was = old[found[n - 1]]
            if any(row[0] not in [x[0] for x in was[kind]] for m, s in enumerate(theirs)
                   if numbers[m] == n and s["kind"] not in _PREHEAT_KINDS for kind in KINDS for row in s[kind]):
                unsure = unsure or f"The copy says something else than the original in step {n}, and that would be lost."
    if any(n - 1 in found and n not in numbers for n in remade):
        unsure = unsure or "Companion can't tell where this belongs in the copy, so it would be a step more."
    there = {s["uid"] for s in theirs}
    if any(s.get("from") == old[found[n - 1]]["uid"] and s["uid"] not in there for n in remade if n - 1 in found
           for s in base["copy"]["steps"]):
        unsure = "A step for this was removed from the copy, and would be put back."
    if remade or order:  # a step that stays as it is, with nothing in the copy: making others again could lose what it says
        for n, step in enumerate(steps, 1):
            text = easy.plain_step(step.get("text") or "")[0].strip()
            if text and n not in changed and n not in numbers and not easy.only_preheat(text):
                raise CleanupRefused("Companion can't tell which steps of the copy belong to which of the original")
    made, tools, model = answers.items(original, remade)
    for n in remade:
        for kind in KINDS:
            wrong = astray(placed([new[n - 1]["raw"]], kind), placed([i["text"] for i in made[n]], kind))
            if True in wrong.values():
                raise CleanupRefused(f"The AI's new steps have the values of step {n} in other places")
            if wrong:
                unsure = unsure or f"The new steps say the values of step {n} in another order."

    # a sentence that someone edited in the copy, and that the original still says as it was: the edit stays, as its own change
    theirs_now: dict[int, dict] = {}  # id of what the AI made -> the step of the copy
    edit_lost = False
    for m, s in enumerate(theirs):
        was = before.get(s["uid"])
        if was and (was["raw"] != s["raw"] or s.get("own")) and s["kind"] not in _PREHEAT_KINDS and (numbers[m] == -1 or numbers[m] in changed):
            same_said = [i for n in remade for i in made[n] if _same_said(step_facts(i), was)]
            also = [i for n in remade for i in made[n] if same_said and i is not same_said[0]
                    and (any(_same_said(a, b) for a in _parts([{"raw": i["text"]}]) for b in _parts([was]))
                         or any(not _rows([a["text"]]) and _in(a, was) for a in _parts([{"raw": i["text"]}])))]  # in other words
            if len(same_said) == 1 and not also and id(same_said[0]) not in theirs_now:
                theirs_now[id(same_said[0])] = entries[m][0]
            elif also:  # the step says more than one of them: it can't stay beside the others
                edit_lost = True

    kept_own = {id(step) for step in theirs_now.values()}
    own_lost = edit_lost or any(theirs[m].get("own") and (numbers[m] == -1 or numbers[m] in changed
                                             and theirs[m]["kind"] not in _PREHEAT_KINDS) and id(entries[m][0]) not in kept_own for m in range(len(entries)))
    titles: dict[int, str] = {}  # of the groups that are made again
    head: list[tuple[dict, int | None, str]] = []
    rows: list[tuple[dict, int | None, str]] = []
    for entry in entries:
        step, number, kind = entry
        aside = number in (0, None, -1) or kind in _PREHEAT_KINDS
        if not rows and (number == 0 or kind in _PREHEAT_KINDS):
            head.append(entry)
        elif aside or number not in changed:
            if number != -1 or kind in _PREHEAT_KINDS:
                rows.append(entry)
        else:
            if step.get("title"):
                titles.setdefault(number, step["title"])
            rows.append(({}, number, "remade"))  # where the new ones go

    lang = easy.language(original)
    texts = easy.TEXTS.get(lang)
    if preheats and other_oven:
        own_words: list[str] = []
        by_person = {theirs[m]["raw"] for m in preheats if theirs[m].get("own")}

        def move(entry: tuple) -> list:
            if entry[2] not in _PREHEAT_KINDS:
                return [entry]
            text = entry[0]["text"]
            more = text in by_person and not easy.only_preheat(text)
            if not temp or not texts:
                rest = easy.oven_apart(text)[1:] if more else []
                own_words.extend([text] if more and not rest else [])
                return [({**entry[0], "text": x}, 0, "") for x in rest]
            key = values(old_temp)["temps"][0].key if old_temp else None
            there = [v for v in values(text)["temps"] if v.key == key]
            if len(there) == 1:  # with its second size
                text = text[:there[0].start] + temp + text[(there[0].second or there[0]).end:]
            else:
                own_words.extend([text] if more else [])
                text = texts["preheat"].format(temp)
            return [({**entry[0], "text": text}, oven_step, entry[2])]
        first = next((e[0]["title"] for e in head if e[0].get("title")), "")
        head, rows = [e for x in head for e in move(x)], [e for x in rows for e in move(x)]
        if own_words:
            own_lost = True
        if first and head and not any(e[0].get("title") for e in head):  # the oven line had it, and went
            head[0] = ({**head[0][0], "title": first}, *head[0][1:])
    if preheats:
        def ours_says(text: str) -> bool:
            return easy.only_preheat(text) and checks.numbers(text) <= checks.numbers(temp)
        # only the part that our line says already goes: "Preheat the oven to 350°F and mix the dough." is still to mix it
        made = {n: [i if text == i["text"] else {**i, "text": text} for i in items
                    for text in ((x for x in easy.oven_apart(i["text"]) if not ours_says(x)) if ours_says(easy.oven_apart(i["text"])[0]) else [i["text"]])]
                for n, items in made.items()}

    # what a step of the copy that stays says already is not added
    # (the same words with other numbers say something else, and so does a step that another one of the original stands behind)
    stay = [e for e in head + rows if e[2] != "remade" and not (0 < (e[1] or 0) <= len(new) and _holds(new[e[1] - 1], step_facts(e[0])))]
    there_already: dict[int, tuple] = {}  # id of what the AI made -> the step of the copy
    for i in [i for n in remade for i in made[n] if _words(i["text"]) and id(i) not in theirs_now]:
        facts = step_facts(i)
        e = next((e for e in stay if _words(e[0]["text"]) == _words(i["text"]) and _same_facts(step_facts(e[0]), facts)), None)
        if e:
            stay = [x for x in stay if x is not e]
            there_already[id(i)] = e

    # the new steps, with pictures, links, times and ingredient links as in a new version
    fresh = [i for n in remade for i in made[n] if id(i) not in there_already]
    for n in remade:  # a step that is only a picture
        if not made[n] and easy.plain_step(steps[n - 1].get("text") or "")[1]:
            fresh.append({"text": "", "from": n, "kind": "action", "title": ""})
    ours = [i for i in original.get("recipeIngredient") or [] if i.get("referenceId") in refs]
    linked = {**original, "recipeIngredient": ours,
              "recipeInstructions": [s if n in changed else {"text": ""} for n, s in enumerate(steps, 1)]}
    mirrored = {**target, "recipeIngredient": [{**i, "referenceId": refs[i["referenceId"]]} for i in ours]}
    groups: dict[int, list] = {}
    for item, step in zip(fresh, easy.build_steps(linked, fresh, mirrored)):
        step["text"] = step["text"].strip()
        groups.setdefault(item["from"], []).append((theirs_now.get(id(item), step), item["from"], ""))
    for n in remade:
        title = (steps[n - 1].get("title") or "").strip() or titles.get(n, "")
        if title and groups.get(n):
            groups[n][0][0]["title"] = title

    if order:  # in the original's order; lines that are no step of it stay behind the group they stood behind
        after: dict[int, list] = {}
        last = 0
        for n in remade:
            ready = iter(groups.get(n, []))
            groups[n] = [(*there_already[id(i)][:1], n, "") if there_already.get(id(i)) in rows else next(ready)
                         for i in made[n] if id(i) not in there_already or there_already[id(i)] in rows] + list(ready)
        taken = [id(e[0]) for e in there_already.values()]
        for entry in rows:
            if id(entry[0]) in taken:
                continue
            if entry[1] is None or entry[1] == 0 or entry[2] in _PREHEAT_KINDS:
                after.setdefault(last, []).append(entry)
                continue
            last = entry[1]
            if entry[2] != "remade":
                groups.setdefault(last, []).append(entry)
        body = list(after.get(0, []))
        for n in range(1, len(steps) + 1):
            body += groups.get(n, []) + after.get(n, [])
        stood = [n for m, n in enumerate(numbers) if n and n > 0 and theirs[m]["kind"] not in _PREHEAT_KINDS]
        kept = {n: k for n, k in found.items()}
        if [kept.get(n - 1, n) for n in stood] != sorted(kept.get(n - 1, n) for n in stood):
            unsure = unsure or "The copy has its steps in an order of its own."
    else:  # every other step of the copy stays where it is
        body = []
        for entry in rows:
            body += [entry] if entry[2] != "remade" else groups.pop(entry[1], [])
        for n in [n for n in remade if groups.get(n)]:  # the copy had nothing for it
            at = max((k + 1 for k, e in enumerate(body) if e[1] and 0 < e[1] < n), default=0)
            body[at:at] = groups.pop(n)
    heating = [e for e in body if e[2] not in _PREHEAT_KINDS and e[1] in remade and easy._is_preheat(e[0]["text"])
               and checks.numbers(temp) & checks.numbers(e[0]["text"])] if temp else []
    if heating and texts and len(preheats) == 1 and not theirs[preheats[0]].get("own"):  # "Preheat the oven to 350°F with a stone inside.": once is enough
        head, body = _without_line(head, body, next(e for e in head + body if e[2] in _PREHEAT_KINDS), texts, steps)
    heated = any(easy._is_preheat(s["raw"]) for s in theirs) and not any(easy._is_preheat(e[0]["text"]) for e in head + body)
    if texts and temp and (not old_temp or heated) and not preheats:  # the oven is new, or the line that said it does something else now
        items = [{"text": s["text"], "from": number, "entry": (s, number, kind)} for s, number, kind in body]
        with_oven = easy.place_preheat(items, temp, oven_step, texts, [s.get("text") or "" for s in steps])
        if style == "adhd" and lang == "en":
            with_oven = [i if "entry" in i else {**i, "text": easy.shorter_line(i["text"])} for i in with_oven]
        body = [i["entry"] if "entry" in i else
                ({"title": "", "summary": "", "text": i["text"], "ingredientReferences": [], "noteReferences": [],
                  "durationSeconds": None}, i["from"], i["kind"]) for i in with_oven]

    if texts and temp and len(preheats) == 1:  # a wait that is new or longer now: not with the oven on; and never behind what needs the oven
        home = {s["uid"]: n for n, s in enumerate(old, 1)}
        was = _oven_place([(s["raw"], home.get(s["from"], s["from"] if isinstance(s["from"], int) else -1), s["kind"]) for s in theirs], [s["raw"] for s in old])
        now_at = _oven_place([(s["text"], number, kind) for s, number, kind in head + body], [s.get("text") or "" for s in steps])
        own, spot = theirs[preheats[0]].get("own"), None
        if was and now_at:
            [line] = [e for e in head + body if e[2] in _PREHEAT_KINDS]
            soon = texts["soon"].split("{}")[1]
            if not own and (now_at[3].endswith(soon) and not was[3].endswith(soon) or was[3].endswith(soon) and not now_at[3].endswith(soon)):
                line[0]["text"] = easy.shorter_line(now_at[3]) if style == "adhd" and lang == "en" else now_at[3]
            if not own and was[0] >= was[1] and now_at[0] < now_at[1]:
                spot = now_at[1]
            elif was[0] <= was[2] and now_at[0] > now_at[2]:
                spot = now_at[2]
        if spot is not None:
            head, body = _without_line(head, body, line, texts, steps)
            at = [k for k, e in enumerate(body) if e[1] != 0][spot - 1] + 1 if spot else 0
            body[at:at] = [(line[0], line[1], "oven")]

    persons = {s["raw"] for s in base["copy"]["steps"] + theirs if s.get("own")}
    ours_to_keep = {id(entry[0]) for entry in head if entry[0].get("text") in persons}
    cook = texts["cook"] if texts and head else ""
    if order and cook and not any((s.get("title") or "").strip() == cook for s in steps) \
            and any(s.get("title") == cook for s, _, _ in body[1:]):
        for step, _, _ in body:
            if step.get("title") == cook:
                step["title"] = ""
        body[0][0]["title"] = body[0][0].get("title") or cook
    if gone_lines or changed_lines or tools:
        head = _prepare_part(head, lang, gone_lines, changed_lines, lines, tools, [s["text"] for s, _, _ in body], steps,
                          ours_to_keep, style)
    result = head + body
    have = {i.get("referenceId") for i in lines}
    for step, _, _ in result:
        step["ingredientReferences"] = [r for r in step.get("ingredientReferences") or [] if r.get("referenceId") in have]
    if (remade or order) and (wrong := _twice_or_lost(
            [s["raw"] for s in new], [s["raw"] for m, s in enumerate(theirs) if s["kind"] not in _PREHEAT_KINDS and numbers[m] != 0],
            [s["text"] for s, number, kind in result if kind not in _PREHEAT_KINDS and number != 0])):
        raise CleanupRefused(wrong)
    had = "\n".join(s.get("text") or "" for s in current)
    for step, _, _ in result:
        if (wrong := mismatch("", step["text"])) and wrong not in had:
            raise CleanupRefused(_no_match(wrong, "a new step of the copy").removesuffix(f". {BY_HAND}"))
    if (remade or order) and (wrong := _other_order([s["raw"] for s in new], *([s["text"] for s, number, kind in some if number != 0 and kind not in _PREHEAT_KINDS]
                                                                               for some in (entries, result)))):
        raise CleanupRefused(f"“{wrong}” would come to stand in another place than in the original")
    came: list[int | None] = []
    for step, _, _ in result:  # a line cut in two is the first of them
        came.append(step["_m"] if step.get("_m") not in (None, *came) else None)
    kept_at = [m for m in came if m is not None and theirs[m]["kind"] not in _PREHEAT_KINDS]
    if kept_at != sorted(kept_at):  # steps change places: one that a person joined from two would take the other one along
        joined = any(e["what"] == ORDER and e["gone"] for e in edits(base["copy"], now["copy"], "copy"))
        for m in [] if joined else [m for m in kept_at if 0 < (numbers[m] or 0) <= len(new)]:
            for kind in KINDS:
                own, rest = (placed([s["raw"] for k, s in enumerate(new, 1) if (k == numbers[m]) == mine], kind, near=False) for mine in (True, False))
                joined = joined or any(_often(rest, x) and not _often(own, x) for x in placed([theirs[m]["raw"]], kind, near=False))
        if joined:
            raise CleanupRefused("Steps change places, and a step of the copy belongs to more than one of the original")
    uids = {n: uid for uid, n in number_now.items()}
    warned = [n for n in remade if made[n] and any(warnings_of(x) or nots.read(x)[0] or nots.warning_words(x) for x in (new[n - 1]["text"], *(i["text"] for i in made[n])))]
    if warned:
        unsure = unsure or f"Step {warned[0]} has a warning, and the AI wrote that step again."
    plan = {"origin": [[uids.get(n, n), k] for _, n, k in result], "came": came, "link": link, "model": model,
            "ownLost": own_lost, "unsure": unsure, "order": order,
            "touched": {"steps": _touched(current, [s for s, _, _ in result]),
                        "lines": _other_lines(target.get("recipeIngredient") or [], lines)}}
    out = [{k: v for k, v in s.items() if k != "_m"} for s, _, _ in result]
    changes = {}
    if [easy._line_key(i) for i in lines] != [easy._line_key(i) for i in target.get("recipeIngredient") or []]:
        changes["recipeIngredient"] = lines
    if [(s.get("title") or "", s["text"]) for s in out] != [(s.get("title") or "", s.get("text") or "")
                                                            for s in current] or changes:
        changes["recipeInstructions"] = step_times.follow(current, out)
        easy_notes.follow(current, changes["recipeInstructions"], came, [n for _, n, _ in result], original, base.get("lines"))
    return {**plan, **({"changes": changes} if changes else {"nothing": True})}


def _other_lines(before: list[dict], after: list[dict]) -> list[str]:
    now = {i.get("referenceId"): easy._line_key(i) for i in after}
    return [i.get("referenceId") for i in before if now.get(i.get("referenceId")) != easy._line_key(i)]


def _food_of(line: dict) -> str:
    """The word that says what it is: "red onion" -> "onion"."""
    words = _words(line["name"])
    return _one(words[-1]) if words else ""


def _prepare_part(head: list, lang: str, gone: list, changed: list, lines: list, tools: list, body: list[str],
               steps: list[dict], keep: set[int], style: str = "standard") -> list:
    """The lines under "Prepare", by code: preparation of what went leaves, that of what is new comes. The title stays as
    it is, also the "Get ready" of older copies."""
    texts = easy.TEXTS.get(lang)
    had_title = next((e[0].get("title") for e in head if e[0].get("title")), "")
    still = {w for i in lines for w in line_facts(i)["food"]}
    lost = {w for w in map(_food_of, gone) if w} - still
    take = texts["take"].split("{")[0] if texts else "\0"

    def stays(entry: tuple, foods: set) -> bool:
        step, _, kind = entry
        return (kind in _PREHEAT_KINDS or step["text"].startswith(take) or id(step) in keep
                or not foods & set(_food_words(step["text"])))

    joined = style == "adhd" and lang == "en" and bool(gone or changed)
    if joined:  # "Dice zucchini and peppers.": one line for each food first, and joined again below
        foods = [n for n in {*(x["name"] for x in map(line_facts, lines)), *(x["name"] for x in gone)} if n]
        foods += [w for w in {*map(_food_of, map(line_facts, lines)), *map(_food_of, gone)} if w]
        head = [({**step, "text": text, "title": step.get("title") if not k else ""}, number, kind)
                if text != step["text"] else (step, number, kind)
                for step, number, kind in head
                for k, text in enumerate([step["text"]] if kind in _PREHEAT_KINDS or step["text"].startswith(take)
                                         or id(step) in keep else easy_words.cut_prepare(step["text"], foods))]
    out = [e for e in head if stays(e, lost)]
    if lang == "en" and changed:
        new = easy_prep.table_lines(changed, body, [])
        redone = {w for w in (_food_of(line_facts(i)) for i in changed)
                  if w and any(w in _food_words(text) for text in new)}
        out = [e for e in out if e[0]["text"] in new or stays(e, redone)]
        said = [e[0]["text"] for e in out] + body
        for text in new:
            if text not in said:
                out.append(({"title": "", "summary": "", "text": text, "ingredientReferences": [],
                             "noteReferences": [], "durationSeconds": None}, 0, ""))
    for n, (step, number, kind) in enumerate(out):
        if step["text"].startswith(take) and tools:
            more = [t for t in tools if not set(_words(t)) - easy._ARTICLES <= set(_words(step["text"]))]
            line = easy.tools_line(more, [s.get("text") or "" for s in steps], [], lang)
            if line and style == "adhd":
                line = easy.shorter_line(line)
            if line:
                out[n] = ({**step, "text": f"{step['text'].rstrip('.')}, {line[len(take):]}"}, number, kind)
    if joined:
        own = [n for n, e in enumerate(out) if e[1] == 0 and not e[2] and id(e[0]) not in keep
               and not e[0]["text"].startswith(take)]
        if own:
            blank = {**out[own[0]][0], "title": ""}
            made = [({**blank, "text": text}, 0, "") for text in
                    easy_words.join_prepare([out[n][0]["text"] for n in own])]
            out = [e for n, e in enumerate(out) if n not in own[1:]]
            out[own[0]:own[0] + 1] = made
    if out and texts and not any(e[0].get("title") for e in out):
        out[0][0]["title"] = had_title or texts["ready"]
    return out


def _no_match(said: str, where: str) -> str:
    return f"The two sizes in {where} do not match: “{said}”. {BY_HAND}"


def _line_text(line: dict) -> str:
    """A line with what its note says about the amount right behind the amount: "2 pound (905 g) beef"."""
    if not line["parsed"]:
        return line["raw"]
    notes = [x.strip() for x in re.split(r"[;,](?!\d)|(?=\()|(?<=\))", line["note"]) if x.strip()]
    sizes = [x if x[0] == "(" else f"({x})" for x in notes if is_size(x)]
    return " ".join([line["said"], *sizes, line["name"], *(x for x in notes if not is_size(x))])


def _wrong_line(was: dict | None, line: dict) -> str:
    """The two sizes of an ingredient line that do not match, or ""."""
    foods = [[w for w in x["food"] if w not in UNITS] if x else None for x in (was, line)]  # "2 lb/905 g beef"
    return mismatch(_line_text(was) if foods[0] == foods[1] else "", _line_text(line))


def _wrong_lines(before: list[dict], after: list[dict]) -> str:
    was = {i.get("referenceId"): line_facts(i) for i in before}
    lines = [(was.get(i.get("referenceId")), line_facts(i)) for i in after]
    return next((wrong for old, new in lines if old != new and (wrong := _wrong_line(old, new))), "")


def _own_mismatch(old: dict, new: dict, side: str) -> str:
    """Why an edit can't be handed on: only one of two sizes was changed, "3 pounds (905 g)"."""
    for n, k in _found(old["steps"], new["steps"]).items():
        was, step = old["steps"][k], new["steps"][n]
        if not _same_facts(was, step) and (wrong := mismatch(was["text"], step["text"])):
            return _no_match(wrong, f"step {step.get('at', n) + 1} of the {side}")
    found = match_lines(old["lines"], new["lines"])
    for n, line in enumerate(new["lines"]):
        was = old["lines"][found[n]] if n in found else None
        if not (was and _same_line(was, line)) and (wrong := _wrong_line(was, line)):
            return _no_match(wrong, f"an ingredient of the {side}")
    return ""


# --- to the original ------------------------------------------------------------------------------


def _changed_places(before: list, after: list) -> bool:
    """It can't be told which value went where."""
    return any(a != b and (b in before or a in after) for a, b in zip(before, after))


def _place_of(value: str, rows: list[Value], base_rows: list[list] | None) -> Value | None:
    """Where the step says the value. When it was edited too, what stands in its place now. ``base_rows``: what the step
    said before; a value that was not there is another one with the same number."""
    keys, was = [str(v.row[0]) for v in rows], [str(row[0]) for row in base_rows or []]
    if base_rows is not None and value not in was:
        return None
    if keys != was and was.count(value) == 1 and len(keys) == len(was):
        return None if _changed_places(was, keys) else rows[was.index(value)]
    if [k for k in was if k in keys] != [k for k in keys if k in was] and base_rows is not None:
        return None  # edited too, and in another order now
    return rows[keys.index(value)] if keys.count(value) == 1 else None


_GOES_ON = re.compile(r"\s*(?:$|[.,;:!?)]|(?:in|at|on|or|and|until|before|with|covered|uncovered|then|to|if|im|bei|oder|und|bis|"
                      r"mit|ruhen|ziehen|gehen|kühlen|marinieren|einweichen|quellen)\b)", re.I)


def _night(text: str, here: Value, said: str) -> tuple[int, str]:
    """(from where, what to write) to put a time where "overnight" is, or the other way round: "overnight" <-> "for 2
    hours". "" when the sentence would not be right."""
    before, english = text[:here.start], bool(re.search(r"over ?night", text[here.start:here.end] + said, re.I))
    if not _GOES_ON.match(text, here.end) or not before.strip() or re.search(r"[.!?:]\s*$", before):
        return 0, ""
    lead = re.search(r"\b(?:for|für)\s+(?:(?:about|around|approximately|etwa|ca\.)\s+)?$", before, re.I)
    if not lead and re.search(r"(?:\b(?:the|an?|your|in|after|of|until|than|least|most|about|around|to|within|every|another|up|over|by|from|"
                              r"or|der|die|das|nach|seit|mindestens|etwa|bis|vor|alle)|[-–—])\s*$", before, re.I):
        return 0, ""
    if easy._NIGHT.match(said):
        return (lead.start() if lead else here.start), said[:1].lower() + said[1:]
    return here.start, said if lead or not english else f"for {said}"


def _about_another(text: str, here: Value, source: str, a: Value, kind: str) -> bool:
    """The value stands in a step about something else than the value it would become: "2 cups water" and "2 cups stock"."""
    ours, theirs = placed([text], kind, near=False), placed([source], kind, near=False)
    if other_thing(clause(text, here), clause(source, a)):
        return True
    if any(of_another(i, ours, j, theirs) for i, x in enumerate(ours) if x[0].start == here.start for j, y in enumerate(theirs) if y[0].start == a.start):
        return True
    one, other = beside(text, here, kind), beside(source, a, kind)
    whole = subject(text), subject(source)
    return bool(whole[0] and whole[1]) and not whole[0] & whole[1] or bool(kind == "amounts" and one and other) and not one & other


def _put_in(text: str, here: Value, a: Value, b: Value,
            there: str = "original") -> tuple[list[tuple[int, int, str]] | None, str]:
    """(what to replace in ``text``, a doubt) so that ``here`` says what became of ``a`` in the other one, ``b``. Both sizes
    change together; one that only the original has is taken away, since it would be the old one. None: not certain."""
    out, unsure, other = [], "", "copy" if there == "original" else "original"
    if here.key != b.key:
        said = b.said[:b.end - b.start]
        if there == "copy" and b.second and not here.second:  # an amount goes over with both of its sizes
            said = b.said
        if said.endswith(".") and text[here.end:here.end + 1] == ".":
            said = said[:-1]
        start = here.start
        if bool(easy._NIGHT.match(text, start)) != bool(easy._NIGHT.match(said)):
            start, said = _night(text, here, said)
            if not said:
                return None, ""
        out.append((start, here.end, said))
    ours, theirs = here.second, b.second
    if not ours or (theirs and theirs.key == ours.key) or (not theirs and (here.key == b.key or ours.each)):
        return out, ""
    if here.key == a.key and (a.second is None or a.second.key != ours.key):
        unsure = f"The {there} gave another second size than the {other}: “{here.said}”."
    if theirs and len(theirs.spans) == len(ours.spans):
        for (start, end), (x, y) in zip(ours.spans, theirs.spans):
            out.append((start, end, theirs.text[x - theirs.start:y - theirs.start]))
    elif not ours.pure:
        return None, ""
    else:
        out.append((ours.start, ours.end, theirs.text if theirs else ""))
        unsure = unsure if theirs else f"The second size in “{here.said}” would go, since the {other} gives no new one."
    return out, unsure


def plan_to_original(base: dict, now: dict, original: dict, copy_recipe: dict) -> dict:
    """``{"changes": ...}``, or ``{"manual": why}`` when it is not certain what to change. ``now``: as ``carried``;
    the copy's may leave out changes that are items of their own."""
    old, new = base["copy"]["steps"], now["copy"]["steps"]
    found = _found(old, new)
    if len(found) != len(old) or len(found) != len(new) or len(_stayed(found)) != len(found):
        return {"manual": f"Steps were added, removed or moved in the copy. {BY_HAND}"}

    if why := _own_mismatch(base["copy"], now["copy"], "copy"):
        return {"manual": why}

    ours, theirs = base["original"]["steps"], now["original"]["steps"]
    place = {ours[k]["uid"]: n for k, n in _moved_to(ours, theirs).items()}
    base_of = {n: ours[k] for n, k in _found(ours, theirs).items()}
    steps = copy.deepcopy(original.get("recipeInstructions") or [])
    wanted: dict[tuple, tuple[Value, Value]] = {}  # (step of the original, kind, value) -> in the copy: was, is now
    source: dict[tuple, tuple[str, Value]] = {}  # the text the copy had it in; not a line about the oven, which has other words
    unsure, mixed = "", set()  # steps of the original where times or temperatures moved, so that they don't tell which is which
    for n, k in found.items():
        was, step = old[k], new[n]
        said = step.get("at", n) + 1
        if _warning_change(was["text"], step["text"]):  # words can't be carried over by code
            return {"manual": f"A warning changed in step {said} of the copy. {BY_HAND}"}
        if _same_facts(was, step):
            continue
        before, after = values(was["text"]), values(step["text"])
        for kind in KINDS:
            if _same_kind(was, step, kind):
                continue
            number = place.get(step.get("from")) if isinstance(step.get("from"), str) else None
            if number is None or len(before[kind]) != len(after[kind]):
                return {"manual": f"It is not clear where step {said} of the copy belongs in the original. {BY_HAND}"}
            if _moved(was, step, kind):
                mixed.add(number)
            here = _flat(new, step["from"], kind)
            if in_order(theirs[number][kind], [x[0].row for x in here]) and not astray(placed([theirs[number]["raw"]], kind), here):
                continue  # it says so already
            if _moved(was, step, kind):
                return {"manual": f"Values changed places in step {said} of the copy. {BY_HAND}"}
            if _other_things(was, step, kind):
                return {"manual": f"Step {said} of the copy is about something else now. {BY_HAND}"}
            for a, b in zip(before[kind], after[kind]):
                if not differ(a, b):
                    continue
                if step.get("kind") not in _PREHEAT_KINDS:
                    source.setdefault((number, kind, str(a.row[0])), (was["text"], a))
                if any(s.get("from") == step["from"] and a.row[0] in [v[0] for v in s[kind]]
                       and a.row[0] in [v[0] for v in old[found[m]][kind]] for m, s in enumerate(new)):
                    unsure = f"Another step of the copy still says the old value of step {number + 1}."
                if differ(wanted.setdefault((number, kind, str(a.row[0])), (a, b))[1], b):
                    return {"manual": f"The copy says two different things about step {number + 1}. {BY_HAND}"}
    made_in: dict[int, list[tuple[int, int, str]]] = {}
    for (n, kind, value), (a, b) in wanted.items():
        here = _place_of(value, values(steps[n].get("text") or "")[kind], base_of[n][kind] if n in base_of else None)
        if n in base_of:
            rows = placed([base_of[n]["raw"]], kind, n not in mixed)
            if any(str(rows[i][0].row[0]) == value for i in unplaced(rows, _flat(old, base_of[n]["uid"], kind, n not in mixed))):
                return {"manual": f"The original says the values of step {n + 1} otherwise, so it is not certain where "
                                  f"“{b.said}” belongs. {BY_HAND}"}
        if not here:
            return {"manual": f"Step {n + 1} of the original does not say the old value exactly once. {BY_HAND}"}
        if (n, kind, value) in source and _about_another(steps[n]["text"], here, *source[n, kind, value], kind):
            return {"manual": f"“{here.said}” in step {n + 1} of the original is about something else. {BY_HAND}"}
        made, doubt_about = _put_in(steps[n]["text"], here, a, b)
        if made is None:
            return {"manual": f"Companion can't tell what to do with “{here.said}” in step {n + 1} of the original. "
                              f"{BY_HAND}"}
        unsure = unsure or doubt_about
        made_in.setdefault(n, []).extend(made)
    try:
        for n, made in made_in.items():
            steps[n]["text"] = _put_all(steps[n]["text"], made, f"step {n + 1} of the original")
    except CleanupRefused as exc:
        return {"manual": f"{exc}. {BY_HAND}"}

    lines, link, doubt_about = _lines_for_original(base, now["copy"], original, copy_recipe)
    if lines is None:
        return {"manual": f"A changed ingredient of the copy has no partner in the original. {BY_HAND}"}
    if wrong := _wrong_lines(original.get("recipeIngredient") or [], lines):
        return {"manual": _no_match(wrong, "an ingredient of the original")}
    changes = {}
    if [easy._line_key(i) for i in lines] != [easy._line_key(i) for i in original.get("recipeIngredient") or []]:
        changes["recipeIngredient"] = lines
        have = {i.get("referenceId") for i in lines}
        for step in steps:
            step["ingredientReferences"] = [r for r in step.get("ingredientReferences") or []
                                            if r.get("referenceId") in have]
    if any(made_in.values()) or changes:
        changes["recipeInstructions"] = step_times.follow(original.get("recipeInstructions") or [], steps)
    marked = [{**s, "_m": m} for m, s in enumerate(steps)]
    return {**({"changes": changes} if changes else {"nothing": True}), "came": list(range(len(steps))), "link": link,
            "touched": {"steps": _touched(original.get("recipeInstructions") or [], marked),
                        "lines": _other_lines(original.get("recipeIngredient") or [], lines)},
            "unsure": unsure or doubt_about}


def _lines_for_original(base: dict, copy_snap: dict, original: dict, copy_recipe: dict) -> tuple[list | None, dict, str]:
    old, new = base["copy"]["lines"], copy_snap["lines"]
    refs = base.get("refs") or {}
    back = {b: a for a, b in refs.items()}
    link: dict[str, str | None] = {}
    unsure = ""
    found = match_lines(old, new)
    lines = copy.deepcopy(original.get("recipeIngredient") or [])
    where = {i.get("referenceId"): n for n, i in enumerate(lines)}
    drop, add = set(), []
    linked = {b for a, b in refs.items() if a in where}
    # What the copy still has of a line that Companion made two of ("salt and pepper to taste") and that is one line again in the original.
    halves = {i.get("originalText") for i in copy_recipe.get("recipeIngredient") or [] if i.get("originalText") and i.get("referenceId") not in linked}

    def both_in_one(ref: str | None) -> bool:
        """Only a person can say what an edit of the one half means for this line: else the other half is lost."""
        ours = lines[where[ref]] if ref in where else {}
        said = {ours.get("originalText"), ours.get("note"), *(x["raw"] for x in base["original"]["lines"] if x["ref"] == ref),
                *(i.get("originalText") for i in copy_recipe.get("recipeIngredient") or [] if i.get("referenceId") == refs.get(ref))}
        return bool(ours and said & halves)
    for n, facts in enumerate(new):
        line = _full(copy_recipe, facts)
        if n not in found:
            own = next((i for i in lines if i.get("referenceId") not in refs and facts["food"]
                        and line_facts(i)["food"] == facts["food"]), None)
            if own is None:
                made = {**copy.deepcopy(line), "referenceId": str(uuid.uuid4())}
                add.append(made)
                link[made["referenceId"]] = line.get("referenceId")
                continue
            link[own["referenceId"]] = line.get("referenceId")
            if not _same_line(line_facts(own), facts):
                unsure = f"The original has a line of its own for {facts['name'] or facts['raw']}."
                lines[where[own["referenceId"]]] = {**copy.deepcopy(line), "referenceId": own["referenceId"],
                                                    "title": own.get("title")}
            continue
        was = old[found[n]]
        if was["ref"] != facts["ref"] and was["ref"] in back:
            link[back[was["ref"]]] = facts["ref"]
        if not _same_line(was, facts):
            ref = back.get(was["ref"])
            if ref not in where or both_in_one(ref):
                return None, link, ""
            ours = lines[where[ref]]
            if _same_line(line_facts(ours), facts):
                continue  # it says so already
            if line.get("food") and ours.get("food") and was["food"] == facts["food"]:
                # the amount and unit; their own note stays unless the copy's was changed
                lines[where[ref]] = {**ours, "quantity": line.get("quantity"), "unit": copy.deepcopy(line.get("unit")),
                                     **({"note": line.get("note")} if was.get("note") != facts["note"] else {}),
                                     "display": ""}
            else:
                lines[where[ref]] = {**copy.deepcopy(line), "referenceId": ref, "title": ours.get("title")}
    for k, line in enumerate(old):
        if k not in found.values():
            ref = back.get(line["ref"])
            if ref is None or both_in_one(ref):
                return None, link, ""
            drop.add(ref)  # (it may be gone there too)
            link[ref] = None
    return [i for i in lines if i.get("referenceId") not in drop] + add, link, unsure


# --- is it certain? ---------------------------------------------------------------------------------


def _doubt_steps(old: dict, new: dict) -> str:
    found = _found(old["steps"], new["steps"])
    if old["steps"] and not new["steps"]:
        return "All the steps are gone."
    if any(n in found or sum(_in(s, new["steps"][n]) for s in old["steps"]) > 1 for n in reshaped(old["steps"], new["steps"], found)):
        return "A step was split, or two were joined."
    if len(found) < len(new["steps"]) and len(found) < len(old["steps"]):
        return "A step was rewritten, so Companion is not sure which step is which."
    if len(found) < len(old["steps"]) and any(old["steps"][k]["raw"] != new["steps"][n]["raw"]
                                              for n, k in found.items()):
        return "A step was removed and another one changed."
    return ""


def doubt(base: dict, now: dict, way: str, plan: dict, original: dict, target: dict, whole: dict | None = None) -> str:
    """Why Companion is not sure what goes over, for auto to ask. "" when it is certain. ``now`` may leave out changes
    that are items of their own; ``whole`` is the edited side with all of them."""
    lost = [x for x in (plan.get("unsure"), OWN_LOST if plan.get("ownLost") else "") if x and x.endswith(("would be lost.", "would be put back."))]
    if way == TO_COPY and lost:
        return " ".join(lost)  # first of all: it is what a yes would take away
    side = SOURCE[way]
    old, new = base[side], now[side]
    whole = whole or new
    found = _found(old["steps"], new["steps"])
    if any(old["steps"][k]["raw"] != new["steps"][n]["raw"] for n, k in found.items()) \
            or len(found) != len(old["steps"]) or len(found) != len(new["steps"]):
        if why := _doubt_steps(old, new) or _doubt_steps(old, whole):
            return why
    if any(_alike(old["steps"][k], new["steps"][n]) < CLEAR and not _same_facts(old["steps"][k], new["steps"][n])
           for n, k in found.items()):
        return "A step reads very differently now, so it may not be the same step."
    every = [sorted(k for s in part["steps"] for k, _ in warnings_of(s["text"], numbers=True))
             for part in (old, new)]
    if every[0] != every[1]:
        return "A warning changed. Companion never does that by itself."

    lines = match_lines(old["lines"], new["lines"])
    pairs = [(old["lines"][k], new["lines"][n]) for n, k in lines.items()
             if not _same_line(old["lines"][k], new["lines"][n])]
    added = [(None, line) for n, line in enumerate(new["lines"]) if n not in lines]
    removed = [(line, None) for k, line in enumerate(old["lines"]) if k not in lines.values()]
    after = {**target, **(plan.get("changes") or {})}
    steps = [s.get("text") or "" for s in after.get("recipeInstructions") or []]
    for was, line in pairs + added + removed:
        one = line or was
        food, name = _food_of(one), one["name"] or one["raw"]
        food_now = food if line else ""
        for side_lines in (old["lines"], new["lines"], whole["lines"]):
            if one["food"] and sum(x["food"] == one["food"] for x in side_lines) > 1:
                return f"There is more than one line of {name}, so Companion is not sure which one changed."
        if line and (line["unit"] not in ("", *UNIT_WORDS) or (was and bool(was["unit"]) != bool(line["unit"]))):
            return f"The unit of {name} is not clear."
        if was and line and was.get("word") == line["food"] and was["amount"] == line["amount"]:
            continue  # it is the same food under its proper name
        if was and (not line or _food_of(was) != food_now) and \
                not any(_food_of(was) in x["food"] for x in new["lines"]) \
                and any(_food_of(was) in _food_words(text) for text in steps):
            return f"A step still names {was['name']}, which is no longer an ingredient."
        if was and line:
            said = {f"{a:g} {was['unit']}".strip() for a in was["amount"]} | set().union(
                *(v.second.key.split("|") for v in values(_line_text(was))["amounts"] if v.second and not v.second.each))
            if any(food in _food_words(text) and said & amounts_said(text) for text in steps):
                return f"A step still says the old amount of {name}."
    if plan.get("unsure"):
        return plan["unsure"]
    if any(set(things(a["text"])) != set(things(b["text"])) and _split(a, b) for a, b in ((old["steps"][k], new["steps"][n]) for n, k in found.items())):
        return "A step names something else now, so it may not be the same step."  # "the pie" -> "the pie crust"
    if way != TO_COPY:
        return ""
    if now["copy"].get("lost") and "recipeInstructions" in (plan.get("changes") or {}) \
            and any(where is None for where in plan["touched"]["steps"].values()):
        return OWN_LOST
    theirs = {x["ref"]: x for x in base["copy"]["lines"]}
    ours = {x["ref"]: x for x in base["original"]["lines"]}
    for was, line in pairs + removed:
        there = theirs.get((base.get("refs") or {}).get(was["ref"]))
        if there and was["ref"] in ours and not (there["raw"] == was["raw"] or _same_line(was, there)):
            return f"The copy's line for {was['name'] or was['raw']} was different already."
    return ""


# --- which edits are one change -------------------------------------------------------------------


def _amounts_of(line: dict) -> set[str]:
    return {v.key for v in values(_line_text(line))["amounts"][:1]}


def _step_foods(base: dict, now: dict, e: dict) -> set[str]:
    """The foods that only the step before or only the step after names."""
    old, new = base[e["side"]]["steps"], now[e["side"]]["steps"]
    if e["what"] == STEP:
        return set(_food_words(old[e["k"]]["text"])) ^ set(_food_words(new[e["n"]]["text"]))
    before = {w for k in e["gone"] for w in _food_words(old[k]["text"])}
    return before ^ {w for n in e["loose"] for w in _food_words(new[n]["text"])}


def _together(base: dict, now: dict, a: dict, b: dict) -> bool:
    """Two edits that are clearly one change, or the same thing changed in both recipes."""
    if APART in (a["what"], b["what"]):
        a, b = (a, b) if a["what"] == APART else (b, a)
        if b["what"] not in (VALUE, STEP, APART):
            return False
        there = base[b["side"]]["steps"][b["k"]]
        return base["original"]["steps"][a["k"]]["uid"] == (there["uid"] if b["side"] == "original" else there.get("from"))
    if a["side"] == b["side"]:
        side = a["side"]
        old, new = base[side], now[side]
        if a["what"] == b["what"] == VALUE:
            steps = [new["steps"][e["n"]].get("from") for e in (a, b)]
            if a["kind"] == b["kind"] and isinstance(steps[0], str) and steps[0] == steps[1] \
                    and (a["a"][0] == b["b"][0] or b["a"][0] == a["b"][0]):
                return True  # one step says now what the other one said: they changed places
            if a["kind"] != b["kind"] or a["a"][0] != b["a"][0]:
                return False
            return a["kind"] == "temps" and a["b"][0] == b["b"][0] or isinstance(steps[0], str) and steps[0] == steps[1]
        if {a["what"], b["what"]} <= {STEP, ORDER}:  # an amount went from one step to another one
            here, there = (_new_and_gone(old["steps"], new["steps"], e) for e in (a, b))
            if any(x[0] == y[0] and same_thing(x[2], y[2]) for these, those in ((here[0], there[1]), (here[1], there[0])) for x in these for y in those):
                return True  # the same food with another value, in another step now
            one, other = (_came_and_went(old["steps"], new["steps"], e) for e in (a, b))
            return any(x[0] == y[0] and (x[1] == y[1] or _alike_words(x[1], y[1]) and (x[0] == "amounts" or len(x[1] & y[1]) > 1)) for these, those in ((one[0], other[1]), (one[1], other[0]))
                       for x in these for y in those)
        line, step = (a, b) if b["what"] in (VALUE, STEP, ORDER) else (b, a)
        if line["what"] not in (LINE, NEW_LINE, GONE_LINE) or step["what"] not in (VALUE, STEP, ORDER):
            return False
        was = old["lines"][line["k"]] if "k" in line else None
        is_now = new["lines"][line["n"]] if "n" in line else None
        food = _food_of(is_now or was)
        if step["what"] == VALUE:
            return bool(step["kind"] == "amounts" and was and is_now and step["a"][0] in _amounts_of(was)
                        and step["b"][0] in _amounts_of(is_now)
                        and food and food in _food_words(new["steps"][step["n"]]["text"]))
        foods = _step_foods(base, now, step)
        if was and is_now and _food_of(was) == food:  # another amount
            return bool(step["what"] == STEP and food and food in _food_words(new["steps"][step["n"]]["text"])
                        and _amounts_of(was) & {r[0] for r in old["steps"][step["k"]]["amounts"]}
                        and _amounts_of(is_now) & {r[0] for r in new["steps"][step["n"]]["amounts"]})
        return any(x and _food_of(x) in foods for x in (was, is_now))
    if a["side"] == "copy":
        a, b = b, a
    refs = base.get("refs") or {}
    if a["what"] == b["what"] == ORDER:  # steps the copy only has more or less stay as they are
        return not b["plain"]
    if a["what"] == b["what"] == NEW_LINE:
        lines = [now[e["side"]]["lines"][e["n"]]["food"] for e in (a, b)]
        return bool(lines[0]) and lines[0] == lines[1]
    if a.get("was") and b.get("was"):
        return refs.get(a["was"]) == b["was"]
    line, step = (a, b) if b["what"] == VALUE else (b, a)
    if line["what"] == LINE and step["what"] == VALUE and step["kind"] == "amounts":
        was = base[line["side"]]["lines"][line["k"]]
        return step["a"][0] in _amounts_of(was) and _food_of(was) in _food_words(
            now[step["side"]]["steps"][step["n"]]["text"])
    return False


def _hit(plan: dict, e: dict) -> bool:
    """The plan writes where the other recipe has the edit ``e`` of its own."""
    steps = plan["touched"]["steps"]
    if e["what"] == VALUE:
        return e["n"] in steps and (steps[e["n"]] is None or (e["kind"], e["i"]) in steps[e["n"]])
    if e["what"] in (STEP, APART):
        return e["n"] in steps
    if e["what"] == ORDER:
        return any(n in steps for n in e["loose"]) or bool(plan.get("order") and not e["plain"])
    return e.get("ref") in plan["touched"]["lines"]


def _offers(base: dict, now: dict, recipes: dict, answers: Answers) -> list[dict]:
    """Every change with its plan for each way. One that needs the AI while it can't be asked has ``later``."""
    every = {side: edits(base[side], now[side], side) for side in ("original", "copy")}
    known = {e["key"]: e for side in every for e in every[side]}
    groups = [{key} for key in known]

    def join(some: Callable[[set, set], bool]) -> bool:
        for n, a in enumerate(groups):
            for b in groups[n + 1:]:
                if some(a, b):
                    a |= b
                    groups.remove(b)
                    return True
        return False

    while join(lambda a, b: any(_together(base, now, known[x], known[y]) for x in a for y in b)):
        pass
    planned: dict[frozenset, dict] = {}
    while True:
        for keys in map(frozenset, groups):
            if keys not in planned:
                planned[keys] = _plans(base, now, recipes, every, keys, answers)

        def hits(a: set, b: set) -> bool:
            return any(_hit(plan, known[key]) for x, y in ((a, b), (b, a))
                       for way, plan in planned[frozenset(x)]["ways"].items() if "touched" in plan
                       for key in y if known[key]["side"] == TARGET[way])
        if not join(hits):
            offers = [planned[frozenset(keys)] for keys in groups]
            return offers + _own_lines(base, now, recipes, offers)


def _lines_said(old: list[dict], new: list[dict]) -> list[str]:
    """What becomes of Companion's own lines above these steps, in plain words."""
    lines = [easy_notes.lines_in(steps) for steps in (old, new)]
    return [f"Step {n}: “{a}” -> “{b}”" if a and b else f"Step {n}: “{b}” comes here" if b else f"Step {n}: “{a}” goes, it does not fit any more" for n, (a, b) in enumerate(zip(*lines), 1) if a != b]


def _line_marks(old: list[dict], new: list[dict], steps: list[dict], ours: list[dict], total: float) -> dict[int, str]:
    """For each of Companion's own lines that becomes another one or goes: what that was judged about, so that a "no" is only about that. The words of its step
    and of that step in the original; for the line about the whole recipe also every time in the copy, and the recipe's own ``total``;
    for a cooking word that is explained above another step now, the words of both steps."""
    home, times = {s["uid"]: s["raw"] for s in ours}, easy_notes._said({"recipeInstructions": [{"text": s["raw"]} for s in steps]})
    moved = [set(a) ^ set(b) for a, b in zip(easy_notes.words_in(old), easy_notes.words_in(new))]

    def both(n: int) -> list:
        return [[s["raw"] for words, s in zip(moved, steps) if words & moved[n]]] if moved[n] else []
    return {n: hashlib.sha256(json.dumps([a, b, s["raw"], home.get(s.get("from")), [times, total] if a.startswith("Whole recipe") else None, *both(n)]).encode()).hexdigest()[:16]
            for n, (a, b, s) in enumerate(zip(easy_notes.lines_in(old), easy_notes.lines_in(new), steps)) if a != b}


def _kept(base: dict, marks: dict[int, str]) -> dict:
    """``base["lines"]`` with these left as they are."""
    lines = {k: v for k, v in (base.get("lines") or {}).items() if k != "left"}
    return {**lines, "kept": [*sorted(_kept_marks(base) - set(marks.values())), *marks.values()][-MOST_KEPT:]}


def _kept_marks(base: dict) -> set[str]:
    """An earlier version saved only the words of the card ("left"): they were about the steps as they are saved in the pair."""
    lines, steps = base.get("lines") or {}, base["copy"]["steps"]
    found = set(lines.get("kept") or ())
    for said in lines.get("left") or ():
        m = re.fullmatch(r"Step (\d+): “(.*?)”(?: -> “(.*)”| goes, it does not fit any more)", said)
        if m and 0 < (n := int(m[1])) <= len(steps):
            old, new = [[{"summary": text if k == n - 1 else ""} for k in range(len(steps))] for text in (m[2], m[3] or "")]
            found |= set(_line_marks(old, new, steps, base["original"]["steps"], lines.get("total") or 0).values())
    return found


def _own_lines(base: dict, now: dict, recipes: dict, offers: list[dict]) -> list[dict]:
    """An item for the lines of Companion's own in the copy that an edit made wrong. None while another change would write the steps of the copy:
    that one puts them right too, and shows it."""
    if not base.get("lines") or any("recipeInstructions" in o["ways"].get(TO_COPY, {}).get("changes", {}) for o in offers):
        return []
    target, places = recipes["copy"], {s["uid"]: n for n, s in enumerate(now["original"]["steps"], 1)}
    theirs = _saved(base, now, {})["copy"]["steps"]  # each with the step it belongs to by now
    current = target.get("recipeInstructions") or []
    steps = copy.deepcopy(current)
    easy_notes.follow(current, steps, list(range(len(steps))), [None if s.get("kind") in _PREHEAT_KINDS else places.get(s.get("from")) for s in theirs],
                      recipes["original"], base["lines"])
    marks, kept = _line_marks(current, steps, theirs, now["original"]["steps"], easy_notes._own_total(recipes["original"])), _kept_marks(base)
    for n in [n for n, mark in marks.items() if mark in kept]:  # someone said that this one stays
        steps[n]["summary"] = current[n]["summary"]
        del marks[n]
    if not marks:
        return []
    said = _lines_said(current, steps)
    changes = {"recipeInstructions": steps}
    return [{"keys": [OWN_LINES], "changes": {"copy": said}, "says": [[OWN_LINES, said]], "ways": {TO_COPY: {
        "changes": changes, "marks": list(marks.values()), "came": list(range(len(steps))), "link": {}, "unsure": "", "old": _shown(target), "new": _shown({**target, **changes})}}}]


def _agree(base: dict, now: dict, mine: list[dict]) -> bool:
    """Were the values that stood in other places put right in Mealie? Only when both say the same in the same order now."""
    def about(e: dict) -> str | None:  # the step of the original
        if e["what"] not in (APART, VALUE, STEP):
            return None
        step = base[e["side"]]["steps"][e["k"]]
        return step["uid"] if e["side"] == "original" else step.get("from")

    if len({about(e) for e in mine}) != 1:
        return False  # more was changed than that
    for e in mine:
        if e["what"] != APART:
            continue
        was = base["original"]["steps"][e["k"]]
        text, steps = now["original"]["steps"][e["n"]]["raw"], now["copy"]["steps"]
        kinds = {kind for _, _, kind in was["apart"]} | {kind for x in mine if x["what"] != APART
                                                          for kind in ([x["kind"]] if x["what"] == VALUE else KINDS)}
        for kind in kinds:
            ours = placed([text], kind, near=False)
            if not any(same([x[0].row for x in ours], [x[0].row for x in theirs]) and not astray(ours, theirs)
                       for theirs in (_flat(steps, was["uid"], kind, near=False, oven=oven) for oven in (False, True))):
                return False
    return True


def _only_a_part(base: dict, now: dict, plan: dict, mine: list[dict]) -> bool:
    """Both were changed, and the plan leaves a value that the recipe it writes to has of its own: the two would go on saying
    different things there, without a word about it."""
    for e in mine:
        if e["what"] == VALUE:
            there, step = plan["touched"]["steps"].get(e["n"], set()), now[e["side"]]["steps"][e["n"]]
            source = now["original" if e["side"] == "copy" else "copy"]["steps"]
            uid = step.get("from") if e["side"] == "copy" else step["uid"]
            said = _rows([s["text"] for s in source if uid in (s["uid"], s.get("from"))])
            mine_now = (e["kind"], str(e["b"][0]), clause(step["raw"], values(step["raw"])[e["kind"]][e["i"]]))
            if there is not None and (e["kind"], e["i"]) not in there and not _says(said, mine_now):
                return True
        if e["what"] == ORDER:
            old, new, source = base[e["side"]]["steps"], now[e["side"]]["steps"], now["original" if e["side"] == "copy" else "copy"]["steps"]
            for kind in KINDS:
                was, after, said = (placed(texts, kind, near=False) for texts in (
                    [s["raw"] for s in old], [s.get("text") or "" for s in plan["changes"].get("recipeInstructions") or []], [s["raw"] for s in source]))
                if any(_often(was, x) < _often(after, x) > _often(said, x)
                       for x in placed([new[n]["raw"] for n in e["loose"]], kind, near=False)):
                    return True
        if e["what"] == STEP and (there := plan["touched"]["steps"].get(e["n"], set())) is not None:
            was, step = base[e["side"]]["steps"][e["k"]], now[e["side"]]["steps"][e["n"]]
            if {kind for kind in KINDS if not _same_kind(was, step, kind)} - {kind for kind, _ in there}:
                return True
    return False


def _still_apart(base: dict, now: dict, way: str, mine: list[dict], source: list[dict], after: list[dict], others: list[dict] = ()) -> str:
    """A value this card is about that only one of the two recipes would say after a yes (``source``: the steps as they were
    changed, ``after``: those of the other one as they would be), or "". Then the card would be gone, and the difference not.
    ``others``: edits of the recipe that is written to with a card of their own; what they changed stays different."""
    open_still = [row for e in others if e["what"] in (VALUE, STEP) for steps, n in ((base[e["side"]]["steps"], e["k"]), (now[e["side"]]["steps"], e["n"]))
                  for row in _rows([steps[n]["text"]])]
    ours, theirs = (_rows([easy.plain_step(s.get("text") or "")[0] for s in steps]) for steps in (source, after))
    for e in mine:
        old, new = base[e["side"]]["steps"], now[e["side"]]["steps"]
        if e["what"] == VALUE and e["side"] == SOURCE[way]:  # it was put into the step that belongs to it, maybe in other words
            if not any(x[:2] == (e["kind"], str(e["b"][0])) for x in theirs):
                return e["b"][1]
            was = old[e["k"]]["raw"]
            row = (e["kind"], str(e["a"][0]), clause(was, values(was)[e["kind"]][e["i"]]))
            if not _says(ours, row) and any(x[:2] == row[:2] and same_thing(x[2], row[2]) for x in theirs):
                return row[2].strip(" .")  # the old value stays beside the new one
            continue
        steps = [new[e["n"]], old[e["k"]]] if e["what"] in (VALUE, STEP) else \
            [new[n] for n in e["loose"]] + [old[k] for k in e["gone"]] if e["what"] == ORDER else []
        for row in _rows([s["text"] for s in steps]):
            if (_misses(ours, row, theirs) or _misses(theirs, row, ours)) and not _says(open_still, row):
                return row[2].strip(" .")
    return ""


def _plans(base: dict, now: dict, recipes: dict, every: dict, keys: frozenset, answers: Answers) -> dict:
    mine = [e for side in every.values() for e in side if e["key"] in keys]
    out = {"keys": sorted(keys), "ways": {}, "changes": {}, "says": [[e["key"], e["says"]] for e in mine]}
    for side in ("original", "copy"):
        said = [line for e in mine if e["side"] == side for line in e["lines"]]
        if not said:
            continue
        out["changes"][side] = said
        way = TO_COPY if side == "original" else TO_ORIGINAL
        if any(e["what"] == APART for e in mine):
            out["ways"][way] = {"nothing": True, "link": {}} if _agree(base, now, mine) else {
                "manual": "The original and the copy have these values in other places, so one of the two is probably wrong. "
                          "Companion can't tell which. Please compare them and correct the wrong one by hand in Mealie."}
            continue
        alone = revert(now[side], base[side], [e for e in every[side] if e["key"] not in keys])
        if alone is None:
            out["ways"][way] = {"manual": f"Companion can't tell this change apart from another one. {BY_HAND}"}
            continue
        source, target = recipe_of(recipes[side], alone), recipes[TARGET[way]]
        then = {**now, side: {**alone, "lines": [{**x, "at": n} for n, x in enumerate(alone["lines"])]}}
        try:
            if way == TO_COPY:
                plan = plan_to_copy(answers.ai, base, then, source, target, answers.style, answers)
            else:
                plan = plan_to_original(base, then, target, source)
        except (Later, AiUnavailable) as exc:
            out.update(later=True, trouble=exc if isinstance(exc, AiUnavailable) else None)
            continue
        except CleanupRefused as exc:
            plan = {"manual": f"{exc}. {BY_HAND}"}
        if way == TO_COPY and "recipeInstructions" in plan.get("changes", {}) and (wrong := _twice_or_lost(  # with its other changes
                *([s.get("text") or "" for s in steps] for steps in (recipes[side].get("recipeInstructions") or [], target.get("recipeInstructions") or [],
                                                                    plan["changes"]["recipeInstructions"])))):
            plan = {"manual": f"{wrong}. {BY_HAND}"}
        says = [s for s, facts in zip(source["recipeInstructions"], alone["steps"]) if way == TO_COPY or facts.get("kind") not in _PREHEAT_KINDS]
        if ("changes" in plan or "nothing" in plan) and (wrong := _still_apart(
                base, now, way, mine, says, plan.get("changes", {}).get("recipeInstructions", target.get("recipeInstructions") or []),
                [e for e in every[TARGET[way]] if e["key"] not in keys])):
            plan = {"manual": f"The two would still say different things about “{wrong}”. {BY_HAND}"}
        if way == TO_COPY and "recipeInstructions" in plan.get("changes", {}) and any(e["what"] == ORDER and e["side"] == "copy" for e in mine) and (
                wrong := _still_moved(base["copy"]["steps"], now["copy"]["steps"],
                                      [easy.plain_step(s.get("text") or "")[0] for s in plan["changes"]["recipeInstructions"]])):
            plan = {"manual": f"“{wrong}” was moved in the copy, and would stay in another place than in the original. {BY_HAND}"}
        if "recipeInstructions" in plan.get("changes", {}):
            after = [easy.plain_step(s.get("text") or "")[0] for s in plan["changes"]["recipeInstructions"]]
            if wrong := _given_up(base, now, way, alone, after) or _moved_back(base, now, way, alone, after):
                plan = {"manual": f"“{wrong}” was changed in the {TARGET[way].removeprefix('to-')}, and a yes would undo that. {BY_HAND}"}
            elif _only_here(base, now, way, mine, alone, after):
                plan = {"manual": f"Both recipes were changed here, each in another way. {BY_HAND}"}
        if "changes" in plan and _only_a_part(base, now, plan, [e for e in mine if e["side"] == TARGET[way]]):
            plan = {"manual": f"Both recipes were changed here, each in another way. {BY_HAND}"}
        if "changes" in plan:
            plan["unsure"] = doubt(base, then, way, plan, source, target, now[side])
            plan.update(old=_shown(target), new=_shown({**target, **plan["changes"]}))
        out["ways"][way] = plan
    return out


def _other(old: list, new: list) -> list[tuple[list, list]]:
    """The parts of two lists that are not the same."""
    found = difflib.SequenceMatcher(None, old, new, autojunk=False).get_opcodes()
    return [(old[a:b], new[c:d]) for what, a, b, c, d in found if what != "equal"]


def _sign(offer: dict) -> str:
    """Stands for what a person says yes to: what changed, and which words would be others in the other recipe. The
    rest of a step is not in it, so another change that is answered leaves this one as it is."""
    ways = {}
    for way, plan in offer["ways"].items():
        if "changes" not in plan:
            ways[way] = plan.get("manual")
            continue
        old, new = ([(s["title"], s["text"]) for s in plan[k]["steps"]] for k in ("old", "new"))
        ways[way] = [_other(plan["old"]["lines"], plan["new"]["lines"]), [
            [_other([a[0], *a[1].split()], [b[0], *b[1].split()]) for a, b in zip(was, now)] if len(was) == len(now)
            else [was, now] for was, now in _other(old, new)]]
        lines = [easy_notes.breaks_in(plan[k]["steps"]) for k in ("old", "new")]
        if lines[0] != lines[1]:  # (the line about the whole recipe can only go, and may have gone with another change)
            ways[way].append(_other(*lines))
        if any(words := easy_notes.words_in(plan["new"]["steps"])) or any(easy_notes.words_in(plan["old"]["steps"])):  # above which step each one comes to stand
            had, came = easy_notes.words_in(plan["old"]["steps"]), plan.get("came") or list(range(len(words)))
            moved = [[had[m] if m is not None and m < len(had) else [], x, step[1]] for x, m, step in zip(words, came, new)]
            if moved := [x for x in moved if x[0] != x[1]]:
                ways[way].append(moved)
    return hashlib.sha256(json.dumps([offer["says"], ways], sort_keys=True).encode()).hexdigest()[:32]


# --- looking --------------------------------------------------------------------------------------


def _shown(recipe: dict) -> dict:
    return {"lines": [ingredient_line(i) for i in recipe.get("recipeIngredient") or []],
            "steps": [{"title": s.get("title") or "", "text": s.get("text") or "", **({"summary": s["summary"]} if s.get("summary") else {})}
                      for s in recipe.get("recipeInstructions") or []]}


class Seen(list):
    """The items that wait, each with ``fresh``: nobody was told about it. ``trouble``: the AI did not answer."""
    trouble: AiUnavailable | None = None


def look(store: easy.EasyStore, queue: SyncStore, original: dict, copy_recipe: dict, *, ai: AiClient | None,
         style: str, wait: bool = False, again: bool = False, tell: bool = True,
         now: Callable[[], datetime] = utc_now) -> Seen:
    """Compare a pair; returns what waits about it now. ``wait``: the AI can't be asked right now; a change that needs
    it is looked at later, the others are not held up. ``again``: ask the AI anew. ``tell``: the caller tells people
    about what is fresh."""
    rid = original["id"]
    recipes = {"original": original, "copy": copy_recipe}
    checked = [original["updatedAt"], copy_recipe["updatedAt"]]
    pair = store.pair(rid)
    if not pair:
        return Seen()
    if not pair.get("sync"):  # a pair from before this: from here on
        with _lock(store.data_dir):
            store.set_pair(rid, {**pair, "sync": first_baseline(original, copy_recipe, []), "checked": checked})
        return Seen()
    base = _upgraded(pair["sync"])
    basis = {side: easy.basis(r) for side, r in recipes.items()}
    data = queue.load(rid)
    if data and all(easy.same_basis(data["basis"].get(side), b) for side, b in basis.items()) and not again and not data.get("open") and is_current(pair["sync"]):
        with _lock(store.data_dir):  # nothing that counts was saved since: only what could not be written last time
            if store.pair(rid) != pair or queue.load(rid) != data:
                return Seen()
            fresh = {x["no"] for x in data["items"] if x.get("retry") or x["told"] != x["sign"]}
            if tell or not fresh:
                data["items"] = [{**x, "retry": False, "told": x["sign"]} for x in data["items"]]
                queue.save(data)
                store.set_pair(rid, {**pair, "sync": base, "checked": checked})
        return Seen({**x, "fresh": x["no"] in fresh} for x in queue.of(rid))

    both = carried(base, snap(original), snap(copy_recipe))
    answers = Answers(ai, style, None if again else (data or {}).get("made"), wait)
    offers, same_now = _offers(base, both, recipes, answers), set()
    while settled := [o for o in offers if not o.get("later") and all("nothing" in p for p in o["ways"].values())]:
        keys = {k for o in settled for k in o["keys"]}  # the other one says it already
        sync = _settled(base, both, keys, {a: b for o in settled for p in o["ways"].values() for a, b in p["link"].items()})
        if not sync:
            offers = [o for o in offers if o not in settled]
            break
        base, same_now = sync, same_now | keys
        both = carried(base, snap(original), snap(copy_recipe))
        offers = _offers(base, both, recipes, answers)
    trouble = next((o["trouble"] for o in offers if o.get("trouble")), None)
    if again and trouble:  # what waits already stays
        raise trouble
    with _lock(store.data_dir):
        there = store.pair(rid)
        if there != pair:  # someone answered while this was worked out: the next look starts from that
            return Seen()
        pair = {**pair, "sync": base, **(_left(pair, drop=same_now) if same_now else {})}
        if not offers:
            sync = _saved(base, both, dict(base.get("refs") or {}))
            store.set_pair(rid, {**pair, "sync": sync, "checked": checked})
            queue.remove(rid)
            return Seen()
        items, number, waits = _numbered(offers, data, pair, now), pair.get("syncNo") or 0, False
        fresh = {x["no"] for x in items if x["told"] != x["sign"] or x["retry"]}
        waits = any(o.get("later") for o in offers) or bool(fresh and not tell)
        if tell:
            items = [{**x, "told": x["sign"], "retry": False} for x in items]
        number = max([number, *(x["no"] for x in items)])
        queue.save({"recipeId": rid, "slug": original["slug"], "name": original.get("name") or original["slug"],
                    "copyId": copy_recipe["id"], "copySlug": copy_recipe["slug"],
                    "copyName": copy_recipe.get("name") or copy_recipe["slug"], "basis": basis, "snaps": both,
                    "style": style, "checked": checked, "mixed": bool(base.get("mixed")),
                    "made": answers.used, "items": items, "open": waits})
        pair = {**pair, "syncNo": number, "checked": checked}
        if waits:
            pair.pop("checked")
        store.set_pair(rid, pair)
    seen = Seen({**x, "fresh": x["no"] in fresh} for x in queue.of(rid))
    seen.trouble = trouble
    for x in seen:
        if x["fresh"]:
            log.info("%r or its Easy to follow copy was changed: %s", x["name"], changes_text(x))
    return seen


def _numbered(offers: list[dict], data: dict | None, pair: dict, now: Callable[[], datetime]) -> list[dict]:
    """The offers as items. A change that was offered before keeps its number, also when it is another value now."""
    old = list((data or {}).get("items", ()))
    number = max([pair.get("syncNo") or 0, *(x["no"] for x in old)])
    items = []
    for offer in offers:
        if offer.get("later"):
            continue
        was = next((x for x in old if x["keys"] == offer["keys"]), None) \
            or next((x for x in old if set(x["keys"]) & set(offer["keys"])
                     and not any(x["keys"] == o["keys"] for o in offers)), None)
        if was:
            old.remove(was)
        else:
            number += 1
        sign = _sign(offer)
        kept = was if was and was["sign"] == sign else {}
        items.append({"no": was["no"] if was else number, "keys": offer["keys"], "changes": offer["changes"],
                      "ways": {way: {k: v for k, v in p.items() if k not in ("touched", "came", "origin", "link", "order")}
                               for way, p in offer["ways"].items()},
                      "sign": sign, "told": (was or {}).get("told", ""), "retry": bool(kept.get("retry")),
                      "why": kept.get("why") or "", "createdAt": (was or {}).get("createdAt") or now().isoformat(),
                      "model": next((p["model"] for p in offer["ways"].values() if p.get("model")), "")})
    return sorted(items, key=lambda x: x["no"])


def forget_change(store: easy.EasyStore, queue: SyncStore, key: str) -> None:
    """Make this suggestion anew at the next look; the others stay."""
    with _lock(store.data_dir):
        rid = key.partition(".")[0]
        _look_again(store, rid)
        queue.change(key, drop=True)
        data = queue.load(rid)
        if data:
            queue.save({**data, "open": True})


def _look_again(store: easy.EasyStore, rid: str) -> None:
    pair = store.pair(rid)
    if pair:
        store.set_pair(rid, {k: v for k, v in pair.items() if k != "checked"})


def try_again(store: easy.EasyStore, queue: SyncStore, key: str) -> None:
    """It could not be written just now: the same suggestion is taken up at the next look."""
    with _lock(store.data_dir):
        _look_again(store, key.partition(".")[0])
        queue.change(key, retry=True)


# --- yes and no -----------------------------------------------------------------------------------


def _settled(base: dict, now: dict, keys: set[str], link: dict, way: str = "", plan: dict | None = None,
             after: dict | None = None) -> dict | None:
    """The facts to save when the changes ``keys`` are answered: how it is now, without the changes that still wait.
    ``after``: the recipe as it was written (``way``, ``plan``). None: that can't be told."""
    sides, waits = {}, False
    for side in ("original", "copy"):
        rest = [e for e in edits(base[side], now[side], side) if e["key"] not in keys]
        waits = waits or bool(rest)
        if after is not None and TARGET[way] == side:
            made = _onward(base[side], now[side], after, rest, plan["came"], plan.get("origin"))
        else:
            made = _sure(revert(now[side], base[side], rest), now[side], rest)
        if made is None:
            log.warning("A change of a recipe or its easy copy could not be told apart from the others")
            return None
        sides[side] = made
    refs = {**(base.get("refs") or {}), **link}
    return {**_saved(base, sides, {a: b for a, b in refs.items() if b}),
            **({"mixed": True} if waits and base.get("mixed") else {})}


def _left(pair: dict, *, drop: set[str] = frozenset(), add: set[str] = frozenset()) -> dict:
    """The changes that someone wants to be different in the two."""
    left_ = sorted((set(pair.get("left") or ()) - set(drop)) | set(add))
    return {"left": left_, "differs": bool(left_)}


def _that_one(queue: SyncStore, key: str) -> dict:
    rid, _, number = key.partition(".")
    items = [x for x in queue.of(rid) if number in ("", str(x["no"]))] if rid else []
    if not items:
        raise CleanupRefused("Nothing is waiting about that recipe")
    if len(items) > 1:
        raise CleanupRefused("More than one change is waiting: say which one ("
                             + ", ".join(str(x["no"]) for x in items) + ")")
    return items[0]


def leave(store: easy.EasyStore, queue: SyncStore, key: str) -> dict:
    """"Leave them different", or "Keep these lines": this change is not asked about again. Works without Mealie."""
    with _lock(store.data_dir):
        item = _that_one(queue, key)
        rid = item["recipeId"]
        pair, data = store.pair(rid), queue.load(rid)
        if pair:
            keys = set(item["keys"])
            base = _upgraded(pair["sync"])
            sync = _settled(base, {**data["snaps"], **{k: _read_again(data["snaps"][k]) for k in ("original", "copy")}}, keys, {})
            if sync is None:
                raise CleanupRefused("Companion can't tell this change apart from the others. Answer those first")
            if OWN_LINES in keys:  # nothing that the two say is different
                marks = item["ways"][TO_COPY].get("marks")  # (a card from before has none)
                sync = {**sync, "lines": _kept(base, dict(enumerate(marks))) if marks else {**(base.get("lines") or {}), "left": item["changes"]["copy"]}}
            store.set_pair(rid, {**pair, "sync": sync, **_left(pair, add=keys - {OWN_LINES})})
        queue.change(item["key"], drop=True)
    return item


def _by_hand(client: MealieClient, store: easy.EasyStore, queue: SyncStore, item: dict) -> dict:
    """"Done, I changed it": go on from how this change is in the two now."""
    recipes = {"original": client.get_recipe(item["recipeId"]), "copy": client.get_recipe(item["copyId"])}
    with _lock(store.data_dir):
        rid = item["recipeId"]
        pair, data = store.pair(rid), queue.load(rid) or {}
        _that_one(queue, item["key"])  # still there
        if pair:
            base = _upgraded(pair["sync"])
            both = carried(base, snap(recipes["original"]), snap(recipes["copy"]))
            offers = _offers(base, both, recipes, Answers(None, item["style"], data.get("made"), wait=True))
            keys = {k for o in offers if set(o["keys"]) & set(item["keys"]) for k in o["keys"]}
            sync = _settled(base, both, keys, {})
            if sync is None:
                raise CleanupRefused("Companion can't tell this change apart from the others. Answer those first")
            store.set_pair(rid, {**pair, "sync": sync, **_left(pair, drop=keys)})
        queue.change(item["key"], drop=True)
        _look_again(store, rid)
    return {**item, "way": ""}


def approve(client: MealieClient, snapshots: SnapshotStore, store: easy.EasyStore, queue: SyncStore, key: str,
            *, way: str = "", dry_run: bool = False, now: Callable[[], datetime] = utc_now) -> dict:
    """Write one change one way. Returns the item with "way", the written recipe's "targetSlug" and "targetName". With
    nothing to write (by hand) it counts as done. The change is worked out again from the recipes as they are now, and
    only written when it is still what the person saw."""
    item = _that_one(queue, key)
    rid = item["recipeId"]
    pair = store.pair(rid)
    if not pair:
        raise CleanupRefused("Nothing is waiting about that recipe")
    ready = ready_ways(item)
    if not ready:
        return _by_hand(client, store, queue, item)
    if not way and len(ready) == 1 and len(item["changes"]) == 1:
        way = ready[0]
    if way not in ready:
        raise CleanupRefused("Say which way the change goes: to the copy or to the original"
                             if not way else f"There is nothing to write to {WAY_WORDS.get(way, way)}")
    recipes = {"original": client.get_recipe(rid), "copy": client.get_recipe(item["copyId"])}
    data = queue.load(rid) or {}
    base = _upgraded(pair["sync"])
    both = carried(base, snap(recipes["original"]), snap(recipes["copy"]))
    offers = _offers(base, both, recipes, Answers(None, item["style"], data.get("made"), wait=True))
    offer = next((o for o in offers if o["keys"] == item["keys"] and not o.get("later")), None)
    doubts = [(offer or {"ways": {}})["ways"].get(way, {}).get("unsure"), item["ways"][way].get("unsure")]
    if not offer or _sign(offer) != item["sign"] or doubts[0] and doubts[0] != doubts[1]:
        forget_change(store, queue, item["key"])
        raise Outdated(f"{item['name']!r} or its copy was changed after this suggestion; a new one is made")
    plan, side = offer["ways"][way], TARGET[way]
    target = recipes[side]
    refuse_left_alone(client, target)
    if other := next((r for r in recipes.values() if has_tag(r, client.leave_alone.archive)), None):  # one archived, and neither changes
        refuse_left_alone(client, other)
    done = {**item, "way": way, "targetSlug": target["slug"], "targetName": target.get("name") or target["slug"]}
    if dry_run:
        return done
    result = apply_change(client, snapshots, target, copy.deepcopy(plan["changes"]), feature=FEATURE,
                          note={"sync": way, "syncChange": changes_text(item), "suggestionModel": plan.get("model")},
                          now=now)
    with _lock(store.data_dir):
        pair, keys = store.pair(rid), set(offer["keys"])
        if pair:  # (another change may have been answered while Mealie wrote)
            base = _upgraded(pair["sync"])
            sync = _settled(base, both, keys, plan["link"], way, plan, snap(result.recipe))
            if sync and OWN_LINES in keys:  # for an undo of this: what it was judged about
                sync = {**sync, "lines": {**sync["lines"], "now": easy_notes._own_total(recipes["original"])}}
            if sync:
                store.set_pair(rid, {**pair, "sync": sync, **_left(pair, drop=keys)})
            else:  # both say it now, which the next look finds
                store.set_pair(rid, {**{k: v for k, v in pair.items() if k != "checked"}, "sync": {**base, "mixed": True}})
        queue.change(item["key"], drop=True)
    log.info("The change was put on %s of %r", WAY_WORDS[way], item["name"])
    try:  # what still waits is shown as it would be now
        fresh = {**recipes, side: result.recipe}
        look(store, queue, fresh["original"], fresh["copy"], ai=None, style=item["style"], wait=True, tell=False,
             now=now)
    except Exception:  # it is written; the next look does this too
        log.exception("What still waits could not be worked out again")
        _look_again(store, rid)
    if "recipeIngredient" in plan["changes"] and target.get("notes"):
        _look_again(store, rid)  # a note with the measurements may say the old amount: measure_again.py
    return done


def left_text(item: dict) -> str:
    """What to say after ``leave``."""
    if item.get("keys") == [OWN_LINES]:
        return f"The lines stay. Companion asks about them again only when their step in {item['name']} or its copy changes."
    return f"Left different. Companion does not ask about this change of {item['name']} again."


def changes_text(item: dict) -> str:
    return "; ".join(x for found in item["changes"].values() for x in found)


def told(item: dict) -> str:
    """What happened, for a message: "Shepherd's Pie was changed: Step 3: 350°F -> 375°F."."""
    both = {"original": item["name"], "copy": f"The easy copy of {item['name']}"}
    if len(item["changes"]) > 1:
        what = "; ".join(f"in {WAY_WORDS[way]}, {'; '.join(item['changes'][TARGET[way]])}"
                         for way in (TO_ORIGINAL, TO_COPY))
        return f"{item['name']} and its easy copy were changed in the same place: {what}."
    [side] = item["changes"]
    if item.get("keys") == [OWN_LINES]:
        return f"{both[side]} has lines that do not fit any more: {'; '.join(item['changes'][side])}."
    return f"{both[side]} was changed: {'; '.join(item['changes'][side])}."


def _marked(plan: dict) -> dict:
    """"old" and "new" of a plan, each step that differs with its "mark"."""
    old, new = [[dict(s) for s in plan[k]["steps"]] for k in ("old", "new")]
    found = match_steps([step_facts(s) for s in old], [step_facts(s) for s in new])
    for n, step in enumerate(new):
        if n not in found:
            step["mark"] = "new"
        elif (step["title"], step["text"]) != (old[found[n]]["title"], old[found[n]]["text"]) or easy_notes.lines_in([step]) != easy_notes.lines_in([old[found[n]]]):
            step["mark"] = old[found[n]]["mark"] = "changed"
    for k, step in enumerate(old):
        if k not in found.values():
            step["mark"] = "goes away"
    return {"old": {**plan["old"], "steps": old}, "new": {**plan["new"], "steps": new}}


def card(item: dict) -> dict:
    """What the page and the commands show."""
    ready = ready_ways(item)
    return {"copyName": item["copyName"], "why": item.get("why") or "",
            "doubts": [item["ways"][w]["unsure"] for w in ready
                       if item["ways"][w].get("unsure") and item["ways"][w]["unsure"] != item.get("why")],
            "own_lines": item.get("keys") == [OWN_LINES],
            "changes": [{"title": "Lines that do not fit any more:" if item.get("keys") == [OWN_LINES] else f"Changed in {'the original' if side == 'original' else 'the copy'}:", "lines": found}
                        for side, found in item["changes"].items()],
            "ways": [{"way": way, "where": WAY_WORDS[way], **_marked(item["ways"][way])} for way in ready],
            "manual": [plan["manual"] for plan in item["ways"].values() if "manual" in plan],
            "both": len(item["changes"]) > 1}


def describe(item: dict) -> list[str]:
    seen = card(item)
    out = [f"{item['name']}  ({item['slug']})  and  {item['copyName']}"]
    for part in seen["changes"]:
        out += [part["title"]] + [f"  - {x}" for x in part["lines"]]
    for way in seen["ways"]:
        out += ["", f"Suggested for {way['where']}:"]
        out += [f"  {x}" for x in way["new"]["lines"] if way["new"]["lines"] != way["old"]["lines"]]
        for n, (s, line) in enumerate(zip(way["new"]["steps"], easy_notes.lines_in(way["new"]["steps"])), 1):
            out += ([f"  ({line})"] if line else []) + [f"  {n}. {s['text']}"]
    out += seen["manual"] + seen["doubts"] + ([seen["why"]] if seen["why"] else [])
    return out
