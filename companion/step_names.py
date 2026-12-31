"""Step names: the AI suggests a short name for each step ("Bake"), and on request section titles ("Dough").

Mealie shows a step's ``summary`` as its name (without one: "Step: 8") and its ``title`` as the heading of a
section. The step text never changes. Nothing changes in Mealie until a person approves.

    suggest  ->  AI reply  ->  checks in code (a bad name is dropped, the good ones stay)  ->  saved suggestion
    apply    ->  steps unchanged since?  ->  shared write path (snapshot, undo works)
    reject   ->  suggestion removed; not asked again until the step texts change

Suggestions live in ``<data>/name-suggestions/<recipe id>.json``, the handled ones in ``log/`` under it.
"""

from __future__ import annotations

import copy
import re
import unicodedata
from datetime import datetime
from pathlib import Path
from typing import Callable

from .ai import AiBadReply, AiClient
from .cleanup_feature import CleanupRefused, Outdated, has_step
from .log import get_logger
from .mealie import MealieClient
from .store import _SAFE_ID, SnapshotStore, check_rows, read_checked, utc_now, write_json
from .writer import MARKERS, WriteResult, apply_change, find_or_create_tag, marker_value, with_marker, with_tag

log = get_logger("names")
FEATURE = "names"
MODES = ("off", "missing", "all")
SECTION_STEPS = 6  # sections are only asked for from this many steps
MAX_WORDS, MAX_CHARS = 6, 40
MAX_REPLY_TOKENS = 1500

TASK = """You give short names to the steps of a cooking recipe. You get the recipe name and its numbered
steps, each with its text and the name it has now (empty if it has none).

For each step you are asked about, give a name:
- 1 to 4 words: the main thing that is done in that step, and to what. Examples: "Bake in the preheated oven for 8
  minutes" -> "Bake"; "Beat the butter and sugar, then beat in the eggs and vanilla" -> "Beat butter and sugar".
- It reads like a heading, not like a list of everything in the step. If a step does several things, name the main one.
- In the language of the recipe.
- No amounts, times or temperatures.
- The same style for all names.
- Use words from the recipe. Do not add new information."""
SECTION_TASK = """

Also suggest section titles, but only if the recipe has at least 2 clear parts (for example a dough and a
filling). For each part give the number of its first step and a short title. The first part starts at step 1
and each part has at least 2 steps. If there are no clear parts, give an empty list."""


class NothingToName(CleanupRefused):
    """No step needs a name, or no suggested name passed the checks."""


def _schema(sections: bool) -> dict:
    def rows(key: str) -> dict:
        return {"type": "array", "items": {"type": "object", "additionalProperties": False, "required": ["step", key],
                                           "properties": {"step": {"type": "integer"}, key: {"type": "string"}}}}
    props = {"names": rows("name"), **({"sections": rows("title")} if sections else {})}
    return {"type": "object", "additionalProperties": False, "required": list(props), "properties": props}


# --- what counts as a name --------------------------------------------------------------------

REPEATED_WORDS = 4  # a name longer than this that is also the text says nothing more
_GENERIC = {
    "step", "steps", "directions", "direction", "method", "instructions", "instruction", "preparation", "procedure",
    "how to make it", "zubereitung", "anleitung", "schritt", "schritte", "préparation", "étape", "étapes", "etape",
    "méthode", "paso", "pasos", "preparación", "preparacion", "instrucciones", "elaboración", "modo de preparación",
    "passo", "passaggio", "preparazione", "procedimento", "istruzioni", "stap", "stappen", "bereiding",
    "bereidingswijze", "instructies",
}
_STEP_WORD = r"(?:step|schritt|étape|etape|paso|passo|passaggio|fase|stap)"
_NUMBER_WORD = (r"(?:\d+|one|two|three|four|five|six|seven|eight|nine|ten|eins|zwei|drei|vier|fünf|sechs|un|une|deux|"
                r"trois|quatre|cinq|uno|dos|tres|cuatro|cinco|due|tre|quattro|cinque|een|één|twee|drie|vijf)")
_NUMBERED = re.compile(rf"^(?:{_STEP_WORD}\s*(?:{_NUMBER_WORD})?|\d+\.?\s*{_STEP_WORD})$")
_STOP = {"with", "and", "the", "from", "into", "onto", "over", "then", "for", "until", "your", "some", "them", "that",
         "this", "after", "before", "again", "together"}
# Words that only say how far the cook is, so a name may use them although the step does not ("Make the dough").
_PLAIN = {"make", "prepare", "prep", "assemble", "finish", "combine", "cook", "serve", "shape", "ready"}
# Chinese, Japanese, Thai and the like write no spaces between words: whole words can't be looked up there.
_NO_SPACES = re.compile(r"[\u0e00-\u0eff\u1000-\u109f\u1780-\u17ff\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff]")
_MARKUP = re.compile(r"[<>\[\]{}*_`#|\\]|://|www\.", re.I)


def _norm(text: str) -> str:
    return unicodedata.normalize("NFC", str(text or "")).casefold()


def is_generic(name: str) -> bool:
    """A step name that says nothing: empty, a number, "Step 1", "Method" and the like."""
    text = " ".join(_norm(name).split()).strip(" .:;,-#()")
    if not text or all(not c.isalpha() for c in text):
        return True
    return bool(_NUMBERED.match(text)) or re.sub(r"[\s\d.:]+$", "", text) in _GENERIC


def says_nothing(step: dict) -> bool:
    """A step without a name of its own: a generic one, or the text of the step (or its first sentence) once more, as some imports write it.
    A short one such as "Bake" stays."""
    name, text = (" ".join(_norm(step.get(key)).split()).strip(" .:;,-") for key in ("summary", "text"))
    if is_generic(step.get("summary") or ""):
        return True
    return len(name.split()) > REPEATED_WORDS and (name == text or text.startswith(name) and re.match(r"[.:;!](?:\s|$)", text[len(name):]) is not None)


def _words(text: str) -> list[str]:
    return re.findall(r"[^\W\d_]+", _norm(text))


def _stem(word: str) -> str:
    for end in ("ing", "ed", "es", "s", "e"):
        if word.endswith(end) and len(word) - len(end) >= 3:
            return word[:-len(end)]
    return word


def _same_word(a: str, b: str) -> bool:
    """Crude: forms of one word ("Baking" and "bake", "Mixture" and "mix")."""
    x, y = _stem(a), _stem(b)
    if x == y:
        return True
    short = min(len(x), len(y))
    common = next((i for i, (c, d) in enumerate(zip(x, y)) if c != d), short)
    return common >= 4 or (short == 3 and common == 3)


def _form_problem(value: str) -> str:
    if not value:
        return "it is empty"
    if "\n" in value or "\r" in value:
        return "it has more than one line"
    if len(value) > MAX_CHARS:
        return f"it is longer than {MAX_CHARS} characters"
    if any(c.isdigit() for c in value):
        return "it has a number in it"
    if _MARKUP.search(value):
        return "it has markup or a web address in it"
    return ""


def _name_problem(name: str, text: str, recipe_text: str = "") -> str:
    """``recipe_text``: the name and all steps of the recipe. "Simmer the filling" is fine when only another step
    says "filling", as long as something in the name is about this step."""
    problem = _form_problem(name)
    if problem:
        return problem
    if len(name.split()) > MAX_WORDS:
        return f"it is more than {MAX_WORDS} words"
    if is_generic(name):
        return "it says nothing about the step"

    def says(source: str, word: str) -> bool:
        return any(_same_word(word, w) for w in _words(source) if len(w) >= 3 and w not in _STOP)

    # In a script without spaces: at least half of the characters have to be ones the step uses.
    letters = _NO_SPACES.findall(_norm(name))
    if letters and 2 * sum(c in _norm(text) for c in letters) < len(letters):
        return "it is not about this step"
    words = [w for w in _words(name) if len(w) >= 4 and w not in _STOP and not _NO_SPACES.search(w)]
    new = [w for w in words if w not in _PLAIN and not says(text, w) and not says(recipe_text, w)]
    if new:
        return f"the recipe does not say “{new[0]}”"
    if words and not any(w in _PLAIN or says(text, w) for w in words):
        return "it is not about this step"
    return ""


# --- what is asked and what is kept -------------------------------------------------------------


def step_texts(steps: list[dict]) -> list[str]:
    return [s.get("text") or "" for s in steps or []]


def _state(steps: list[dict]) -> list[dict]:
    return [{"title": s.get("title") or "", "summary": s.get("summary") or "", "text": s.get("text") or ""}
            for s in steps or []]


def is_named(recipe: dict) -> bool:
    return MARKERS[FEATURE] in (recipe.get("extras") or {})


def no_steps(recipe: dict) -> set[int]:
    """The numbers of the "steps" that are none: empty, Mealie's stand-in, or one of the ingredient lines."""
    def plain(text) -> str:
        return " ".join(_norm(text).split()).strip(" .-•*")

    lines = {plain(i.get(key)) for i in recipe.get("recipeIngredient") or [] for key in ("originalText", "display")}
    return {n for n, s in enumerate(recipe.get("recipeInstructions") or [], 1)
            if not has_step(s.get("text") or "") or plain(s.get("text")) in lines}


def targets(recipe: dict, mode: str) -> list[int]:
    """The numbers of the steps that may get a name."""
    skip = no_steps(recipe)
    return [n for n, s in enumerate(recipe.get("recipeInstructions") or [], 1)
            if n not in skip and (mode == "all" or says_nothing(s))]


def wants_sections(recipe: dict, sections: bool) -> bool:
    steps = recipe.get("recipeInstructions") or []
    return sections and len(steps) >= SECTION_STEPS and not any((s.get("title") or "").strip() for s in steps)


def something_to_name(recipe: dict, mode: str, sections: bool) -> bool:
    return bool(targets(recipe, mode)) or wants_sections(recipe, sections)


def request_data(recipe: dict, mode: str) -> dict:
    return {"name": recipe.get("name") or "",
            "nameTheseSteps": targets(recipe, mode),
            "steps": [{"number": n, "text": s.get("text") or "", "name": s.get("summary") or ""}
                      for n, s in enumerate(recipe.get("recipeInstructions") or [], 1)]}


def check_names(steps: list[dict], rows: list, mode: str, recipe_name: str = "",
                skip: set[int] = frozenset()) -> tuple[dict[str, str], list[str]]:
    """({step number as text: name}, why the others were left out)."""
    names: dict[str, str] = {}
    dropped: list[str] = []
    seen: set[int] = set()
    everything = "\n".join([recipe_name, *step_texts(steps)])
    for row in rows if isinstance(rows, list) else []:
        row = row if isinstance(row, dict) else {}
        n, name = row.get("step"), str(row.get("name") or "").strip()
        if not isinstance(n, int) or not 1 <= n <= len(steps):
            dropped.append(f"“{name[:MAX_CHARS]}”: there is no step {n}")
            continue
        now = (steps[n - 1].get("summary") or "").strip()
        if n in skip:
            problem = "it is not a step of the recipe"
        elif n in seen:
            problem = "the step already has a suggestion"
        elif mode != "all" and not says_nothing(steps[n - 1]):
            problem = "the step already has a name"
        elif _norm(name) == _norm(now) and name:
            continue  # the name it has now
        else:
            problem = _name_problem(name, steps[n - 1].get("text") or "", everything)
        if problem:
            dropped.append(f"Step {n}, “{name[:MAX_CHARS]}”: {problem}")
        else:
            seen.add(n)
            names[str(n)] = name
    return dict(sorted(names.items(), key=lambda kv: int(kv[0]))), dropped


def check_sections(steps: list[dict], rows: list) -> tuple[dict[str, str], str]:
    """({first step of the section: title}, ""), or ({}, why all of them were left out)."""
    if not rows:
        return {}, ""
    if any((s.get("title") or "").strip() for s in steps):
        return {}, "the recipe already has section titles"
    if not isinstance(rows, list) or not all(isinstance(r, dict) and isinstance(r.get("step"), int) for r in rows):
        return {}, "the answer was not usable"
    rows = sorted(rows, key=lambda r: r["step"])
    starts = [r["step"] for r in rows]
    titles = [str(r.get("title") or "").strip() for r in rows]
    if len(rows) < 2:
        return {}, "there is only one section"
    if starts[0] != 1:
        return {}, "the first section does not start at step 1"
    if any(b - a < 2 for a, b in zip(starts, [*starts[1:], len(steps) + 1])):
        return {}, "a section would have fewer than 2 steps"
    bad = next((p for p in map(_form_problem, titles) if p), "")
    if bad:
        return {}, f"a title can't be used: {bad}"
    return {str(n): t for n, t in zip(starts, titles)}, ""


# --- suggestions on disk ------------------------------------------------------------------------


class NameSuggestionStore:
    def __init__(self, data_dir: Path):
        self.root = Path(data_dir) / "name-suggestions"

    def path(self, recipe_id: str) -> Path:
        if not _SAFE_ID.match(recipe_id or ""):
            raise ValueError(f"unexpected recipe id {recipe_id!r}")
        return self.root / f"{recipe_id}.json"

    def get(self, recipe_id: str) -> dict | None:
        return self._read(self.path(recipe_id))

    def _read(self, p: Path) -> dict | None:
        def fits(data: dict) -> None:
            if data["recipeId"] != p.stem:
                raise ValueError("another recipe's id")
            steps = data.setdefault("oldSteps", [])  # without them it can only count as outdated
            check_rows(steps)
            numbers = [*data["names"].keys(), *data["sections"].keys()]
            if steps and not all(1 <= int(n) <= len(steps) for n in numbers):
                raise ValueError("the steps and names do not fit")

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

    def was_rejected(self, recipe_id: str, texts: list[str]) -> bool:
        """A person rejected names for these very step texts."""
        folder = self.root / "log"
        if not folder.is_dir():
            return False
        for p in folder.glob(f"*-{recipe_id}-rejected.json"):
            record = read_checked(p, lambda d: check_rows(d.get("oldSteps")), aside=False)
            if record and step_texts(record["oldSteps"]) == texts:
                return True
        return False


# --- the actions --------------------------------------------------------------------------------


def suggest(ai: AiClient, store: NameSuggestionStore, recipe: dict, *, mode: str = "missing",
            sections: bool = False, now: Callable[[], datetime] = utc_now) -> dict:
    """Ask the AI, check, save. Raises NothingToName, AiBadReply or AiUnavailable."""
    steps = recipe.get("recipeInstructions") or []
    name = recipe.get("name")
    if not something_to_name(recipe, mode, sections):
        raise NothingToName(f"{name!r} has no step that needs a name")
    ask = wants_sections(recipe, sections)
    base = {"recipeId": recipe["id"], "slug": recipe["slug"], "name": name, "basedOnUpdatedAt": recipe["updatedAt"]}
    try:
        reply = ai.ask(TASK + (SECTION_TASK if ask else ""), request_data(recipe, mode), _schema(ask),
                       schema_name="step_names", max_tokens=MAX_REPLY_TOKENS)
    except AiBadReply as exc:
        store.log({**base, "problems": [str(exc)]}, "bad-reply", now())
        raise
    names, dropped = check_names(steps, reply.data.get("names"), mode, name or "", no_steps(recipe))
    parts, why = check_sections(steps, reply.data.get("sections")) if ask else ({}, "")
    if why:
        dropped.append(f"Section titles: {why}")
    data = {**base, "createdAt": now().isoformat(), "model": reply.model, "mode": mode, "oldSteps": _state(steps),
            "names": names, "sections": parts, "dropped": dropped}
    if not names and not parts:
        store.log(data, "failed-checks", now())
        raise NothingToName(f"The AI has no usable step names for {name!r}")
    store.save(data)
    log.info("Step names saved for %r (%d names, %d sections)", name, len(names), len(parts))
    return data


def follow_own_write(data_dir: Path, before: dict, after: dict) -> None:
    """Companion changed only what stands in brackets (the other measurements) or nothing in the step texts:
    waiting names still fit. Never a reason for the write to fail."""
    def words(steps: list[dict]) -> list[str]:
        return [re.sub(r"\s*\([^()]*\)", "", s.get("text") or "").strip() for s in steps or []]

    try:
        if not (data_dir / "name-suggestions").is_dir():
            return
        store = NameSuggestionStore(data_dir)
        saved = store.get(before["id"])
        old, new = before.get("recipeInstructions") or [], after.get("recipeInstructions") or []
        if saved and _state(old) == saved["oldSteps"] and _state(new) != saved["oldSteps"] and words(old) == words(new):
            store.save({**saved, "oldSteps": _state(new), "basedOnUpdatedAt": after["updatedAt"]})
    except Exception:
        log.exception("Could not note Companion's own change for waiting step names")


def apply(client: MealieClient, store: SnapshotStore, suggestions: NameSuggestionStore, recipe: dict, *,
          dry_run: bool = False, ai_tag: str = "", only: list[str] | None = None,
          now: Callable[[], datetime] = utc_now) -> WriteResult:
    """Write a saved suggestion. Only the names and new section titles change; undo works. ``only``: the step numbers
    that get their name, and "sections" for all the section titles; None = everything."""
    saved = suggestions.get(recipe["id"])
    if not saved:
        raise CleanupRefused(f"No step names waiting for {recipe.get('name')!r}; run names suggest first")
    steps = recipe.get("recipeInstructions") or []
    if _state(steps) != saved["oldSteps"]:
        raise Outdated(f"The steps of {recipe.get('name')!r} are not the ones the names were made for; "
                       "run names suggest again (names reject removes the old one)")
    if only is not None:
        if not only:
            raise CleanupRefused("every name was switched off. Switch on at least one, or press Reject")
        if not set(only) <= {*saved["names"], *(["sections"] if saved["sections"] else [])}:
            raise Outdated(f"The saved step names for {recipe.get('name')!r} are different")
        saved = {**saved, "names": {n: name for n, name in saved["names"].items() if n in only},
                 "sections": saved["sections"] if "sections" in only else {}}
    new = copy.deepcopy(steps)
    for n, name in saved["names"].items():
        new[int(n) - 1]["summary"] = name
    for n, title in saved["sections"].items():
        new[int(n) - 1]["title"] = title
    summary = f"{len(saved['names'])} step names" + (f", {len(saved['sections'])} sections" if saved["sections"] else "")
    changes = {"recipeInstructions": new,
               "extras": with_marker(recipe.get("extras"), FEATURE, marker_value(summary, now()))}
    if ai_tag:
        tag = find_or_create_tag(client, ai_tag, create=not dry_run)
        if tag is None:  # dry run, tag does not exist yet
            tag = {"id": None, "name": ai_tag, "slug": None}
        changes["tags"] = with_tag(recipe.get("tags") or [], tag)
    result = apply_change(client, store, recipe, changes, feature=FEATURE, dry_run=dry_run,
                          note={"suggestionModel": saved.get("model")}, now=now)
    if not dry_run:
        suggestions.log(saved, "applied", now())
        suggestions.remove(recipe["id"])
        from .tagging import TagSuggestionStore  # AI_TAG went on too: waiting tags still fit
        TagSuggestionStore(suggestions.root.parent).moved(recipe, result.recipe)
        log.info("Put the step names on %r", recipe.get("name"))
    return result


def reject(suggestions: NameSuggestionStore, recipe: dict, *, now: Callable[[], datetime] = utc_now) -> dict:
    saved = suggestions.get(recipe["id"])
    if not saved:
        raise CleanupRefused(f"No step names waiting for {recipe.get('name')!r}")
    suggestions.log(saved, "rejected", now())
    suggestions.remove(recipe["id"])
    return saved


def rows(saved: dict) -> list[dict]:
    """One row per step that gets a name or starts a section, for the page and the commands."""
    out = []
    for n, step in enumerate(saved.get("oldSteps") or [], 1):
        name, section = saved.get("names", {}).get(str(n), ""), saved.get("sections", {}).get(str(n), "")
        if name or section:
            text = " ".join((step.get("text") or "").split())
            out.append({"n": n, "old": step.get("summary") or "", "new": name, "section": section,
                        "text": text if len(text) <= 100 else text[:100].rstrip() + "..."})
    return out


def describe(saved: dict) -> list[str]:
    out = [f"{saved.get('name')}  ({saved.get('slug')})",
           f"Suggested by {saved.get('model')} at {saved.get('createdAt', '')[:16]}", ""]
    for r in rows(saved):
        if r["section"]:
            out.append(f"  Section: {r['section']}")
        if r["new"]:
            out.append(f"  Step {r['n']}: {r['old'] or '(no name)'} -> {r['new']}")
            out.append(f"      {r['text']}")
    if saved.get("dropped"):
        out += ["", "Left out:"] + [f"  - {d}" for d in saved["dropped"]]
    return out


# --- what Mealie's AI puts in twice ------------------------------------------------------------------

DOUBLED = "doubled"  # the feature of a write that empties such titles


def without_doubled(steps: list[dict]) -> list[dict]:
    """The steps, without a title or name that only says the same as its step: the whole text, or its whole first sentence. One of up to three words is
    a name, also when the step says no more: "Bake" on "Bake."."""
    def plain(text: str) -> str:
        return " ".join(text.split()).casefold().rstrip(" .!?:;,…")

    out = copy.deepcopy(steps)
    for step in out:
        text = (step.get("text") or "").strip()
        says = {plain(text), plain(re.split(r"(?<=[.!?…])\s+|\n", text)[0])} - {""}
        for key in ("title", "summary"):
            if len((step.get(key) or "").split()) > 3 and plain(step[key]) in says:
                step[key] = ""
    return out
