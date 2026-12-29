"""How long a recipe takes, for the tags that promise something about time.

"Quick" can mean two things: ready soon, or little work and then waiting (overnight oats, a
slow cooker, no-knead bread). So the AI estimates the times, and this module decides:

* ``Quick``       ready within ``quick_minutes``, waiting included
* ``Quick Prep``  at most ``quick_prep_minutes`` of work, then it cooks, chills or rises by itself
* ``Overnight``   has to sit overnight, or ``OVERNIGHT_MINUTES`` or more, before it is ready

and takes back tags the AI picks itself when the numbers or the text say otherwise:

* ``Easy``        more work than ``easy_minutes`` or more than ``easy_ingredients`` ingredients
* ``Weeknight``   more than ``weeknight_minutes`` on the evening itself (an overnight marinade or
                  slow-cooker hours before that don't count)
* ``Make Ahead``  the recipe doesn't say so: no overnight wait, no storing for days, no
                  ``AHEAD_CHILL_MINUTES`` or more in the fridge or freezer

The AI's numbers are checked against the recipe's own text:

* never below it: the times in the steps ADDED UP (low end of ranges), plus the work the AI counts
  that isn't already a timed step ("fry 10 minutes" is work; "bake 30 minutes" is not). Steps done
  "meanwhile", a head start ("30 minutes before baking, heat the pot") and "every / after N minutes"
  don't add up. An optional overnight wait counts only with its stated minimum.
* not far above it: a total at least ``TOO_HIGH`` times every time in the text plus all the work is
  brought down to that, but only when every wait in the recipe has a time (no "rise until doubled",
  "chill", "bake until golden"), nothing sits overnight or in a slow cooker, and the recipe gives no
  longer total of its own.
* the evening after an overnight or slow-cooker wait is at least the steps after that wait, added up.
"""

from __future__ import annotations

import html
import re
from dataclasses import dataclass

from .mixed_numbers import joined, without_more
from .tagsettings import TagSettings, name_key

QUICK, QUICK_PREP, OVERNIGHT, EASY, WEEKNIGHT = "Quick", "Quick Prep", "Overnight", "Easy", "Weeknight"
MAKE_AHEAD = "Make Ahead"
DECIDED_HERE = (QUICK, QUICK_PREP, OVERNIGHT)  # the AI does not pick these
OVERNIGHT_MINUTES = 360
AHEAD_CHILL_MINUTES = 120  # a shorter chill is a step of the recipe, not making it ahead
EVENING_WAIT_MAX = 180  # a longer wait is started earlier in the day, not on the evening
TOO_HIGH = 2  # an AI total this many times what the text allows (all times + all work) is brought down

TIME_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["handsOnMinutes", "totalMinutes", "overnight", "eveningMinutes"],
    "properties": {
        "handsOnMinutes": {"type": "integer"},
        "totalMinutes": {"type": "integer"},
        "overnight": {"type": "boolean"},
        "eveningMinutes": {"type": "integer"},
    },
}

_FRACTIONS = {"½": 0.5, "¼": 0.25, "¾": 0.75, "⅓": 1 / 3, "⅔": 2 / 3}
_NUM = r"(?:\bhalf an?\b|\d+\s+\d/\d|\d/\d|\d+(?:\.\d+)?\s*[½¼¾⅓⅔]|\d+(?:\.\d+)?|[½¼¾⅓⅔]|\ban?\b|\bone\b|\btwo\b|\bthree\b)"
_DURATION = re.compile(rf"({_NUM})(?:\s*(?:-|–|—|to|or)\s*{_NUM})?[\s-]*(minutes?|mins?|hours?|hrs?|h)\b", re.I)
_KEEPING = re.compile(r"\b(keeps?|stor(?:e|es|ed|age|ing)|leftovers?|lasts?|up to)\b", re.I)
_SLOW_COOKER = re.compile(r"\b(slow[ -]?cooker|crock[ -]?pot)\b", re.I)
_OVERNIGHT = re.compile(r"\bovernight\b", re.I)
_DAY_BEFORE = re.compile(r"\b((?:night|day|evening) before|next (?:day|morning))\b", re.I)
_OPTIONAL = re.compile(r"\b(or|even|preferably|if)\b[^.]{0,25}\bovernight\b|\bovernight\b[^.]{0,15}\bif\b", re.I)
_AHEAD = re.compile(r"\b(ahead|in advance|(?:night|day|evening) before|next (?:day|morning)|overnight)\b", re.I)
_NOT_AHEAD = re.compile(r"\b(not|never|avoid|don['’]?t|doesn['’]?t|can['’]?t|cannot|won['’]?t)\b", re.I)
_STORE = re.compile(r"\b(stor(?:e|ed|es|ing)\b(?![ -]bought)|keeps?\b|lasts?\b|up to\b|refrigerat|fridge|freez|frozen|chill)",
                    re.I)
_DAYS = re.compile(r"\b(days?|weeks?|months?)\b", re.I)
_COLD = re.compile(r"\b(refrigerat|fridge|freez|chill)", re.I)
_LEFTOVERS = re.compile(r"\bleft[ -]?overs?\b", re.I)
# Steps that don't add to the time in a row with the others.
_PARALLEL = re.compile(r"\b(meanwhile|in the meantime|at the same time)\b|(?<!a )\bwhile\b", re.I)  # not "after a while"
_LEAD_BEFORE = re.compile(r"\W*(?:(?:about|around|roughly|at least|start)\s+)*", re.I)  # "30 minutes before baking"
_NOT_A_STEP = re.compile(r"\b(?:after|every|each|last|first|within)\s+(?:the\s+)?(?:about\s+)?$", re.I)
# The timed part of a sentence is waiting (bake, rest) or work (fry, stir).
_WAITING = re.compile(r"\b(bak(?!ing\s+(?:soda|powder|sheet|dish|pan|tray|tin|paper|mat|parchment)\b)|roast|simmer|boil|braise|poach|steam|(?<!the )rest(?:s|ed|ing)?\b(?!\s+of)|"
                      r"ris(?:e|es|ing|en)\b|proof|prove|chill|cool|refrigerat|freez|marinat|soak|steep|"
                      r"set\b(?!\s+(?:aside|the|your|oven|a|an|timer)\b)|sit(?:s|ting)?\b|stand(?:s|ing)?\b|"
                      r"leav(?:e|es|ing)\b|air[ -]?fr|slow[ -]?cook|pressure[ -]?cook|crock[ -]?pot)", re.I)
_WORKING = re.compile(r"\b(fr(?:y|ies|ied)\b|saut|cook(?!ie)|brown|stir|whisk|knead|mix|beat|sear|grill|toss|"
                      r"scramble|flip|fold|chop|mash|blend|caramelize)", re.I)
_TO_BOIL = re.compile(r"\bto (?:a )?(?:rolling )?boil\b", re.I)  # "bring to a boil" is only a few minutes


def _number(text: str) -> float:
    text = text.strip().lower()
    words = {"half a": 0.5, "half an": 0.5, "a": 1.0, "an": 1.0, "one": 1.0, "two": 2.0, "three": 3.0}
    if text in words:
        return words[text]
    total = 0.0
    if text[-1] in _FRACTIONS:
        total, text = _FRACTIONS[text[-1]], text[:-1].strip()
    for part in text.split():
        top, _, bottom = part.partition("/")
        total += float(top) / (float(bottom) or 1) if bottom else float(top)
    return total


def _minutes(number: str, unit: str) -> float:
    return _number(number) * (60 if unit.lower().startswith("h") else 1)


def durations(text: str) -> list[float]:
    """Minutes for each time in the text; the low end of a range ("12 to 18 hours" -> 720)."""
    return [_minutes(n, unit) for n, unit in _DURATION.findall(joined(html.unescape(text or "")))]


def _step_times(sentence: str) -> list[float]:
    """The times in a sentence that follow the other steps: not a head start ("30 minutes before
    baking, heat the pot") and not "every 5 minutes" or "after 20 minutes"."""
    found = []
    sentence = without_more(joined(html.unescape(sentence)))
    for m in _DURATION.finditer(sentence):
        before, after = sentence[:m.start()], sentence[m.end():]
        if _LEAD_BEFORE.fullmatch(before) and re.match(r"\s*before\b", after, re.I):
            continue
        if _NOT_A_STEP.search(before):
            continue
        found.append(_minutes(m.group(1), m.group(2)))
    return found


def step_times_top(sentence: str) -> list[tuple[float, str]]:
    """As ``_step_times``, each at the upper end of its range, with the words behind it. "30 minutes to 1 hour" is one time."""
    found: list[tuple[float, str]] = []
    sentence, end = joined(html.unescape(sentence)), None
    for m in _DURATION.finditer(sentence):
        before, after = sentence[:m.start()], sentence[m.end():]
        if _LEAD_BEFORE.fullmatch(before) and re.match(r"\s*before\b", after, re.I) or _NOT_A_STEP.search(before):
            end = None
            continue
        minutes = _minutes(re.findall(_NUM, m.group(0), re.I)[-1], m.group(2))
        if found and end is not None and re.fullmatch(r"\s*(?:-|–|—|to|or)\s*", sentence[end:m.start()], re.I):
            minutes = max(minutes, found.pop()[0])
        found.append((minutes, after))
        end = m.end()
    return found


@dataclass(frozen=True)
class Times:
    hands_on: int  # minutes of work
    total: int  # minutes from starting to eating, waiting included
    evening: int  # minutes on the day itself, after any overnight or slow-cooker wait
    overnight: bool

    def to_data(self) -> dict:
        return dict(self.__dict__)

    @classmethod
    def from_data(cls, data: dict | None) -> "Times | None":
        try:
            return cls(**data) if data else None
        except TypeError:
            return None

    def words(self) -> str:
        wait = "sits overnight" if self.overnight else f"{self.total} min in all"
        return f"about {self.hands_on} min of work, {wait}, {self.evening} min on the day itself"


def read_times(answer: dict | None, recipe: dict) -> Times | None:
    """The AI's estimate, checked against the recipe's text (see the top of this file). None if it
    gave none."""
    if not answer or answer.get("handsOnMinutes", 0) <= 0 or answer.get("totalMinutes", 0) <= 0:
        return None
    sentences = [s for step in recipe.get("recipeInstructions") or []
                 for s in re.split(r"(?<=[.!?;])\s+|\n", step.get("text") or "") if s and not _KEEPING.search(s)]
    longest = evening_wait = 0.0
    must_wait = may_wait = untimed_wait = False
    started_early = bool(_SLOW_COOKER.search(recipe.get("name") or ""))  # work or waiting before the evening
    in_a_row: list[float] = []  # per sentence: minutes that come after the steps before it
    timed_work = every_time = 0.0
    long_wait_at = -1  # the last sentence with an overnight, slow-cooker or other long wait
    for i, s in enumerate(sentences):
        slow = bool(_SLOW_COOKER.search(s))
        night = bool(_OVERNIGHT.search(s) or _DAY_BEFORE.search(s))
        found = durations(s)
        longest = max([longest, *found])
        every_time += sum(found)
        steps = [] if _PARALLEL.search(s) else _step_times(s)
        in_a_row.append(sum(steps))
        waiting = _WAITING.search(_TO_BOIL.sub("", s))
        if steps and _WORKING.search(s) and not waiting:
            timed_work += sum(steps)
        if waiting and not found:
            untimed_wait = True  # "rise until doubled", "bake until golden": the text can't say how long
        if not night:
            evening_wait = max([evening_wait, *(d for d in found if d < EVENING_WAIT_MAX)])
        if _OVERNIGHT.search(s) and not _OPTIONAL.search(s):
            must_wait = True
        if not slow and any(d >= OVERNIGHT_MINUTES for d in found):
            must_wait = True
        may_wait = may_wait or night
        if slow or night or any(d >= EVENING_WAIT_MAX for d in found):
            started_early, long_wait_at = True, i
    overnight = must_wait or (may_wait and bool(answer.get("overnight")))
    hands_on = answer["handsOnMinutes"]
    own_total = sum(durations(recipe.get("totalTime") or ""))
    # Lowest: the steps one after the other, plus the work that isn't one of those timed steps.
    at_least = sum(in_a_row) + max(0.0, hands_on - timed_work)
    # Most the text allows: every time in it plus all the work, overlapping or not.
    at_most = every_time + hands_on
    said = answer["totalMinutes"]
    if (sum(in_a_row) and said >= TOO_HIGH * at_most and own_total <= at_most
            and not (untimed_wait or may_wait or started_early or overnight)):
        said = at_most
    total = max(hands_on, said, longest, at_least, own_total, OVERNIGHT_MINUTES if overnight else 0)
    if started_early or overnight:
        # The evening: the steps after the long wait, one after the other.
        after = sum(in_a_row[long_wait_at + 1:]) if long_wait_at >= 0 else evening_wait
        evening = min(total, max(answer.get("eveningMinutes", 0), after))
    else:
        evening = total  # nothing can be done ahead: the evening is the whole recipe
    return Times(hands_on, round(total), round(evening), overnight)


def decided_tags(times: Times | None, settings: TagSettings) -> list[str]:
    """The time tags this recipe gets, as spelled on the owner's list; a name that is not on the
    list (or is on never / remove) is left out."""
    if times is None:
        return []
    names = []
    if times.total <= settings.quick_minutes:
        names.append(QUICK)
    elif times.hands_on <= settings.quick_prep_minutes:
        names.append(QUICK_PREP)
    if times.overnight:
        names.append(OVERNIGHT)
    return [tag for tag in (settings.canonical(n) for n in names) if tag]


def is_decided_here(tag: str, settings: TagSettings) -> bool:
    return any(name_key(settings.canonical(n) or n) == name_key(tag) for n in DECIDED_HERE)


def time_problem(tag: str, times: Times | None, ingredients: int, settings: TagSettings) -> str:
    """Why a tag the AI picked does not fit the times, or ""."""
    def is_(name: str) -> bool:
        return name_key(settings.canonical(name) or name) == name_key(tag)

    if times is None:
        return ""
    if is_decided_here(tag, settings):
        return f"does not fit the times ({times.words()})"
    if is_(EASY):
        if times.hands_on > settings.easy_minutes:
            return f"about {times.hands_on} min of work, and the limit is {settings.easy_minutes}"
        if ingredients > settings.easy_ingredients:
            return f"{ingredients} ingredients, and the limit is {settings.easy_ingredients}"
    if is_(WEEKNIGHT) and times.evening > settings.weeknight_minutes:
        return f"{times.evening} min on the evening itself, and the limit is {settings.weeknight_minutes}"
    return ""


def make_ahead_problem(tag: str, times: Times | None, recipe: dict, settings: TagSettings) -> str:
    """Why Make Ahead does not fit, or "". Nearly any dish can be made early, so the recipe itself
    has to say it: otherwise the tag ends up on everything."""
    if name_key(settings.canonical(MAKE_AHEAD) or MAKE_AHEAD) != name_key(tag):
        return ""
    if times is not None and times.overnight:
        return ""
    texts = [recipe.get("name") or "", recipe.get("description") or ""]
    texts += [s.get("text") or "" for s in recipe.get("recipeInstructions") or []]
    for n in recipe.get("notes") or []:
        texts += [n.get("title") or "", n.get("text") or ""]
    for s in (s for text in texts for s in re.split(r"(?<=[.!?;])\s+|\n", text)):
        if _LEFTOVERS.search(s) or _NOT_AHEAD.search(s):
            continue
        if _AHEAD.search(s) or (_STORE.search(s) and _DAYS.search(s)):
            return ""
        if _COLD.search(s) and any(d >= AHEAD_CHILL_MINUTES for d in durations(s)):
            return ""
    return "the recipe doesn't say it can be made ahead"
