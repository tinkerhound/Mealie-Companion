"""Easy to follow: a second copy of a recipe, with one thing to do in every step.

The AI cuts each old step into single actions. The risky parts are done by code: it checks every fact step by step,
places "Preheat the oven", and keeps what happens at the same time. Nothing is made in Mealie until a person approves,
and the original recipe is never changed.

    suggest  ->  AI reply  ->  checks per old step (ask again for a failing one)  ->  saved suggestion
    apply    ->  recipe unchanged since?  ->  Mealie duplicates it  ->  new steps on the COPY (shared write path)
    reject   ->  suggestion removed; not asked again until the recipe changes

Suggestions live in ``<data>/easy-suggestions/<recipe id>.json`` (handled ones in ``log/``), and which recipe has
which copy in ``<data>/easy-pairs.json``.
"""

from __future__ import annotations

import copy
import re
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Callable

from . import cleanup_checks as checks
from .ai import AiBadReply, AiClient
from .cleanup_feature import CleanupRefused, Outdated, SuggestionRejected, ingredient_line
from .httpclient import NOT_FOUND, HttpError
from .log import get_logger
from .mealie import MealieClient
from .step_names import _same_word, _words
from .store import _SAFE_ID, FAILED, PENDING, SnapshotStore, file_lock, read_checked, utc_now, write_json
from .writer import (MARKERS, VerifyError, apply_change, find_or_create_tag, refuse_left_alone, with_tag)

log = get_logger("easy")
FEATURE = "easy"
FOR = ("chosen", "new")
STYLES = ("standard", "adhd")
MAX_STEPS = 40  # a longer recipe is left as it is
PART_STEPS, PART_CHARS = 5, 1600  # per question, so that a small model's context (about 4096 tokens) is enough
RETRIES = 2
MAX_REPLY_TOKENS = 2000
LONG_WAIT = 15  # minutes: the oven is not heated before a wait this long
# The lines and section titles that the code writes. A recipe in another language gets none of them.
TEXTS = {
    "en": {"ready": "Get ready", "cook": "Cook", "take": "Take out: {}.", "preheat": "Preheat the oven to {}.",
           "same": "At the same time:"},
    "de": {"ready": "Vorbereiten", "cook": "Kochen", "take": "Bereitlegen: {}.", "preheat": "Den Ofen auf {} vorheizen.",
           "same": "Gleichzeitig:"},
}

TASK = """You rewrite the steps of a cooking recipe so that they are easy to follow while cooking. The dish stays the same.
You get the recipe name, its ingredient lines and some of its numbered steps.

For every step you get, give "actions": the same step, cut into single actions in the order you do them.
- Each action is one short sentence that starts with a verb and has only ONE thing to do.
- Cut at every "and", "then" and comma that starts something new to do.
- Keep the sign or time that says when it is done in the same action: "Cook for 8 minutes, until soft."
- When a step says that something happens at the same time ("meanwhile", "while the chicken cooks"), that action MUST
  start with "{same}". Never use it for anything else. Do not write "meanwhile".
- Name the thing: write "the beef", not "it".
- Keep every amount, time, temperature, ingredient, warning, "optional", "if using" and "about" exactly as written.
- Cover every sentence of the step, to the last one.
- Add nothing: no heat level, no tool, no tip, no technique that the step does not say. Drop nothing either.
- Write in the same language as the recipe{language}. That goes for "prepare" and "tools" too.

Example step: "Meanwhile, melt the butter in a pan, stir in the flour and cook for 2 minutes. Don't let it brown."
Example actions: ["{same} melt the butter in a pan.", "Stir in the flour.", "Cook the flour for 2 minutes. Don't let it brown."]

Also give:
- "tools": the pots, pans, dishes and tools that the steps name. Only those.
- "prepare": what the ingredient lines ask to do with an ingredient before cooking, such as "chopped" or "beaten", one short
  sentence each: "Chop the onion." Leave out ingredients that need nothing."""
ADHD_TASK = """

Make the actions very short: at most about 12 words each, and exactly one action each. Also cut "X and Y" of small
things into two actions, such as "Add the salt." and "Add the pepper.". Never leave out "about", a time or a sign to
make an action shorter."""
FIX_TASK = """

Your last answer for these steps was not right. "fix" says what was wrong with each. Give them again, without that mistake."""

_STRINGS = {"type": "array", "items": {"type": "string"}}
SCHEMA = {
    "type": "object", "additionalProperties": False, "required": ["steps", "tools", "prepare"],
    "properties": {
        "steps": {"type": "array", "items": {
            "type": "object", "additionalProperties": False, "required": ["number", "actions"],
            "properties": {"number": {"type": "integer"}, "actions": {"type": "array", "minItems": 1,
                                                                     "items": {"type": "string"}}}}},
        "tools": _STRINGS, "prepare": _STRINGS},
}


class NothingToEase(CleanupRefused):
    """The recipe has no steps to work on."""


class NeedsReplace(CleanupRefused):
    """There is a copy already: its steps are only replaced when someone says so."""


class CopyUnfinished(CleanupRefused):
    """Making the copy failed halfway. The message says what is in Mealie now."""


# --- words ----------------------------------------------------------------------------------------

_LANG_WORDS = {
    "en": {"the", "and", "with", "until", "for", "into", "of", "a", "then", "to", "add"},
    "de": {"und", "die", "der", "das", "mit", "bis", "den", "dem", "ein", "eine", "auf", "dann", "zum"},
    "other": {"le", "la", "les", "et", "avec", "jusqu", "des", "el", "los", "y", "con", "hasta", "il", "gli", "per",
              "het", "een", "met", "och", "com"},
}
_STOP = {"with", "and", "the", "from", "into", "onto", "over", "then", "for", "until", "your", "some", "them", "that",
         "this", "after", "before", "again", "together", "meanwhile", "while", "about", "each", "other", "minutes",
         "minute", "hours", "hour", "und", "oder", "dann", "bis", "mit", "etwa", "ungefähr", "inzwischen",
         "währenddessen", "während", "dabei", "minuten", "stunden", "gleichzeitig"}
_ARTICLES = {"a", "an", "the", "your", "one", "ein", "eine", "einen", "einer", "einem", "der", "die", "das", "den"}
_NOT_VERBS = {"ripe", "cold", "fresh", "large", "small", "medium", "warm", "hot", "dry", "soft", "room", "optional"}
_SAME_TIME = re.compile(r"\b(?:meanwhile|in the meantime|at the same time|while\s+(?:the|it|they|this|that|those|these)|"
                        r"währenddessen|inzwischen|in der zwischenzeit|gleichzeitig|während)\b", re.I)
_SAME_PREFIX = re.compile(r"^(?:at the same time|gleichzeitig)\s*[:,]\s*", re.I)
_WARNING = re.compile(r"^(?:careful|be careful|caution|warning|do not|don[’']t|vorsicht|achtung)\b", re.I)
_KEPT_WORDS = (("until", r"\buntil\b"), ("if using", r"\bif using\b"), ("bis", r"\bbis\b"),
               ("nicht / ohne", r"\b(?:nicht|kein\w*|ohne|niemals)\b"))


def language(recipe: dict) -> str:
    """"en", "de" or "other", by the small words. Unclear counts as English."""
    steps = " ".join(s.get("text") or "" for s in recipe.get("recipeInstructions") or [])
    words = _words(f"{recipe.get('name') or ''} {steps}")
    found = {lang: sum(w in known for w in words) for lang, known in _LANG_WORDS.items()}
    if found["de"] > found["en"] and found["de"] >= found["other"]:
        return "de"
    return "other" if found["other"] > max(found["en"], found["de"]) else "en"


def _content(text: str) -> list[str]:
    return [w for w in _words(text) if len(w) >= 4 and w not in _STOP]


def _has_word(word: str, words: list[str]) -> bool:
    return any(w == word or _same_word(word, w) for w in words)


# --- times and the facts of a recipe -----------------------------------------------------------------

_WAIT = re.compile(r"(\d+(?:[.,]\d+)?)(?:\s*(?:-|–|—|to|or|bis)\s*(\d+(?:[.,]\d+)?))?\s*"
                   r"(seconds?|secs?|sekunden|minutes?|mins?|min|minuten|hours?|hrs?|stunden?|std|days?|tagen?|tage)\b",
                   re.I)
_NIGHT = re.compile(r"\bovernight\b|\bover night\b|\büber nacht\b", re.I)


def _times(text: str) -> list[tuple[float, float]]:
    """Every time in the text, as (seconds, seconds) from and to, in order."""
    out = []
    for m in _WAIT.finditer(checks._clean(text)):
        unit = m.group(3).lower()
        each = 1 if unit.startswith("se") else 60 if unit.startswith("mi") else 86400 if unit[0] in "dt" else 3600
        low = float(m.group(1).replace(",", ".")) * each
        high = float(m.group(2).replace(",", ".")) * each if m.group(2) else low
        out.append((low, high))
    return out + [(28800.0, 28800.0)] * len(_NIGHT.findall(text))


def wait_minutes(text: str) -> float:
    """The longest time the text names, in minutes."""
    return max((low / 60 for low, _ in _times(text)), default=0)


_TEMP = re.compile(r"\d{2,3}(?:\s*(?:-|–|to|bis)\s*\d{2,3})?\s*"
                   r"(?:[°º](?:\s*[FC](?![a-z]))?|degrees?(?:\s*(?:fahrenheit|celsius|[FC])\b)?|grad(?:\s*celsius)?\b|[FC]\b)"
                   r"(?:\s*\(\s*\d{2,3}\s*(?:[°º]|degrees?)?\s*[FC]?\s*\))?", re.I)


def fingerprint(recipe: dict) -> dict:
    """The facts that count when two versions are compared: every ingredient with amount, unit and food, and the
    times and temperatures of each step in order. Wording, names, titles and tags don't count."""
    lines = []
    for ing in recipe.get("recipeIngredient") or []:
        food = ((ing.get("food") or {}).get("name") or "").strip().casefold()
        unit = ((ing.get("unit") or {}).get("name") or "").strip().casefold()
        if not food:  # a line that is still text
            food = " ".join((ing.get("note") or ing.get("originalText") or ing.get("display") or "").split()).casefold()
        lines.append([round(float(ing.get("quantity") or 0), 2), unit, food])
    steps = []
    for step in recipe.get("recipeInstructions") or []:
        text = step.get("text") or ""
        temps = [re.sub(r"[^\d-]", "", m.group(0).split("(")[0]) for m in _TEMP.finditer(checks._clean(text))]
        steps.append({"times": [list(t) for t in _times(text)], "temps": temps})
    return {"ingredients": sorted(lines), "steps": steps}


def basis(recipe: dict) -> dict:
    """What a suggestion was made from. It can only be approved while this is the same."""
    return {
        "steps": [[s.get("title") or "", s.get("text") or ""] for s in recipe.get("recipeInstructions") or []],
        "ingredients": [_line_key(i) for i in recipe.get("recipeIngredient") or []],
    }


def _line_key(ing: dict) -> list:
    return [round(float(ing.get("quantity") or 0), 2), (ing.get("unit") or {}).get("name") or "",
            (ing.get("food") or {}).get("name") or "", ing.get("note") or "", ing.get("title") or ""]


# --- what the code does with the AI's answer ----------------------------------------------------------


def _more_last(text: str) -> str:
    """"30 more minutes" -> "30 minutes more": only then does the check see the time."""
    return re.sub(r"\b(\d+(?:\s*(?:-|to)\s*\d+)?) more (minutes?|hours?)\b", r"\1 \2 more", text)


def tidy_actions(step_text: str, actions: list[str], lang: str) -> list[str]:
    """The AI's actions of one step, cleaned: "10 more minutes" the other way round, a lone warning joined to the
    action before it, and "At the same time:" only where the step says so."""
    out: list[str] = []
    same_time = bool(_SAME_TIME.search(step_text))
    in_run = False  # the one before already started with "At the same time:"
    for action in actions:
        text = _more_last(" ".join(str(action).split()))
        said = bool(_SAME_PREFIX.match(text))
        if not same_time or (said and in_run):
            stripped = _SAME_PREFIX.sub("", text)
            if stripped != text:
                text = stripped[:1].upper() + stripped[1:]
        elif lang == "de":
            text = re.sub(r"^at the same time\s*[:,]", TEXTS["de"]["same"], text, flags=re.I)
        in_run = said
        if not text:
            continue
        if out and _WARNING.match(text):
            out[-1] = f"{out[-1].rstrip()} {text}"
        else:
            out.append(text)
    return out


def step_problems(step_text: str, ingredients: list[dict], actions: list[str]) -> list[str]:
    """What is wrong with the actions of one old step; empty if nothing."""
    if not actions:
        return ["there is no action for this step"]
    step_text = _more_last(step_text)
    # Only the text goes in: links, titles and times are carried over by ``build_steps``.
    reply = {"steps": [{"text": a, "from": [1]} for a in actions], "additions": []}
    problems = [p for p in checks.check_suggestion([{"text": step_text}], ingredients, reply, level="thorough").problems
                if not p.startswith("the suggestion has more than")]
    new = " ".join(actions)
    lost = checks.numbers(step_text) - checks.numbers(new)
    if lost:
        problems.append("numbers lost: " + ", ".join(checks._show(n) for n in sorted(lost)))
    sentences = re.split(r"(?<=[.!?;])\s+", step_text)
    together = next((x for x in sentences if _SAME_TIME.search(x)), "")
    if together:
        marked = [_SAME_PREFIX.sub("", a) for a in actions if _SAME_PREFIX.match(a)]
        if not marked:
            problems.append("something happens at the same time, and no action starts with \"At the same time:\"")
        elif _content(together) and not any(_has_word(w, _words(a)) for a in marked for w in _content(together)):
            problems.append(f"\"At the same time:\" is on the wrong action, it belongs to: \"{together.strip()[:100]}\"")
    for word, pattern in _KEPT_WORDS:
        if len(re.findall(pattern, new, re.I)) < len(re.findall(pattern, step_text, re.I)):
            problems.append(f"\"{word}\" was dropped")
    said = _words(new)
    for sentence in sentences:
        words = _content(sentence)
        if words and sum(_has_word(w, said) for w in words) * 2 < len(words):
            problems.append(f"this sentence got lost: \"{sentence.strip()[:100]}\"")
    return problems


def oven_temperature(steps: list[dict]) -> tuple[str, int]:
    """(the oven temperature as the recipe writes it, the number of its step), or ("", 0)."""
    for n, step in enumerate(steps or [], 1):
        for sentence in re.split(r"(?<=[.!?;])\s+", step.get("text") or ""):
            if not re.search(r"\b(?:oven|bake\w*|roast\w*|broil\w*|pre-?heat\w*|ofen|backofen|\w*backen|backe)\b",
                             sentence, re.I):
                continue
            for m in _TEMP.finditer(sentence):
                inside = re.match(r"\s*(?:inside|internal)", sentence[m.end():], re.I)
                if not inside and not re.search(r"\b(?:reach\w*|internal|registers?|reads?)\b[^,]{0,20}$",
                                                sentence[:m.start()], re.I):
                    return " ".join(m.group(0).split()), n
    return "", 0


_PREHEAT = re.compile(r"^(?:pre-?heat|heat)\s+(?:the\s+|your\s+|an\s+)?oven\b|^(?:den\s+|die\s+)?(?:back)?ofen\b.*"
                      r"\bvorheizen\b|^heizen sie den (?:back)?ofen\b.*\bvor\b", re.I)
_USES_OVEN = re.compile(r"\b(?:bake(?!\s+(?:soda|powder))|bakes|roast|broil|oven|backe|backen|backofen|ofen|überbacken)\b|"
                        r"\bbaking\b(?!\s+(?:soda|powder|sheet|tray|dish|pan|paper|tin))", re.I)


def _is_preheat(text: str) -> bool:
    return bool(_PREHEAT.match(_SAME_PREFIX.sub("", text)))


def place_preheat(items: list[dict], temp: str, step: int, texts: dict) -> list[dict]:
    """Drop the AI's own "preheat" actions and put ours in: at the start, unless a long wait comes before the oven is
    used; then after the last such wait. ``items`` are {"text", "from"}."""
    degrees = checks.numbers(temp)

    def pure(text: str) -> bool:  # only preheats, and at our temperature
        return (_is_preheat(text) and not re.search(r"\b(?:and|und|then)\b|,", text, re.I)
                and checks.numbers(text) <= degrees)

    kept = [i for i in items if not pure(i["text"])]
    if any(_is_preheat(i["text"]) for i in kept):  # the AI's line does more than preheating: it stays as it is
        return kept
    first = next(iter(sorted(degrees)), None)
    use = next((k for k, i in enumerate(kept)
                if _USES_OVEN.search(i["text"]) or (first is not None and _TEMP.search(i["text"])
                                                   and first in checks.numbers(i["text"]))), 0)
    at = next((k + 1 for k in range(use - 1, -1, -1) if wait_minutes(kept[k]["text"]) >= LONG_WAIT), 0)
    line = {"text": texts["preheat"].format(temp), "from": step, "kind": "oven" if at else "preheat"}
    return kept[:at] + [line] + kept[at:]


def _first_and_last(text: str, lang: str) -> str:
    """The verb of a short instruction: the first word in English, the last one in German."""
    words = _words(text)
    return (words[-1] if lang == "de" else words[0]) if words else ""


def prepare_lines(lines: list[str], ingredient_lines: list[str], actions: list[str], lang: str) -> list[str]:
    """The AI's "prepare" lines that an ingredient line really asks for and no action does already."""
    numbers = checks.numbers("\n".join(ingredient_lines))
    out: list[str] = []
    for line in (" ".join(str(x).split()) for x in lines or []):
        verb = _first_and_last(line, lang)
        rest = [w for w in _words(line)  # the food: "egg" counts too
                if len(w) >= 3 and w != verb and w not in _STOP and w not in _ARTICLES]
        if not verb or verb in _NOT_VERBS or not rest or not checks.numbers(line) <= numbers or line in out:
            continue

        def asks(source: str) -> bool:
            words = [re.sub(r"^ge(?=...)", "", w) if lang == "de" else w for w in _words(source)]
            return (_has_word(verb, [w for w in words if w not in _NOT_VERBS])
                    and any(_has_word(w, _words(source)) for w in rest))

        if not any(asks(source) for source in ingredient_lines):
            continue
        if any(_same_word(verb, _first_and_last(a, lang)) and any(_has_word(w, _words(a)) for w in rest)
               for a in (_SAME_PREFIX.sub("", a) for a in actions)):
            continue
        out.append(line)
    return out


def tools_line(tools: list[str], steps: list[str], foods: list[str], lang: str) -> str:
    """"Take out: a large pot, a pie dish." with only the tools whose words are in the steps."""
    said, numbers = _words(" ".join(steps)), checks.numbers(" ".join(steps))
    out: list[str] = []
    seen: list[set[str]] = []
    for tool in (" ".join(str(t).split()).strip(" .,;") for t in tools or []):
        tool = re.split(r"\s+(?:of|with|for|mit|für)\s+", tool)[0]  # "a pan of simmering water": a pan
        words = [w for w in _words(tool) if w not in _ARTICLES and len(w) > 1]
        if (not words or len(tool) > 40 or set(words) & {"oven", "ofen", "backofen"} or set(words) in seen
                or not checks.numbers(tool) <= numbers or not all(_has_word(w, said) for w in words)
                or any(f.casefold() == " ".join(words) for f in foods)):
            continue
        seen.append(set(words))
        if lang == "en" and tool.split()[0].lower() not in _ARTICLES and not tool.endswith("s") and not tool[0].isdigit():
            tool = f"{'an' if tool[0].lower() in 'aeiou' else 'a'} {tool}"
        out.append(tool[:1].lower() + tool[1:] if lang == "en" else tool)
    return TEXTS[lang]["take"].format(", ".join(out)) if out and lang in TEXTS else ""


def assemble(recipe: dict, per_step: dict[int, list[str]], tools: list[str], prepare: list[str]) -> list[dict]:
    """The whole list: {"text", "from": old step number or 0, "kind", "title"}."""
    lang = language(recipe)
    texts = TEXTS.get(lang)
    steps = recipe.get("recipeInstructions") or []
    actions = [{"text": a, "from": n, "kind": "action"} for n in sorted(per_step) for a in per_step[n]]
    ready: list[dict] = []
    if texts:
        temp, step = oven_temperature(steps)
        if temp:
            actions = place_preheat(actions, temp, step, texts)
            if actions and actions[0]["kind"] == "preheat":
                ready.append(actions.pop(0))
        ingredients = recipe.get("recipeIngredient") or []
        take = tools_line(tools, [s.get("text") or "" for s in steps], checks.ingredient_names(ingredients), lang)
        if take:
            ready.append({"text": take, "from": 0, "kind": "tools"})
        ready += [{"text": p, "from": 0, "kind": "prepare"}
                  for p in prepare_lines(prepare, [ingredient_line(i) for i in ingredients],
                                         [a["text"] for a in actions], lang)]
    items = [{**i, "title": ""} for i in ready + actions]
    for n, step in enumerate(steps, 1):  # the recipe's own section titles
        title = (step.get("title") or "").strip()
        if title and items:
            here = next((i for i in items if i["from"] == n and i["kind"] == "action"),
                        next((i for i in items if i["from"] >= n and i["kind"] == "action"), None))
            if here:
                here["title"] = here["title"] or title
    if ready and texts:
        items[0]["title"] = texts["ready"]
        cook = next((i for i in items[len(ready):] if i["kind"] == "action"), None)
        if cook and not cook["title"]:
            cook["title"] = texts["cook"]
    return items


def build_steps(original: dict, items: list[dict], target: dict) -> list[dict]:
    """``recipeInstructions`` for the copy ``target``: the items, with the ingredient links, times and note links of
    the old steps. Lines are matched by position, or by what they say if the copy's list differs."""
    new = [{"title": i["title"], "summary": "", "text": i["text"], "ingredientReferences": [], "noteReferences": [],
            "durationSeconds": None} for i in items]
    ours, theirs = original.get("recipeIngredient") or [], target.get("recipeIngredient") or []
    lines: dict[str, tuple[str, dict]] = {}
    free = list(range(len(theirs)))
    for n, line in enumerate(ours):
        same = [k for k in free if _line_key(theirs[k]) == _line_key(line)]
        k = n if n in same else same[0] if same else None
        if k is not None:
            free.remove(k)
            lines[line.get("referenceId")] = (theirs[k].get("referenceId"), line)
    notes = {a.get("referenceId"): b.get("referenceId")
             for a, b in zip(original.get("notes") or [], target.get("notes") or []) if a.get("referenceId")}
    for n, step in enumerate(original.get("recipeInstructions") or [], 1):
        here = [k for k, i in enumerate(items) if i["from"] == n]
        if not here:
            continue
        for ref in step.get("ingredientReferences") or []:
            if ref.get("referenceId") not in lines:
                continue
            new_id, line = lines[ref["referenceId"]]
            food = line.get("food") or {}
            names = [x for x in (food.get("name"), food.get("pluralName")) if x] or checks._food_guesses([line])
            named = [k for k in here if any(checks._mentions(items[k]["text"], x) for x in names)]
            for k in named or here[:1]:
                new[k]["ingredientReferences"].append({"referenceId": new_id})
        duration = step.get("durationSeconds")
        timed = [k for k in here if _times(items[k]["text"])]
        exact = [k for k in timed if duration and any(low <= float(duration) <= high
                                                      for low, high in _times(items[k]["text"]))]
        spot = (exact or timed or here)[0]
        if duration:
            new[spot]["durationSeconds"] = duration
        for ref in step.get("noteReferences") or []:
            ref = copy.deepcopy(ref)
            ref["noteId"] = notes.get(ref.get("noteId"), ref.get("noteId"))
            new[spot]["noteReferences"].append(ref)
    return new


# --- asking the AI ------------------------------------------------------------------------------------


def parts(steps: list[dict]) -> list[list[int]]:
    """The step numbers, cut so that each question stays small."""
    out: list[list[int]] = []
    size = 0
    for n, step in enumerate(steps, 1):
        text = (step.get("text") or "").strip()
        if not text:
            continue
        if not out or len(out[-1]) >= PART_STEPS or size + len(text) > PART_CHARS:
            out.append([])
            size = 0
        out[-1].append(n)
        size += len(text)
    return out


def _ask(ai: AiClient, recipe: dict, numbers: list[int], task: str, fix: dict[int, str] | None = None):
    steps = recipe["recipeInstructions"]
    data = {"name": recipe.get("name") or "",
            "ingredients": [ingredient_line(i) for i in recipe.get("recipeIngredient") or []],
            "steps": [{"number": n, "text": steps[n - 1].get("text") or ""} for n in numbers]}
    if fix:
        data["fix"] = {str(n): why for n, why in fix.items()}
        task += FIX_TASK
    return ai.ask(task, data, SCHEMA, schema_name="easy", max_tokens=MAX_REPLY_TOKENS)


def make(ai: AiClient, recipe: dict, style: str = "standard") -> dict:
    """{"items", "warnings", "newWords", "model"}. Raises SuggestionRejected when a step stays wrong, AiBadReply,
    AiUnavailable."""
    steps = recipe.get("recipeInstructions") or []
    ingredients = recipe.get("recipeIngredient") or []
    lang = language(recipe)
    task = (TASK.replace("{same}", TEXTS.get(lang, TEXTS["en"])["same"])
            .replace("{language}", ", which is German: write German, never English" if lang == "de" else "")
            + (ADHD_TASK if style == "adhd" else ""))
    per_step: dict[int, list[str]] = {}
    tools: list[str] = []
    prepare: list[str] = []
    model = ai.model
    for numbers in parts(steps):
        wrong: dict[int, str] = {}
        for attempt in range(RETRIES + 1):
            ask_for = sorted(wrong) or numbers
            reply = _ask(ai, recipe, ask_for, task, wrong or None)
            model = reply.model
            if not attempt:
                tools += reply.data["tools"]
                prepare += reply.data["prepare"]
            got = {row["number"]: row["actions"] for row in reply.data["steps"]}
            wrong = {}
            for n in ask_for:
                text = steps[n - 1].get("text") or ""
                actions = tidy_actions(text, got.get(n) or [], lang)
                problems = step_problems(text, ingredients, actions)
                if problems:
                    wrong[n] = "; ".join(problems[:4])
                    if "approximate amount" in wrong[n]:
                        wrong[n] += ". Write \"about\" wherever the step does"
                else:
                    per_step[n] = actions
            if not wrong:
                break
        if wrong:
            problems = [f"step {n}: {why}" for n, why in sorted(wrong.items())]
            raise SuggestionRejected(f"The AI's version of {recipe.get('name')!r} failed the checks: "
                                     + "; ".join(problems), problems)
    items = assemble(recipe, per_step, tools, prepare)
    reply = {"steps": [{"text": i["text"], "from": [i["from"]]} for i in items if i["from"]], "additions": []}
    whole = checks.check_suggestion([{"text": _more_last(s.get("text") or "")} for s in steps], ingredients, reply,
                                    level="thorough")
    ours = TEXTS.get(lang, TEXTS["en"])
    marker = set(_words(f"{ours['same']} {ours['preheat']}"))  # the code's own words are not news
    return {"items": items, "model": model, "warnings": whole.warnings,
            "newWords": [w for w in whole.new_words if w not in marker]}


# --- suggestions and pairs on disk ----------------------------------------------------------------------


class EasyStore:
    def __init__(self, data_dir: Path):
        self.data_dir = Path(data_dir)
        self.root = self.data_dir / "easy-suggestions"
        self.pairs_file = self.data_dir / "easy-pairs.json"

    def path(self, recipe_id: str) -> Path:
        if not _SAFE_ID.match(recipe_id or ""):
            raise ValueError(f"unexpected recipe id {recipe_id!r}")
        return self.root / f"{recipe_id}.json"

    def get(self, recipe_id: str) -> dict | None:
        return self._read(self.path(recipe_id))

    @staticmethod
    def _read(p: Path) -> dict | None:
        """A damaged file is put aside, so that it stops nothing else."""
        def fits(data: dict) -> None:
            if (data["recipeId"] != p.stem or not isinstance(data["basis"], dict)
                    or not all(isinstance(i["text"], str) for i in data["items"])):
                raise ValueError("not a suggestion")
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

    def was_rejected(self, recipe_id: str, made_from: dict) -> bool:
        """A person said no to a version of exactly this recipe, or removed the copy."""
        folder = self.root / "log"
        if not folder.is_dir():
            return False
        return any((read_checked(p, aside=False) or {}).get("basis") == made_from
                   for kind in ("rejected", "removed") for p in folder.glob(f"*-{recipe_id}-{kind}.json"))

    def turned_down(self) -> set[str]:
        """The ids that "older recipes" skips: rejected, removed, or the AI's version did not pass."""
        folder = self.root / "log"
        if not folder.is_dir():
            return set()
        found = (re.match(r"^[^-]+-(.+)-(rejected|removed|failed|bad-reply)\.json$", p.name)
                 for p in folder.glob("*.json"))
        return {m.group(1) for m in found if m}

    def pairs(self) -> dict[str, dict]:
        def fits(data: dict) -> None:
            if not all(isinstance(x["copyId"], str) for x in data.values()):
                raise ValueError("not a list of copies")
        # (strict: a list that can't be read must not be written over; the marker in a copy holds anyway)
        return read_checked(self.pairs_file, fits, strict=True) or {}

    def pair(self, recipe_id: str) -> dict | None:
        return self.pairs().get(recipe_id)

    def copy_ids(self) -> set[str]:
        return {p.get("copyId") for p in self.pairs().values()}

    def set_pair(self, recipe_id: str, pair: dict | None) -> None:
        with file_lock(self.data_dir / "easy-pairs.lock", timeout=10):
            pairs = self.pairs()
            if pair is None:
                pairs.pop(recipe_id, None)
            else:
                pairs[recipe_id] = pair
            write_json(self.pairs_file, pairs)

    def is_copy(self, recipe: dict) -> bool:
        """Companion leaves its own copies alone: by the marker in the recipe, and by the list of pairs, which also
        holds between Mealie making the copy and Companion writing it."""
        return MARKERS[FEATURE] in (recipe.get("extras") or {}) or recipe.get("id") in self.copy_ids()

    def removed_copy(self, copy_id: str, now: datetime) -> None:
        """The copy was deleted by Undo: forget the pair, and don't make one again for the same recipe."""
        for rid, pair in self.pairs().items():
            if pair.get("copyId") == copy_id:
                self.log({"recipeId": rid, "basis": pair.get("basis")}, "removed", now)
                self.set_pair(rid, None)


# --- the actions ------------------------------------------------------------------------------------------


def suggest(ai: AiClient, store: EasyStore, recipe: dict, *, style: str = "standard",
            now: Callable[[], datetime] = utc_now) -> dict:
    """Ask the AI, check, save. Raises NothingToEase, SuggestionRejected, AiBadReply or AiUnavailable."""
    name = recipe.get("name") or recipe.get("slug")
    steps = recipe.get("recipeInstructions") or []
    if not any((s.get("text") or "").strip() for s in steps):
        raise NothingToEase(f"{name!r} has no steps")
    if len(steps) > MAX_STEPS:
        raise NothingToEase(f"{name!r} has more than {MAX_STEPS} steps")
    if store.is_copy(recipe):
        raise NothingToEase(f"{name!r} is itself an Easy to follow copy")
    base = {"recipeId": recipe["id"], "slug": recipe["slug"], "name": name, "basedOnUpdatedAt": recipe["updatedAt"],
            "basis": basis(recipe)}
    try:
        made = make(ai, recipe, style)
    except AiBadReply as exc:
        store.log({**base, "problems": [str(exc)]}, "bad-reply", now())
        raise
    except SuggestionRejected as exc:
        store.log({**base, "problems": exc.problems}, "failed", now())
        raise
    data = {**base, "createdAt": now().isoformat(), "style": style, "replaces": bool(store.pair(recipe["id"])),
            "oldSteps": [{"title": s.get("title") or "", "summary": s.get("summary") or "", "text": s.get("text") or ""}
                         for s in steps], **made}
    store.save(data)
    log.info("Easy to follow version saved for %r (%d steps)", name, len(made["items"]))
    return data


@dataclass
class Applied:
    name: str  # of the copy
    steps: int
    slug: str = ""  # of the copy
    replaced: bool = False
    dry_run: bool = False
    notes: list[str] = field(default_factory=list)  # to tell the person


def copy_name(recipe: dict, suffix: str) -> str:
    return f"{(recipe.get('name') or recipe['slug']).strip()} {suffix.strip()}"


def _existing_copy(client: MealieClient, store: EasyStore, recipe_id: str) -> dict | None:
    pair = store.pair(recipe_id)
    if not pair:
        return None
    try:
        return client.get_recipe(pair["copyId"])
    except HttpError as exc:
        if exc.kind != NOT_FOUND:
            raise
        store.set_pair(recipe_id, None)  # deleted in Mealie
        return None


def apply(client: MealieClient, snapshots: SnapshotStore, store: EasyStore, recipe: dict, *, dry_run: bool = False,
          replace: bool = False, suffix: str = "(Easy to follow)", tag: str = "Easy to follow",
          cookbook: str = "", ai_tag: str = "", now: Callable[[], datetime] = utc_now) -> Applied:
    """Make the copy of ``recipe`` (the original, which is not changed), or with ``replace`` put the new steps on
    the copy there already is."""
    name = recipe.get("name") or recipe["slug"]
    saved = store.get(recipe["id"])
    if not saved:
        raise CleanupRefused(f"No Easy to follow version waiting for {name!r}; run easy suggest first")
    if basis(recipe) != saved["basis"]:
        raise Outdated(f"{name!r} was changed after this version was made; run easy suggest again "
                       "(easy reject removes the old one)")
    refuse_left_alone(client, recipe)
    there = _existing_copy(client, store, recipe["id"])
    if there and not replace:
        raise NeedsReplace(f"there is a copy of {name!r} already; to replace its steps, say so (easy apply --replace)")
    new_name = there["name"] if there else copy_name(recipe, suffix)
    if dry_run:
        return Applied(new_name, len(saved["items"]), replaced=bool(there), dry_run=True)
    tags = [find_or_create_tag(client, n) for n in (tag, ai_tag) if n]  # first: a failure here leaves no copy
    if there:
        refuse_left_alone(client, there)
        target = there
    else:
        target = client.duplicate_recipe(recipe["slug"], new_name)
    pair = {"copyId": target["id"], "copySlug": target["slug"], "at": now().isoformat(),
            "names": [name, target.get("name") or new_name], "basis": saved["basis"],
            "basedOn": {"original": recipe["updatedAt"], "copy": target["updatedAt"]},
            "fingerprint": {"original": fingerprint(recipe), "copy": fingerprint(target)}}
    if not there:
        store.set_pair(recipe["id"], pair)  # at once, so that nothing else of Companion works on the copy
    try:
        new_tags = target.get("tags") or []
        for one in tags:
            new_tags = with_tag(new_tags, one)
        changes = {"recipeInstructions": build_steps(recipe, saved["items"], target), "tags": new_tags,
                   "extras": {**(target.get("extras") or {}), MARKERS[FEATURE]: recipe["id"]}}
        result = apply_change(client, snapshots, target, changes, feature=FEATURE,
                              note={"suggestionModel": saved.get("model"),
                                    **({} if there else {"createdCopyOf": recipe["id"]})}, now=now)
    except VerifyError:
        raise  # writing stops; the copy stays for a person to look at
    except Exception as exc:
        if there:
            raise
        raise _take_away(client, snapshots, store, recipe["id"], target, exc, now) from exc
    pair["basedOn"]["copy"] = result.recipe["updatedAt"]
    pair["fingerprint"]["copy"] = fingerprint(result.recipe)
    store.set_pair(recipe["id"], pair)
    store.log(saved, "applied", now())
    store.remove(recipe["id"])
    done = Applied(result.recipe.get("name") or new_name, len(saved["items"]), result.recipe["slug"], bool(there))
    if there and fingerprint(recipe)["ingredients"] != fingerprint(there)["ingredients"]:
        done.notes.append("The copy's ingredient list is not the same as the original's. Only the steps were replaced.")
    if cookbook and tag and tags:
        done.notes += ensure_cookbook(client, cookbook, tags[0]["id"])
    log.info("Easy to follow copy of %r %s", name, "got new steps" if there else "made")
    return done


def _take_away(client: MealieClient, snapshots: SnapshotStore, store: EasyStore, original_id: str, made: dict,
               why: Exception, now: Callable[[], datetime]) -> CopyUnfinished:
    """The write after the duplicate failed: delete the copy again, if it is still just as Mealie made it."""
    try:
        current = client.get_recipe(made["id"])
        if current["id"] == made["id"] and current["updatedAt"] == made["updatedAt"]:
            client.delete_recipe(current["slug"])
            for path, snap in snapshots.history(made["id"]):
                if snap["status"] == PENDING:
                    snapshots.update(path, status=FAILED, failure="the copy was deleted again")
            store.set_pair(original_id, None)
            return CopyUnfinished(f"Making the copy failed ({why}), so the half-made copy was deleted again. "
                                  "Try once more.")
    except Exception as exc:  # whatever happened: say that the copy is there
        log.warning("The unfinished copy %r could not be removed: %s", made.get("name"), exc)
    return CopyUnfinished(f"Making the copy failed ({why}). An unfinished copy called {made.get('name')!r} is in "
                          "Mealie. Look at it, and delete it there if you don't want it.")


def ensure_cookbook(client: MealieClient, name: str, tag_id: str) -> list[str]:
    """Make the cookbook that fills itself by the tag, once. One with that name is never changed."""
    try:
        if not any((c.get("name") or "").strip().casefold() == name.strip().casefold()
                   for c in client.list_cookbooks()):
            client.create_cookbook(name, f'tags.id IN ["{tag_id}"]')
    except HttpError as exc:
        log.warning("Could not make the cookbook %r: %s", name, exc)
        return [f"The cookbook “{name}” could not be made. You can make one in Mealie yourself."]
    return []


def reject(store: EasyStore, recipe: dict, *, now: Callable[[], datetime] = utc_now) -> dict:
    saved = store.get(recipe["id"])
    if not saved:
        raise CleanupRefused(f"No Easy to follow version waiting for {recipe.get('name')!r}")
    store.log(saved, "rejected", now())
    store.remove(recipe["id"])
    return saved


def card(saved: dict) -> dict:
    """What the page, the commands and programs show."""
    return {"old": saved.get("oldSteps") or [],
            "new": [{"title": i.get("title") or "", "text": i["text"]} for i in saved.get("items") or []],
            "warnings": saved.get("warnings") or [], "words": saved.get("newWords") or [],
            "replaces": bool(saved.get("replaces"))}


def describe(saved: dict) -> list[str]:
    out = [f"{saved.get('name')}  ({saved.get('slug')})",
           f"Made by {saved.get('model')} at {saved.get('createdAt', '')[:16]}", "", "Now:"]
    out += [f"  {n}. {s.get('text')}" for n, s in enumerate(saved.get("oldSteps") or [], 1)]
    out += ["", "Easy to follow:"]
    for n, item in enumerate(saved.get("items") or [], 1):
        if item.get("title"):
            out.append(f"  == {item['title']} ==")
        out.append(f"  {n}. {item['text']}")
    if saved.get("warnings"):
        out += ["", "Check:"] + [f"  - {w}" for w in saved["warnings"]]
    if saved.get("newWords"):
        out += ["", "Words that were not in the recipe: " + ", ".join(saved["newWords"])]
    if saved.get("replaces"):
        out += ["", "There is a copy already: apply with --replace to replace its steps."]
    return out
