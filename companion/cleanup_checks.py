"""Mechanical checks for a clean-up suggestion (Phase 5, step 21).

The AI suggests new step texts. Before anyone sees a suggestion, it must pass every check
here; one failure and the whole suggestion is thrown away. The checks are deliberately
strict and dumb: they don't trust the model's own list of what it changed.

- Every number in the new steps already exists in the recipe (steps or ingredients),
  compared by value, so "1/2", "½" and "0.5" are the same. Number words ("ten") count too.
- No temperature and no time from the original steps is lost or changed.
- Every ingredient that the original steps mention is still mentioned.
- No "not", "never", "without" ... is lost or goes to something else: "Do not stir. Add the milk." may not become "Stir. Do not
  add the milk." (``nots``). One that is added is a warning.
- The times and the temperatures of an original step stay in their order, and two amounts do not trade foods.
- "At least", "up to", "minus", "half of the 2 cups" beside an amount stay, and a range keeps both ends.
- No food-safety claim ("safe to eat", "kills bacteria") that the original didn't make.
- No web address that the original didn't have (a sign the model followed recipe text).
- Vague amounts ("a few handfuls", "a pinch", "to taste"), approximate amounts ("about 2
  minutes") and optional wording ("you may need", "if desired") are kept.
- At the level "light", every step stays one step, in its own place: only the wording changes.
- No amount in a step that its original step did not have ("the sugar" may not become "1 cup sugar"): step text does not
  scale when the servings change. An amount that came along from another step is a warning. (Suggestions from before this
  rule, and Easy to follow copies, get a warning for both: ``amounts_stay``.)
- "Room temperature butter", "beaten egg", "sift", "cool completely" and "just begin to turn golden" keep what they say (``details``; also only with ``amounts_stay``).
- Every original step is used; links, titles and durations can be carried over safely:
  a step with a title, links or a duration may not be split over several new steps, and
  two titled (or two timed) steps may not be merged into one.

The model's ``additions`` list is shown to the reader; ``new_words`` lists words that are in
the new text but nowhere in the original, so the reader can spot an unlisted addition.
"""

from __future__ import annotations

import copy
import re
import unicodedata
from collections import Counter
from dataclasses import dataclass, field
from fractions import Fraction
from functools import lru_cache

from . import details, food_weights, nots, step_times
from .easy_words import _VERBS
from .mixed_numbers import unmarked, without_more

MAX_STEPS = 40
MAX_STEP_CHARS = 1500

# The reply the AI must give (used by the clean-up feature with AiClient.ask).
SUGGESTION_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["steps", "additions"],
    "properties": {
        "steps": {
            "type": "array", "minItems": 1, "maxItems": MAX_STEPS,
            "items": {
                "type": "object", "additionalProperties": False, "required": ["text", "from", "uses"],
                "properties": {
                    "text": {"type": "string"},
                    # 1-based numbers of the original steps this new step comes from
                    "from": {"type": "array", "minItems": 1, "items": {"type": "integer", "minimum": 1}},
                    # the numbers of the ingredients that go in at this step: a proposal, see step_links
                    "uses": {"type": "array", "items": {"type": "integer", "minimum": 1}},
                },
            },
        },
        "additions": {"type": "array", "items": {"type": "string"}},
    },
}

# What is accepted: without "uses", or with nonsense in it, the steps are still good.
ACCEPTED_SCHEMA = copy.deepcopy(SUGGESTION_SCHEMA)
ACCEPTED_SCHEMA["properties"]["steps"]["items"].update(required=["text", "from"])
ACCEPTED_SCHEMA["properties"]["steps"]["items"]["properties"]["uses"] = {}

NUMBER_WORDS = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8,
                "nine": 9, "ten": 10, "eleven": 11, "twelve": 12, "fifteen": 15, "twenty": 20, "thirty": 30,
                "forty": 40, "forty-five": 45, "sixty": 60, "a dozen": 12}
_VULGAR = {"¼": "1/4", "½": "1/2", "¾": "3/4", "⅓": "1/3", "⅔": "2/3", "⅛": "1/8", "⅜": "3/8", "⅝": "5/8",
           "⅞": "7/8", "⅕": "1/5", "⅙": "1/6"}
_NUM = r"\d+(?:[.,]\d+)?(?:\s*/\s*\d+)?"
# (whole words only: "Tent" is not "ten t", ten teaspoons)
_NUMWORD = "(?:" + "|".join(sorted((re.escape(w) for w in NUMBER_WORDS), key=len, reverse=True)) + ")(?![a-z])"
_AMOUNT = rf"(?:{_NUM}|{_NUMWORD})"
# Also "1 1/2": a time of that is not half an hour.
_RANGE = rf"(?:{_NUM}\s+\d+\s*/\s*\d+|{_AMOUNT})(?:\s*(?:-|–|—|to|or)\s*(?:{_NUM}\s+\d+\s*/\s*\d+|{_AMOUNT}))?"

TIME_UNITS = {"second": "s", "seconds": "s", "sec": "s", "secs": "s", "s": "s",
              "minute": "min", "minutes": "min", "min": "min", "mins": "min",
              "hour": "h", "hours": "h", "hr": "h", "hrs": "h", "h": "h",
              "day": "d", "days": "d", "overnight": "night"}
_TIME_RE = re.compile(rf"\b({_RANGE})\s*({'|'.join(sorted(TIME_UNITS, key=len, reverse=True))})\b", re.I)
_TEMP_STRICT = re.compile(rf"\b({_RANGE})\s*(?:(°|º)\s*([fc])?|degrees?\s*([fc]|fahrenheit|celsius)?|([fc]))\b",
                          re.I)
# Digits may touch letters ("375F", "9x13", "8x8-inch"): those numbers count too.
_NUMBER_RE = re.compile(rf"(?<![\d.,/])({_NUM}(?:\s+\d+\s*/\s*\d+)?)(?![\d])|\b({_NUMWORD})\b", re.I)
MEASURE_UNITS = {
    "cup": "cup", "cups": "cup", "c": "cup",
    "tablespoon": "tbsp", "tablespoons": "tbsp", "tbsp": "tbsp", "tbsps": "tbsp", "tbs": "tbsp", "tbl": "tbsp", "T": "tbsp",
    "teaspoon": "tsp", "teaspoons": "tsp", "tsp": "tsp", "tsps": "tsp", "t": "tsp",
    "gram": "g", "grams": "g", "g": "g", "kilogram": "kg", "kilograms": "kg", "kg": "kg",
    "milliliter": "ml", "milliliters": "ml", "millilitre": "ml", "millilitres": "ml", "ml": "ml",
    "liter": "l", "liters": "l", "litre": "l", "litres": "l", "l": "l",
    "ounce": "oz", "ounces": "oz", "oz": "oz", "fluid ounce": "floz", "fluid ounces": "floz", "fl oz": "floz",
    "pound": "lb", "pounds": "lb", "lb": "lb", "lbs": "lb",
    "pint": "pint", "pints": "pint", "quart": "quart", "quarts": "quart", "gallon": "gallon", "gallons": "gallon",
    "pinch": "pinch", "pinches": "pinch", "dash": "dash", "dashes": "dash",
    "stick": "stick", "sticks": "stick", "clove": "clove", "cloves": "clove", "can": "can", "cans": "can",
    "inch": "inch", "inches": "inch", "cm": "cm",
}
_UNIT_WORDS = "|".join(sorted((re.escape(u) for u in MEASURE_UNITS), key=len, reverse=True))
_QTY_RE = re.compile(rf"(?<![\w.])({_NUM}(?:\s+\d+\s*/\s*\d+)?|{_NUMWORD})\s*({_UNIT_WORDS})\b\.?", re.I)
# An amount with a unit as written in one step, ranges included ("4-5 cups", "1 1/2 cups").
_MIXED = rf"(?:{_NUM}(?:\s+\d+\s*/\s*\d+)?|{_NUMWORD})"
_STEP_QTY_RE = re.compile(rf"(?<![\w.])({_MIXED}(?:\s*(?:-|–|—|to|or)\s*{_MIXED})?)\s*({_UNIT_WORDS})\b", re.I)
_SAFETY_RE = re.compile(r"\b(safe(?:ly)?\s+to\s+eat|food[- ]safe|(?:kill|kills|killing|destroy|destroys)\s+"
                        r"(?:\w+\s+){0,3}(?:bacteria|germs|pathogens|salmonella|e\.?\s?coli)|"
                        r"sanitiz\w*|pasteuri[sz]\w*|safe\s+for\s+(?:consumption|eating)|"
                        r"(?:makes?|making)\s+(?:it|them|the\s+\w+)\s+safe)\b", re.I)
# Vague amounts: each one the original steps use must still be there.
VAGUE = {"handful": r"handfuls?", "a few": r"\ba few\b|\bfew\b", "pinch": r"pinch(?:es)?", "dash": r"dash(?:es)?",
         "splash": r"splash(?:es)?", "to taste": r"to taste", "drizzle": r"drizzl\w*", "sprinkle": r"sprinkl\w*"}
# "about 2 minutes": the new text must keep at least as many approximate amounts.
_APPROX_RE = re.compile(rf"\b(?:about|approximately|approx\.?|roughly|around|~)\s*{_AMOUNT}", re.I)
# Optional wording: the new text must keep at least as many.
_OPTIONAL_RE = re.compile(r"\b(?:may|might|optional(?:ly)?|if (?:desired|you (?:like|wish|want|prefer))|"
                          r"have the option|to your liking|if needed|as needed)\b", re.I)
# "Do not stir": the new text must keep at least as many.
_NOT_RE = re.compile(r"\b(?:not|cannot|never|without|avoid(?:ing)?|nor|neither|no|rather than|instead of|\w+n't)\b", re.I)
_URL_RE = re.compile(r"(https?://|www\.)\S+", re.I)
_WORD_RE = re.compile(r"[^\W\d_]+(?:'[^\W\d_]+)?")  # umlauts and accents are letters too


@dataclass
class CheckResult:
    problems: list[str] = field(default_factory=list)
    steps: list[dict] = field(default_factory=list)  # new recipeInstructions, ready to send
    additions: list[str] = field(default_factory=list)
    new_words: list[str] = field(default_factory=list)
    # Not a failure: things the reader should look at before approving.
    warnings: list[str] = field(default_factory=list)
    unchanged: bool = False  # the AI gave back the same steps
    # New step (from 1) -> the amounts it may not have. Each one is in ``problems`` too.
    added_amounts: dict[int, list[str]] = field(default_factory=dict)

    @property
    def ok(self) -> bool:
        return not self.problems


def _clean(text: str) -> str:
    text = re.sub(r"(\d)(?=[¼-¾⅐-⅞])", r"\1 ", text or "")  # "1½" must not become "11/2"
    text = unicodedata.normalize("NFKC", text)
    for k, v in _VULGAR.items():
        text = text.replace(k, f" {v}")
    text = re.sub(r"(\d)\s*[⁄∕]\s*(\d)", r"\1/\2", text)  # fraction slash, division slash
    return text.replace(" ", " ")


def _value(token: str) -> Fraction | None:
    token = token.strip().lower()
    if token in NUMBER_WORDS:
        return Fraction(NUMBER_WORDS[token])
    total = Fraction(0)
    try:
        for part in token.split():
            if "/" in part or re.match(r"^\d+\s*/", part):
                a, b = part.replace(" ", "").split("/")
                total += Fraction(int(a), int(b))
            else:
                total += Fraction(part.replace(",", "."))
    except (ValueError, ZeroDivisionError):
        return None
    return total


_AN_HOUR = "hours?|hrs?|minutes?|mins?"
_ANY_UNIT = rf"(?:{_UNIT_WORDS}|{'|'.join(sorted(TIME_UNITS, key=len, reverse=True))})"
_A_FRACTION = r"(?:\d+/\d+(?![\d/])|(?:an?|one)[\s-]+(?:half|quarter|third)\b|half(?=\s+(?:an?\s+)?" + _ANY_UNIT + r"\b))"
_AND = r"\s*(?:\band\b|&|\+|\bplus\b)\s*"
# with typing errors too: "1and 1/2", "1 adn a 1/2"
_AND_A_PART = re.compile(rf"(?<![\w.,/])(\d+|{_NUMWORD})(?:{_AND}|\s*,?\s*(?<![a-z])[and]{{1,4}}\s+)(?:an?\s+(?=\d|(?:scant|generous|heap\w+)\s))?(?:(?:scant|generous|heap(?:ed|ing))\s+)?({_A_FRACTION})(?:\s+an?(?=\s+{_ANY_UNIT}\b))?", re.I)  # "2 and 1/2", not "1 egg and 1/2"
_JOINED_PART = re.compile(r"(?<![\d.,/])(\d+)\s*[-‐–—]\s*(\d+/\d+)(?![\d/])")  # "1-1/2"
# "1 hour and a half", "a cup and a half"; not "1 cup and 1/2 teaspoon".
_UNIT_AND_A_PART = re.compile(rf"(?<![\w.,/])(\d+|{_NUMWORD}|an?)\s*-?\s*({_ANY_UNIT}){_AND}({_A_FRACTION})(?!\s*-?\s*(?:an?\s+|of\s+an?\s+)?{_ANY_UNIT}\b)", re.I)
_PART_OF_AN_HOUR = re.compile(rf"\b(?:(half)(?:\s+an?|\s*-)?|(?:an?\s+)(half|quarter)(?:\s+of)?(?:\s+an?|\s*-)?|(quarter)(?:\s+of)?\s+an?|(\d+/\d+)\s+(?:of\s+)?an?)\s*(?=(?:{_AN_HOUR})\b)", re.I)
_ONE_HOUR = re.compile(rf"\ban?\s+(?=(?:{_AN_HOUR})\b)", re.I)
_HOURS_MINUTES = re.compile(r"(?<![\w.,/])(\d+)\s*(?:h|hrs?|hours?)\.?\s*(?:(?:and|&|,)\s*)?(\d+)\s*m\b|(?<![\w.,/])(\d+)\s*h(\d+)\b", re.I)  # "1h 30m", "1h30"
_ONLY_M = re.compile(r"(?<=\d)\s*m\b(?!\.)")
_UNIT_TWICE = re.compile(rf"(?<![\w.,/])((?:\d+\s+)?\d+(?:[./]\d+)?)\s*({_ANY_UNIT})\s*(?:-|–|—|\b(?:up\s+)?to\b)\s*((?:\d+\s+)?\d+(?:[./]\d+)?)\s*({_ANY_UNIT})\b", re.I)  # "1/2 cup to 1 cup"
_DEGREES_TWICE = re.compile(r"(?<![\w.,/-])(\d+)(\s*(?:°|degrees)\s*([fc])\b)\s*(?:-|–|—|\bto\b)\s*(\d+)(\s*(?:°|degrees)\s*([fc])\b)", re.I)
_A_SIDE = re.compile(rf"\b({_ANY_UNIT})\s+an?\s+(?=(?:side|pound|lb|ounce|kilo|kilogram|kg|person|head|serving|portion|piece|slice|batch|loaf|waffle|pancake|cookie|muffin)\b(?!\s+(?:at\s+a\s+time|of)\b))", re.I)  # "3 minutes a side"
# What is left of "and a half" after that: nobody knows what of.
_UNCLEAR = re.compile(rf"(?:\d|\b{_ANY_UNIT}|\b{_NUMWORD})\s*,?{_AND}(?:an?\s+|one\s+)?(?:half|quarter|third)\b", re.I)


@lru_cache(maxsize=256)  # each check reads the same steps
def _whole(text: str) -> str:
    """The text with each amount and time written in one way: "2 and 1/2", "2-½", "two and a half" are "2 1/2", "an hour and a half" is
    "1 1/2 hour" and "8-inch" is "8 inch". Read in parts, "2 and 1/2 cups" would allow 1/2 cup."""
    def join(whole: str, part: str, as_it_was: str) -> str:
        if "/" not in part:
            part = f"1/{_PARTS[re.split(r'[^a-z]+', part.lower())[-1]]}"
        if whole.lower() == "a dozen" or not 0 < (_value(part) or 0) < 1:
            return as_it_was
        return f"{1 if whole.lower() in ('a', 'an') else _value(whole)} {part}"

    text = re.sub(r"(\d)\s*/\s*(\d)", r"\1/\2", _digits(unmarked(text)))
    text = _JOINED_PART.sub(lambda m: join(m.group(1), m.group(2), m.group(0)), text)
    text = _AND_A_PART.sub(lambda m: join(m.group(1), m.group(2), m.group(0)), text)
    text = _UNIT_AND_A_PART.sub(lambda m: m.group(0) if (n := join(m.group(1), m.group(3), "")) == "" else f"{n} {m.group(2)}", text)
    text = _HOURS_MINUTES.sub(lambda m: f"{m.group(1) or m.group(3)} h {m.group(2) or m.group(4)} min", text)
    text = _ONLY_M.sub(" min", text)
    text = _PART_OF_AN_HOUR.sub(lambda m: f"{m.group(4) or f'1/{_PARTS[(m.group(1) or m.group(2) or m.group(3)).lower()]}'} ", text)
    text = _ONE_HOUR.sub("1 ", text)
    text = _QUARTER.sub("1/4 ", _HALF.sub("1/2 ", text))
    text = re.sub(r"(?<=\d)x(?=\d)", " x ", text)  # "8x8-inch" is "8 x 8 inch"
    text = _HYPHEN_UNIT.sub(r"\1 ", text)
    text = re.sub(r"(?<=\d)\s+up\s+to\s+(?=\d)", " to ", text)
    text = re.sub(r"\bminus\s+(?=\d+\s*(?:°|degrees))", "-", text, flags=re.I)
    text = _UNIT_TWICE.sub(lambda m: f"{m[1]} to {m[3]} {m[4]}" if _a_unit(m[2]) == _a_unit(m[4]) and (_value(m[1]) or 0) < (_value(m[3]) or 0) else m[0], text)
    text = _DEGREES_TWICE.sub(lambda m: f"{m[1]} to {m[4]}{m[5]}" if m[3].lower() == m[6].lower() and int(m[1]) < int(m[4]) else m[0], text)
    return _A_SIDE.sub(r"\1 per ", text)


def _a_unit(word: str) -> str:
    return TIME_UNITS.get(word.lower()) or _unit(word)


def numbers(text: str) -> set[Fraction]:
    text = _whole(text)
    out = set()
    for m in _NUMBER_RE.finditer(text):
        v = _value(m.group(1) or m.group(2))
        if v is not None:
            out.add(v)
    return out


def _unit(word: str) -> str:
    return MEASURE_UNITS.get(word) or MEASURE_UNITS.get(word.lower()) or word.lower()


def quantities(text: str, foods: list[str] = ()) -> set[tuple]:
    """(amount, unit, food) written in text, e.g. "1/2 cup chocolate chips" ->
    (1/2, "cup", "chocolate chips"). food is "" when no known food follows the amount."""
    text = _whole(text)
    names = sorted({f.lower() for f in foods if f}, key=len, reverse=True)
    out = set()
    for m in _QTY_RE.finditer(text):
        v = _value(m.group(1))
        if v is None:
            continue
        rest = text[m.end():m.end() + 60].lower()
        food = _food_after(rest, names)
        out.add((v, _unit(m.group(2)), food))
    return out


def _named(food: str) -> str:
    """The pattern of a food name, also in the plural. No \\b: a name can begin or end with a sign, "half & half (10%)"."""
    return rf"(?<!\w){re.escape(food)}(?:e?s)?(?!\w)"


def _food_after(rest: str, names: list[str]) -> str:
    """The known food closest after an amount, allowing "of", "the" and up to two words
    ("softened", "dark") in between. Closest wins, then the longest name."""
    for skip in range(3):
        for n in names:
            if re.match(rf"\s*(?:of\s+)?(?:the\s+)?(?:[a-z]+\s+){{{skip}}}{_named(n)}", rest):
                return n
    return ""


def ingredient_quantities(ingredients: list[dict]) -> set[tuple]:
    out = set()
    for ing in ingredients or []:
        q, unit = ing.get("quantity"), (ing.get("unit") or {})
        food = ((ing.get("food") or {}).get("name") or "").lower()
        if q not in (None, 0) and unit:
            v = Fraction(q).limit_denominator(64) if isinstance(q, float) else Fraction(q)
            for name in (unit.get("name"), unit.get("pluralName"), unit.get("abbreviation")):
                if name:
                    out.add((v, _unit(name), food))
    return out


def _amount_known(q: tuple, known: set[tuple]) -> bool:
    """A written amount is known if the recipe has it for the same food; an amount with no
    food after it only needs the same amount and unit somewhere in the recipe."""
    v, unit, food = q
    if food:
        return q in known
    return any(k[0] == v and k[1] == unit for k in known)


def _range_key(text: str) -> tuple:
    parts = re.split(r"\s*(?:-|–|—|\bto\b|\bor\b)\s*", text.strip().lower())
    return tuple(_value(p) for p in parts if p)


def times(text: str, more: bool = True) -> set[tuple]:
    """``more``: "5 more minutes" is 5 minutes too."""
    out = set()
    for m in _TIME_RE.finditer(without_more(_whole(text)) if more else _whole(text)):
        out.add((_range_key(m.group(1)), TIME_UNITS[m.group(2).lower()]))
    return out


def temperatures(text: str) -> set[tuple]:
    """Oven/liquid temperatures: a number with a degree sign, 'degrees', or F/C after it."""
    out = set()
    for m in _TEMP_STRICT.finditer(_whole(text)):
        scale = (m.group(3) or m.group(4) or m.group(5) or "").lower()[:1]
        out.add((_degrees_key(m), scale))
    return out


def _degrees_key(m: re.Match) -> tuple:
    """"-18°C" is not "18°C"."""
    values = _range_key(m.group(1))
    if values[0] is not None and re.search(r"(?:(?<![\w°º)])[-–−]|\bminus\s+)$", m.string[max(m.start() - 10, 0):m.start()], re.I):
        return -values[0], *values[1:]
    return values


def _has_temp(found: set[tuple], want: tuple) -> bool:
    """A temperature counts as kept if the same number is there with the same or no scale."""
    value, scale = want
    return any(v == value and (s == scale or not s or not scale) for v, s in found)


FILLER = {"a", "an", "the", "and", "or", "it", "its", "it's", "them", "they", "they're", "then", "to", "into",
          "onto", "of", "in", "on", "at", "for", "with", "until", "is", "are", "be", "use", "using", "well",
          "this", "that", "these", "those", "your", "you", "so", "as", "from", "by", "up", "out", "over"}


def _words(text: str) -> set[str]:
    return set(_WORD_RE.findall(_clean(text).replace("’", "'").lower()))


def _mentions(text: str, name: str) -> bool:
    name = name.strip().lower()
    if not name:
        return True
    return re.search(_named(name).replace(r"\ ", r"\s+"), text, re.I) is not None or (
        name.endswith("s") and re.search(rf"(?<!\w){re.escape(name[:-1])}(?!\w)", text, re.I) is not None)


def _without(text: str, names: list[str]) -> str:
    for name in sorted(names, key=len, reverse=True):
        text = re.sub(_named(name).replace(r"\ ", r"\s+"), " ", text, flags=re.I)
    return text


def ingredient_names(ingredients: list[dict]) -> list[str]:
    out = []
    for ing in ingredients or []:
        name = ((ing.get("food") or {}).get("name") or "").strip()
        if name:
            out.append(name)
    return out


def ingredient_text(ingredients: list[dict]) -> str:
    parts = []
    for ing in map(food_weights.unweighed, ingredients or []):
        q = ing.get("quantity")
        parts += [str(q) if q not in (None, 0) else "", (ing.get("unit") or {}).get("name") or "",
                  (ing.get("food") or {}).get("name") or "", ing.get("note") or "", ing.get("originalText") or "",
                  ing.get("display") or "", ing.get("title") or ""]
    return "\n".join(p for p in parts if p)


def ingredient_lines(ingredients: list[dict]) -> list[str]:
    """All that each line says, for ``details``."""
    return [ingredient_text([ing]).replace("\n", " ") for ing in ingredients or []]


def check_suggestion(original_steps: list[dict], ingredients: list[dict], reply: dict, *,
                     level: str = "normal", amounts_stay: bool = False) -> CheckResult:
    """Check the AI's ``reply`` (shape: SUGGESTION_SCHEMA) against the recipe.

    Returns the problems, and when there are none, the new steps with titles, links and
    durations carried over from the original steps.
    """
    r = CheckResult(additions=[a.strip() for a in reply.get("additions") or [] if a and a.strip()])
    p = r.problems
    new = reply.get("steps") or []
    old_texts = [s.get("text") or "" for s in original_steps]
    old_all = "\n".join(old_texts + [s.get("title") or "" for s in original_steps]
                        + [s.get("summary") or "" for s in original_steps])
    new_texts = [(s.get("text") or "").strip() for s in new]
    new_all = "\n".join(new_texts)
    # What the new words must still say. A title stays with its step, and so does a summary, except the second one of joined steps.
    kept = [next((k for k in _sources(s, len(original_steps)) if (original_steps[k].get("summary") or "").strip()), None) for s in new]
    must = "\n".join(old_texts + [s.get("summary") or "" for k, s in enumerate(original_steps) if k not in kept])
    source_all = old_all + "\n" + ingredient_text(ingredients)

    if not original_steps:
        p.append("the recipe has no steps to clean up")
        return r
    if not new:
        p.append("the suggestion has no steps")
        return r
    if len(new) > MAX_STEPS:
        p.append(f"the suggestion has more than {MAX_STEPS} steps")
    for i, t in enumerate(new_texts, 1):
        if not t:
            p.append(f"new step {i} is empty")
        elif len(t) > MAX_STEP_CHARS:
            p.append(f"new step {i} is longer than {MAX_STEP_CHARS} characters")

    # --- mapping new steps to original ones ---
    n_old = len(original_steps)
    if level == "light" and [s.get("from") for s in new] != [[i] for i in range(1, n_old + 1)]:
        p.append("steps were moved, joined or split, and only the wording may change (CLEANUP_LEVEL=light)")
    used: dict[int, list[int]] = {}
    for i, s in enumerate(new):
        if not s.get("from"):
            p.append(f"new step {i + 1} does not say which original step it is from")
        for src in s.get("from") or []:
            if not isinstance(src, int) or not 1 <= src <= n_old:
                p.append(f"new step {i + 1} names original step {src}, which does not exist")
                continue
            used.setdefault(src - 1, []).append(i)
    for j in range(n_old):
        if j not in used:
            p.append(f"original step {j + 1} is not used by any new step")
    for j, targets in used.items():
        step = original_steps[j]
        if len(set(targets)) > 1 and _carries(step):
            p.append(f"original step {j + 1} has a title, ingredient links or a time and would be split "
                     f"over new steps {', '.join(str(t + 1) for t in sorted(set(targets)))}")
    for i, s in enumerate(new):
        srcs = [k - 1 for k in dict.fromkeys(s.get("from") or []) if isinstance(k, int) and 1 <= k <= n_old]
        titled = [k for k in srcs if (original_steps[k].get("title") or "").strip()]
        timed = [k for k in srcs if _own_time(original_steps[k])]
        if len(titled) > 1:
            p.append(f"new step {i + 1} merges {len(titled)} steps that each have a title")
        if len(timed) > 1:
            p.append(f"new step {i + 1} merges {len(timed)} steps that each have a time")

    # --- facts ---
    known = numbers(source_all)
    invented = sorted(numbers(new_all) - known)
    if invented:
        p.append("numbers not in the recipe: " + ", ".join(_show(v) for v in invented))
    foods = ingredient_names(ingredients)
    known_q = (quantities(old_all, foods) | quantities(ingredient_text(ingredients), foods)
               | ingredient_quantities(ingredients))
    for q in sorted(quantities(new_all, foods), key=str):
        if not _amount_known(q, known_q):
            p.append(f"amount not in the recipe: {_show(q[0])} {q[1]}" + (f" {q[2]}" if q[2] else ""))
    new_times = times(new_all, more=bool(_ANOTHER.search(source_all)))  # "20 minutes" may not become "20 more minutes"
    for t in sorted(times(must) - new_times, key=str):
        p.append(f"time lost or changed: {_show_key(t)}")
    for t in sorted(new_times - times(source_all), key=str):
        p.append(f"time not in the recipe: {_show_key(t)}")
    new_temps = temperatures(new_all)
    for t in sorted(temperatures(must), key=str):
        if not _has_temp(new_temps, t):
            p.append(f"temperature lost or changed: {_show_key(t)}")
    old_temps = temperatures(source_all)
    for t in sorted(new_temps, key=str):
        if not _has_temp(old_temps, t):
            p.append(f"temperature not in the recipe: {_show_key(t)}")
    for name in ingredient_names(ingredients):
        longer = [f for f in foods if len(f) > len(name) and _mentions(f, name)]  # "peanut butter" does not say that the butter is still there
        if _mentions(_without(must, longer), name) and not _mentions(_without(new_all, longer), name):
            p.append(f"ingredient no longer mentioned: {name}")
    for m in _SAFETY_RE.finditer(new_all):
        if not _SAFETY_RE.search(old_all):
            p.append(f"food-safety claim not in the original: {m.group(0)!r}")
            break
    for name, pattern in VAGUE.items():
        if re.search(rf"\b(?:{pattern})", must, re.I) and not re.search(rf"\b(?:{pattern})", new_all, re.I):
            p.append(f"vague amount dropped: {name!r}")
    if len(_APPROX_RE.findall(_whole(new_all))) < len(_APPROX_RE.findall(_whole(must))):
        p.append("an approximate amount (\"about ...\") became exact")
    old_opt, new_opt = len(_OPTIONAL_RE.findall(must)), len(_OPTIONAL_RE.findall(new_all))
    if new_opt < old_opt:
        p.append(f"optional wording dropped: the original has {old_opt} (may, if desired, optional...), "
                 f"the suggestion {new_opt}")
    old_not, new_not = (len(_NOT_RE.findall(t.replace("’", "'"))) for t in (must, new_all))
    if new_not < old_not:
        p.append(f"a \"not\" was dropped: the original has {old_not} (not, never, without...), the suggestion {new_not}")
    lost_nots, added_nots = _nots(old_texts, new)
    p += [f"the \"not\" in {said} is gone, or is about something else now" for said in lost_nots]
    if len(_UNCLEAR.findall(_whole(new_all))) < len(_UNCLEAR.findall(_whole(must))):
        p.append("an amount with \"and a half\" in it can't be read for certain, and it changed")
    p += _changed_places(old_texts, new) + _lost_each(old_texts, new_texts) + _traded(old_texts, new) + _lost_beside("\n".join(old_texts), new_all) + _other_heat(old_texts, new)
    if _URL_RE.search(new_all) and not _URL_RE.search(old_all):
        p.append("the suggestion contains a web address")

    if amounts_stay:
        r.added_amounts, about_amounts = _amounts_not_there(original_steps, new, _all_names(ingredients))
        p += [f"step {n}: amount added to the step text: {written}" for n, all_ in r.added_amounts.items() for written in all_]
        p += details.lost(old_texts, new_texts, [_sources(s, n_old) for s in new], foods or _food_guesses(ingredients), ingredient_lines(ingredients))
    else:
        about_amounts = _added_amounts(original_steps, new, foods)
    r.warnings = (about_amounts + _moved_facts(old_texts, new)
                  + _other_partners(old_all, new_all, foods or _food_guesses(ingredients)))
    if new_not > old_not or added_nots or nots.warning_words(new_all) != nots.warning_words(must):
        r.warnings.append("a \"not\", \"never\" or \"without\" was added: check that it says the same"
                          if new_not > old_not or added_nots else "a warning was added or dropped: check that it says the same")
    r.new_words = sorted(w for w in _words(new_all) - _words(source_all) if w not in FILLER)
    r.unchanged = [t for t in new_texts] == [t.strip() for t in old_texts]
    if not p:
        r.steps = [_build_step(original_steps, s.get("from") or [], text) for s, text in zip(new, new_texts)]
    return r


def _in_order(found: re.Pattern, text: str, key) -> list[tuple]:
    return list(dict.fromkeys(key(m) for m in found.finditer(_whole(text))))


def _times_in_order(text: str) -> list[tuple]:
    return _in_order(_TIME_RE, text, lambda m: (_range_key(m.group(1)), TIME_UNITS[m.group(2).lower()]))


def _temps_in_order(text: str) -> list[tuple]:
    return _in_order(_TEMP_STRICT, text, _degrees_key)


def _sources(s: dict, n_old: int) -> list[int]:
    return [k - 1 for k in dict.fromkeys(s.get("from") or []) if isinstance(k, int) and 1 <= k <= n_old]


def _nots(old_texts: list[str], new: list[dict]) -> tuple[list[str], list[str]]:
    """What the steps forbid and lost, and what was added, each step beside those it was made of."""
    groups: list[tuple[set[int], list[str]]] = []
    for s in new:
        sources, texts = set(_sources(s, len(old_texts))), [s.get("text") or ""]
        for g in [g for g in groups if g[0] & sources]:
            groups.remove(g)
            sources, texts = sources | g[0], g[1] + texts
        groups.append((sources, texts))
    found = [nots.compare("\n".join(old_texts[k] for k in sorted(sources)), "\n".join(texts)) for sources, texts in groups]
    return [x for lost, _ in found for x in lost], [x for _, added in found for x in added]


def _changed_places(old_texts: list[str], new: list[dict]) -> list[str]:
    """"350F for 10 minutes, then 425F for 20" may not become "425F for 10, then 350F for 20"."""
    out = []
    for what, read in (("times", _times_in_order), ("temperatures", _temps_in_order)):
        for j, old in enumerate(old_texts):
            had = read(old)
            now = read("\n".join(s.get("text") or "" for s in new if j in _sources(s, len(old_texts))))
            if [f for f in now if f in had] != [f for f in had if f in now]:
                out.append(f"the {what} of original step {j + 1} changed places")
    return out


# "Per waffle", "on each side", "every 10 minutes", next to an amount or a time.
_EACH = re.compile(r"\b(?<!\bas )(?:per(?!\s+(?:the\s+|your\s+)?(?:[\w']+\s+){0,2}(?:instructions?|directions?|label|recipe)\b)|each|every|apiece)\b", re.I)
_BOTH_SIDES = re.compile(r"\b(?:both|either|a)\s+sides?\b", re.I)
_SAME_SIZE = re.compile(rf"(?<=\w)\s*\(\s*(?:about\s+)?{_MIXED}\s*(?:{_UNIT_WORDS})\s*\)", re.I)  # "1/3 cup (80 ml)"
_SECOND_SIZE = re.compile(rf"(?<=\d)(\s*(?:{_UNIT_WORDS})\b\.?)\s*\(\s*(?:about\s+)?{_MIXED}\s*(?:{_UNIT_WORDS})\s*\)", re.I)  # not "flour (2 cups)"
_NEAR = 6  # words between the two


def _sentences(text: str, second: re.Pattern = _SAME_SIZE) -> list[str]:
    return re.split(r"(?<=[.!?;])\s+|\n", second.sub(lambda m: m[1] if m.re.groups else "", _whole(text)))


def _amounts_at(sentence: str) -> list[tuple[int, int, tuple]]:
    """Every time, temperature, amount and number in it: (start, end, (values, unit))."""
    amounts: list[tuple[int, int, tuple]] = []
    taken = bytearray(len(sentence))
    for found, units in ((_TIME_RE, TIME_UNITS), (_TEMP_STRICT, None), (_STEP_QTY_RE, MEASURE_UNITS), (_COUNT_RE, None)):
        for m in found.finditer(sentence):
            if not any(taken[slice(*m.span())]):
                taken[slice(*m.span())] = b"x" * len(m[0])
                unit = "" if units is None else units.get(m.group(2)) or units.get(m.group(2).lower(), "")
                amounts.append((m.start(), m.end(), (_range_key(m.group(1)), unit)))
    return amounts


# What stands beside an amount and makes it another one, in the words before and behind it.
_BESIDE = [(what, re.compile(rf"(?<![\w-])(?:{front})\s+(?:the\s+|about\s+|a\s+total\s+of\s+)?$", re.I), re.compile(rf"\s*,?\s*(?:{behind})\b", re.I)) for what, front, behind in (
    ("at least", r"at least|(?:a |the )?min(?:imum|\.)?(?: of)?|(?:no|not) (?:less|fewer|shorter) than", r"or (?:more|longer|over)|at (?:the )?least|(?:at )?minimum|and up"),
    ("at most", r"at most|up to|(?:a |the )?max(?:imum|\.)?(?: of)?|(?:no|not) (?:more|longer|over|higher) than|not over|(?:not|never|n't) (?:exceed|go over)",
     r"or (?:less|fewer|under)|at (?:the )?most|(?:at )?max(?:imum)?|tops"),
    ("more than", r"(?<!no )(?<!not )more than", r"\Z\A"), ("less than", r"(?<!no )(?<!not )(?:less|fewer) than|under", r"\Z\A"),
    ("minus", r"minus|less", r"\Z\A"), ("plus", r"plus", r"\Z\A"),
    ("another", r"another|an? (?:extra|additional|further)", r"more|longer"))]
_ANOTHER = re.compile(r"\b(?:another|more|longer|extra|additional|further)\b", re.I)
_PART_OF_THE = re.compile(r"(?:(?:\b(?:half|third|quarter)|\d/\d+)\s+(?:of\s+)?|\b(?:most|rest|remainder)\s+of\s+)(?:(?:the|your|these|those|that)\s+)?$", re.I)


def _beside(text: str) -> tuple[dict[str, Counter], Counter]:
    """("at least" -> the amounts with it, "part" -> those only a part is taken of; all amounts)"""
    out, every = {what: Counter() for what in ("part", *(x[0] for x in _BESIDE))}, Counter()
    for sentence in _sentences(text, _SECOND_SIZE):
        for start, end, key in _amounts_at(sentence):
            front, behind = sentence[max(start - 40, 0):start], sentence[end:end + 30]
            every[key] += 1
            out["part"][key] += bool(_PART_OF_THE.search(front))
            for what, before, after in _BESIDE:
                out[what][key] += bool(before.search(front) or after.match(behind))
    return out, every


def _lost_beside(old: str, new: str) -> list[str]:
    """"At least 2 hours" may not become "2 hours", "half of the 2 cups" not "the 2 cups", and "1 to 2 cups" not "2 cups"."""
    (was, had), (now, has) = _beside(old), _beside(new)
    out = []
    for what, keys in was.items():
        if what == "another":  # "another 5 minutes" can be "5 more minutes"
            continue
        for key, many in keys.items():
            if not many or now[what][key] >= 1 and (has[key] <= had[key] or now[what][key] >= many):
                continue
            if what == "plus" and has[key] and now["minus"][key] <= was["minus"][key]:
                continue  # "1 cup plus 2 tablespoons", now "1 cup and 2 tablespoons"
            if what == "part" and not has[key] and re.search(r"\b(?:half|third|quarter|most|rest|remainder)\b|\d/\d", _whole(new), re.I):
                continue  # "half of the stock"
            out.append(f"\"{'half' if what == 'part' else what}\" lost beside an amount: {_show_key(key)}")
    out += [f"\"minus\" added beside an amount: {_show_key(key)}" for key, many in now["minus"].items() if many > was["minus"][key] and had[key]]
    for what in ("at least", "at most", "more than", "less than", "another"):
        out += [f"\"{what}\" added beside an amount: {_show_key(key)}" for key, many in now[what].items()
                if many and had[key] and not was[what][key] and not (what == "another" and (has[key] > had[key] or _ANOTHER.search(old)))]
    for (values, unit), _ in had.items():
        if len(values) == 2 and unit and not has[values, unit] and any(has[(v,), unit] > had[(v,), unit] for v in values):
            out.append(f"only one end is left of {_show_key((values, unit))}")
    return out


_LEVEL = r"(?:very[\s-]+low|(?:medium|moderate|moderately)[\s-]+(?:to[\s-]+)?(?:low|high)|low[\s-]+(?:to[\s-]+)?medium|lowest|highest|low|medium|moderate|high)"
_HEAT = re.compile(rf"\b({_LEVEL})[\s-]+(?:heat|flame|fire|temperature|temp|setting|speed|power|pressure|oven)\b"
                   rf"|\b(?:heat|flame|burner|speed|power|oven|cooker|crock-?pot|mixer|microwave)\s+(?:back\s+|down\s+|up\s+)?(?:to|on|at)\s+(?:a\s+)?({_LEVEL})\b(?!-)"
                   rf"|\b(?:on|over|at|to)\s+(?:a\s+)?({_LEVEL})\b(?=\s*(?:$|[.,;:)]|\d|(?:heat|for|until|till|and|or|then|about|while|with|in|so|before|after)\b))"
                   r"|\b(hot|warm|slow|cool)\s+oven\b|\b(direct|indirect)\s+(?:heat|flame|grilling)\b", re.I)
_A_SHARE = re.compile(r"(?<!\bserve )\b(half|(?:a|one|two)[\s-]+(?:third|quarter)s?|three[\s-]+quarters|\d/\d|most|some)\s+(?:of\s+(?:(?:the|your)\s+)?|(?:the|your)\s+)(?!an?\b|way\b|time\b|cooking\b|heat\b)[a-z0-9]", re.I)
_THE_REST = re.compile(r"\b(?:(?:(?<=the )|(?<=all )|(?<=any ))remaining|remaining(?!\s*(?:$|[.,;:)]))|leftover|left-over|remainder|the\s+rest|the\s+other\s+(?:half|third|quarter))\b", re.I)


_REST_TOO = re.compile(rf"{_THE_REST.pattern}|\b(?:rest\s+of|the\s+(?:other|last)\s+(?!sides?\b|minutes?\b|hours?\b)|extra)", re.I)  # says the same
_COVER = r"(?<!\bto )\bcover(?=\s*(?:$|[.,;]|(?:and|tightly|loosely|again|the\s+(?:pan|pot|dish|bowl|skillet))\b|with\s+(?:an?\s+|the\s+|its\s+)?(?:lid|foil|plastic|cling|towel|wrap)))"
_COVERED = re.compile(rf"{_COVER}|(?<!un)(?<!not )\bcovered\s*(?=$|[.,;]|(?:for|on|over|in|at|until)\b)|\b(?:put|place)\s+(?:the\s+|a\s+)?lid\b|\bwith\s+(?:the\s+|a\s+)?lid\s+on\b|\blid\s+on\b", re.I)
_UNCOVERED = re.compile(r"\b(?:uncover(?:ed)?|un-covered|not\s+cover(?:ed)?|(?:remove|take|without|lift|no)\w*\s+(?:\w+\s+){0,3}(?:lid|cover|foil)|lid\s+off)\b", re.I)
_SIDES = re.compile(r"\b(?:sides?|turn\w*|flip\w*|each|per|both|every|apiece)\b", re.I)
_RACK = re.compile(r"\b(upper|lower|middle|center|centre|top|bottom)(?:[\s-]+(?:third|part))?(?:\s+of\s+the)?(?:\s+oven)?\s+(?:rack|shelf|oven)\b", re.I)
_RACKS = {"center": "middle", "centre": "middle", "top": "upper", "bottom": "lower"}
_SPOONED = {"scant": r"\bscant\b", "heaped": r"\bheap(?:ed|ing)\b", "rounded": r"\brounded\s+(?:tea|table)?(?:spoon|tsp|tbsp|cup)", "generous": r"\bgenerous\b"}


def _heats(text: str) -> list[str]:
    """The heat levels in order, one after the other the same only once: "medium-low", "high"."""
    out: list[str] = []
    for m in _HEAT.finditer(text):
        level = re.sub(r"[\s-]+(?:to[\s-]+)?", " ", next(x for x in m.groups() if x).lower()).replace("moderately", "moderate").replace("moderate", "medium")
        level = {"low medium": "medium low", "lowest": "very low"}.get(level, level)
        if out[-1:] != [level]:
            out.append(level)
    return out


def _other_heat(old_texts: list[str], new: list[dict]) -> list[str]:
    """"Over low heat" may not become "over high heat", and "half the sugar" not "the sugar": there is no number to compare."""
    out, before, after = [], "\n".join(old_texts), "\n".join(s.get("text") or "" for s in new)
    for level in dict.fromkeys(_heats(before)):
        if level not in _heats(after) and not re.search(rf"\b{level.replace(' ', '(?:[ -]+(?:to[ -]+)?)')}\b", after, re.I):
            out.append(f"heat lost or changed: {level}")
    for n, s in enumerate(new, 1):
        left = iter(x for k in sorted(set(_sources(s, len(old_texts)))) for x in _heats(old_texts[k]))
        if wrong := [x for x in _heats(s.get("text") or "") if not any(x == y for y in left)]:
            out.append(f"heat not in the recipe there: {wrong[0]} (step {n})")
    shares = [Counter(re.sub(r"^(?:a|one)[\s-]+|[\s-]+$", "", m[1].lower().replace("1/2", "half").replace("1/3", "third").replace("1/4", "quarter"))
                      for m in _A_SHARE.finditer(x)) for x in (before, after)]
    out += [f"\"{x} the ...\" lost" for x in shares[0] - shares[1]] + [f"\"{x} the ...\" added" for x in shares[1] - shares[0]]
    of = [re.escape(m[1]) for m in re.finditer(rf"{_THE_REST.pattern}\s+(?:of\s+)?(?:the\s+)?([^\W\d_]+)", before, re.I)]
    said = sum(bool(re.search(rf"\d\S*\s+(?:[^\W\d_]+\s+){{0,2}}{x}\b", after, re.I)) for x in of)  # "the remaining water" -> "2 cups water"
    if len(_REST_TOO.findall(after)) + said < len(_THE_REST.findall(before)):
        out.append("\"the remaining ...\" lost")
    was, now = ({_RACKS.get(x.lower(), x.lower()) for x in _RACK.findall(text)} for text in (before, after))
    if was != now and was and now:
        out.append(f"another place in the oven: {', '.join(sorted(now))}")
    lid, open_ = ([bool(x.search(text)) for text in (before, after)] for x in (_COVERED, _UNCOVERED))
    if open_[1] and not open_[0] or open_[0] and not open_[1] and lid[1] and not lid[0]:
        out.append("covered and uncovered changed places")
    if lid[0] and not lid[1] and not re.search(r"\b(?:cover|lid|foil|wrap)", after, re.I):
        out.append("\"cover\" lost")
    if re.search(r"\b(?:per|each|a|every|both)\s+sides?\b", after, re.I) and not _SIDES.search(before) and times(before):
        out.append("\"per side\" is not in the recipe")
    out += [f"\"{x}\" lost" for x, pattern in _SPOONED.items() if re.search(pattern, before, re.I) and not re.search(pattern, after, re.I)]
    return out


def _words_beside(text: str) -> dict[tuple, set[str]]:
    """Amount -> the words behind it, up to one like "and" or "to"; or those before it, "flour (2 cups)"."""
    out: dict[tuple, set[str]] = {}
    for sentence in _sentences(text, _SECOND_SIZE):
        amounts = sorted(_amounts_at(sentence))
        for n, (start, end, key) in enumerate(amounts):
            if key[1] in TIME_UNITS.values():
                continue
            behind = sentence[end:amounts[n + 1][0] if n + 1 < len(amounts) else len(sentence)][:80]
            behind = re.split(rf"[^\w\s'-]|\b(?:{'|'.join(sorted(FILLER - {'of', 'the', 'a', 'an', 'your', 'this', 'that', 'these', 'those'}))})\b", behind, maxsplit=1, flags=re.I)[0]
            words = _names_in(behind)
            if not words:
                front = sentence[amounts[n - 1][1] if n else 0:start][-60:]
                words = _names_in(re.split(r"[.,;)]|\band\b", front.rstrip(" (:,–—-"), flags=re.I)[-1])
            out.setdefault(key, set()).update(words)
    return out


def _names_in(text: str) -> set[str]:
    return {re.sub(r"(?<=\w\w)(?:es|s|e)$", "", w) for w in _WORD_RE.findall(text.lower()) if w not in FILLER and w not in _ACTIONS and w not in MEASURE_UNITS}


def _traded(old_texts: list[str], new: list[dict]) -> list[str]:
    """"2 cups flour and 1 cup sugar" may not become "1 cup flour and 2 cups sugar"."""
    pairs = [(old, "\n".join(s.get("text") or "" for s in new if j in _sources(s, len(old_texts)))) for j, old in enumerate(old_texts)]
    out = []
    for old, now in [*pairs, ("\n".join(old_texts), "\n".join(s.get("text") or "" for s in new))]:
        was, has = _words_beside(old), _words_beside(now)
        for a in was:
            for b in was:
                own, other = was[a] - was[b], was[b] - was[a]
                if a != b and a in has and has[a] & other and not has[a] & own and not has.get(b, set()) & other:
                    out.append(f"an amount went to something else: {_show_key(a)} {' '.join(sorted(has[a] & other))}")
    return list(dict.fromkeys(out))


def _each_said(text: str) -> tuple[list[tuple[tuple, str, set[str]]], list[tuple]]:
    """(for each "per waffle" with an amount beside it: that amount, "every" when it says how often, and the words "waffle"; all amounts)"""
    said, every = [], []
    for sentence in _sentences(text):
        amounts = _amounts_at(sentence)
        every += [key for _, _, key in amounts]
        for m in _EACH.finditer(sentence):
            after = [x for x in amounts if x[0] >= m.end()]
            if after and not sentence[m.end():min(after)[0]].strip() and min(after)[2][1] in TIME_UNITS.values():
                said.append((min(after)[2], "every", set()))
                continue
            before = [x for x in amounts if x[1] <= m.start()]
            near = [x for x, between in ((max(before), sentence[max(before)[1]:m.start()]) if before else (None, ""),
                                         (min(after), sentence[m.end():min(after)[0]]) if after else (None, ""))
                    if x and len(re.findall(r"[\w'-]+", between)) <= _NEAR]
            if near:
                said.append((near[0][2], "", _what_each(sentence[m.end():])))
    return said, every


def _what_each(rest: str) -> set[str]:
    """The next words, up to one that is no name: "large waffle for 5 minutes" -> large, waffle."""
    out: set[str] = set()
    for word in re.findall(r"[^\W\d_][\w'-]*|\S", rest)[:3]:
        if word.lower() in FILLER | _ACTIONS or not word[0].isalpha():
            break
        out.add(re.sub(r"(?<=\w\w)e?s$|(?<=\w\w)e$", "", word.lower()))
    return out


def _lost_each(old_texts: list[str], new_texts: list[str]) -> list[str]:
    """"1/3 cup of batter per waffle" may not become "1/3 cup of batter": then it is for all of them."""
    if not any(_EACH.search(_whole(t)) for t in old_texts):
        return []
    was, had = _each_said("\n".join(old_texts))
    steps = [(set(now), _each_places(text)) for text in new_texts for now in [_each_said(text)[1]]]
    has = [key for text in new_texts for key in _each_said(text)[1]]
    out = []
    for key, often, what in was:
        if key not in has or not what and has.count(key) > had.count(key):  # "1 tsp each salt and pepper", now written twice
            continue
        if {"sid"} & what and has.count(key) > had.count(key):  # "5 minutes, turn it, 5 minutes"
            continue
        if any(key in now and any(often == o and (o != "every" or k == key) and (not what or not w or what & w) for k, o, w in places) for now, places in steps):
            continue
        out.append(f"\"each\" or \"per\" lost beside an amount: {_show_key(key)}" + (f" per {' '.join(sorted(what))}" if what and not often else ""))
    return list(dict.fromkeys(out))


def _each_places(text: str) -> list[tuple[tuple | None, str, set[str]]]:
    """Every "per waffle" in a new step, also far from an amount: "For each waffle, pour ... and cook ..."."""
    often = [x for x in _each_said(text)[0] if x[1]]
    plain = _whole(text)
    return often + [(None, "", _what_each(plain[m.end():])) for m in _EACH.finditer(plain) if not re.match(r"\s*\d", plain[m.end():])] + [
        (None, "", {"sid"}) for _ in _BOTH_SIDES.finditer(plain)]


def _moved_facts(old_texts: list[str], new: list[dict]) -> list[str]:
    """A time or temperature that a new step has, but none of the steps it comes from."""
    out = []
    for i, s in enumerate(new, 1):
        source = "\n".join(old_texts[k] for k in _sources(s, len(old_texts)))
        for t in _times_in_order(s.get("text") or ""):
            if t not in _times_in_order(source):
                out.append(f"step {i}: the time {_show_key(t)} comes from another step")
        for t in _temps_in_order(s.get("text") or ""):
            if t not in _temps_in_order(source):
                out.append(f"step {i}: the temperature {_show_key((t, ''))} comes from another step")
    return out


def _food_guesses(ingredients: list[dict]) -> list[str]:
    """For lines that are still text: "2 cups brown sugar, packed" -> "sugar"."""
    out = []
    for ing in ingredients or []:
        words = _WORD_RE.findall(re.split(r"[,(]", _clean(ing.get("note") or "").lower())[0])
        if words and words[-1] not in FILLER and words[-1] not in MEASURE_UNITS:
            out.append(words[-1])
    return out


def _partners(text: str, foods: list[str]) -> dict[str, set[str]]:
    """Food -> the foods named in the same sentence."""
    out: dict[str, set[str]] = {}
    for sentence in re.split(r"(?<=[.!?;])\s+|\n", text):
        here = {f for f in foods if _mentions(sentence, f)}
        for f in here:
            out.setdefault(f, set()).update(here - {f})
    return out


def _other_partners(old: str, new: str, foods: list[str]) -> list[str]:
    """"Add the salt to the water" may not quietly become "Add the salt to the eggs"."""
    foods = sorted({f.strip().lower() for f in foods if f.strip()})
    before, after = _partners(old, foods), _partners(new, foods)
    return [f"{f} was with {', '.join(sorted(before[f]))}, and is now with {', '.join(sorted(after[f]))}"
            for f in foods if before.get(f) and after.get(f) and not before[f] & after[f]]


# "Preheat the oven to 350°F." and nothing else, so nothing gets lost without it.
_HEAT_ONLY = re.compile(rf"\s*(?:pre-?heat|heat)\s+(?:(?:the|your|an)\s+)?oven\s+to\s+{_AMOUNT}"
                        r"(?:[\s\d°º()/.,-]|degrees?\b|fahrenheit\b|celsius\b|[fc]\b)*", re.I)
_HEATS_OVEN = re.compile(r"\bpre-?heat|\bheat\w*\s+(?:(?:the|your|an)\s+)?oven\b", re.I)

_ACTIONS = {*_VERBS, "mix", "heat", "warm", "toast", "steam"}


def single_changes(original_steps: list[dict], ingredients: list[dict], new: list[dict],
                   linked: frozenset[int] = frozenset()) -> list[list[dict]]:
    """The smallest parts of a checked suggestion that can be left out. A change is a list of parts that belong
    together, each {"old": [numbers of original steps], "new": [numbers of new steps]}; both are always steps in a
    row, so either side can stand in that place. A part without "old" is a line that was added. ``linked``: new steps that get ingredient links; one with the same words
    is a change too, with "links": True."""
    old_texts = [s.get("text") or "" for s in original_steps]
    texts, froms = [s.get("text") or "" for s in new], [set(_sources(s, len(old_texts))) for s in new]
    extra = [i for i, t in enumerate(texts) if _HEAT_ONLY.fullmatch(t)
             and froms[i] <= set().union(*(f for j, f in enumerate(froms) if j != i))]
    if len(extra) != 1 or _HEATS_OVEN.search("\n".join(old_texts)):
        extra = []
    parts = _in_a_row([(i, f) for i, f in enumerate(froms) if i not in extra])
    if extra and any(p["new"][0] <= extra[0] < p["new"][-1] for p in parts):  # in the middle of something else
        extra, parts = [], _in_a_row(list(enumerate(froms)))
    parts = sorted([*parts, *({"old": [], "new": [i + 1]} for i in extra)], key=lambda p: p["new"][0])
    parts = [p for p in parts if len(p["old"]) != 1 or len(p["new"]) != 1
             or p["new"][0] in linked or old_texts[p["old"][0] - 1].strip() != texts[p["new"][0] - 1].strip()]
    for p in parts:
        if len(p["old"]) == len(p["new"]) == 1 and old_texts[p["old"][0] - 1].strip() == texts[p["new"][0] - 1].strip():
            p["links"] = True
    foods = ingredient_names(ingredients) or _food_guesses(ingredients)
    had = [_facts([old_texts[k - 1] for k in p["old"]], foods) for p in parts]
    has = [_facts([texts[k - 1] for k in p["new"]], foods) for p in parts]
    # "1 cup sugar" went from step 4 to step 2: with only one of the two it would be there twice, or not at all.
    # Counted, and not only what the AI says about where a step came from: that can be wrong.
    out: list[list[int]] = []
    for n in range(len(parts)):
        tied = [g for g in out if any((has[a] - had[a]) & (had[b] - has[b]) for m in g for a, b in ((m, n), (n, m)))]
        out = [g for g in out if g not in tied] + [sorted([n, *(m for g in tied for m in g)])]
    return [[parts[n] for n in g] for g in sorted(out)]


def _in_a_row(froms: list[tuple[int, set[int]]]) -> list[dict]:
    """Cut both lists of steps wherever everything before the cut only has to do with each other."""
    parts, used, now, before = [], set(), [], 0
    for n, (i, sources) in enumerate(froms):
        used |= sources
        now.append(i + 1)
        if used == set(range(len(used))) and not any(used & later for _, later in froms[n + 1:]):
            parts.append({"old": list(range(before + 1, len(used) + 1)), "new": now})
            now, before = [], len(used)
    return parts


def _facts(texts: list[str], foods: list[str]) -> Counter:
    """How often each thing that may not get lost or doubled is said: also what to do, "stir"."""
    text = _whole("\n".join(texts))
    out = Counter(("time", _range_key(m.group(1)), TIME_UNITS[m.group(2).lower()]) for m in _TIME_RE.finditer(text))
    out.update(("temperature", _range_key(m.group(1))) for m in _TEMP_STRICT.finditer(text))
    out.update(("amount", _range_key(m.group(1)), _unit(m.group(2))) for m in _STEP_QTY_RE.finditer(text))
    out.update({("food", f): len(re.findall(rf"(?<!\w){re.escape(f.strip())}", text, re.I)) or 1 for f in foods if f.strip() and _mentions(text, f)})
    out.update(("do", w) for w in re.findall(r"[a-z]+", text.lower()) if w in _ACTIONS)
    return out


def _step_amounts(text: str) -> dict[tuple, str]:
    """Amounts with a unit in one step: key (values, unit) -> the words as written."""
    text = _whole(text)
    return {(_range_key(m.group(1)), _unit(m.group(2))): (m.group(0), m.end())
            for m in _STEP_QTY_RE.finditer(text)}


def _added_amounts(original_steps: list[dict], new: list[dict], foods: list[str]) -> list[str]:
    """Amounts a new step has that its own original step(s) did not. They may be right (copied
    from the ingredient list), but step text does not scale when the servings change."""
    names = sorted({f.lower() for f in foods if f}, key=len, reverse=True)
    out = []
    for i, s in enumerate(new, 1):
        srcs = [k for k in dict.fromkeys(s.get("from") or []) if isinstance(k, int) and 1 <= k <= len(original_steps)]
        had = set()
        for k in srcs:
            st = original_steps[k - 1]
            had |= set(_step_amounts((st.get("title") or "") + "\n" + (st.get("text") or "")))
        text = _whole(s.get("text") or "")
        for key, (written, end) in _step_amounts(text).items():
            if key in had:
                continue
            rest = text[end:end + 60]
            food = _food_after(rest.lower(), names)
            if not food:  # unlinked ingredient lines: show the next words instead
                m = re.match(r"\s*((?:of\s+)?(?:the\s+)?[\w'-]+(?:\s+[\w'-]+)?)", rest)
                food = m.group(1) if m else ""
            out.append(f"step {i}: amount added to the step text: {written}" + (f" {food}" if food else "")
                       + " (step text does not scale when you change the servings)")
    return out


_SIZES = ("inch", "cm")  # "1 inch pieces" does not change with the servings
_HALF_WORDS = "cups?|tablespoons?|tbsps?|teaspoons?|tsps?|pounds?|lbs?|ounces?|oz|sticks?|pints?|quarts?|gallons?|cans?|cloves?|liters?|litres?"
_HALF = re.compile(rf"\b(?:a\s+half|half(?:\s+(?:of\s+)?an?)?)\s+(?=(?:{_HALF_WORDS})\b)", re.I)
_QUARTER = re.compile(rf"\b(?:a\s+)?quarter(?:\s+(?:of\s+)?an?)?\s+(?=(?:{_HALF_WORDS})\b)", re.I)
_A_UNIT = rf"\ban?\s+(?=(?:{_HALF_WORDS}|pinch|dash)\b"
_NO_AMOUNT = re.compile(r"\b(?:mixture|mix|blend|combination|layer|bowl|pan|pot|dish)\b", re.I)  # "a mixture of butter and sugar"
_HYPHEN_UNIT = re.compile(rf"((?<=\d)|\b{_NUMWORD})\s*[-‐]\s*(?=(?:{_ANY_UNIT})\b)", re.I)
_COUNT_RE = re.compile(rf"(?<![\w.,/°-])({_MIXED}(?:\s*(?:-|–|—|to|or)\s*{_MIXED})?)(?!\d|[.,/]\d|[°%/-]|\s*x\s*\d)", re.I)


# 2 tbsp. sugar, a full cup, 2x eggs, eggs x2, three (3) eggs, a couple of eggs.
_OTHER_WAYS = [(re.compile(pattern, re.I), value) for pattern, value in (
    (r"(?<![a-z])(tbsps?|tsps?|oz|lbs?|ml|k?g)\.(?=\s)", r"\1"), (rf"\ba\s+(?:full|whole|heaped|heaping|level|scant|generous|good|large|small)\s+(?=(?:{_HALF_WORDS})\b)", "a "),
    (r"(?<=\d)\s*c\.(?=\s+[a-z])", " cup"), (r"(?<=\d)\s+garlic\s+(cloves?)\b", r" \1 garlic"),
    (r"(?<![\w.,/])(\d+)\s*x\s+(?=[a-z])", r"\1 "), (r"(?<=[a-z]\s)x(?=\d)", "x "),
    (rf"\b({_NUMWORD})\s*\(\s*\d+\s*\)", r"\1"), (r"\ba\s+(?:couple|pair)\s+(?:of\s+)?", "2 "))]

# Numbers that NUMBER_WORDS does not have, only for the amounts: "thirteen", "twenty-four", "two-thirds".
_TENS = {"twenty": 20, "thirty": 30, "forty": 40, "fifty": 50, "sixty": 60, "seventy": 70, "eighty": 80, "ninety": 90}
_MORE_WORDS = {**_TENS, "thirteen": 13, "fourteen": 14, "sixteen": 16, "seventeen": 17, "eighteen": 18, "nineteen": 19}
_ONES = "one|two|three|four|five|six|seven|eight|nine"
_TENS_RE = re.compile(rf"\b({'|'.join(_TENS)})[\s-]+({_ONES})\b(?!-)", re.I)
_MORE_RE = re.compile(rf"\b({'|'.join(_MORE_WORDS)})\b", re.I)
_PARTS = {"half": 2, "third": 3, "quarter": 4, "fourth": 4, "fifth": 5, "sixth": 6, "eighth": 8}
_PARTS_RE = re.compile(rf"\b({_ONES})[\s-]+({'|'.join(_PARTS)})s?\b(?!-\s*(?:inch|cm))", re.I)  # not "three quarter-inch slices"
_A_PART = re.compile(rf"\b(half|an?\s+(?:{'|'.join(_PARTS)}))\s+(?:of\s+)?(?:an?\s+)?", re.I)
_BOTH = re.compile(r"\bboth\s+(?:of\s+)?(?:the\s+)?(?!(?:[\w'-]+\s+){1,3}and\b)", re.I)  # not "both sugar and milk"
_BARE_UNITS = "|".join(u for u in MEASURE_UNITS if u.endswith("s") and len(u) > 3)


def _digits(text: str) -> str:
    """Numbers written in a way the patterns do not know, as digits. "Cut into four quarters" is no part of something."""
    text = re.sub(r"(?<![\w.,)])\.(?=\d)", "0.", _clean(text))
    text = re.sub(r"(?<!\d)×|×(?!\d)", "x", text)
    text = _TENS_RE.sub(lambda m: str(_TENS[m.group(1).lower()] + NUMBER_WORDS[m.group(2).lower()]), text)
    text = _MORE_RE.sub(lambda m: str(_MORE_WORDS[m.group(1).lower()]), text)
    return _PARTS_RE.sub(lambda m: f"{top}/{under}" if (top := NUMBER_WORDS[m.group(1).lower()]) < (under := _PARTS[m.group(2).lower()])
                         else m.group(0), text)


def _all_names(ingredients: list[dict]) -> list[str]:
    plural = [((i.get("food") or {}).get("pluralName") or "").strip() for i in ingredients or []]
    text_lines = _food_guesses([i for i in ingredients or [] if not i.get("food")])
    names = {n.lower() for n in [*ingredient_names(ingredients), *plural, *text_lines] if n}
    return sorted(names | {n[:-1] for n in names if n.endswith("s") and len(n) > 3}, key=lambda n: (-len(n), n))


def _amounts_said(text: str, names: list[str], *, old: bool = False) -> list[tuple[tuple, str, str, str]]:
    """Every amount in a step: (values, unit, food, as written). Unit "" is a number of something: "2 eggs", also when
    it is no food that we know.
    ``old``: also "a cup" of something we do not know. Without it that is no amount: "pour it into a cup"."""
    text = _whole(text)
    for pattern, value in _OTHER_WAYS:
        text = pattern.sub(value, text)
    if old:
        text = _BOTH.sub("2 ", text)
    text = _A_PART.sub(lambda m: f"1/{_PARTS[m.group(1).lower().split()[-1]]} " if _counted(" " + text[m.end():m.end() + 60].lower(), names)
                       or re.match(rf"(?:{_HALF_WORDS})\b", text[m.end():], re.I) else m.group(0), text)
    text = re.sub(_A_UNIT + r"(\s+of\b)?)", lambda m: "1 " if old or m.group(1) or _counted_before(text[:m.start()].lower(), "", names)
                  or _food_after(re.sub(r"^\S+", "", text[m.end():m.end() + 60].lower()), names) else m.group(0), text, flags=re.I)
    text = re.sub(r"(\d)\s*/\s*(\d)", r"\1/\2", text)
    text = re.sub(rf"\b(\d+|{_NUMWORD})\s+and\s+(?=\d+/\d)", lambda m: f"{_value(m.group(1))} ", text, flags=re.I)  # one and a half
    out, taken = [], []
    for m in _STEP_QTY_RE.finditer(text):
        values, unit = _range_key(m.group(1)), _unit(m.group(2))
        if m.group(2) in ("c", "C") and any(v is not None and v > 20 for v in values):
            continue  # 180 C is no amount
        taken.append((m.start(), m.end()))
        rest = text[m.end():m.end() + 80].lower()
        out.append((values, unit, _food_of(rest, names) or (_counted_before(text[:m.start()].lower(), rest, names) if old else ""), m.group(0)))
    for m in re.finditer(rf"\b({_BARE_UNITS})\s+(?:of\s+)" + "?" * old, text, re.I):  # "cups of sugar": how many is not said
        if not any(a < m.end() and m.start() < b for a, b in taken) and (food := _counted(" " + text[m.end():m.end() + 80].lower(), names)):
            out.append(((), _unit(m.group(1)), food, m.group(0).strip()))
    taken += [m.span() for found in (_TIME_RE, _TEMP_STRICT) for m in found.finditer(text)]
    for m in _COUNT_RE.finditer(text):
        if any(a < m.end() and m.start() < b for a, b in taken):
            continue
        taken.append(m.span())
        rest = text[m.end():m.end() + 80].lower()
        if food := _counted(rest, names) or _counted_before(text[:m.start()].lower(), rest, names) or old and _food_of(rest, names):
            out.append((_range_key(m.group(1)), "", food, m.group(0)))
        elif word := re.match(r"\s+[^\W\d_][\w'-]*", text[m.end():]):
            out.append((_range_key(m.group(1)), "", "", m.group(0) + word.group(0)))
    for m in re.finditer(r"\b(?:an?|another)(?=\s)", text, re.I):  # "an egg", "a handful of eggs"; not "a butter mixture"
        rest = text[m.end():m.end() + 60].lower()
        if not any(a <= m.start() < b for a, b in taken) and (food := _counted(rest, names)):
            between, after = re.split(_named(food), rest, maxsplit=1)
            word = re.match(r"\s+([\w'-]+)", after)
            if not (word and word.group(1).lower() not in FILLER or _NO_AMOUNT.search(between)):
                out.append(((Fraction(1),), "", food, (m.group(0) + between).strip()))
    return out


def _food_of(rest: str, names: list[str]) -> str:
    """Also in "1 cup (240 ml) milk" and "1 cup very finely chopped fresh parsley", but not in "1 cup water with the milk"."""
    in_front, rest = rest, re.sub(r"^\s*\([^)]*\)", "", rest)
    if food := _food_after(in_front, names) or _food_after(rest, names):  # first "(vegan) butter" itself
        return food
    near = re.split(rf"[^\w\s'-]|\d|\b(?:{'|'.join(sorted(FILLER - {'of'}))})\b", rest, maxsplit=1)[0]
    return next((n for n in names if re.search(_named(n), near)), "")


def _counted(rest: str, names: list[str]) -> str:
    """The food in "2 eggs", "3 large ripe bananas", "2 sprigs of thyme"; not in "2 bowls and add eggs"."""
    for skip in range(3):
        for n in names:
            m = re.match(rf"\s+(?:of\s+)?(?:the\s+)?((?:[a-z-]+\s+(?:of\s+)?){{{skip}}}){_named(n)}(?!\s+at\s+a\s+time)", rest)
            if m and not (set(m.group(1).split()) - {"of"}) & (FILLER | _ACTIONS):
                return n
    return ""


def _counted_before(text: str, rest: str, names: list[str]) -> str:
    """The food in "eggs (2)", "eggs x 2"; not in "eggs, one at a time"."""
    if re.match(r"\s+(?:[\w-]+\s+)?(?:at\s+a\s+time|by\s+one)\b", rest):
        return ""
    return next((n for n in names if re.search(rf"{_named(n)}\s*(?:[(:,–—-]|\bx)\s*(?:all\s+)?$", text)), "")


def _amounts_not_there(original_steps: list[dict], new: list[dict], names: list[str]) -> tuple[dict[int, list[str]], list[str]]:
    """Amounts a new step has and its own original step(s) did not: (new step -> the ones copied from the ingredient list,
    warnings for the ones that came along from another step)."""
    said = [_amounts_said((s.get("title") or "") + "\n" + (s.get("text") or ""), names, old=True) for s in original_steps]
    now = [_amounts_said(s.get("text") or "", names) for s in new]
    before, after = (Counter((v, u, f) for step in steps for v, u, f, _ in step if f) for steps in (said, now))
    anywhere = numbers(_digits("\n".join((s.get("title") or "") + "\n" + (s.get("text") or "") for s in original_steps)))
    added: dict[int, list[str]] = {}
    warnings = []
    for n, (s, found) in enumerate(zip(new, now), 1):
        sources = _sources(s, len(original_steps))
        there_text = "\n".join((original_steps[k].get("title") or "") + "\n" + (original_steps[k].get("text") or "") for k in sources)
        numbers_there, there_text = numbers(_digits(there_text)), there_text.lower()
        for values, unit, food, written in found:
            there = {f for k in sources for v, u, f, _ in said[k] if u == unit and (v == values or not values)}
            named = food and re.search(_named(food), there_text)
            if food in there or not unit and not food and (set(values) <= numbers_there or values == (1,)):  # "in one layer"
                continue
            if there and (not food or "" in there and not named):  # "beat 3 big ones", and no eggs are named there
                continue
            if re.match(r"an?\b", written, re.I) and {food, *written.lower().split()[1:]} - {"of", "the"} <= set(re.findall(r"[\w'-]+", there_text)):
                continue  # "beat egg", "add handful parsley"
            if not unit and not food and values == (2,) and re.search(r"\bin\s+half\b|\bhalve\b", there_text):
                continue
            words = f"{written} {food}".strip()
            if unit in _SIZES:
                warnings.append(f"step {n}: size added to the step text: {words}")
            elif after[values, unit, food] <= before[values, unit, food] if food else not unit and set(values) <= anywhere:
                warnings.append(f"step {n}: the amount {words} comes from another step")
            else:
                added.setdefault(n, []).append(words)
    return added, warnings


def _own_time(step: dict) -> int | None:
    """A time that is not just the one its words say: that one is worked out again from the new words."""
    return None if step_times.says_so(step) else step.get("durationSeconds")


def _carries(step: dict) -> bool:
    return bool((step.get("title") or "").strip() or step.get("ingredientReferences")
                or step.get("noteReferences") or _own_time(step) or (step.get("summary") or "").strip())


def _build_step(original_steps: list[dict], sources: list[int], text: str) -> dict:
    srcs = [original_steps[k - 1] for k in dict.fromkeys(sources)]
    step = copy.deepcopy(srcs[0])
    step["text"] = text
    step["title"] = next((s.get("title") for s in srcs if (s.get("title") or "").strip()), step.get("title") or "")
    step["summary"] = next((s.get("summary") for s in srcs if (s.get("summary") or "").strip()),
                           step.get("summary") or "")
    if any(s.get("durationSeconds") for s in srcs):
        step["durationSeconds"] = next((t for s in srcs if (t := _own_time(s))), None) or step_times.stated(text)
    for key in ("ingredientReferences", "noteReferences"):
        merged, seen = [], set()
        for s in srcs:
            for ref in s.get(key) or []:
                k = ref.get("referenceId") if isinstance(ref, dict) else ref
                if k not in seen:
                    seen.add(k)
                    merged.append(copy.deepcopy(ref))
        step[key] = merged
    return step


def _show(v: Fraction) -> str:
    return str(v.numerator) if v.denominator == 1 else f"{v.numerator}/{v.denominator}"


def _show_key(t: tuple) -> str:
    values, unit = t
    return "-".join(_show(v) if v is not None else "?" for v in values) + (f" {unit}" if unit else "")
