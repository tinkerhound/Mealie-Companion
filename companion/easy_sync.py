"""Easy to follow: when the original or its copy is edited in Mealie, offer the same change for the other one.

Only facts count: an ingredient added, removed or with another amount or unit; a step added, removed or moved; another
amount, time or temperature. Wording, names, tags, pictures and Companion's own writes don't.

    look     the facts of both now, against the facts saved in the pair  ->  what differs  ->  a suggestion per way
    approve  both unchanged since?  ->  write the other recipe (shared write path)  ->  new facts saved
    leave    new facts saved, nothing written

To the copy, only the changed and new steps are made again by the AI; every other step stays byte for byte. To the
original there is no AI: a changed value is replaced in the step it came from, only when it is there exactly once.

The saved facts are ``pair["sync"]`` in ``easy-pairs.json``; what waits is ``<data>/easy-sync/<original id>.json``.
"""

from __future__ import annotations

import copy
import difflib
import re
import uuid
from datetime import datetime
from pathlib import Path
from typing import Callable

from . import cleanup_checks as checks
from . import easy, easy_prep, easy_words
from .ai import AiBadReply, AiClient
from .cleanup_feature import CleanupRefused, Outdated, SuggestionRejected, ingredient_line
from .easy_values import UNIT_WORDS, UNITS, Value, amounts_said, differ, is_size, left, mismatch, same, values
from .log import get_logger
from .mealie import MealieClient
from .store import _SAFE_ID, SnapshotStore, read_checked, utc_now, write_json
from .step_names import _words
from .writer import apply_change, refuse_left_alone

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
PART_OF = 0.6  # of a step's words are in another one: it was split off or joined to it
_PREHEAT_KINDS = ("preheat", "oven")
KINDS = ("amounts", "times", "temps")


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
    unit = ((ing.get("unit") or {}).get("name") or "").strip().casefold()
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
        clean = checks._clean(raw)
        sizes = _amounts(" ".join(a or b for a, b in re.findall(  # "2 pounds (905 g)", "2 lb/905 g"
            r"\(([^)]*)\)|[^\W\d_]\s*/\s*(?=\d)([^,(]*)", clean)))
        head = re.sub(r"\([^)]*\)", " ", clean).split(",")[0]
        found = _LEADING.match(head)
        lead = (found.group(1) or "").strip()
        amount = [1.0] if lead.lower() in ("a", "an", "one") else _amounts(lead)
        name = head[found.end():].strip()
        said = lead
    words = name.split()
    for k, word in enumerate(words):  # "3 garlic cloves", "2 cups flour"
        if not unit or UNITS.get(unit, unit) == UNITS.get(word.casefold().rstrip("."), ""):
            known = UNITS.get(word.casefold().rstrip("."))
            if known and len(words) > 1:
                unit, said = unit or known, f"{said} {word}".strip() if not parsed else said
                words = words[:k] + words[k + 1:]
                break
    if words and words[0].casefold() == "of":
        words = words[1:]
    name = " ".join(words)
    return {"ref": ing.get("referenceId") or "", "amount": amount, "unit": UNITS.get(unit, unit.rstrip("s")),
            "food": _food_words(name), "name": name, "said": said, "sizes": sizes, "raw": raw,
            "parsed": parsed, "note": note, "from": " ".join(str(ing.get("originalText") or "").split())}


def _same_line(old: dict, new: dict) -> bool:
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
    return all(same(a[kind], b[kind]) for kind in KINDS)


def _alike(a: dict, b: dict) -> float:
    return difflib.SequenceMatcher(None, _words(a["text"]), _words(b["text"]), autojunk=False).ratio()


def match_steps(old: list[dict], new: list[dict]) -> dict[int, int]:
    """new position -> old position: the most alike first; then, between the same neighbours, a step that was only
    put in other words."""
    scores = sorted(((_alike(a, b) + (0.05 if _same_facts(a, b) else 0), -abs(k - n), n, k)
                     for n, b in enumerate(new) for k, a in enumerate(old)), reverse=True)
    found: dict[int, int] = {}
    for score, _, n, k in scores:
        if score >= SIMILAR and n not in found and k not in found.values():
            found[n] = k
    for n, step in enumerate(new):
        if n in found:
            continue
        low = max((found[m] for m in found if m < n), default=-1)
        high = min((found[m] for m in found if m > n), default=len(old))
        k = next((k for k in range(low + 1, high) if k not in found.values() and _same_facts(old[k], step)), None)
        if k is not None:
            found[n] = k
    return found


def _said_words(step: dict) -> set[str]:
    return {w for w in _words(step["text"]) if len(w) >= 3 and w not in easy._STOP | easy._ARTICLES}


def _in(part: dict, whole: dict) -> bool:
    """Most of what ``part`` says is in ``whole``."""
    words = _said_words(part)
    return len(words) > 1 and len(words & _said_words(whole)) / len(words) >= PART_OF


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
    return {"lines": [f for f in map(line_facts, recipe.get("recipeIngredient") or []) if f["raw"]],
            "steps": [step_facts(s) for s in recipe.get("recipeInstructions") or []]}


def _said(line: dict) -> str:
    return line["said"] or "no amount"


def _sizes_said(line: dict) -> str:
    """The amount of a line with its second size: "2 pounds (905 g)"."""
    first = next(iter(values(_line_text(line))["amounts"]), None)
    return first.said if first and first.second and first.said.startswith(line["said"]) else _said(line)


def differences(old: dict, new: dict) -> list[str]:
    """What another cook would notice, in plain words. Empty: only wording."""
    out: list[str] = []
    found = match_lines(old["lines"], new["lines"])
    for n, line in enumerate(new["lines"]):
        if n not in found:
            out.append(f"New ingredient: {line['raw']}")
            continue
        was = old["lines"][found[n]]
        if _same_line(was, line):
            continue
        name = line["name"][:1].upper() + line["name"][1:]
        if was["food"] == line["food"] and _said(was) != _said(line):
            out.append(f"{name}: {_sizes_said(was)} -> {_sizes_said(line)}")
        else:
            out.append(f"Ingredient changed: “{was['raw']}” -> “{line['raw']}”")
    out += [f"Ingredient removed: {line['raw']}" for k, line in enumerate(old["lines"]) if k not in found.values()]

    found = match_steps(old["steps"], new["steps"])
    stayed = _stayed(found)
    for n, step in enumerate(new["steps"]):
        if n not in found:
            out.append(f"New step after step {n}" if n else "New first step")
            if change := _warning_change("", step["text"]):
                out.append(f"Step {n + 1}: the warning changed: {change}")
            continue
        was = old["steps"][found[n]]
        if n not in stayed:
            out.append(f"Step {found[n] + 1} moved to place {n + 1}")
        for kind in KINDS:
            if not same(was[kind], step[kind]):
                before, after = left(was[kind], step[kind]), left(step[kind], was[kind])
                out.append(f"Step {n + 1}: {', '.join(before) or 'nothing'} -> {', '.join(after) or 'nothing'}")
        if change := _warning_change(was["text"], step["text"]):
            out.append(f"Step {n + 1}: the warning changed: {change}")
    for k, was in enumerate(old["steps"]):
        if k not in found.values():
            out.append(f"Step {k + 1} removed")
            if change := _warning_change(was["text"], ""):
                out.append(f"Step {k + 1}: the warning changed: {change}")
    return out


# --- the saved facts of a pair --------------------------------------------------------------------


def _with_origin(copy_snap: dict, origin: list[tuple]) -> dict:
    """``from``: the original's step a step of the copy came from (0 = Get ready, None = the person's own)."""
    for step, (number, kind) in zip(copy_snap["steps"], origin):
        step["from"], step["kind"] = number, kind
    return copy_snap


def first_baseline(original: dict, copy_recipe: dict, items: list[dict]) -> dict:
    origin = [(i["from"], i["kind"] if i["kind"] in _PREHEAT_KINDS else "") for i in items]
    return {"original": snap(original), "copy": _with_origin(snap(copy_recipe), origin),
            "refs": {a: b for a, (b, _) in easy.line_pairs(original, copy_recipe).items()}}


def _moved_to(old: list[dict], new: list[dict]) -> dict[int, int]:
    """old position -> new position of the original's steps. Two may go to one that was made of both."""
    found = {k: n for n, k in match_steps(old, new).items()}
    for k, step in enumerate(old):
        words = set(_words(step["text"]))
        if k in found or not words:
            continue
        shared, n = max(((len(words & set(_words(s["text"]))) / len(words), n) for n, s in enumerate(new)),
                        default=(0, 0))
        if shared >= 0.6:
            found[k] = n
    return found


def carried(base: dict, original_snap: dict, copy_snap: dict, *, theirs: bool = True) -> dict:
    """The pair's facts for these two snapshots, keeping which step of the copy came from which."""
    moved = _moved_to(base["original"]["steps"], original_snap["steps"])
    found = match_steps(base["copy"]["steps"], copy_snap["steps"])
    origin = []
    for n in range(len(copy_snap["steps"])):
        was = base["copy"]["steps"][found[n]] if n in found else {"from": None, "kind": ""}
        number = was.get("from")
        if number:
            number = moved[number - 1] + 1 if number - 1 in moved else None
        origin.append((number, was.get("kind") or ""))
        step = copy_snap["steps"][n]  # ``own``: the words are a person's, not what Companion put there
        if was.get("own") or (theirs and (n not in found or was.get("raw", step["raw"]) != step["raw"])):
            step["own"] = True
    if theirs and len(found) < min(len(base["copy"]["steps"]), len(copy_snap["steps"])) \
            or base["copy"].get("lost"):
        copy_snap["lost"] = True  # a step of the copy was rewritten: where it belongs is not known
    return {"original": original_snap, "copy": _with_origin(copy_snap, origin), "refs": dict(base.get("refs") or {})}


def own_write(data_dir: Path, before: dict, after: dict) -> None:
    """Companion changed a recipe itself (parsing, clearer steps, undo ...): that is no edit to hand on. A person's
    edit that was not handled yet stays one. Never a reason for the write to fail."""
    try:
        store = easy.EasyStore(data_dir)
        if not store.pairs_file.exists():
            return
        for rid, pair in store.pairs().items():
            side = "original" if rid == before["id"] else "copy" if pair.get("copyId") == before["id"] else ""
            base = pair.get("sync")
            if not side or not base:
                continue
            old, new = snap(before), snap(after)
            if not differences(base[side], old):
                both = {"original": base["original"], "copy": base["copy"], side: new}
                pair["sync"] = {**carried(base, both["original"], copy.deepcopy(both["copy"]), theirs=False),
                                **({"mixed": True} if base.get("mixed") else {})}
            elif differences(old, new):
                pair["sync"] = {**base, "mixed": True}  # both in one: never by itself
            else:
                continue
            store.set_pair(rid, pair)
    except Exception:
        log.exception("Could not note Companion's own change for Easy to follow")


# --- what waits -----------------------------------------------------------------------------------


class SyncStore:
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
            if data["recipeId"] != p.stem or not isinstance(data["ways"], dict) or not isinstance(data["snaps"], dict):
                raise ValueError("not a change to hand on")
        return read_checked(p, fits)

    def get(self, recipe_id: str) -> dict | None:
        return self._read(self.path(recipe_id))

    def save(self, data: dict) -> None:
        write_json(self.path(data["recipeId"]), data)

    def remove(self, recipe_id: str) -> None:
        self.path(recipe_id).unlink(missing_ok=True)

    def waiting(self) -> list[dict]:
        if not self.root.is_dir():
            return []
        return [data for p in sorted(self.root.glob("*.json")) if (data := self._read(p))]


def ready_ways(item: dict) -> list[str]:
    """The ways there is something to write for."""
    return [way for way, plan in item["ways"].items() if "changes" in plan]


# --- to the copy ----------------------------------------------------------------------------------


def _lines_for_copy(pair_base: dict, original: dict, target: dict, now_original: dict) -> tuple[list, dict, list, list]:
    """(the copy's new ingredient lines, refs, the original lines that are new or changed, the foods that went)."""
    base = pair_base["original"]["lines"]
    refs = dict(pair_base.get("refs") or {})
    theirs = {i.get("referenceId"): i for i in target.get("recipeIngredient") or []}
    found = match_lines(base, now_original["lines"])
    out, changed, new_refs, replaced = [], [], {}, []
    n = -1
    for line in original.get("recipeIngredient") or []:
        if not line_facts(line)["raw"]:  # only a heading: the copy's own stays
            there = refs.get(line.get("referenceId"))
            if there in theirs:
                out.append(copy.deepcopy(theirs[there]))
                new_refs[line["referenceId"]] = there
            continue
        n += 1
        was = base[found[n]] if n in found else None
        there = refs.get(was["ref"]) if was else None
        if was and _same_line(was, now_original["lines"][n]):
            if there in theirs:  # else: the copy has it no more, and that stays so
                out.append(copy.deepcopy(theirs[there]))
                new_refs[line["referenceId"]] = there
            continue
        if was and not there:  # a second line beside the old one would be wrong
            raise CleanupRefused("Companion can't tell which ingredient of the copy belongs to a changed one")
        made = {**copy.deepcopy(line), "referenceId": there or str(uuid.uuid4())}
        if was and _food_of(was) != _food_of(now_original["lines"][n]):
            replaced.append(was)
        out.append(made)
        new_refs[line["referenceId"]] = made["referenceId"]
        changed.append(line)
    from_original = set(refs.values())
    out += [copy.deepcopy(i) for ref, i in theirs.items() if ref not in from_original]  # the copy's own
    gone = [base[k] for k in range(len(base)) if k not in found.values()] + replaced
    return out, new_refs, changed, gone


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


def plan_to_copy(ai: AiClient | None, base: dict, now: dict, original: dict, target: dict, style: str) -> dict:
    """``now``: the pair's facts for both recipes as they are (``carried``)."""
    if why := _own_mismatch(base["original"], now["original"], "original"):
        raise CleanupRefused(why.removesuffix(f". {BY_HAND}"))
    steps = original.get("recipeInstructions") or []
    lines, refs, changed_lines, gone_lines = _lines_for_copy(base, original, target, now["original"])
    found = match_steps(base["original"]["steps"], now["original"]["steps"])
    changed = [n + 1 for n, s in enumerate(now["original"]["steps"])
               if n not in found or not _same_facts(base["original"]["steps"][found[n]], s)
               or _warning_change(base["original"]["steps"][found[n]]["text"], s["text"])]
    changed = sorted(set(changed) | {n + 1 for n in reshaped(base["original"]["steps"], now["original"]["steps"],
                                                             found)})
    # the same facts, but a step names another of the ingredients that changed ("the butter" -> "the oil")
    have = {w for w in map(_food_of, base["original"]["lines"]) if w}
    swapped = {w for w in map(_food_of, gone_lines + [line_facts(i) for i in changed_lines]) if w
               if w not in have or w in {_food_of(x) for x in gone_lines}}
    changed = sorted(set(changed) | {
        n + 1 for n, k in found.items()
        if swapped & set(_food_words(base["original"]["steps"][k]["text"]))
        != swapped & set(_food_words(now["original"]["steps"][n]["text"]))})
    if changed and not any(s.get("from") for s in base["copy"]["steps"]):  # it would double the steps
        raise CleanupRefused("Companion can't tell which steps of the copy belong to which of the original")
    made, tools, model = _new_items(ai, original, changed, style)

    # which old step of the original each step of the copy stands for now, by the original's numbering today
    number_now = {k + 1: n + 1 for n, k in found.items()}
    was = match_steps(base["copy"]["steps"], now["copy"]["steps"])
    current = target.get("recipeInstructions") or []
    if changed:  # a step that stays as it is, with nothing in the copy: making others again could lose what it says
        placed = {number_now.get(base["copy"]["steps"][k].get("from")) for k in was.values()}
        for n, step in enumerate(steps, 1):
            text = easy.plain_step(step.get("text") or "")[0].strip()
            if text and n not in changed and n not in placed and not easy._is_preheat(text):
                raise CleanupRefused("Companion can't tell which steps of the copy belong to which of the original")
    own_lost = False  # words of a person in a step that goes or is made again
    titles: dict[int, str] = {}  # of the groups that are made again
    head: list[tuple[dict, int, str]] = []
    groups: dict[int, list] = {}
    after: dict[int, list] = {}  # lines that are no step of the original: behind the group they stood behind
    last = 0
    for k, step in enumerate(current):
        info = base["copy"]["steps"][was[k]] if k in was else {"from": None, "kind": ""}
        number, kind = info.get("from"), info.get("kind") or ""
        entry = (copy.deepcopy(step), number_now.get(number) if number else number, kind)
        if (number == 0 or kind in _PREHEAT_KINDS) and not last:
            head.append(entry)
        elif number == 0 or kind in _PREHEAT_KINDS or number is None:
            after.setdefault(last, []).append(entry)
        elif number in number_now:
            last = number_now[number]
            if last not in changed:
                groups.setdefault(last, []).append(entry)
            else:
                own_lost = own_lost or bool(info.get("own"))
                if step.get("title"):
                    titles.setdefault(last, step["title"])
        else:
            own_lost = own_lost or bool(info.get("own"))

    lang = easy.language(original)
    texts = easy.TEXTS.get(lang)
    old_temp = easy.oven_temperature(base["original"]["steps"])[0]
    temp, oven_step = easy.oven_temperature(steps)
    preheats = [e for e in head + [e for some in after.values() for e in some] if e[2] in _PREHEAT_KINDS]
    if preheats and checks.numbers(temp) != checks.numbers(old_temp):
        def move(entry: tuple) -> list:
            if entry[2] not in _PREHEAT_KINDS:
                return [entry]
            if not temp or not texts:
                return []
            text = entry[0]["text"]
            there = [v for v in values(text)["temps"] if v.key == values(old_temp)["temps"][0].key] if old_temp else []
            if len(there) == 1:  # with its second size
                text = text[:there[0].start] + temp + text[(there[0].second or there[0]).end:]
            else:
                text = texts["preheat"].format(temp)
            return [({**entry[0], "text": text}, oven_step, entry[2])]
        head = [e for x in head for e in move(x)]
        after = {key: [e for x in some for e in move(x)] for key, some in after.items()}
    if preheats:
        made = {n: [i for i in items if not (easy._is_preheat(i["text"])
                                             and checks.numbers(i["text"]) <= checks.numbers(temp))]
                for n, items in made.items()}

    # the new steps, with pictures, links, times and ingredient links as in a new version
    fresh = [i for n in changed for i in made[n]]
    for n in changed:  # a step that is only a picture
        if not made[n] and easy.plain_step(steps[n - 1].get("text") or "")[1]:
            fresh.append({"text": "", "from": n, "kind": "action", "title": ""})
    ours = [i for i in original.get("recipeIngredient") or [] if i.get("referenceId") in refs]
    linked = {**original, "recipeIngredient": ours,
              "recipeInstructions": [s if n in changed else {"text": ""} for n, s in enumerate(steps, 1)]}
    mirrored = {**target, "recipeIngredient": [{**i, "referenceId": refs[i["referenceId"]]} for i in ours]}
    built = easy.build_steps(linked, fresh, mirrored)
    for item, step in zip(fresh, built):
        step["text"] = step["text"].strip()
        groups.setdefault(item["from"], []).append((step, item["from"], ""))
    for n in changed:
        title = (steps[n - 1].get("title") or "").strip() or titles.get(n, "")
        if title and groups.get(n):
            groups[n][0][0]["title"] = title

    body = list(after.get(0, []))
    for n in range(1, len(steps) + 1):
        body += groups.get(n, []) + after.get(n, [])
    if texts and temp and not old_temp and not preheats:  # the oven is new
        items = [{"text": s["text"], "from": number, "entry": (s, number, kind)} for s, number, kind in body]
        placed = easy.place_preheat(items, temp, oven_step, texts, [s.get("text") or "" for s in steps])
        if style == "adhd" and lang == "en":
            placed = [i if "entry" in i else {**i, "text": easy.shorter_line(i["text"])} for i in placed]
        body = [i["entry"] if "entry" in i else
                ({"title": "", "summary": "", "text": i["text"], "ingredientReferences": [], "noteReferences": [],
                  "durationSeconds": None}, i["from"], i["kind"]) for i in placed]

    persons = {s.get("raw") for s in base["copy"]["steps"] + now["copy"]["steps"] if s.get("own")}
    ours_to_keep = {id(entry[0]) for entry in head if entry[0].get("text") in persons}
    cook = texts["cook"] if texts and head else ""
    if cook and not any((s.get("title") or "").strip() == cook for s in steps) \
            and any(s.get("title") == cook for s, _, _ in body[1:]):
        for step, _, _ in body:
            if step.get("title") == cook:
                step["title"] = ""
        body[0][0]["title"] = body[0][0].get("title") or cook
    head = _get_ready(head, lang, gone_lines, changed_lines, lines, tools, [s["text"] for s, _, _ in body], steps,
                      ours_to_keep, style)
    result = head + body
    have = {i.get("referenceId") for i in lines}
    for step, _, _ in result:
        step["ingredientReferences"] = [r for r in step.get("ingredientReferences") or [] if r.get("referenceId") in have]
    had = "\n".join(s.get("text") or "" for s in current)
    for step, _, _ in result:
        if (wrong := mismatch("", step["text"])) and wrong not in had:
            raise CleanupRefused(_no_match(wrong, "a new step of the copy").removesuffix(f". {BY_HAND}"))
    changes = {}
    if [easy._line_key(i) for i in lines] != [easy._line_key(i) for i in target.get("recipeIngredient") or []]:
        changes["recipeIngredient"] = lines
    if [(s.get("title") or "", s["text"]) for s, _, _ in result] != [(s.get("title") or "", s.get("text") or "")
                                                                   for s in current] or changes:
        changes["recipeInstructions"] = [s for s, _, _ in result]
    return {**({"changes": changes} if changes else {"nothing": True}), "origin": [[n, k] for _, n, k in result],
            "refs": refs, "model": model, "ownLost": own_lost}


def _food_of(line: dict) -> str:
    """The word that says what it is: "red onion" -> "onion"."""
    words = _words(line["name"])
    return _one(words[-1]) if words else ""


def _get_ready(head: list, lang: str, gone: list, changed: list, lines: list, tools: list, body: list[str],
               steps: list[dict], keep: set[int], style: str = "standard") -> list:
    """The "Get ready" lines, by code: preparation of what went leaves, that of what is new comes."""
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
    for n, k in match_steps(old["steps"], new["steps"]).items():
        was, step = old["steps"][k], new["steps"][n]
        if not _same_facts(was, step) and (wrong := mismatch(was["text"], step["text"])):
            return _no_match(wrong, f"step {n + 1} of the {side}")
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


def _place_of(value: str, rows: list[Value], base_rows: list[list]) -> Value | None:
    """Where the original says the value. When the original was edited too, what stands in its place now."""
    keys, was = [str(v.row[0]) for v in rows], [str(row[0]) for row in base_rows]
    if keys != was and was.count(value) == 1 and len(keys) == len(was):
        return None if _changed_places(was, keys) else rows[was.index(value)]
    return rows[keys.index(value)] if keys.count(value) == 1 else None


def _put_in(text: str, here: Value, a: Value, b: Value) -> tuple[list[tuple[int, int, str]] | None, str]:
    """(what to replace in ``text``, a doubt) so that ``here`` says what became of ``a`` in the copy, ``b``. Both sizes
    change together; one that only the original has is taken away, since it would be the old one. None: not certain."""
    out, unsure = [], ""
    if here.key != b.key:
        said = b.said[:b.end - b.start]
        if said.endswith(".") and text[here.end:here.end + 1] == ".":
            said = said[:-1]
        out.append((here.start, here.end, said))
    ours, theirs = here.second, b.second
    if not ours or (theirs and theirs.key == ours.key) or (not theirs and (here.key == b.key or ours.each)):
        return out, ""
    if here.key == a.key and (a.second is None or a.second.key != ours.key):
        unsure = f"The original gave another second size than the copy: “{here.said}”."
    if theirs and len(theirs.spans) == len(ours.spans):
        for (start, end), (x, y) in zip(ours.spans, theirs.spans):
            out.append((start, end, theirs.text[x - theirs.start:y - theirs.start]))
    elif not ours.pure:
        return None, ""
    else:
        out.append((ours.start, ours.end, theirs.text if theirs else ""))
        unsure = unsure if theirs else f"The second size in “{here.said}” would go, since the copy gives no new one."
    return out, unsure


def plan_to_original(base: dict, now: dict, original: dict, copy_recipe: dict) -> dict:
    """``{"changes": ...}``, or ``{"manual": why}`` when it is not certain what to change."""
    old, new = base["copy"]["steps"], now["copy"]["steps"]
    found = match_steps(old, new)
    if len(found) != len(old) or len(found) != len(new) or len(_stayed(found)) != len(found):
        return {"manual": f"Steps were added, removed or moved in the copy. {BY_HAND}"}

    if why := _own_mismatch(base["copy"], now["copy"], "copy"):
        return {"manual": why}

    steps = copy.deepcopy(original.get("recipeInstructions") or [])
    wanted: dict[tuple, tuple[Value, Value]] = {}  # (step of the original, kind, value) -> in the copy: was, is now
    unsure = ""
    for n, k in found.items():
        was, step = old[k], new[n]
        if _warning_change(was["text"], step["text"]):  # words can't be carried over by code
            return {"manual": f"A warning changed in step {n + 1} of the copy. {BY_HAND}"}
        if _same_facts(was, step):
            continue
        before, after = values(was["text"]), values(step["text"])
        for kind in KINDS:
            if same(was[kind], step[kind]):
                continue
            number = step.get("from")  # already in the original's numbering of today
            if not number or len(before[kind]) != len(after[kind]):
                return {"manual": f"It is not clear where step {n + 1} of the copy belongs in the original. {BY_HAND}"}
            if _changed_places([v.key for v in before[kind]], [v.key for v in after[kind]]):
                return {"manual": f"Values changed places in step {n + 1} of the copy. {BY_HAND}"}
            for a, b in zip(before[kind], after[kind]):
                if not differ(a, b):
                    continue
                if any(m != n and s.get("from") == number and a.row[0] in [v[0] for v in s[kind]]
                       for m, s in enumerate(new)):
                    unsure = f"Another step of the copy still says the old value of step {number}."
                if differ(wanted.setdefault((number - 1, kind, str(a.row[0])), (a, b))[1], b):
                    return {"manual": f"The copy says two different things about step {number}. {BY_HAND}"}
    edits: dict[int, list[tuple[int, int, str]]] = {}
    origin_of = match_steps(base["original"]["steps"], now["original"]["steps"])
    for (n, kind, value), (a, b) in wanted.items():
        text = steps[n].get("text") or ""
        here = _place_of(value, values(text)[kind],
                         base["original"]["steps"][origin_of[n]][kind] if n in origin_of else [])
        if not here:
            return {"manual": f"Step {n + 1} of the original does not say the old value exactly once. {BY_HAND}"}
        made, doubt_about = _put_in(text, here, a, b)
        if made is None:
            return {"manual": f"Companion can't tell what to do with “{here.said}” in step {n + 1} of the original. "
                              f"{BY_HAND}"}
        unsure = unsure or doubt_about
        edits.setdefault(n, []).extend(made)
    for n, made in edits.items():
        text = was_text = steps[n]["text"]
        for start, end, said in sorted(made, reverse=True):
            text = text[:start] + said + text[end:]
        if wrong := mismatch(was_text, text):
            return {"manual": _no_match(wrong, f"step {n + 1} of the original")}
        steps[n]["text"] = text
    spots = [n for n, made in edits.items() if made]

    lines, refs = _lines_for_original(base, now["copy"], original, copy_recipe)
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
    if spots or changes:
        changes["recipeInstructions"] = steps
    origin = [[s.get("from"), s.get("kind") or ""] for s in new]
    return {**({"changes": changes} if changes else {"nothing": True}), "origin": origin, "refs": refs,
            "unsure": unsure}


def _lines_for_original(base: dict, copy_snap: dict, original: dict, copy_recipe: dict) -> tuple[list | None, dict]:
    old, new = base["copy"]["lines"], copy_snap["lines"]
    back = {b: a for a, b in (base.get("refs") or {}).items()}
    refs = dict(base.get("refs") or {})
    found = match_lines(old, new)
    theirs = [i for i in copy_recipe.get("recipeIngredient") or [] if line_facts(i)["raw"]]
    lines = copy.deepcopy(original.get("recipeIngredient") or [])
    where = {i.get("referenceId"): n for n, i in enumerate(lines)}
    drop, add = set(), []
    for n, line in enumerate(theirs):
        if n not in found:
            made = {**copy.deepcopy(line), "referenceId": str(uuid.uuid4())}
            add.append(made)
            refs[made["referenceId"]] = line.get("referenceId")
        elif not _same_line(old[found[n]], new[n]):
            ref = back.get(old[found[n]]["ref"])
            if ref not in where:
                return None, refs
            ours = lines[where[ref]]
            if line.get("food") and ours.get("food") and old[found[n]]["food"] == new[n]["food"]:
                # the amount and unit; their own note stays unless the copy's was changed
                lines[where[ref]] = {**ours, "quantity": line.get("quantity"), "unit": copy.deepcopy(line.get("unit")),
                                     **({"note": line.get("note")} if old[found[n]].get("note") != new[n]["note"]
                                        else {}), "display": ""}
            else:
                lines[where[ref]] = {**copy.deepcopy(line), "referenceId": ref, "title": ours.get("title")}
    for k, line in enumerate(old):
        if k not in found.values():
            ref = back.get(line["ref"])
            if ref not in where:
                return None, refs
            drop.add(ref)
            refs.pop(ref, None)
    return [i for i in lines if i.get("referenceId") not in drop] + add, refs


# --- is it certain? ---------------------------------------------------------------------------------


def doubt(base: dict, now: dict, way: str, plan: dict, original: dict, target: dict) -> str:
    """Why Companion is not sure what goes over, for auto to ask. "" when it is certain."""
    side = SOURCE[way]
    old, new = base[side], now[side]
    found = match_steps(old["steps"], new["steps"])
    if old["steps"] and not new["steps"]:
        return "All the steps are gone."
    if reshaped(old["steps"], new["steps"], found):
        return "A step was split, or two were joined."
    if len(found) < len(new["steps"]) and len(found) < len(old["steps"]):
        return "A step was rewritten, so Companion is not sure which step is which."
    if len(found) < len(old["steps"]) and any(old["steps"][k]["raw"] != new["steps"][n]["raw"]
                                              for n, k in found.items()):
        return "A step was removed and another one changed."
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
        for side_lines in (old["lines"], new["lines"]):
            if one["food"] and sum(x["food"] == one["food"] for x in side_lines) > 1:
                return f"There is more than one line of {name}, so Companion is not sure which one changed."
        if line and (line["unit"] not in ("", *UNIT_WORDS) or (was and bool(was["unit"]) != bool(line["unit"]))):
            return f"The unit of {name} is not clear."
        if was and (not line or _food_of(was) != food_now) and \
                not any(_food_of(was) in x["food"] for x in new["lines"]) \
                and any(_food_of(was) in _food_words(text) for text in steps):
            return f"A step still names {was['name']}, which is no longer an ingredient."
        if was and line:
            said = {f"{a:g} {was['unit']}".strip() for a in was["amount"]} | set().union(
                *(v.second.key.split("|") for v in values(_line_text(was))["amounts"] if v.second and not v.second.each))
            if any(food in _food_words(text) and said & amounts_said(text) for text in steps):
                return f"A step still says the old amount of {name}."
    if way != TO_COPY:
        return plan.get("unsure") or ""
    if plan.get("ownLost") or (now["copy"].get("lost") and "recipeInstructions" in (plan.get("changes") or {})):
        return "You changed the words of a step of the copy that would be made again."
    theirs = {x["ref"]: x for x in base["copy"]["lines"]}
    ours = {x["ref"]: x for x in base["original"]["lines"]}
    for was, line in pairs + removed:
        there = theirs.get((base.get("refs") or {}).get(was["ref"]))
        if there and was["ref"] in ours and not (there["raw"] == was["raw"] or _same_line(was, there)):
            return f"The copy's line for {was['name'] or was['raw']} was different already."
    return ""


# --- looking --------------------------------------------------------------------------------------


def _shown(recipe: dict) -> dict:
    return {"lines": [ingredient_line(i) for i in recipe.get("recipeIngredient") or []],
            "steps": [{"title": s.get("title") or "", "text": s.get("text") or ""}
                      for s in recipe.get("recipeInstructions") or []]}


def look(store: easy.EasyStore, queue: SyncStore, original: dict, copy_recipe: dict, *, ai: AiClient | None,
         style: str, wait: bool = False, again: bool = False, now: Callable[[], datetime] = utc_now) -> dict | None:
    """Compare a pair; returns what waits about it now, or None. ``wait``: the AI can't be asked right now (raises
    Later when it is needed). ``again``: make the suggestion anew. The item's ``fresh`` says that the change is one
    that nobody was told about."""
    rid = original["id"]
    pair = store.pair(rid)
    base = pair.get("sync")
    checked = [original["updatedAt"], copy_recipe["updatedAt"]]
    if not base:  # a pair from before this: from here on
        pair.update(sync=first_baseline(original, copy_recipe, []), checked=checked)
        store.set_pair(rid, pair)
        return None
    both = carried(base, snap(original), snap(copy_recipe))
    changed = {side: differences(base[side], both[side]) for side in ("original", "copy")}
    changed = {side: found for side, found in changed.items() if found}
    if not changed:
        pair.update(sync=both, checked=checked)
        store.set_pair(rid, pair)
        queue.remove(rid)
        return None
    basis = {"original": easy.basis(original), "copy": easy.basis(copy_recipe)}
    old = queue.get(rid)
    if old and old["basis"] == basis and not again:
        pair["checked"] = checked
        store.set_pair(rid, pair)
        retry = old.pop("retry", False)  # it could not be written last time
        if retry:
            queue.save(old)
        return {**old, "fresh": retry}

    ways = {}
    for side in changed:
        way = TO_COPY if side == "original" else TO_ORIGINAL
        if way == TO_ORIGINAL:
            ways[way] = plan_to_original(base, both, original, copy_recipe)
            continue
        try:
            if wait and any(x.startswith(("New", "Step")) for x in changed[side]):
                raise Later()
            ways[way] = plan_to_copy(ai, base, both, original, copy_recipe, style)
        except SuggestionRejected:
            ways[way] = {"manual": f"The AI's new steps did not pass Companion's checks. {BY_HAND}"}
        except AiBadReply:
            ways[way] = {"manual": f"The AI gave an answer Companion can't use. {BY_HAND}"}
        except CleanupRefused as exc:
            ways[way] = {"manual": f"{exc}. {BY_HAND}"}
    if all("nothing" in plan for plan in ways.values()):  # the other one says it already
        pair.update(sync=both, checked=checked, differs=False)
        store.set_pair(rid, pair)
        queue.remove(rid)
        return None
    targets = {"copy": copy_recipe, "original": original}
    for way, plan in ways.items():
        if "changes" in plan:
            plan["unsure"] = doubt(base, both, way, plan, original, targets[TARGET[way]])
            after = {**targets[TARGET[way]], **plan["changes"]}
            plan.update(old=_shown(targets[TARGET[way]]), new=_shown(after))
    item = {"recipeId": rid, "slug": original["slug"], "name": original.get("name") or original["slug"],
            "copyId": copy_recipe["id"], "copySlug": copy_recipe["slug"],
            "copyName": copy_recipe.get("name") or copy_recipe["slug"],
            "createdAt": (old or {}).get("createdAt") or now().isoformat(), "changes": changed, "ways": ways,
            "basis": basis, "snaps": both, "checked": checked, "mixed": bool(base.get("mixed")),
            "why": (old or {}).get("why") or "",
            "model": next((p["model"] for p in ways.values() if p.get("model")), "")}
    queue.save(item)
    pair["checked"] = checked
    store.set_pair(rid, pair)
    log.info("%r or its Easy to follow copy was changed: %s", item["name"],
             "; ".join(x for found in changed.values() for x in found))
    return {**item, "fresh": again or not old or old["changes"] != changed}


def forget_change(store: easy.EasyStore, queue: SyncStore, recipe_id: str) -> None:
    """Make the suggestion anew at the next look."""
    pair = store.pair(recipe_id)
    if pair:
        pair.pop("checked", None)
        store.set_pair(recipe_id, pair)
    queue.remove(recipe_id)


def try_again(store: easy.EasyStore, queue: SyncStore, recipe_id: str) -> None:
    """It could not be written just now: the same suggestion is taken up at the next look."""
    pair, item = store.pair(recipe_id), queue.get(recipe_id)
    if pair and item:
        pair.pop("checked", None)
        store.set_pair(recipe_id, pair)
        queue.save({**item, "retry": True})


# --- yes and no -----------------------------------------------------------------------------------


def leave(store: easy.EasyStore, queue: SyncStore, recipe_id: str, *, differs: bool = True) -> dict:
    """"Leave them different" (or "Done, I changed it"): these facts are not asked about again."""
    item = queue.get(recipe_id)
    if not item:
        raise CleanupRefused("Nothing is waiting about that recipe")
    pair = store.pair(recipe_id)
    if pair:
        pair.update(sync=item["snaps"], checked=item["checked"], differs=differs)
        store.set_pair(recipe_id, pair)
    queue.remove(recipe_id)
    return item


def approve(client: MealieClient, snapshots: SnapshotStore, store: easy.EasyStore, queue: SyncStore, recipe_id: str,
            *, way: str = "", dry_run: bool = False, now: Callable[[], datetime] = utc_now) -> dict:
    """Write one way. Returns the item with "way", the written recipe's "targetSlug" and "targetName". With nothing to
    write (by hand) it counts as done."""
    item = queue.get(recipe_id)
    pair = store.pair(recipe_id)
    if not item or not pair:
        raise CleanupRefused("Nothing is waiting about that recipe")
    ready = ready_ways(item)
    if not ready:
        return {**leave(store, queue, recipe_id, differs=False), "way": ""}
    if not way and len(ready) == 1 and len(item["changes"]) == 1:
        way = ready[0]
    if way not in ready:
        raise CleanupRefused("Say which way the change goes: to the copy or to the original"
                             if not way else f"There is nothing to write to {WAY_WORDS.get(way, way)}")
    recipes = {"original": client.get_recipe(recipe_id), "copy": client.get_recipe(item["copyId"])}
    if any(easy.basis(recipes[side]) != item["basis"][side] for side in recipes):
        forget_change(store, queue, recipe_id)
        raise Outdated(f"{item['name']!r} or its copy was changed after this suggestion; a new one is made")
    plan, side = item["ways"][way], TARGET[way]
    target = recipes[side]
    refuse_left_alone(client, target)
    done = {**item, "way": way, "targetSlug": target["slug"], "targetName": target.get("name") or target["slug"]}
    if dry_run:
        return done
    result = apply_change(client, snapshots, target, copy.deepcopy(plan["changes"]), feature=FEATURE,
                          note={"sync": way, "suggestionModel": plan.get("model")}, now=now)
    snaps = copy.deepcopy(item["snaps"])
    own = {s["raw"] for s in snaps[side]["steps"] if s.get("own")}
    snaps[side] = snap(result.recipe)
    for step in snaps[side]["steps"]:
        if step["raw"] in own:
            step["own"] = True
    _with_origin(snaps["copy"], plan["origin"])
    snaps["refs"] = plan["refs"]
    checked = list(item["checked"])
    checked[0 if side == "original" else 1] = result.recipe["updatedAt"]
    pair = store.pair(recipe_id)
    pair.update(sync=snaps, checked=checked, differs=False)
    store.set_pair(recipe_id, pair)
    queue.remove(recipe_id)
    log.info("The change was put on %s of %r", WAY_WORDS[way], item["name"])
    return done


def changes_text(item: dict) -> str:
    return "; ".join(x for found in item["changes"].values() for x in found)


def _marked(plan: dict) -> dict:
    """"old" and "new" of a plan, each step that differs with its "mark"."""
    old, new = [[dict(s) for s in plan[k]["steps"]] for k in ("old", "new")]
    found = match_steps([step_facts(s) for s in old], [step_facts(s) for s in new])
    for n, step in enumerate(new):
        if n not in found:
            step["mark"] = "new"
        elif (step["title"], step["text"]) != (old[found[n]]["title"], old[found[n]]["text"]):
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
            "changes": [{"where": "the original" if side == "original" else "the copy", "lines": found}
                        for side, found in item["changes"].items()],
            "ways": [{"way": way, "where": WAY_WORDS[way], **_marked(item["ways"][way])} for way in ready],
            "manual": [plan["manual"] for plan in item["ways"].values() if "manual" in plan],
            "both": len(item["changes"]) > 1}


def describe(item: dict) -> list[str]:
    seen = card(item)
    out = [f"{item['name']}  ({item['slug']})  and  {item['copyName']}"]
    for part in seen["changes"]:
        out += [f"Changed in {part['where']}:"] + [f"  - {x}" for x in part["lines"]]
    for way in seen["ways"]:
        out += ["", f"Suggested for {way['where']}:"]
        out += [f"  {x}" for x in way["new"]["lines"] if way["new"]["lines"] != way["old"]["lines"]]
        out += [f"  {n}. {s['text']}" for n, s in enumerate(way["new"]["steps"], 1)]
    out += seen["manual"] + seen["doubts"] + ([seen["why"]] if seen["why"] else [])
    return out
