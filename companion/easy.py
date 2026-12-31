"""Easy to follow: a second copy of a recipe, with one thing to do in every step.

The AI cuts each old step into single actions. The risky parts are done by code: it checks every fact step by step,
places "Preheat the oven", and keeps what happens at the same time. Nothing is made in Mealie until a person approves,
and the original recipe is never changed. Only for recipes in English for now.

    suggest  ->  AI reply  ->  checks per old step (ask again for a failing one; if it stays wrong, that step keeps
                 the recipe's own words)  ->  saved suggestion
    apply    ->  recipe unchanged since?  ->  Mealie duplicates it  ->  new steps on the COPY (shared write path)
    reject   ->  suggestion removed; not asked again until the recipe changes

Suggestions live in ``<data>/easy-suggestions/<recipe id>.json`` (handled ones in ``log/``), and which recipe has
which copy in ``<data>/easy-pairs.json``.
"""

from __future__ import annotations

import copy
import itertools
import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable

from . import cleanup_checks as checks
from . import choices, details, easy_notes, easy_prep, easy_words, nots, step_links, until
from .ai import AiBadReply, AiClient
from .cleanup_feature import CleanupRefused, Outdated, SuggestionRejected, has_step, ingredient_line
from .httpclient import NOT_FOUND, HttpError
from .log import get_logger
from .mealie import MealieClient
from .mixed_numbers import without_more
from .step_names import _same_word, _stem, _words
from .store import _SAFE_ID, FAILED, PENDING, SnapshotStore, file_lock, read_checked, utc_now, write_json
from .writer import (MARKERS, VerifyError, apply_change, find_or_create_tag, refuse_left_alone, slugify, with_tag)

log = get_logger("easy")
FEATURE = "easy"
FOR = ("chosen", "new")
STYLES = ("standard", "adhd")
MAX_STEPS = 40  # a longer recipe is left as it is
PART_STEPS, PART_CHARS = 5, 1600  # per question, so that a small model's context (about 4096 tokens) is enough
RETRIES = 2
MAX_REPLY_TOKENS = 2000
ONLY_ENGLISH = "Easy to follow is only for recipes in English for now"
LONG_WAIT = 15  # minutes: the oven is not heated before a wait this long
# The lines and section titles that the code writes. A recipe in another language gets none of them. Copies from before
# say "Get ready" and keep it: no code may look for a title to find these lines (see ``from`` in ``easy_sync._known``).
TEXTS = {
    "en": {"ready": "Prepare", "cook": "Cook", "take": "Take out: {}.", "preheat": "Preheat the oven to {}.",
           "soon": "Preheat the oven to {} only shortly before you need it.",
           "same": "At the same time:"},
    "de": {"ready": "Vorbereiten", "cook": "Kochen", "take": "Bereitlegen: {}.", "preheat": "Den Ofen auf {} vorheizen.",
           "soon": "Den Ofen auf {} vorheizen, aber erst kurz bevor er gebraucht wird.",
           "same": "Gleichzeitig:"},
}

TASK = """You rewrite the steps of a cooking recipe so that they are easy to follow while cooking. The dish stays the same.
You get the recipe name, its ingredient lines and some of its numbered steps.

For every step you get, give "actions": the same step, cut into single actions in the order you do them.
- Each action is one short sentence that starts with a verb and has only ONE thing to do.
- Cut at every "and", "then" and comma that starts something new to do.
- Keep the sign or time that says when it is done in the same action: "Cook for 8 minutes, until soft." Never cut
  "for 30 minutes" and "until tender" of the same cooking into two actions.
- Every action can stand alone: none starts with "Until", "Or" or "After which".
- Keep a choice whole: "in the fridge for 3 days or in the freezer for 2 months" is one action.
  So is "Add the milk, cream or yogurt.": name every one of them, never "Add the milk." and "Add the cream or yogurt."
- Keep a warning whole and in its own words: "Do not put water on it; use a lid."
- When a step says that something happens at the same time ("meanwhile", "while the chicken cooks"), that action MUST
  start with "{same}". Never use it for anything else. Do not write "meanwhile".
- Name the thing: write "the beef", not "it".
- Keep every amount, time, temperature, ingredient, warning, "optional", "if using", "about" and "completely" exactly as written.
- Cover every sentence of the step, to the last one.
- Add nothing: no heat level, no tool, no tip, no technique that the step does not say. Drop nothing either.
- Write in the same language as the recipe{language}. That goes for "prepare" and "tools" too.

Example step: "Meanwhile, melt the butter in a pan, stir in the flour and cook for 2 minutes. Don't let it brown."
Example actions: ["{same} melt the butter in a pan.", "Stir in the flour.", "Cook the flour for 2 minutes. Don't let it brown."]

Also give:
- "tools": the pots, pans, dishes and tools that the steps name. Only those.
- "prepare": what the ingredient lines ask to do with an ingredient before cooking, such as "chopped" or "beaten", one short
  sentence each: "Chop the onion." Leave out ingredients that need nothing."""
ADHD_TASK = """You shorten a cooking recipe for a cook who is easily distracted and reads each line in one look.
You get the recipe name, its ingredient lines and some of its steps, each already cut into lines.

For every step you get, give "actions": the same lines in the same order, each in as FEW WORDS as you can. Exactly one action
for every line: join none, cut none, leave none out.
- Write short commands: "Bake 25-30 minutes, until golden." "Add garlic, cook 1 minute more."
- Leave out: small talk, explanations ("so that it stays crisp"), "the", words that say nothing new, and what the line before
  already named.
- Never leave out or change: an amount, a time, a temperature, a sign that it is done ("until ..."), a size with its second size
  ("9x13-inch (23x33 cm)"), the full name of an ingredient ("vegetable oil", not "oil"), a unit ("teaspoon", not "tsp"),
  "about", "at least", "internal", "or", "optional", "not", "without", "gently", "covered", "completely",
  "halfway", "large", "remaining".
- Add nothing. A line that can't be shorter stays as it is.

Example lines: ["Now go ahead and give the soup a good stir every now and then so that nothing sticks", "Bake in the middle of the
oven for about 20 minutes, until the top is golden brown and the filling is bubbling away nicely"]
Example actions: ["Stir soup now and then.", "Bake in middle of oven about 20 minutes, until golden brown and bubbling."]

Also give:
- "tools": the pots, pans, dishes and tools that the steps name. Only those.
- "prepare": what the ingredient lines ask to do with an ingredient before cooking, such as "chopped" or "beaten", one short
  sentence each: "Chop the onion." Leave out ingredients that need nothing."""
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


class NotEnglish(NothingToEase):
    """Only for recipes in English for now."""


class NeedsReplace(CleanupRefused):
    """There is a copy already: its steps are only replaced when someone says so."""


class CopyUnfinished(CleanupRefused):
    """Making the copy failed halfway. The message says what is in Mealie now."""


# --- words ----------------------------------------------------------------------------------------

_LANG_WORDS = {
    "en": {"the", "and", "with", "until", "for", "into", "of", "a", "then", "to", "add", "or", "it", "from", "over",
           "bake", "cook", "stir", "heat", "mix", "minutes", "serve", "cut", "put", "pour", "place", "each", "oven"},
    "de": {"und", "die", "der", "das", "mit", "bis", "den", "dem", "ein", "eine", "auf", "dann", "zum", "minuten",
           "backen", "kochen", "mischen", "rühren", "verrühren", "schneiden", "ofen", "backofen", "stunden", "geben",
           "lassen", "bei"},
    "other": {"le", "la", "les", "et", "avec", "jusqu", "des", "el", "los", "y", "con", "hasta", "il", "gli",
              "het", "een", "och", "com", "du", "au", "dans", "une", "ajouter", "cuire", "mélanger", "pendant", "las",
              "una", "en", "minutos", "horno", "mezclar", "añadir", "agregar", "hornear", "minuti", "forno", "di",
              "aggiungere", "mescolare", "cuocere", "até", "misture", "leve", "bakken", "roer", "voeg",
              "toe", "minuter", "ugn", "rör", "blanda", "minutter", "ovn", "bland", "tilsæt", "tilsett"},
}
_STOP = {"with", "and", "the", "from", "into", "onto", "over", "then", "for", "until", "your", "some", "them", "that",
         "this", "after", "before", "again", "together", "meanwhile", "while", "about", "each", "other", "minutes",
         "minute", "hours", "hour", "und", "oder", "dann", "bis", "mit", "etwa", "ungefähr", "inzwischen",
         "währenddessen", "während", "dabei", "minuten", "stunden", "gleichzeitig"}
_ARTICLES = {"a", "an", "the", "your", "one", "ein", "eine", "einen", "einer", "einem", "der", "die", "das", "den"}
_NOT_VERBS = {"ripe", "cold", "fresh", "large", "small", "medium", "warm", "hot", "dry", "soft", "room", "optional",
              "mix", "grind", "smoke"}  # ("mixed seeds", "ground beef")
_SAME_TIME = re.compile(r"\b(?:meanwhile|in the meantime|at the same time|while\s+(?:the|it|they|this|that|those|these)|"
                        r"währenddessen|inzwischen|in der zwischenzeit|gleichzeitig|während)\b", re.I)
# ("Meanwhile:" and "While rice rests 10 minutes:" are how ADHD Friendly says it)
_SAME_PREFIX = re.compile(r"^(?:(?:at the same time|meanwhile|gleichzeitig)(?:\s*\([^()]*\))?\s*[:,]|"
                          r"while\s+[^,.:;!?()]+:)\s*", re.I)
# The words that say what with: "while the rice cooks", "während der Reis kocht"
_DURING = re.compile(r"\b(?:while\s+(?:the|it|they|this|that|those|these)|während\s+(?:der|die|das|er|sie|es))\b"
                     r"[^,.;:!?()]*", re.I)
DURING_WORDS = 8  # a longer clause says too much to stand in front of an action
_WARNING = re.compile(r"^(?:careful|be careful|caution|warning|take care|do not|don[’']t|never|avoid|vorsicht|achtung)\b", re.I)
WARNING_WORDS = 25  # an action with its warnings; what is over it gets a line of its own
_KEPT_WORDS = (("until", r"\buntil\b"), ("if using", r"\bif using\b"), ("bis", r"\bbis\b"),
               ("nicht / ohne", r"\b(?:nicht|kein\w*|ohne|niemals)\b"),
               ("at least", r"\bat least\b|\bmindestens\b"),
               ("or", r"\bor\b"), ("internal", r"\binternal\b"), ("while you", r"\bwhile you\b"),
               ("low, medium or high", r"\b(?:low|medium|high)\b"),
               ("half, a third or a quarter", r"\b(?:half|halves|halfway|thirds?|quarters?)\b"),
               ("contains / allergy", r"\bcontains\b|\ballerg\w*|\benthält\b"))


# Pictures and links in a step: the AI never sees them, and they are put back on the copy as they were.
_EXTRA = re.compile(r"(!\[[^\]]*\]\([^)]*\)|<img\b[^>]*>)|<a\b[^>]*>(.*?)</a>|\[([^\]]+)\]\([^)]+\)|"
                    r"https?://[^\s<>\")\]]*[^\s<>\")\].,;:]", re.I | re.S)


def plain_step(text: str) -> tuple[str, list[str]]:
    """(the words of a step, its pictures and links). HTML tags go."""
    extras = [m.group(0) for m in _EXTRA.finditer(text)]
    words = _EXTRA.sub(lambda m: m.group(2) or m.group(3) or "", text)
    words = re.sub(r"<(?:br|/?p|/?li|/?div|/?[uo]l)\b[^<>]*>", " ", words)
    words = re.sub(r"</?[a-zA-Z][^<>]*>", "", words)
    return (" ".join(words.split()) if words != text else text), extras


def _plain_recipe(recipe: dict) -> dict:
    return {**recipe, "recipeInstructions": [{**s, "text": plain_step(s.get("text") or "")[0]}
                                             for s in recipe.get("recipeInstructions") or []]}


def language(recipe: dict) -> str:
    """"en", "de" or "other", by the small words. Unclear counts as English."""
    steps = " ".join(s.get("text") or "" for s in recipe.get("recipeInstructions") or [])
    words = _words(f"{recipe.get('name') or ''} {steps}")
    if sum(ord(w[0]) > 0x24F for w in words) * 2 > len(words):  # another alphabet
        return "other"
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


_HOUR_WORDS = (  # said in words -> as a number
    (r"\b(?:an|one|1) hour and a half\b", "1.5 hours"), (r"\b(\d+) and a half hours?\b", r"\1.5 hours"),
    (r"\b(?:half an|a half|half a) hour\b", "0.5 hour"), (r"\b(?:a )?quarter of an hour\b", "0.25 hour"),
    (r"\bthree quarters of an hour\b", "0.75 hour"), (r"\ban hour\b", "1 hour"),
    (r"\b(?:anderthalb|eineinhalb) stunden\b", "1.5 stunden"), (r"\beine halbe stunde\b", "0.5 stunde"),
    (r"\beine viertelstunde\b", "0.25 stunde"), (r"\beine stunde\b", "1 stunde"),
)


def _decimal_times(text: str) -> str:
    """"1 1/2 hours" -> "1.5 hours": else only the last number is read."""

    def number(m: re.Match) -> str:
        return f"{int(m.group(1) or 0) + int(m.group(2)) / int(m.group(3)):.4g}" if int(m.group(3)) else m.group(0)

    text = re.sub(r"(?:\b(\d+)[ \t]+(?:and[ \t]+)?)?\b(\d+)/(\d+)", number, text)
    for pattern, plain in _HOUR_WORDS:
        text = re.sub(pattern, plain, text, flags=re.I)
    return text


def _times(text: str) -> list[tuple[float, float]]:
    """Every time in the text, as (seconds, seconds) from and to, in order."""
    out = []
    for m in _WAIT.finditer(without_more(_decimal_times(checks._clean(text)))):
        unit = m.group(3).lower()
        each = 1 if unit.startswith("se") else 60 if unit.startswith("mi") else 86400 if unit[0] in "dt" else 3600
        low = float(m.group(1).replace(",", ".")) * each
        high = float(m.group(2).replace(",", ".")) * each if m.group(2) else low
        out.append((low, high))
    return out + [(28800.0, 28800.0)] * len(_NIGHT.findall(text))


def wait_minutes(text: str) -> float:
    """The longest time the text names, in minutes."""
    return max((low / 60 for low, _ in _times(text)), default=0)


_ONE_TEMP = (r"\d{2,3}(?:\s*(?:-|–|to|bis)\s*\d{2,3})?\s*"
             r"(?:[°º](?:\s*[FC](?![a-z]))?|degrees?(?:\s*(?:fahrenheit|celsius|[FC])\b)?|grad(?:\s*celsius)?\b|[FC]\b)")
_TEMP = re.compile(_ONE_TEMP + r"(?:\s*\(\s*\d{2,3}\s*(?:[°º]|degrees?)?\s*[FC]?\s*\))?", re.I)


# The main things done in a step, with the words that mean them.
_DOES = {
    "heat": "bake roast broil grill backen rösten", "cook": "cook simmer boil fry saute sauté brown sear steam poach "
    "kochen köcheln braten anbraten", "mix": "mix stir whisk beat combine fold blend mischen rühren verrühren",
    "chill": "chill refrigerate freeze cool kühlen abkühlen", "cut": "chop slice dice cut mince schneiden hacken",
    "wait": "rest stand rise proof marinate soak ruhen gehen marinieren", "work": "knead roll shape kneten ausrollen formen",
    "serve": "serve servieren", "drain": "drain strain abgießen",
}
_DOING = {word: group for group, words in _DOES.items() for word in words.split()}


def _done_in(text: str, foods: list[str]) -> list[str]:
    """What a step is about: its main verbs and the ingredients it names."""
    words = _words(text)
    found = {_DOING[w] for w in words if w in _DOING}
    found |= {f for f in foods if f and _has_word(_words(f)[-1] if _words(f) else f, words)}
    return sorted(found)


def fingerprint(recipe: dict) -> dict:
    """The facts that count when two versions are compared: every ingredient with amount, unit and food, and for each
    step in order its times, temperatures, main verbs and ingredients. Names, titles and tags don't count.

    Limits: two swapped steps with the same verbs and ingredients look the same; a rewording that changes the kind of
    verb ("stir in" -> "add") or stops naming an ingredient counts as a change; verbs outside the list, and languages
    other than English and German, are only seen by ingredients, times and temperatures."""
    lines = []
    for ing in recipe.get("recipeIngredient") or []:
        food = ((ing.get("food") or {}).get("name") or "").strip().casefold()
        unit = ((ing.get("unit") or {}).get("name") or "").strip().casefold()
        if not food:  # a line that is still text
            food = " ".join((ing.get("note") or ing.get("originalText") or ing.get("display") or "").split()).casefold()
        lines.append([round(float(ing.get("quantity") or 0), 2), unit, food])
    steps = []
    foods = _order_names(recipe.get("recipeIngredient") or [])
    for step in recipe.get("recipeInstructions") or []:
        text = step.get("text") or ""
        temps = [re.sub(r"[^\d-]", "", m.group(0).split("(")[0]) for m in _TEMP.finditer(checks._clean(text))]
        steps.append({"times": [list(t) for t in _times(text)], "temps": temps, "does": _done_in(text, foods)})
    return {"ingredients": sorted(lines), "steps": steps}


def basis(recipe: dict) -> dict:
    """What a suggestion was made from. It can only be approved while this is the same (``same_basis``)."""
    return {
        "steps": [[s.get("title") or "", s.get("text") or ""] for s in recipe.get("recipeInstructions") or []],
        "ingredients": [_line_key(i) for i in recipe.get("recipeIngredient") or []],
    }


def same_basis(a: Any, b: Any) -> bool:
    """Whatever the capitals of a food are: Mealie shows a new name of a food in all recipes, and nobody changed the recipe."""
    def plain(x: Any) -> Any:
        return {**x, "ingredients": [[*i[:2], i[2].casefold(), *i[3:]] for i in x["ingredients"]]} if isinstance(x, dict) and "ingredients" in x else x
    return plain(a) == plain(b)


def _line_key(ing: dict) -> list:
    return [round(float(ing.get("quantity") or 0), 2), (ing.get("unit") or {}).get("name") or "",
            (ing.get("food") or {}).get("name") or "", ing.get("note") or "", ing.get("title") or ""]


# --- what the code does with the AI's answer ----------------------------------------------------------


def _more_last(text: str) -> str:
    """"30 more minutes" -> "30 minutes more": only then does the check see the time."""
    return re.sub(r"\b(\d+(?:\s*(?:-|to)\s*\d+)?) more (minutes?|hours?)\b", r"\1 \2 more", text)


def tidy_actions(step_text: str, actions: list[str], lang: str) -> list[str]:
    """The AI's actions of one step, cleaned: "10 more minutes" the other way round, what can't stand alone and lone
    warnings joined to the action before, and "At the same time:" only where the step says so."""
    out: list[str] = []
    same_time = bool(_SAME_TIME.search(step_text))
    in_run = False  # the one before already started with "At the same time:"
    actions = [_more_last(" ".join(str(a).split())) for a in actions]
    if lang == "en":
        actions = _whole_warnings(step_text, _joined_pieces(step_text, actions))
    for text in actions:
        if lang == "en":
            text = easy_prep.as_instruction(text)
            if same_time and not _SAME_PREFIX.match(text) and _SAME_TIME.search(text):
                text = easy_words.same_time(text)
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
        if out and (_WARNING.match(text) or (lang == "en" and easy_words.only_says(text))):
            # to the earlier action about the same things, else the one before
            words = _content(_WARNING.sub("", text))
            about = [sum(_has_word(w, _words(a)) for w in words) for a in out]
            k = max(range(len(out)), key=lambda n: (about[n] if about[n] >= 2 else 0, n))
            if easy_words.count(out[k]) + easy_words.count(text) <= WARNING_WORDS:
                out[k] = f"{out[k].rstrip()} {text}"
            else:
                out.insert(k + 1, text)
        else:
            out.append(text)
    if same_time and not any(_SAME_PREFIX.match(a) for a in out):
        _mark_same_time(step_text, out, lang)
    return [_say_what_with(step_text, a, out) for a in out]


def _joined_pieces(step_text: str, actions: list[str]) -> list[str]:
    """What the AI cut out of its sentence goes back to it: "Until browned.", "After which you ...", the second half of
    a choice ("or"), the "until" of a cooking time, and the second half of an "until"."""
    out: list[str] = []
    for text in actions:
        text = easy_words.strip_link(text)
        rest = easy_words.rest_of_sign(step_text, text)
        if rest and out and re.search(r"\buntil\b", out[-1], re.I) and easy_words.one_sentence(out[-1]):
            out[-1] = f"{out[-1].rstrip().rstrip('.!')} {rest}"
        elif out and easy_words.is_loose(text) and easy_words.one_sentence(out[-1]):
            out[-1] = easy_words.attach(out[-1], text)
        elif text:
            out.append(text)
    for piece in easy_words.cooking_with_sign(step_text):
        at = re.search(r"\buntil\b", piece, re.I).start()
        sign, times = _content(piece[at:]), _times(piece[:at])
        for k in range(1, len(out)):
            found = re.search(r"\b(?:or\s+)?until\b", out[k], re.I)
            if (found and not _times(out[k]) and [t for t in _times(out[k - 1]) if t in times]
                    and not re.search(r"\buntil\b", out[k - 1], re.I) and easy_words.one_sentence(out[k - 1])
                    and len(out[k][:found.start()].split()) <= 4 and _shares(sign, out[k])):
                out[k - 1:k + 1] = [easy_words.attach(out[k - 1], out[k][found.start():])]
                break
    for m in re.finditer(r"\s+or\s+(?!\d)([^,.;!?]+)", step_text, re.I):
        if len(re.findall(r"\bor\b", " ".join(out), re.I)) >= len(re.findall(r"\bor\b", step_text, re.I)):
            break
        left = _content(re.split(r"[.;!?]\s", step_text[:m.start()])[-1])
        for k in range(1, len(out)):
            if (not re.search(r"\bor\b", out[k - 1] + out[k], re.I) and _shares(_content(m.group(1)), out[k])
                    and _shares(left[-4:], out[k - 1]) and easy_words.one_sentence(out[k - 1])):
                out[k - 1:k + 1] = [easy_words.attach(out[k - 1], f"or {easy_words.lower_first(out[k])}")]
                break
    return out


def _shares(words: list[str], text: str) -> bool:
    """At least half of the words are in the text."""
    said = _words(text)
    return bool(words) and sum(_has_word(w, said) for w in words) * 2 >= len(words)


def _whole_warnings(step_text: str, actions: list[str]) -> list[str]:
    """A warning with two parts comes back in the recipe's own words: "Do not put water on an oil fire; cover it with a
    lid." must not become a step "Cover the oil fire with a lid."."""
    whole = easy_words.warnings(step_text)
    if not whole or all(any(w in a for a in actions) for w in whole):
        return actions
    others = [s for s in easy_words.sentences(step_text) if s not in whole]

    def about(sentence: str, text: str) -> float:
        words = _content(text) or _words(text)
        said = _words(sentence)
        return sum(_has_word(w, said) for w in words) / len(words) if words else 0

    out: list[str] = []
    placed: set[str] = set()
    for action in actions:
        kept = []
        for sentence in easy_words.sentences(action):
            best = max(whole, key=lambda w: about(w, sentence))
            if about(best, sentence) >= 0.6 and about(best, sentence) > max((about(o, sentence) for o in others),
                                                                            default=0):
                if best not in placed:
                    placed.add(best)
                    kept.append(best)
            else:
                kept.append(sentence)
        if kept:
            out += kept if any(k in whole for k in kept) else [" ".join(kept)]
    return out + [w for w in whole if w not in placed and not any(w in a for a in out)]


def _say_what_with(step_text: str, action: str, actions: list[str] = ()) -> str:
    """"At the same time: chop the onion." -> "At the same time (while the rice cooks): chop the onion.", with the
    step's own words, when its sentence has them."""
    prefix = _SAME_PREFIX.match(action)
    if not prefix or "(" in prefix.group(0):
        return action
    body = action[prefix.end():]
    together = [x for x in re.split(r"(?<=[.!?;])\s+", step_text) if _SAME_TIME.search(x)]
    if not together:
        return action
    words = _content(body)
    sentence = max(together, key=lambda x: sum(_has_word(w, _words(_DURING.sub(" ", x))) for w in words))
    found = _DURING.search(sentence)
    if not found:
        return action
    clause = re.split(r"\s+(?:then|until|so that|dann|bis)\b", found.group(0))[0].strip()
    clause = clause[:1].lower() + clause[1:]
    rest = re.sub(rf",?\s*\b{re.escape(clause)}\b,?", "", body, flags=re.I).strip()
    about = _content(clause)
    said = " ".join(actions or [action])
    if (len(clause.split()) > DURING_WORDS or len(_words(rest)) < 2
            or (re.search(r"\d", clause) and checks.numbers(clause) <= checks.numbers(said))  # said already
            or (about and all(_has_word(w, _words(rest)) for w in about))):  # this action is that thing itself
        return action
    start = prefix.group(0).rstrip(" :,")
    return f"{start} ({clause}): {rest}"


def _mark_same_time(step_text: str, actions: list[str], lang: str) -> None:
    """The AI forgot "At the same time:": put it on the action that is made of the rest of that sentence."""
    sentence = next((x for x in re.split(r"(?<=[.!?;])\s+", step_text) if _SAME_TIME.search(x)), "")
    rest = re.sub(r"\b(?:while|während)\b[^,]*,", " ", sentence, flags=re.I)
    words = _content(_SAME_TIME.sub(" ", rest))
    prefix = TEXTS.get(lang, TEXTS["en"])["same"]

    def mark(k: int) -> None:
        actions[k] = f"{prefix} {actions[k][:1].lower() if lang == 'en' else actions[k][:1]}{actions[k][1:]}"

    if _SAME_TIME.match(sentence):  # it starts with the words, so they go to the first action of that sentence
        before = _words(step_text[:step_text.find(sentence)])
        for k, action in enumerate(actions):
            said = _content(action)
            here = sum(_has_word(w, _words(rest)) for w in said)
            if said and here * 2 >= len(said) and here > sum(_has_word(w, before) for w in said):
                return mark(k)
    scores = [sum(_has_word(w, _words(a)) for w in words) for a in actions]
    if words and scores and max(scores) * 2 >= len(words):
        mark(scores.index(max(scores)))


# Words that let a sentence say things in another order than they are done.
_REORDERS = re.compile(r"\b(?:after|before|once|first|while|meanwhile|prior|having|pre-?heat\w*|at the same time|"
                       r"in the meantime|nachdem|bevor|zuvor|vorher|während|inzwischen)\b", re.I)
_BOUNDARY = re.compile(r"(?<=[.!?;])\s+|(\bthen\b|\bdann\b)|,\s*(?:and\s+)?|\band\b|\bund\b", re.I)
_TIME_THEN_SIGN = re.compile(r"\b\d+(?:\s*(?:-|to)\s*\d+)?\s*(?:minutes?|mins?|hours?)(?:\s+more)?(?:\s+(?:per|a|on each)\s+side)?,?\s+(?:or\s+)?until\b",
                             re.I)


def _marks(text: str, names: list[str]) -> dict:
    """Where the ingredients, times and temperatures of a text are first named: what -> position."""
    out: dict = {}
    for m in _WAIT.finditer(text):
        out.setdefault(("time", " ".join(m.group(0).lower().split())), m.start())
    for m in _TEMP.finditer(text):
        out.setdefault(("temperature", re.sub(r"\D", "", m.group(0).split("(")[0])), m.start())
    low = text.casefold()
    for name in names:
        found = re.search(rf"\b{re.escape(name)}(?:e?s)?\b", low)
        if found:
            out.setdefault(("ingredient", name), found.start())
    return out


def _order_names(ingredients: list[dict]) -> list[str]:
    """What the ingredients are called in a step: the last word of each food, if no two share it."""
    foods = checks.ingredient_names(ingredients) or []
    foods = list(foods) + checks._food_guesses([i for i in ingredients if not (i.get("food") or {}).get("name")])
    heads = [w[-1].casefold().rstrip("s") for w in (_words(f) for f in foods) if w and len(w[-1]) > 2]
    return sorted({h for h in heads if heads.count(h) == 1 or len(set(foods)) == 1})


def _unmarked(action: str) -> str:
    """Without "At the same time (while the rice cooks):", unless a number is in there."""
    prefix = _SAME_PREFIX.match(action)
    return action if not prefix or re.search(r"\d", prefix.group(0)) else action[prefix.end():]


def step_order(step_text: str, ingredients: list[dict], actions: list[str]) -> tuple[list[str], list[str]]:
    """(problems, warnings): things that come in another order than in the old step. A reversal across two sentences or
    a "then" is a problem; across an "and" or a comma, or where the step says "after" or "before", it is a warning."""
    names = _order_names(ingredients)
    old = checks._clean(step_text)
    new = checks._clean(" ".join(_unmarked(x) for a in actions for x in oven_apart(a) if not _is_preheat(x)))
    before, after = _marks(old, names), _marks(new, names)
    shared = sorted((k for k in before if k in after), key=lambda k: before[k])
    problems: list[str] = []
    warnings: list[str] = []
    for n, one in enumerate(shared):
        for two in shared[n + 1:]:
            if after[one] <= after[two]:
                continue
            between = old[before[one]:before[two]]
            cuts = [m.group(0) for m in _BOUNDARY.finditer(between)]
            if not cuts:
                continue  # "bake at 350°F for 20 minutes": one thing, said in either order
            hard = any(c.strip().lower() in ("then", "dann") for c in cuts) or re.search(r"[.!?;]\s", between)
            start = max((m.end() for m in re.finditer(r"[.!?;]\s", old[:before[one]])), default=0)
            end = re.search(r"[.!?;](?:\s|$)", old[before[two]:])
            around = old[start:before[two] + end.end() if end else len(old)]
            said = f"\"{two[1]}\" now comes before \"{one[1]}\""
            (problems if hard and not _REORDERS.search(around) else warnings).append(said)
    return problems, warnings


def order_warnings(step_text: str, ingredients: list[dict], actions: list[str]) -> list[str]:
    return step_order(step_text, ingredients, actions)[1]


# The step wants something more than once, or does it to something else too, without saying the verb again.
_AGAIN = re.compile(r"\b(?:again|repeat\w*|twice|once|\w+\s+times|each|every|per|both|more|an?other|others?|second|third|last|half|halves|rest|remaining|same|sides?|flip\w*|"
                    r"turn(?:ing)?\s+(?:it|them|over|the\s+(?!heat|oven|stove|burner))|one at a time|batch\w*|wieder|nochmals?|zweimal|zweite\w*|andere\w*|je\w*|seiten?)\b", re.I)
_LITTLE = _ARTICLES | {"it", "them", "in", "to", "of", "on", "and", "with", "for", "then", "until", "about", "at", "by", "into", "all", "minutes", "minute", "hours", "hour",
                       "seconds", "und", "mit", "in", "auf", "bis", "minuten", "stunden"}


def _does_what(text: str) -> tuple[str, frozenset]:
    """(the verb, the other words that count) of one action."""
    words = _words(_SAME_PREFIX.sub("", text))
    while len(words) > 1 and words[0].endswith("ly"):
        words = words[1:]
    return words[0] if words else "", frozenset(w.removesuffix("s") for w in words[1:] if w not in _LITTLE)


def _same_action(a: str, b: str) -> bool:
    """The same words and the same numbers. "Add the cheese" is not "Add the goat cheese"."""
    one, two = ([w for w in _words(_SAME_PREFIX.sub("", x)) if w not in _ARTICLES] for x in (a, b))
    return one == two and _NUMBER_AS_IS.findall(a) == _NUMBER_AS_IS.findall(b)


_NUMBER_AS_IS = re.compile(r"\d+(?:[.,/]\d+)?|[½¼¾⅓⅔⅛]")


def _says_verb(text: str, verb: str) -> bool:
    return any(w == verb or w.endswith("ing") and _stem(w) == _stem(verb) for w in _words(text))


def _times_said(step_text: str, action: str) -> int:
    """How many times the step says this action, 0 when it uses another word for it."""
    verb, words = _does_what(action)
    said = 0
    for piece in (p for x in easy_words.sentences(step_text) for _, p in easy_words.pieces(x)):
        others = [w.removesuffix("s") for w in _words(piece)]
        if _says_verb(piece, verb) and (not words or not _does_what(piece)[1] - {verb} or words & set(others)):
            said += max(1, min((others.count(w) for w in words), default=1))  # "Layer the noodles, sauce, noodles, sauce"
    return said


def said_twice(step_text: str, actions: list[str]) -> str:
    """An action that is there more often than the step says it, or "". Never what may be meant: the other side, another cup, the same time again."""
    for n, action in enumerate(actions):
        same = 1 + sum(_same_action(action, x) for x in actions[:n])
        if same < 2 or _AGAIN.search(step_text):
            continue
        numbers, there = _NUMBER_AS_IS.findall(action), _NUMBER_AS_IS.findall(step_text)
        if numbers and all(there.count(x) >= same for x in numbers):
            continue
        words = [w.removesuffix("s") for w in _words(step_text)]
        if same > max(_times_said(step_text, action) or min((words.count(w) for w in _does_what(action)[1]), default=0), 1):
            return action
    return ""


def said_elsewhere(step: int, steps: list[dict], per_step: dict[int, list[str]]) -> str:
    """An action of this step that only another step says, and has in the same words, or "". When the step names a thing of it, only if
    its other lines have that thing as often as the step ("Fold in the cream." beside "Whip the cream."): else it may be the step's own."""
    def named(x: str) -> list[str]:
        return [w.removesuffix("s") for w in _words(x)]
    text = steps[step - 1].get("text") or ""
    here = named(text)
    for action in per_step.get(step, []):
        verb, words = _does_what(action)
        others = [w for x in per_step[step] if not _same_action(x, action) for w in named(x)]
        if words and all(others.count(w) >= here.count(w) for w in words) and not _says_verb(text, verb) and not _is_preheat(action) and not _AGAIN.search(text) and any(
                m != step and _times_said(steps[m - 1].get("text") or "", action) and any(_same_action(action, x) for x in lines) for m, lines in per_step.items()):
            return action
    return ""


def _choice_problems(step_text: str, actions: list[str]) -> list[str]:
    """The choices of a step that its actions do not give as it does: a part is gone, "or" is now "and" or the other way round, or a list is cut up. The words are
    those of the step, for the AI to use. English only, as choices.py is."""
    texts = [step_text], actions, [[1]] * len(actions)
    both = choices.joined(*texts).get(0, [])
    gone = choices.lost(*texts).get(0) or ([] if both else choices.put_right(*texts)[1].get(0, []))
    parts: dict[str, list[str]] = {}
    for part in gone:
        parts.setdefault(choices.whole(step_text, part), []).append(part)
    return ([f"\"{', '.join(some)}\" got lost: keep the whole choice \"{whole[:160]}\" in one action" for whole, some in parts.items()]
            + [f"\"{said[:80]}\" is a choice in the step, not both: keep its \"or\"" for said in both]
            + [f"\"{said[:80]}\" is no choice in the step: keep its \"and\"" for said in choices.made_a_choice(*texts).get(0, [])]
            + [f"a choice was cut up: keep the whole choice \"{whole[:160]}\" in one action"
               for whole in choices.cut_up(step_text, actions) if whole not in parts])


def step_problems(step_text: str, ingredients: list[dict], actions: list[str], short: bool = False, lang: str = "en") -> list[str]:
    """What is wrong with the actions of one old step; empty if nothing. ``short``: it was meant to lose words, so also
    look for the ones that count."""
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
    if lang == "en":
        problems += _choice_problems(step_text, actions)
    if added := nots.compare(step_text, "\n".join(actions))[1]:
        problems.append(f"the step does not say this \"not\": {', '.join(added[:2])[:160]}")
    before, after = nots.warning_words(step_text), nots.warning_words(new)
    if before != after:
        problems.append(f"a warning was {'lost' if before - after else 'added'}: {', '.join(sorted(before ^ after))}")
    wrong = step_order(step_text, ingredients, actions)[0]
    if wrong:
        problems.append("the order changed: " + ", ".join(wrong[:2]) + ". Keep the order of the step")
    if twice := said_twice(step_text, actions):
        problems.append(f"\"{twice[:80]}\" is there twice, and the step says it once")
    for piece in easy_words.cooking_with_sign(step_text):
        wanted = _times(piece[:re.search(r"\buntil\b", piece, re.I).start()])
        if not any(re.search(r"\buntil\b", a, re.I) and set(wanted) <= set(_times(a)) for a in actions):
            problems.append(f"the time and the \"until\" of the same cooking were cut apart: keep \"{piece[:120]}\" in "
                            "one action")
    if loose := next((a for a in actions if easy_words.is_loose(a) or easy_words.rest_of_sign(step_text, a)), ""):
        problems.append(f"\"{loose[:60]}\" can't stand alone: it belongs to the action before it")
    for warning in easy_words.warnings(step_text):
        words = _content(warning)
        if not any(all(_has_word(w, _words(a)) for w in words) for a in actions):
            problems.append(f"this warning must stay whole, in its own words: \"{warning[:200]}\"")
    if short and (gone := easy_words.left_out(step_text, actions, _same_word)):
        problems.append("these words got lost: " + ", ".join(gone[:6]))
    if gone := easy_words.how_far_lost(step_text, actions, _same_word):
        problems.append(f"how far it goes got lost: keep {', '.join(dict.fromkeys(gone))}")
    if len(_TIME_THEN_SIGN.findall(step_text)) > len([a for a in actions if _TIME_THEN_SIGN.search(a)]):
        problems.append("the time and the \"until\" of the same cooking were cut apart: keep them in one action")
    sentences = re.split(r"(?<=[.!?;])\s+", step_text)
    together = next((x for x in sentences if _SAME_TIME.search(x)), "")
    if together:
        marked = [_SAME_PREFIX.sub("", a) for a in actions if _SAME_PREFIX.match(a)]
        if not marked:
            problems.append("something happens at the same time, and no action starts with \"At the same time:\"")
        elif _content(together) and not any(_has_word(w, _words(a)) for a in marked for w in _content(together)):
            problems.append(f"\"At the same time:\" is on the wrong action, it belongs to: \"{together.strip()[:100]}\"")
    for word, pattern in _KEPT_WORDS:
        there = len(re.findall(pattern, new, re.I))
        if word == "or" and lang == "en":  # "milk/cream" for "milk or cream"
            there += max(0, choices.slashes(new) - choices.slashes(step_text))
        if there < len(re.findall(pattern, step_text, re.I)):
            problems.append(f"\"{word}\" was dropped")
    said = _words(new)
    for sentence in sentences:
        words = _content(sentence)
        if short and easy_words.is_chat(sentence):
            continue
        if words and sum(_has_word(w, said) for w in words) * 2 < len(words):
            problems.append(f"this sentence got lost: \"{sentence.strip()[:100]}\"")
    return problems


_DUTCH = re.compile(r"\bdutch oven\b", re.I)  # a pot


def oven_temperature(steps: list[dict]) -> tuple[str, int]:
    """(the oven temperature as the recipe writes it, the number of its step), or ("", 0)."""
    for n, step in enumerate(steps or [], 1):
        for sentence in re.split(r"(?<=[.!?;])\s+", _DUTCH.sub("big pot", step.get("text") or "")):
            if not re.search(r"\b(?:oven|bake\w*|baking(?=\s+(?:(?:it|them)\s+)?at\b)|roast\w*|broil\w*|pre-?heat\w*|ofen|backofen|\w*backen|backe)\b",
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


# A "preheat" line with any other word says more (the rack, the fan), so it stays.
_ONLY_PREHEAT = set("at the same time meanwhile preheat pre heat your an a oven to den backofen ofen auf vorheizen heizen sie vor "
                    "gleichzeitig".split())


def _is_preheat(text: str) -> bool:
    """It starts with heating the oven. It may do more: only ``only_preheat`` may be left out for the line of ours."""
    return bool(_PREHEAT.match(_SAME_PREFIX.sub("", text)))


def only_preheat(text: str) -> bool:
    return _is_preheat(text) and set(_words(_TEMP.sub(" ", text))) <= _ONLY_PREHEAT


# "Preheat the oven to 350°F and ...": this is still about the oven, so the line stays one
_ABOUT_OVEN = re.compile(r"\b(?:ovens?|racks?|shel(?:f|ves)|stones?|steel|inside|fan|convection|element|(?:pre-?)?heat(?:s|ed|ing)?|hot|warms?|middle|cent(?:er|re)|"
                         r"on\s+the\s+bottom|(?:in|into)\s+it|while|meanwhile)\b|^(?:let|leave|allow|keep|wait|set)\b|\d\s*[°º]", re.I)
_OVEN_AND = re.compile(r"[^,;.]*?(?=\s*[,;.]\s*\S|\s+(?:and|then)\b)", re.I)


def oven_apart(text: str) -> list[str]:
    """"Preheat the oven to 350°F and mix the dough." as two actions, when it is certain where to cut; else the line as it is."""
    heat = _OVEN_AND.match(text)
    if not heat or not only_preheat(heat.group(0)):
        return [text]
    rest = re.sub(r"^(?:\s|[,;.]|(?:and|then)\b)+", "", text[heat.end():], flags=re.I)
    if not easy_words._START.match(rest) or _ABOUT_OVEN.search(rest):
        return [text]
    return [heat.group(0).strip() + ".", rest[0].upper() + rest[1:]]


# The recipe itself says to heat the oven ("an oven preheated to 400°F" does not).
_HEAT_OVEN = re.compile(r"\b(?:pre-?heat|heat|turn\s+on|switch\s+on)\s+(?:the\s+|your\s+|an\s+)?oven\b|"
                        r"\bset\s+(?:the\s+|your\s+)?oven\b|\bturn\s+(?:the\s+|your\s+)?oven\s+(?:on|to)\b|"
                        r"\bofen\b[^.;]*\bvorheizen\b", re.I)
_HEAT_TO = re.compile(r"(?:^|[,:]\s*|\b(?:and|then)\s+)(?:pre-?)?heat\b", re.I)
_BAKES = re.compile(r"\b(?:bake(?!\s+(?:soda|powder))|roast|broil|backen|backe|überbacken)\b", re.I)


# Waits without a time ("until doubled", "chill the dough", "at room temperature"). They count as long.
_WAITS = re.compile(
    r"\b(?:chill|refrigerate|freeze|marinate|soak|proof|prove|thaw|defrost|ferment)\b|^(?:\W*\w+ly\W+)?(?:rest|rise|cool)\b(?!\s+(?:slightly|briefly|a\s))|"
    r"\b(?:let|leave|allow|set)\b[^.;]*?\b(?:rest(?!\s+of)|rise|stand|sit|cool|dry)\b(?!\s+(?:slightly|briefly|a\s))|"
    r"\b(?:after|once|when)\s+(?:chilling|refrigerating|freezing|marinating|soaking|proofing|proving|thawing|resting|rising|cooling)\b|"
    r"\b(?:cool|cooled)\s+(?:completely|fully)\b|\b(?:completely|fully)\s+cool(?:ed)?\b|\b(?:until|once|when|after)\b[^.;,]*\b(?:doubled?|risen|puffy|cold|chilled|cooled|thawed)\b|"
    r"\b(?:cool|come|bring|leave|let|keep|stand|rest|rise)\b[^.;]*\broom temperature\b|\b(?:in|into|to)\s+(?:the\s+)?(?:fridge|refrigerator|freezer)\b|"
    r"\b(?:ahead(?:\s+of\s+time)?|in\s+advance|(?:day|night|evening)\s+before)\b|"
    r"\b(?:gehen|ruhen|ziehen|abkühlen|auskühlen)\s+lassen\b|\bkalt\s*stellen\b|\bmarinieren\b|\beinweichen\b", re.I)
_NEXT_DAY = re.compile(r"\W*(?:on\s+|in\s+)?(?:the\s+)?(?:next|following)\s+(?:day|morning)\b|\W*am\s+nächsten\s+(?:tag|morgen)\b", re.I)
_BEFORE_IT = re.compile(r"\b\d+(?:\s*(?:-|to)\s*\d+)?\s*(?:minutes?|mins?|hours?)\s+before\b", re.I)  # "30 minutes before the rise is over"
# Not using the oven: a roast, an oven-safe pan, "before baking"
_NO_OVEN = re.compile(
    r"\b(?:the|a|an|your|this|rib|chuck|rump|beef|pork|lamb|veal|pot|loin|sirloin|shoulder|pasta|assemble|make|build|wrap)\s+(?:roast|bake|broil)\b|\boven[- ]?(?:safe|proof)\b|"
    r"\boven\s+(?:mitts?|gloves?)\b|\b(?:(?:before|until|till|after|when|if)(?:\s+(?:you|you[’']re|we|they|it|is|are|ready|time|to|the|just|going))*|ready[\s-]+to(?:\s+be)?|for(?:\s+the)?)"
    r"[\s-]+(?:bak(?:e|ing)|roast(?:ing)?)\b", re.I)


_IN_OVEN = re.compile(r"\b(?:in|into|to)\s+(?:(?:the|an?|your|hot|preheated|\d+\s*[°º]\s*[FC]?)\s+)*oven\b(?![- ]?(?:safe|proof))|\b(?:bak|roast)(?:ing|ed)\s+(?:it\s+|them\s+)?at\s+\d", re.I)
_BEFORE_BAKE = re.compile(r"\bbefore\s+(?:you\s+|we\s+|they\s+|it\s+|is\s+|are\s+)*(?:bake[sd]?|roast(?:s|ed)?)\b[^.;,]*?\bat\s+\d", re.I)  # "rest 30 minutes before you bake it at 400°F"
_ROAST = re.compile(r"(^|[.,;:!?(]\s*|\b(?:and|then|or|now|finally|\w+ly)\s+|\bto\s+(?=roast\s+(?:for|until|at|\w+ly|\d)))?\broast\b", re.I)


def _oven_words(text: str) -> str:
    text = _NO_OVEN.sub(" ", _DUTCH.sub("big pot", _SAME_PREFIX.sub("", text)))
    return _ROAST.sub(lambda m: m.group(0) if m.group(1) is not None else " ", text)  # "Rub roast with salt": the meat, in ADHD Friendly without "the"


def _oven_use(text: str) -> re.Match | None:
    """Where the text uses the oven: "bake", "baking at 350°F", "put it in the oven", "chill before it goes in the oven", but not "let it rise in the oven"."""
    if _BAKES.search(_oven_words(text)):
        return next((m for m in _BAKES.finditer(text) if _BAKES.search(_oven_words(text[:m.end()]))), None)
    found = _IN_OVEN.search(_DUTCH.sub("big pot   ", text)) or _BEFORE_BAKE.search(text)
    return None if found and "oven" in found.group(0).lower() and (wait := _WAITS.search(text)) and wait.start() < found.start() and not re.search(r"[,.;]|\b(?:then|and|before)\b", text[wait.start():found.start()]) else found


def long_wait(text: str) -> bool:
    """``LONG_WAIT`` minutes or more, or a wait without a time."""
    for part in re.split(r"(?<=[.!?;])\s+|,?\s+\bthen\b\s+", text):
        if wait_minutes(part) >= LONG_WAIT:
            return True
        m = _WAITS.search(part)
        # "let it rest, covered, for 10 minutes" has a time; the one in "chill until firm and roll for 2 minutes" is not the wait's
        if m and not _times(re.split(r"\b(?:and|until)\b", part[m.start():], flags=re.I)[0]):
            return True
    return False


def _waits_first(before: str) -> bool:
    """The words in front of "bake" in the same line have a long wait. Not "Give it 40 minutes to bake": that is the baking."""
    return (long_wait(before) and bool(_WAITS.search(before) or _NIGHT.search(before))
            or any(long_wait(x) for x in re.split(r"[.;,]\s+|\b(?:then|and)\b", before)[:-1]))


def _after_waits(source: str, texts: list[str]) -> int:
    """How many of the actions ``texts`` of a step come before its "heat the oven", when the step has a long wait before that; else 0."""
    heat = _HEAT_OVEN.search(source)
    before = _BEFORE_IT.sub(" ", source[:heat.start()]) if heat else ""
    waits = sum(long_wait(x) for x in re.split(r"(?<=[.!?;])\s+|,?\s+\bthen\b\s+", before))
    at = [k + 1 for k, text in enumerate(texts) if not _is_preheat(text) and long_wait(text)]
    return at[min(waits, len(at)) - 1] if waits and at else 0


def place_preheat(items: list[dict], temp: str, step: int, texts: dict, said: list[str] = ()) -> list[dict]:
    """Drop the AI's own "preheat" actions and put ours in: at the start, unless a long wait comes before the oven is
    used; then after the last such wait, or where the recipe says it after that. Never later than the recipe itself says, and not at all when it says it in its
    own way ("30 minutes before the rise is over, put the pot in the oven and heat it to 450°F").
    ``items`` are {"text", "from"}, ``said`` the texts of the old steps."""
    degrees = checks.numbers(temp)
    first = next(iter(sorted(degrees)), None)

    def source(number: int | None) -> str:
        return _DUTCH.sub("big pot", said[number - 1]) if number and number <= len(said) else ""

    def pure(text: str) -> bool:  # only preheats, and at our temperature
        return only_preheat(text) and checks.numbers(text) <= degrees

    def heats(item: dict) -> bool:  # in the recipe's own way: more than a "preheat" line
        text = _DUTCH.sub("big pot", item["text"])
        if _is_preheat(text) or _HEAT_OVEN.search(text):
            return True
        return bool(first is not None and _HEAT_TO.search(text) and first in checks.numbers(text) and any(
            re.search(r"\boven\b", x, re.I) and first in checks.numbers(x)
            for x in re.split(r"(?<=[.!?;])\s+", source(item["from"]))))

    ordered: list[dict] = []  # a "preheat" that the AI put before the wait of its step goes back behind it
    for n, group in itertools.groupby(items, key=lambda i: i["from"]):
        group = list(group)
        at = _after_waits(source(n), [i["text"] for i in group])
        early = [i for i in group[:at] if _is_preheat(i["text"]) and len(oven_apart(i["text"])) == 1]  # what else a line does stays where it is
        ordered += [i for i in group[:at] if i not in early] + early + group[at:]
    kept: list[dict] = []
    stated = None  # where the recipe says it: the place in ``kept``, and the AI's line
    for item in ordered:
        if not pure(item["text"]):
            if stated is None and _HEAT_OVEN.search(source(item["from"])) and not any(
                    pure(i["text"]) or heats(i) for i in items if i["from"] == item["from"]):
                stated = len(kept) + _after_waits(source(item["from"]), [i["text"] for i in items if i["from"] == item["from"]]), None
            kept.append(item)
        elif stated is None and (not said or _HEAT_OVEN.search(source(item["from"]))):
            stated = len(kept), item
    bakes = next((k for k, i in enumerate(kept) if _BAKES.search(_oven_words(i["text"]))), len(kept))
    own = next((k for k, i in enumerate(kept[:bakes + 1]) if heats(i)), None)
    if own is not None and (stated is None or own < stated[0]):
        return kept

    def uses(text: str) -> bool:
        if first is not None and _TEMP.search(text) and first in checks.numbers(text):
            return True
        text = _oven_words(text)
        wait = _WAITS.search(text)  # "let it rise in the oven with the light on"
        return bool(_USES_OVEN.search(text)) and not (wait and not _BAKES.search(text) and wait.start() < _USES_OVEN.search(text).start())

    use = next((k for k, i in enumerate(kept) if uses(i["text"])),
               len(kept) if stated else next((k for k, i in enumerate(kept) if (i["from"] or 0) >= step), 0))
    # one line that waits and then bakes: no place is right for "preheat", so the line in front of it says when
    if not stated and use < len(kept) and (oven := _oven_use(kept[use]["text"])) and _waits_first(kept[use]["text"][:oven.start()]) \
            and not (use and re.match(r"(?:after|once|when)\b", kept[use]["text"], re.I) and long_wait(kept[use - 1]["text"])):  # that wait has its own line
        return kept[:use] + [{"text": texts["soon"].format(temp), "from": step, "kind": "oven"}] + kept[use:]
    until = min(use, stated[0]) if stated else use
    at = next((k + 1 for k in range(until - 1, -1, -1) if long_wait(kept[k]["text"])), 0)
    for k, item in enumerate(kept[:until + 1]):  # "The next day, ...": the wait is before it
        if _NEXT_DAY.match(item["text"]) or _NEXT_DAY.match(source(item["from"])) and (not k or kept[k - 1]["from"] != item["from"]):
            at = max(at, k)
    if at and stated and stated[1] and _SAME_PREFIX.match(stated[1]["text"]) and (not said or any(
            _HEAT_OVEN.search(x) and _SAME_TIME.search(x) for x in re.split(r"(?<=[.!?;])\s+", source(stated[1]["from"])))):  # during that wait, not after it
        return kept[:stated[0]] + [stated[1]] + kept[stated[0]:]
    if at and stated and stated[1]:
        at = stated[0]
    line = {"text": texts["preheat"].format(temp), "from": step, "kind": "oven" if at else "preheat"}
    return kept[:at] + [line] + kept[at:]


def oven_before_wait(old: list[str], new: list[str]) -> str:
    """The long wait that stands between "heat the oven" and its use in the steps ``new``, and not in ``old``, or ""."""
    def waits(steps: list[str]) -> tuple[list[str], list[str]]:
        """(between the two, elsewhere)"""
        parts = [x for t in steps for s in re.split(r"(?<=[.!?;])\s+|\n+|,?\s+\bthen\b\s+", _DUTCH.sub("big pot", t)) for _, x in easy_words.pieces(s) if x]
        on = next((k for k, x in enumerate(parts) if _HEAT_OVEN.search(x)), len(parts))
        used = next((k for k in range(on + 1, len(parts)) if _oven_use(parts[k])), len(parts))
        found: tuple[list[str], list[str]] = [], []
        for k, x in enumerate(parts):
            oven = _HEAT_OVEN.search(x) if k == on else _oven_use(x) if k == used else None
            for part, between in ((x, on < k < used),) if not oven else ((x[:oven.start()], k == used), (x[oven.end():], k == on)):
                if long_wait(part) and (_WAITS.search(part) or _NIGHT.search(part) or wait_minutes(part) >= 60):
                    found[not between].append(part)
        return found

    def alike(wait: str, others: list[str]) -> int:
        words = {*_words(wait), *checks.numbers(wait)} - _LITTLE
        return max((len(words & {*_words(x), *checks.numbers(x)}) for x in others), default=0)
    between, elsewhere = waits(old)
    return next((x for x in waits(new)[0] if not between or alike(x, elsewhere) > alike(x, between)), "")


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


_TOOL_NOUNS = {"bowl", "pan", "pot", "dish", "tray", "saucepan", "skillet", "jug", "tin", "rack", "knife", "spoon", "fork"}
_IMPLIED = {"blender": "blend", "whisk": "whisk", "sieve": "sift"}  # a tool that a verb clearly asks for
_NO_ARTICLE = {"paper", "foil", "parchment", "wrap", "film", "string", "twine"}
_NOT_A_TOOL = {"surface", "oven", "ofen", "backofen", "water", "hands", "stove", "stovetop", "hob", "counter",
               "kitchen", "fridge", "freezer"}
_STATE_WORDS = {"hot", "warm", "cold", "floured", "greased", "prepared", "preheated", "same", "clean", "lined", "warmed", "covered", "biggest",
                "largest", "smallest"}


def _named_tool(tool: str, said: list[str]) -> str:
    """The tool as far as the steps name it: "a mixing bowl" where they say "a bowl" is a bowl. Empty if they don't."""
    def one(word: str) -> str:
        return word[:-1] if word.endswith("s") and not word.endswith("ss") else word

    text = f" {' '.join(one(w) for w in said)} "
    words = [one(w) for w in _words(tool)]
    if f" {' '.join(words)} " in text:
        return tool
    last = words[-1]
    if last in _TOOL_NOUNS and f" {last} " in text:
        return last
    return tool if len(words) == 1 and f" {_IMPLIED.get(last, chr(0))} " in text else ""


def tools_line(tools: list[str], steps: list[str], foods: list[str], lang: str) -> str:
    """"Take out: a large pot, a pie dish." with only the tools that the steps name."""
    said, numbers = _words(" ".join(steps)), checks.numbers(" ".join(steps))
    found: list[tuple[list[str], str]] = []
    seen: list[set[str]] = []
    for tool in (" ".join(str(t).split()).strip(" .,;") for t in tools or []):
        tool = re.split(r"\s+(?:of|with|for|mit|für)\s+", tool)[0]  # "a pan of simmering water": a pan
        if lang == "en":
            tool = re.sub(r"^(?:an?|the|your|one)\s+", "", tool, flags=re.I)
            tool = " ".join(w for w in tool.split() if w.lower() not in _STATE_WORDS)
        words = [w for w in _words(tool) if w not in _ARTICLES and len(w) > 1]
        if (not words or len(tool) > 40 or (set(words) & _NOT_A_TOOL and "dutch" not in words)
                or not checks.numbers(tool) <= numbers or not all(_has_word(w, said) for w in words)
                or any(f.casefold() == " ".join(words) for f in foods)):
            continue
        if lang == "en":
            tool = _named_tool(tool, said)
            words = [w for w in _words(tool) if len(w) > 1]
        if not words or set(words) in seen:
            continue
        seen.append(set(words))
        if (lang == "en" and tool.split()[0].lower() not in _ARTICLES and not tool.endswith("s") and not tool[0].isdigit()
                and words[-1] not in _NO_ARTICLE):
            tool = f"{'an' if tool[0].lower() in 'aeiou' else 'a'} {tool}"
        found.append((words, tool[:1].lower() + tool[1:] if lang == "en" else tool))
    # "a pan" next to "a springform pan" is the same pan
    out = [tool for words, tool in found
           if not any((set(words) < set(other) and words[-1] == other[-1]) or (words == ["pot"] and "dutch" in other)
                      for other, _ in found)]
    return TEXTS[lang]["take"].format(", ".join(out)) if out and lang in TEXTS else ""


def assemble(recipe: dict, per_step: dict[int, list[str]], tools: list[str], prepare: list[str],
             style: str = "standard") -> list[dict]:
    """The whole list: {"text", "from": old step number or 0, "kind", "title"}."""
    lang = language(recipe)
    texts = TEXTS.get(lang)
    steps = recipe.get("recipeInstructions") or []
    actions = [{"text": a, "from": n, "kind": "action"} for n in sorted(per_step) for a in per_step[n]]
    ready: list[dict] = []
    if texts:
        temp, step = oven_temperature(steps)
        if temp:
            actions = [{**a, "text": x} for a in actions for x in (oven_apart(a["text"]) if _after_waits(
                _DUTCH.sub("big pot", steps[a["from"] - 1].get("text") or ""), per_step[a["from"]]) else [a["text"]])]  # so that only the oven moves behind the wait
            actions = place_preheat(actions, temp, step, texts, [s.get("text") or "" for s in steps])
            if actions and actions[0]["kind"] == "preheat":
                ready.append(actions.pop(0))
        ingredients = recipe.get("recipeIngredient") or []
        take = tools_line(tools, [s.get("text") or "" for s in steps], checks.ingredient_names(ingredients), lang)
        if take:
            ready.append({"text": take, "from": 0, "kind": "tools"})
        done = [a["text"] for a in actions]
        if lang == "en":
            prepare = [easy_prep.to_do(x) for x in prepare]
        extra = prepare_lines(prepare, [ingredient_line(i) for i in ingredients], done, lang)
        if lang == "en":  # the table decides what it knows; the AI's lines only fill the rest
            extra = (easy_prep.table_lines(ingredients, done, prepare)
                     + [x for x in extra if not easy_prep.known(x)])
        if style == "adhd" and lang == "en":  # one line for each thing to do: "Dice zucchini and peppers."
            extra = easy_words.join_prepare(extra)
            for item in [*ready, *(a for a in actions if a["kind"] == "oven")]:
                item["text"] = shorter_line(item["text"])
        ready += [{"text": p, "from": 0, "kind": "prepare"} for p in extra]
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


def shorter_line(text: str) -> str:
    """A line of the code in the words of ADHD Friendly: "Take out: large bowl, jug."."""
    if text.startswith(TEXTS["en"]["take"].split("{")[0]):
        return re.sub(r"(?<=[:,] )an? ", "", text)
    return easy_words.shorten(text)


def line_pairs(original: dict, target: dict) -> dict[str, tuple[str, dict]]:
    """Which line of ``target`` is which line of ``original``: reference id -> (the target's id, the line). By position,
    or by what the line says if the lists differ."""
    ours, theirs = original.get("recipeIngredient") or [], target.get("recipeIngredient") or []
    lines: dict[str, tuple[str, dict]] = {}
    free = list(range(len(theirs)))
    for n, line in enumerate(ours):
        same = [k for k in free if _line_key(theirs[k]) == _line_key(line)]
        k = n if n in same else same[0] if same else None
        if k is not None:
            free.remove(k)
            lines[line.get("referenceId")] = (theirs[k].get("referenceId"), line)
    return lines


def build_steps(original: dict, items: list[dict], target: dict) -> list[dict]:
    """``recipeInstructions`` for the copy ``target``: the items, with the ingredient links, times and note links of
    the old steps. Lines are matched by position, or by what they say if the copy's list differs."""
    new = [{"title": i["title"], "summary": i.get("note") or "", "text": i["text"], "ingredientReferences": [], "noteReferences": [],
            "durationSeconds": None} for i in items]
    lines = line_pairs(original, target)
    notes = {a.get("referenceId"): b.get("referenceId")
             for a, b in zip(original.get("notes") or [], target.get("notes") or []) if a.get("referenceId")}
    for n, step in enumerate(original.get("recipeInstructions") or [], 1):
        here = [k for k, i in enumerate(items) if i["from"] == n]
        extras = plain_step(step.get("text") or "")[1]
        if extras and new:  # a step that is only a picture has no action: it goes with the one before
            last = here[-1] if here else max((k for k, i in enumerate(items) if 0 < i["from"] < n), default=0)
            new[last]["text"] = "\n\n".join([new[last]["text"], *extras])
        if not here:
            continue
        linked = [ref["referenceId"] for ref in step.get("ingredientReferences") or [] if ref.get("referenceId") in lines]
        for ref, spots in step_links.places([_SAME_PREFIX.sub("", items[k]["text"]) for k in here], original.get("recipeIngredient") or [], linked).items():
            for k in spots:
                new[here[k]]["ingredientReferences"].append({"referenceId": lines[ref][0]})
        duration = step.get("durationSeconds")
        timed = [k for k in here if _times(items[k]["text"])]
        exact = [k for k in timed if duration and any(low <= float(duration) <= high
                                                      for low, high in _times(items[k]["text"]))]
        spot = (exact or timed or here)[0]
        if duration:
            new[spot]["durationSeconds"] = duration
        for ref in step.get("noteReferences") or []:
            ref = copy.deepcopy(ref)
            ref["referenceId"] = notes.get(ref.get("referenceId"), ref.get("referenceId"))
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


def _ask(ai: AiClient, recipe: dict, numbers: list[int], task: str, fix: dict[int, str] | None = None,
         lines: dict[int, list[str]] | None = None):
    steps = recipe["recipeInstructions"]
    data = {"name": recipe.get("name") or "",
            "ingredients": [ingredient_line(i) for i in recipe.get("recipeIngredient") or []],
            "steps": [{"number": n, "lines": lines[n]} if lines else
                      {"number": n, "text": steps[n - 1].get("text") or ""} for n in numbers]}
    if fix:
        data["fix"] = {str(n): why for n, why in fix.items()}
        task += FIX_TASK
    return ai.ask(task, data, SCHEMA, schema_name="easy", max_tokens=MAX_REPLY_TOKENS)


def _finished(text: str, actions: list[str], lang: str) -> list[str]:
    if lang == "en":
        actions = [x for a in actions for x in _wait_and_bake(a)]
    return easy_prep.keep_about(text, tidy_actions(text, actions, lang))


def _wait_and_bake(action: str) -> list[str]:
    """"Chill the dough for 1 hour, then bake at 350°F." as two actions, so that the oven can go on between them. Only when it is certain where to cut."""
    found = easy_words.pieces(action) if easy_words.one_sentence(action) and not _SAME_TIME.search(action) else []
    if len(found) == 1 and (m := re.fullmatch(r"(.+?),?\s+and\s+((?:bake|roast|broil)\s+(?:at|for|in)\b.+)", action, re.I)):
        found = [("", m.group(1)), (" and ", m.group(2))]  # "Let the rolls rise for 1 hour and bake at 350°F."
    if len(found) == 2 and _BAKES.match(found[1][1]) and long_wait(found[0][1]) and not re.search(r",\s*\w+$", found[0][1]):  # not "chill, slice, then bake"
        return [f"{found[0][1].rstrip(' ,;.')}.", found[1][1][:1].upper() + found[1][1][1:]]
    return [action]


def own_words(text: str, ingredients: list[dict], lang: str, short: bool = False) -> tuple[list[str], bool]:
    """The step without the AI: in the recipe's own words, cut by code as far as the checks allow it; and whether it
    could be."""
    if lang == "en":
        for cut in (easy_words.own_actions(text, short), easy_words.sentences(text)):
            actions = _finished(text, cut, lang)
            said = [easy_words.shorten(a) for a in actions] if short else actions
            if not step_problems(text, ingredients, said, short):
                return actions, True
    return [text], False


def _own_sign(ours: str, line: str) -> str:
    """The AI's line with the "until ..." as the recipe says it: the sign that it is done is not made shorter."""
    here, there = (re.search(r"\buntil\b", x, re.I) for x in (ours, line))
    if not here or not there or any(len(re.findall(r"\buntil\b", x, re.I)) > 1 for x in (ours, line)):
        return line
    return line[:there.start()] + ours[here.start():]


_AS_IT_IS = re.compile(r"\b(?:on|over)\s+(?:very\s+)?(?:low|medium|high)\b[\w-]*(?:\s+(?:heat|speed))?|"
                       r"\b(?:pinch|handful|splash|dash|drizzle|knob)\s+of\b", re.I)
_MIX_IN = re.compile(r"\b(?:mix|stir|fold|beat|whisk|rub|work|blend|knead)\s+in\b", re.I)
_ABBREVIATED = re.compile(r"\b(?:tsp|tbsp|temp|mins?|hrs?|w/)(?!\w)", re.I)


def _shorter(text: str, ingredients: list[dict], own: list[str], said: list[str]) -> list[str]:
    """ADHD Friendly: each action in the AI's words where these save at least two words and say the same, else in the
    recipe's own, shortened by rules. ``said``: the AI's lines, one for each action of ``own`` that has something to do."""
    rules = [easy_words.shorten(a) for a in own]
    ask = [k for k, a in enumerate(own) if easy_words.parted(a)[1]]
    if len(said) != len(ask):
        return rules
    out = list(rules)
    for k, line in zip(ask, said):
        lead, todo, warning = easy_words.parted(own[k])
        line = _more_last(" ".join(line.replace("–", "-").split())).rstrip(" .") + "."
        line = re.sub(r";\s+(\w)", lambda m: f", {m.group(1).lower()}", line)
        line = easy_prep.keep_about(todo, [easy_words.shorten(easy_prep.as_instruction(line[:1].upper() + line[1:]))])[0]
        line = _own_sign(easy_words.shorten(todo), line)
        new = easy_words.shorten(f"{lead}{easy_words.lower_first(line) if lead else line} {warning}".strip())
        if (len(new.split()) + 1 < len(rules[k].split()) and not easy_words.is_warning(line)
                and all(x.lower() in line.lower() for x in _AS_IT_IS.findall(todo))
                and (not _MIX_IN.search(todo) or re.search(r"\b(?:in|into|add)\b", line, re.I))  # not a bowl of its own
                and set(_ABBREVIATED.findall(line)) <= set(_ABBREVIATED.findall(todo))
                and not step_problems(todo, ingredients, [line], True)):
            out[k] = new
    return rules if step_problems(text, ingredients, out, True) else out


def _with_commas(per_step: dict[int, list[str]]) -> dict[int, list[str]]:
    """The actions of a new version, with a comma between a time and its sign: "25 minutes, until golden"."""
    return {n: [until.comma(a) for a in actions] for n, actions in per_step.items()}


def step_actions(ai: AiClient, recipe: dict, asked: list[list[int]],
                 style: str) -> tuple[dict, list, list, str, dict[int, str]]:
    """(number -> actions, tools, prepare, model, number -> why) for these parts of a recipe without HTML. The last one
    has the steps where the AI's version stayed wrong: these keep the recipe's own words."""
    steps = recipe.get("recipeInstructions") or []
    ingredients = recipe.get("recipeIngredient") or []
    lang = language(recipe)
    if style == "adhd" and lang == "en":
        return _adhd_actions(ai, recipe, asked)
    task = (TASK.replace("{same}", TEXTS.get(lang, TEXTS["en"])["same"])
            .replace("{language}", ", which is German: write German, never English" if lang == "de" else "")
            + ("\nSchreibe alles auf Deutsch." if lang == "de" else ""))
    per_step: dict[int, list[str]] = {}
    tools: list[str] = []
    prepare: list[str] = []
    failed: dict[int, str] = {}
    model = ai.model
    for numbers in asked:
        wrong: dict[int, str] = {}
        for attempt in range(RETRIES + 1):
            ask_for = sorted(wrong) or numbers
            try:
                reply = _ask(ai, recipe, ask_for, task, wrong or None)
            except AiBadReply:
                if not attempt:
                    raise
                break  # the steps that were right stay
            model = reply.model
            if not attempt:
                tools += reply.data["tools"]
                prepare += reply.data["prepare"]
            got = {row["number"]: row["actions"] for row in reply.data["steps"]}
            wrong = {}
            for n in ask_for:
                text = steps[n - 1].get("text") or ""
                actions = _finished(text, got.get(n) or [], lang)
                problems = step_problems(text, ingredients, actions, lang=lang)
                if problems:
                    wrong[n] = "; ".join(problems[:4])
                    if "approximate amount" in wrong[n]:
                        wrong[n] += ". Write \"about\" wherever the step does"
                else:
                    per_step[n] = actions
            for n in numbers:
                if n in per_step and (action := said_elsewhere(n, steps, per_step)):
                    wrong[n] = f"\"{action[:80]}\" is not in this step, only in another one"
                    del per_step[n]
            if not wrong:
                break
        failed.update(wrong)
    for n, why in failed.items():
        log.info("Step %d of %r keeps its own words: %s", n, recipe.get("name"), why)
        per_step[n] = own_words(steps[n - 1].get("text") or "", ingredients, lang)[0]
    return _with_commas(per_step), tools, prepare, model, failed


def _adhd_actions(ai: AiClient, recipe: dict, asked: list[list[int]]) -> tuple[dict, list, list, str, dict[int, str]]:
    """As ``step_actions``, for ADHD Friendly: code cuts the steps and joins small things, the AI only makes each line
    shorter, and a line that lost something is not used. So nothing has to be asked again."""
    steps = recipe.get("recipeInstructions") or []
    ingredients = recipe.get("recipeIngredient") or []
    per_step: dict[int, list[str]] = {}
    tools: list[str] = []
    prepare: list[str] = []
    whole: dict[int, str] = {}
    model = ai.model
    for numbers in asked:
        own = {n: own_words(steps[n - 1].get("text") or "", ingredients, "en", True) for n in numbers}
        lines = {n: [x for x in (easy_words.parted(a)[1] for a in own[n][0]) if x] for n in numbers}
        reply = _ask(ai, recipe, numbers, ADHD_TASK, lines=lines)
        model = reply.model
        tools += reply.data["tools"]
        prepare += reply.data["prepare"]
        got = {row["number"]: row["actions"] for row in reply.data["steps"]}
        for n in numbers:
            actions, passed = own[n]
            if passed:
                actions = _shorter(steps[n - 1].get("text") or "", ingredients, actions, got.get(n) or [])
            else:
                whole[n] = "the shorter wording did not pass the checks"
            per_step[n] = actions
    return _with_commas(per_step), tools, prepare, model, whole


def make(ai: AiClient, recipe: dict, style: str = "standard") -> dict:
    """{"items", "warnings", "newWords", "model", "ownWords"}. Raises SuggestionRejected when none of the AI's steps
    passed and code could not cut them either, AiBadReply, AiUnavailable."""
    recipe = _plain_recipe(recipe)
    steps = recipe.get("recipeInstructions") or []
    ingredients = recipe.get("recipeIngredient") or []
    lang = language(recipe)
    per_step, tools, prepare, model, failed = step_actions(ai, recipe, parts(steps), style)
    if len(failed) == len(per_step) and all(len(a) == 1 for a in per_step.values()):
        problems = [f"step {n}: {why}" for n, why in sorted(failed.items())]
        raise SuggestionRejected(f"The AI's version of {recipe.get('name')!r} failed the checks: "
                                 + "; ".join(problems), problems)
    items = assemble(recipe, per_step, tools, prepare, style)
    warnings, new_words = _check_whole(steps, ingredients, items, lang)
    order = [f"Step {n}: {w}" for n, actions in sorted(per_step.items())
             for w in order_warnings(steps[n - 1].get("text") or "", ingredients, actions)]
    return {"items": items, "model": model, "language": lang, "warnings": warnings + order, "newWords": new_words,
            "orderWarnings": order, "ownWords": sorted(failed)}


def _lost_details(steps: list[dict], ingredients: list[dict], items: list[dict]) -> list[str]:
    """"The beaten eggs" that are just "the eggs" now. Only a warning: a copy is always read before it is made, and the recipe itself stays."""
    lost = details.lost([_more_last(s.get("text") or "") for s in steps], [i["text"] for i in items], [[i["from"] - 1] if i["from"] else [] for i in items],
                        checks.ingredient_names(ingredients) or checks._food_guesses(ingredients), checks.ingredient_lines(ingredients))
    return [f"The recipe says “{x.removeprefix('detail lost: ')}”, and this version does not" if x.startswith("detail lost: ")
            else f"In this version {x.partition(': ')[2].removesuffix(' now')}, and in the recipe it is not" if x.startswith("optional wording moved: ")
            else f"The recipe says {x.partition(': ')[2].replace(' became ', ', and this version says ')}" for x in lost]


def _check_whole(steps: list[dict], ingredients: list[dict], items: list[dict], lang: str) -> tuple[list, list]:
    """The checks over the whole recipe: (warnings, words that are new)."""
    reply = {"steps": [{"text": i["text"], "from": [i["from"]]} for i in items if i["from"]], "additions": []}
    whole = checks.check_suggestion([{"text": _more_last(s.get("text") or "")} for s in steps], ingredients, reply,
                                    level="thorough")
    ours = TEXTS.get(lang, TEXTS["en"])
    marker = set(_words(f"{ours['same']} {ours['preheat']} meanwhile"))  # the code's own words are not news
    return whole.warnings + (_lost_details(steps, ingredients, items) if lang == "en" else []), [w for w in whole.new_words if w not in marker]


# --- Companion's own changes while a version waits --------------------------------------------------------

REMAKING = "Is being made again: Companion changed the recipe"
NOT_REMADE = "Companion changed the recipe, and the AI could not make this again. Use Suggest again, or reject it."


def _old_steps(recipe: dict) -> list[dict]:
    return [{"title": s.get("title") or "", "summary": s.get("summary") or "", "text": s.get("text") or ""}
            for s in recipe.get("recipeInstructions") or []]


def _only_foods(before: dict, after: dict) -> bool:
    """The only difference in the ingredients: a line got its food, or lost it again, and its amount is as it was (``food_words``)."""
    old, new = (r.get("recipeIngredient") or [] for r in (before, after))
    def same(a: dict, b: dict, *keys: str) -> bool:
        return all((a.get(k) or 0) == (b.get(k) or 0) for k in keys)
    return len(old) == len(new) and all(
        same(a, b, "referenceId", "quantity", "title") and same(a.get("unit") or {}, b.get("unit") or {}, "id")
        and (same(a.get("food") or {}, b.get("food") or {}, "id") and same(a, b, "note") or bool(a.get("food")) != bool(b.get("food"))) for a, b in zip(old, new))


def followed(saved: dict, before: dict, after: dict) -> dict | None:
    """``saved`` after Companion itself changed the recipe from ``before`` to ``after``: it follows when nothing
    it was made from says something else, else it is marked to be made again. None: a person had changed the
    recipe already, so it stays as it is."""
    if not same_basis(saved.get("basis"), basis(before)) or basis(after) == basis(before):
        return None
    from . import easy_sync  # here: it imports this module
    texts = [[s.get("text") or "" for s in r.get("recipeInstructions") or []] for r in (before, after)]
    lines = [{"lines": easy_sync.snap(r)["lines"], "steps": []} for r in (before, after)]
    new = {**saved, "basis": basis(after), "basedOnUpdatedAt": after["updatedAt"], "oldSteps": _old_steps(after),
           "name": after.get("name") or saved.get("name"), "slug": after.get("slug") or saved.get("slug")}
    if texts[0] != texts[1] or easy_sync.differences(lines[0], lines[1]) and not _only_foods(before, after):
        return {**new, "remake": True}
    if saved.get("remake") or saved.get("remakeFailed"):
        return new
    plain = _plain_recipe(after)
    try:
        warnings, words = _check_whole(plain.get("recipeInstructions") or [], after.get("recipeIngredient") or [],
                                       saved["items"], saved.get("language") or language(plain))
    except SuggestionRejected:
        return {**new, "remake": True}
    return {**new, "warnings": warnings + (saved.get("orderWarnings") or []), "newWords": words}


def follow_own_write(data_dir: Path, before: dict, after: dict) -> None:
    """Called after each of Companion's writes. Never a reason for the write to fail."""
    try:
        easy_notes.own_write(data_dir, before, after)
        if not (data_dir / "easy-suggestions").is_dir():
            return
        store = EasyStore(data_dir)
        saved = store.get(before["id"])
        new = followed(saved, before, after) if saved else None
        if new:
            store.save(new)
        store.note_write(before, after)
    except Exception:
        log.exception("Could not note Companion's own change for a waiting easy version")


# --- suggestions and pairs on disk ----------------------------------------------------------------------


LATE = timedelta(minutes=4)  # a duplicate that was not answered may still appear for this long; waiting for that answer can take 2 of them
FORGET_MAKING = timedelta(days=7)  # after this the note about an unfinished copy stops counting


def _stamp(value: object) -> datetime | None:
    try:
        found = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    return found if found.tzinfo else found.replace(tzinfo=timezone.utc)


def _newer(recipe: dict, after: str) -> bool:
    """Made after ``after``, both by Mealie's own clock ("" = there was no recipe yet)."""
    made, since = _stamp(recipe.get("createdAt")), _stamp(after)
    return made is not None and (since is None or made > since)


class PairsUnreadable(OSError):
    """easy-pairs.json or easy-making.json is there and can't be read. That never means "no copies": a copy could be made twice, or
    taken for a normal recipe. What needs them waits."""

    def __str__(self) -> str:
        return str(self.strerror)


def _read_list(path: Path, fits: Callable[[dict], None]) -> dict:
    try:
        return read_checked(path, fits, strict=True) or {}
    except OSError as exc:
        raise PairsUnreadable(exc.errno, f"Companion can't read {path.name} in its data folder ({exc.strerror or type(exc).__name__}), so it "
                              "does not know which recipes have an easy copy", str(path)) from exc


class EasyStore:
    def __init__(self, data_dir: Path, now: Callable[[], datetime] = utc_now):
        self.data_dir = Path(data_dir)
        self.now = now
        self.root = self.data_dir / "easy-suggestions"
        self.pairs_file = self.data_dir / "easy-pairs.json"
        self.making_file = self.data_dir / "easy-making.json"  # duplicates that were asked for and not yet written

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

    def _busy(self, recipe_id: str) -> Path:
        return self.root / "busy" / self.path(recipe_id).name

    def note_write(self, before: dict, after: dict) -> None:
        """A write while the AI is making a version of this recipe: kept for when its answer is saved."""
        p = self._busy(before["id"])
        if p.exists():
            writes = (read_checked(p, aside=False) or {}).get("writes") or []
            write_json(p, {"writes": writes[-9:] + [[before, after]]})  # (a killed process can leave the file behind)

    def was_rejected(self, recipe_id: str, made_from: dict) -> bool:
        """A person said no to a version of exactly this recipe, or removed the copy."""
        folder = self.root / "log"
        if not folder.is_dir():
            return False
        return any(same_basis((read_checked(p, aside=False) or {}).get("basis"), made_from)
                   for kind in ("rejected", "removed") for p in folder.glob(f"*-{recipe_id}-{kind}.json"))

    def was_removed(self, recipe_id: str) -> bool:
        """Its copy was undone."""
        return any((self.root / "log").glob(f"*-{self.path(recipe_id).stem}-removed.json"))

    def turned_down(self) -> set[str]:
        """The ids that "older recipes" skips: rejected, removed, not in English, or the AI's version did not pass."""
        folder = self.root / "log"
        if not folder.is_dir():
            return set()
        found = (re.match(r"^[^-]+-(.+)-(rejected|removed|failed|bad-reply|language)\.json$", p.name)
                 for p in folder.glob("*.json"))
        return {m.group(1) for m in found if m}

    def pairs(self) -> dict[str, dict]:
        def fits(data: dict) -> None:
            if not all(isinstance(x["copyId"], str) for x in data.values()):
                raise ValueError("not a list of copies")
        # (strict: a list that can't be read must not be written over; the marker in a copy holds anyway)
        return _read_list(self.pairs_file, fits)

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

    def making(self) -> dict[str, dict]:
        """The copies that were asked for and not yet written, at most FORGET_MAKING ago."""
        notes = self._making_notes()
        if all(not self._too_old(x) for x in notes.values()):
            return notes
        with file_lock(self.data_dir / "easy-pairs.lock", timeout=10):
            notes = self._making_notes()
            for rid in [r for r, x in notes.items() if self._too_old(x)]:
                log.info("The unfinished copy %r is more than %d days old, so it no longer counts as one",
                         notes.pop(rid)["name"], FORGET_MAKING.days)
            write_json(self.making_file, notes)
        return notes

    def _too_old(self, note: dict) -> bool:
        return self.now() - datetime.fromisoformat(note["at"]) > FORGET_MAKING

    def _making_notes(self) -> dict[str, dict]:
        def fits(data: dict) -> None:
            if not all(isinstance(x["name"], str) and datetime.fromisoformat(x["at"]).tzinfo
                       and isinstance(x["after"], str) for x in data.values()):
                raise ValueError("not a list of copies being made")
        return _read_list(self.making_file, fits)

    def set_making(self, recipe_id: str, what: dict | None) -> None:
        with file_lock(self.data_dir / "easy-pairs.lock", timeout=10):
            making = self._making_notes()
            if what is None and making.pop(recipe_id, None) is None:
                return
            if what is not None:
                making[recipe_id] = what
            write_json(self.making_file, making)

    def is_unfinished_copy(self, recipe: dict) -> bool:
        """It has the name of a copy that was asked for, and was made after that."""
        return any(x["name"] == recipe.get("name") and rid != recipe.get("id") and _newer(recipe, x["after"])
                   for rid, x in self.making().items())

    def is_copy(self, recipe: dict) -> bool:
        """Companion leaves its own copies alone: by the marker in the recipe, and by the list of pairs, which also
        holds between Mealie making the copy and Companion writing it."""
        return (MARKERS[FEATURE] in (recipe.get("extras") or {}) or recipe.get("id") in self.copy_ids()
                or self.is_unfinished_copy(recipe))

    def removed_copy(self, copy_id: str, now: datetime) -> None:
        """The copy was deleted by Undo: forget the pair, and don't make one again for the same recipe."""
        for rid, pair in self.pairs().items():
            if pair.get("copyId") == copy_id:
                self.log({"recipeId": rid, "basis": pair.get("basis")}, "removed", now)
                self.set_pair(rid, None)
                from .easy_sync import SyncStore  # here: it imports this module
                SyncStore(self.data_dir).remove(rid)


# --- the actions ------------------------------------------------------------------------------------------


def suggest(ai: AiClient, store: EasyStore, recipe: dict, *, style: str = "standard", notes: tuple[str, ...] = (),
            now: Callable[[], datetime] = utc_now) -> dict:
    """Ask the AI, check, save. Raises NothingToEase, SuggestionRejected, AiBadReply or AiUnavailable."""
    name = recipe.get("name") or recipe.get("slug")
    steps = recipe.get("recipeInstructions") or []
    if not any(has_step(plain_step(s.get("text") or "")[0]) for s in steps):
        raise NothingToEase(f"{name!r} has no steps")
    if len(steps) > MAX_STEPS:  # remembered, so that "older recipes" moves on
        store.log({"recipeId": recipe["id"], "problems": ["too long"]}, "failed", now())
        raise NothingToEase(f"{name!r} has more than {MAX_STEPS} steps")
    if store.is_copy(recipe):
        raise NothingToEase(f"{name!r} is itself an Easy to follow copy")
    if language(_plain_recipe(recipe)) != "en":  # remembered too
        store.log({"recipeId": recipe["id"], "problems": [ONLY_ENGLISH]}, "language", now())
        raise NotEnglish(f"{name!r}: {ONLY_ENGLISH}")
    base = {"recipeId": recipe["id"], "slug": recipe["slug"], "name": name, "basedOnUpdatedAt": recipe["updatedAt"],
            "basis": basis(recipe)}
    busy = store._busy(recipe["id"])
    write_json(busy, {"writes": []})
    try:
        made = make(ai, recipe, style)
    except AiBadReply as exc:
        store.log({**base, "problems": [str(exc)]}, "bad-reply", now())
        raise
    except SuggestionRejected as exc:
        store.log({**base, "problems": exc.problems}, "failed", now())
        raise
    finally:
        writes = (read_checked(busy, aside=False) or {}).get("writes") or []
        busy.unlink(missing_ok=True)
    easy_notes.add(made["items"], _plain_recipe(recipe), notes, easy_notes.known_times(store.data_dir, recipe))
    pair = store.pair(recipe["id"])
    data = {**base, "createdAt": now().isoformat(), "style": style,
            "replaces": bool(pair) and not pair.get("unfinished"),
            "oldSteps": [{"title": s.get("title") or "", "summary": s.get("summary") or "", "text": s.get("text") or ""}
                         for s in steps], **made}
    if (line := easy_notes.ours(data["items"][0].get("note"))) and line[0]:
        data["totalTime"] = recipe.get("totalTime") or ""  # what the line was made from: ``apply``
    for before, after in writes:  # Companion changed the recipe while the AI was answering
        data = followed(data, before, after) or data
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
    if saved.get("remake") or saved.get("remakeFailed"):
        raise CleanupRefused(REMAKING if saved.get("remake") else NOT_REMADE)
    if not same_basis(basis(recipe), saved["basis"]):
        raise Outdated(f"{name!r} was changed after this version was made; run easy suggest again "
                       "(easy reject removes the old one)")
    if "totalTime" in saved and saved["totalTime"] != (recipe.get("totalTime") or ""):
        raise Outdated(f"The total time of {name!r} was changed after this version was made; run easy suggest again "
                       "(easy reject removes the old one)")
    refuse_left_alone(client, recipe)
    there = _existing_copy(client, store, recipe["id"])
    half = None  # a copy that was made and never (surely) got its steps
    if there and (store.pair(recipe["id"]) or {}).get("unfinished"):
        _refuse_edited(store.pair(recipe["id"]), recipe, saved, there)
        half, there = there, None
    if there and not replace:
        raise NeedsReplace(f"there is a copy of {name!r} already; to replace its steps, say so (easy apply --replace)")
    new_name = (there or half)["name"] if there or half else copy_name(recipe, suffix)
    if dry_run:
        return Applied(new_name, len(saved["items"]), replaced=bool(there), dry_run=True)
    tags = [find_or_create_tag(client, n) for n in (tag, ai_tag) if n]  # first: a failure here leaves no copy
    if there or half:
        refuse_left_alone(client, there or half)
        target = there or half
    else:
        began = store.making().get(recipe["id"])
        target = _unfinished(client, store, recipe, began, now) if began else None
        if target:
            new_name = target["name"]
        else:
            store.set_making(recipe["id"], {"name": new_name, "at": now().isoformat(),
                                            "after": client.newest_created_at() or ""})
            try:
                target = client.duplicate_recipe(recipe["slug"], new_name)
            except HttpError as exc:
                if exc.status is not None and 400 <= exc.status < 500:
                    store.set_making(recipe["id"], None)  # Mealie said no: nothing was made
                raise
    pair = {"copyId": target["id"], "copySlug": target["slug"], "at": now().isoformat(),
            "names": [name, target.get("name") or new_name], "basis": saved["basis"],
            "basedOn": {"original": recipe["updatedAt"], "copy": target["updatedAt"]}}
    if not there:
        pair["unfinished"] = True
        store.set_pair(recipe["id"], pair)  # at once, so that nothing else of Companion works on the copy
        store.set_making(recipe["id"], None)
    try:
        # Edited while Mealie made the copy: it would hold the new ingredients with the old steps.
        if not there and not half and not same_basis(basis(client.get_recipe(recipe["id"])), saved["basis"]):
            raise Outdated(f"{name!r} was changed just now, so no copy was made; run easy suggest again")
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
        failed = _take_away(client, snapshots, store, recipe["id"], target, exc, now)
        if isinstance(exc, Outdated) and not store.pair(recipe["id"]):
            raise
        raise failed from exc
    pair.pop("unfinished", None)
    pair["basedOn"]["copy"] = result.recipe["updatedAt"]
    from . import easy_sync  # here: it imports this module
    pair["sync"] = easy_sync.first_baseline(recipe, result.recipe, saved["items"])
    pair["checked"] = [recipe["updatedAt"], result.recipe["updatedAt"]]
    store.set_pair(recipe["id"], pair)
    easy_sync.SyncStore(store.data_dir).remove(recipe["id"])
    store.log(saved, "applied", now())
    store.remove(recipe["id"])
    done = Applied(result.recipe.get("name") or new_name, len(saved["items"]), result.recipe["slug"], bool(there))
    if there and fingerprint(recipe)["ingredients"] != fingerprint(there)["ingredients"]:
        done.notes.append("The copy's ingredient list is not the same as the original's. Only the steps were replaced.")
    if cookbook and tag and tags:
        done.notes += ensure_cookbook(client, cookbook, tags[0]["id"])
    log.info("Easy to follow copy of %r %s", name, "got new steps" if there else "made")
    return done


def _refuse_edited(pair: dict, recipe: dict, saved: dict, there: dict) -> None:
    """An unfinished copy is only written to while it is just as Mealie, or our own write, left it."""
    if there["updatedAt"] == pair["basedOn"]["copy"]:
        return
    ours = [s["text"] for s in build_steps(recipe, saved["items"], there)]
    if ((there.get("extras") or {}).get(MARKERS[FEATURE]) == recipe["id"]
            and [s.get("text") for s in there.get("recipeInstructions") or []] == ours):
        return
    raise CopyUnfinished(f"An unfinished copy called {there.get('name')!r} is in Mealie and was changed since. "
                         "Look at it, delete it there if you don't want it, then approve again.")


def _unfinished(client: MealieClient, store: EasyStore, recipe: dict, began: dict,
                now: Callable[[], datetime]) -> dict | None:
    """The copy that an earlier try asked for and never wrote to: the one to finish, or None to make it now."""
    name = began["name"]
    wanted = [r.get("slug") for r in client.search_recipes(name) if r.get("name") == name] + [slugify(name)]
    for slug in dict.fromkeys(s for s in wanted if s):
        try:
            found = client.get_recipe(slug)
        except HttpError as exc:
            if exc.kind != NOT_FOUND:
                raise
            continue
        if (found.get("name") != name or found["id"] == recipe["id"] or found["id"] in store.copy_ids()
                or not _newer(found, began["after"])):
            continue
        same = (MARKERS[FEATURE] not in (found.get("extras") or {})
                and [s.get("text") for s in found.get("recipeInstructions") or []]
                == [s.get("text") for s in recipe.get("recipeInstructions") or []]
                and [_line_key(i) for i in found.get("recipeIngredient") or []]
                == [_line_key(i) for i in recipe.get("recipeIngredient") or []])
        if same:
            return found
        raise CopyUnfinished(f"A recipe called {name!r} is in Mealie from a try that did not finish, and it is not "
                             "just as Mealie made it. Look at it, delete or rename it there, then approve again.")
    if now() - datetime.fromisoformat(began["at"]) < LATE:
        raise CopyUnfinished("Mealie did not answer when the copy was asked for, and it may still appear. "
                             "Approve again in a few minutes.")
    return None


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


LANGUAGE_NOTE = "This recipe is not in English. Easy to follow is only for recipes in English for now: read it with care."


def own_words_note(numbers: list[int]) -> str:
    """Which old steps the AI could not do, for the card."""
    if not numbers:
        return ""
    one = len(numbers) == 1
    return (f"Step{'' if one else 's'} {easy_words.listed([str(n) for n in numbers])} under Now "
            f"{'keeps its' if one else 'keep their'} own wording: the easier one did not pass the checks.")


def kept_extras(old_steps: list[dict]) -> str:
    """"The pictures of step 3 stay.", for the card: the AI never sees them, so the new steps don't show them."""
    pictures, links = [], []
    for n, step in enumerate(old_steps or [], 1):
        for extra in plain_step(step.get("text") or "")[1]:
            found = pictures if extra.startswith(("![", "<img")) else links
            if n not in found:
                found.append(n)
    out = []
    for word, steps in (("pictures", pictures), ("links", links)):
        if steps:
            said = [str(n) for n in steps]
            many = f"steps {', '.join(said[:-1])} and {said[-1]}" if len(said) > 1 else f"step {said[0]}"
            out.append(f"The {word} of {many} stay.")
    return " ".join(out)


def card(saved: dict) -> dict:
    """What the page, the commands and programs show."""
    return {"note": "" if saved.get("language", "en") == "en" else LANGUAGE_NOTE,
            "old": saved.get("oldSteps") or [], "kept": kept_extras(saved.get("oldSteps")),
            "new": [{"title": i.get("title") or "", "text": i["text"], **({"summary": i["note"]} if i.get("note") else {})} for i in saved.get("items") or []],
            "own": own_words_note(saved.get("ownWords") or []),
            "warnings": saved.get("warnings") or [], "words": saved.get("newWords") or [],
            "replaces": bool(saved.get("replaces")),
            "remaking": REMAKING if saved.get("remake") else NOT_REMADE if saved.get("remakeFailed") else ""}


def describe(saved: dict) -> list[str]:
    out = [f"{saved.get('name')}  ({saved.get('slug')})",
           f"Made by {saved.get('model')} at {saved.get('createdAt', '')[:16]}", "", "Now:"]
    if card(saved)["note"]:
        out.insert(2, card(saved)["note"])
    out += [f"  {n}. {s.get('text')}" for n, s in enumerate(saved.get("oldSteps") or [], 1)]
    if card(saved)["remaking"]:
        out[2:2] = [card(saved)["remaking"]]
    out += ["", "Easy to follow:"]
    for n, item in enumerate(saved.get("items") or [], 1):
        if item.get("title"):
            out.append(f"  == {item['title']} ==")
        if item.get("note"):
            out.append(f"  ({item['note']})")
        out.append(f"  {n}. {item['text']}")
    if card(saved)["own"]:
        out += ["", card(saved)["own"]]
    if card(saved)["kept"]:
        out += ["", card(saved)["kept"]]
    if saved.get("warnings"):
        out += ["", "Check:"] + [f"  - {w}" for w in saved["warnings"]]
    if saved.get("newWords"):
        out += ["", "Words that were not in the recipe: " + ", ".join(saved["newWords"])]
    if saved.get("replaces"):
        out += ["", "There is a copy already: apply with --replace to replace its steps."]
    return out
