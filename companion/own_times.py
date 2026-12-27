"""The prep and cook time that a recipe says it has, in its own words: "Prep time: 15 minutes". Plain rules, no AI.

For recipes where Mealie's own field is empty. It is only a suggestion: the page What's missing shows the words, and a person presses the
button. Very strict, because a wrong time is worse than none: the words have to be a line of facts with the name of the time in front
("Prep time: 15 min | Cook time: 1 hour"). "Bake for 25 minutes" is a step, not the recipe's cook time. There is none for a range, "about" or
"plus overnight", when the same time is given anywhere in another way, or when it can be about something else (an air fryer, the sauce).
"""

from __future__ import annotations

import html
import re
from typing import Callable

from .cleanup_feature import SuggestionStore
from .measure_feature import still_fits
from .mealie import MealieClient
from .step_times import words
from .store import SnapshotStore, utc_now
from .timing import durations
from .writer import WriteResult, apply_change

FEATURE = "times"
PREP, COOK = "prepTime", "performTime"  # Mealie shows performTime as "Cook Time"; its cookTime is not on the page
FIELDS = {PREP: "prep time", COOK: "cook time"}
LONGEST = 24 * 60
SHOWN = 80  # characters of the recipe's words

_PREP, _COOK = r"prep(?:aration)?", r"cook(?:ing)?"
_NUM = r"\d{1,3}(?:\.(?:5|25|75)|\s*[¼½¾]|\s+(?:1/2|1/4|3/4))?"
_VALUE = re.compile(rf"(?:(?P<h>{_NUM})\s*(?:hours?|hrs?|h)(?![a-z])\.?(?:\s*(?:,|and|&)?\s*(?P<hm>[0-5]?\d)\s*(?:minutes?|mins?|m)\b\.?)?|(?P<m>\d{{1,3}})\s*(?:minutes?|mins?|m)\b\.?)\s*[.!]?", re.I)
_PARTS = {"¼": 0.25, "½": 0.5, "¾": 0.75, "1/4": 0.25, "1/2": 0.5, "3/4": 0.75}
# What a line of facts is made of. The names with "time" also count without a colon: "Prep Time 15 minutes Cook Time 1 hour".
_NAME = (rf"(?:(?:(?:{_PREP}|{_COOK}|total|active|inactive|additional|resting|rest|chill(?:ing)?)\s+time\b|(?:serves|makes|yields?)\b(?=\s*:?\s*\d))|"
         rf"(?:{_PREP}|{_COOK}|total|servings|portions|yields?|serves|makes|difficulty|level|course|cuisine|category|calories|author|source)(?=\s*[:=]))")
_FACT = re.compile(_NAME, re.I)
_BETWEEN = re.compile(rf"(?:\s*[|•·;,/–—-])?\s+(?={_NAME})|[|•·;]\s*(?={_NAME})", re.I)
_BULLET = re.compile(r"^\s*(?:[-–—•·>]+\s+|[•·]\s*)")
_LINE_END = re.compile(r"\n+|(?<=[.!?])\s+(?=[A-Z])")  # not before a number: "1 hr. 10 min."
_SAYS = {PREP: re.compile(rf"{_PREP}(?:\s+time\s*[:=–—-]?|\s*[:=])\s*", re.I), COOK: re.compile(rf"{_COOK}(?:\s+time\s*[:=–—-]?|\s*[:=])\s*", re.I)}
# Every place that gives this time in some way. One that is not read makes the others uncertain too.
_GIVES = r"\s*(?:\([^)]*\)\s*)?(?:[:=–—-]|\bis\b|\bof\b|(?=\d))"
_OTHER_COOKING = r"bak(?:e|ing)|roast(?:ing)?|grill(?:ing)?|fry(?:ing)?|simmer(?:ing)?|smok(?:e|ing)|brais(?:e|ing)|steam(?:ing)?|boil(?:ing)?|oven"
_ANYWHERE = {PREP: re.compile(rf"\b{_PREP}\s+times?\b{_GIVES}", re.I), COOK: re.compile(rf"\b(?:{_COOK}|{_OTHER_COOKING})\s+times?\b{_GIVES}", re.I)}
_BARE = {PREP: re.compile(rf"\b{_PREP}\s*[:=]\s*(?=\W*\d)", re.I), COOK: re.compile(rf"\b{_COOK}\s*[:=]\s*(?=\W*\d)", re.I)}
# The next words go on about the time: "Prep time: 15 minutes. Plus overnight", "Cook time: 10 minutes" and then "for the sauce"
_GOES_ON = re.compile(r"[a-z\d(+&¼½¾]|(?i:plus|and|or|then|overnight|per|each|to|extra|additional)\b")
# Words further on that can take it back, or say what it is about: "For the frosting only.", "Update: I now do 45 minutes."
_TAKES_BACK = re.compile(r"^(?:for|that|this|these|those|it|which|not|but|edit)\b|\b(?:only|just|update[ds]?|actually|original(?:ly)?)\b|\d", re.I)
_SENTENCE = re.compile(r"[.!?][\"'”’)]*$")
# What stands in front makes the times those of something else, or of another way to make it.
_NEUTRAL = re.compile(r"(?:recipe|cooking|the)?\s*(?:times?|timings?|notes?|info(?:rmation)?|details?|facts|summary|at a glance|overview|description)\s*:?", re.I)
_OTHER_WAY = re.compile(r"\b(?:version|variation|variant|alternative(?:ly)?|instead|option(?:al)?|if|double|triple|half|batch|reheat(?:ing)?|leftovers?|frozen|ahead|"
                        r"air[\s-]?fry(?:er|ing)?|instant pot|pressure cook(?:er|ing)?|multi[\s-]?cooker|slow[\s-]?cook(?:er|ing)?|crock[\s-]?pot|microwave|sous[\s-]?vide|"
                        r"grill|smoker)\b|^for the\b", re.I)


def missing(recipe: dict, field: str) -> bool:
    return not any((recipe.get(k) or "").strip() for k in ((field, "cookTime") if field == COOK else (field,)))


def _minutes(text: str) -> int | None:
    m = _VALUE.fullmatch(text.strip())
    if not m:
        return None
    if m["m"]:
        found = float(m["m"])
    else:
        number = re.fullmatch(r"(\d+(?:\.\d+)?)\s*(\S+)?", m["h"])
        found = 60 * (float(number[1]) + _PARTS.get(number[2] or "", 0))
        if m["hm"] and found % 60:  # "1.5 hours 10 minutes"
            return None
        found += int(m["hm"] or 0)
    return int(found) if found == int(found) and 0 < found <= LONGEST else None


def _plain(text: str) -> str:
    """Without its marks. A heading, and a line that is bold as a whole, gets a "#" in front, so that it is still seen as one."""
    text = re.sub(r"</?(?:strong|b)(?:\s[^<>]*)?>", "**", html.unescape(text), flags=re.I)
    text = re.sub(r"<h\d[^<>]*>", "\n# ", text, flags=re.I)
    text = re.sub(r"<br\s*/?>|</?(?:p|li|div|h\d|tr|ul|ol)(?:\s[^<>]*)?>", "\n", text, flags=re.I)
    text = re.sub(r"^\s*(?:\*\*|__)([^*_\n\d]+)(?:\*\*|__)\s*$", r"# \1", text, flags=re.M)
    text = re.sub(r"</?[a-z][^<>]*>|\*+|_{2,}", "", text, flags=re.I).replace("⁄", "/")
    return re.sub(r"[^\S\n]+", " ", text)


def _texts(recipe: dict) -> list[tuple[str, str, bool]]:
    """(heading, text, whether it is a step)"""
    out = [("", recipe.get("description") or "", False)]
    out += [((n or {}).get("title") or "", (n or {}).get("text") or "", False) for n in recipe.get("notes") or []]
    section = ""
    for s in recipe.get("recipeInstructions") or []:
        section = s.get("title") or section  # Mealie has a section's title on its first step only
        out.append((" ".join(filter(None, (section, s.get("summary")))), s.get("text") or "", True))
    return [(_plain(title).strip(), _plain(text), step) for title, text, step in out]


def _heading(line: str, name: str) -> bool:
    """It may be the name of a part ("Frosting", "Day 1"): what is not a sentence counts as one, and so does "Frosting."."""
    bare = line.strip("# ")
    if _NEUTRAL.fullmatch(bare) or bare.rstrip(".:! ").casefold() == name.strip().casefold():
        return False
    return line.startswith("#") or not _SENTENCE.search(bare) or bare.endswith(".") and len(bare.split()) <= 2


def _read(field: str, title: str, text: str, step: bool, name: str) -> tuple[list[tuple[int, str]], int]:
    """(what this text says: minutes and words, how many places give this time in some way)"""
    if _SAYS[field].fullmatch(title + ":"):  # a note "Prep time" with "15 minutes" in it
        title, text = "", f"{title}: {text}"
    places = len(_ANYWHERE[field].findall(f"{title}\n{text}")) + (0 if step else len(_BARE[field].findall(text)))
    lines = [x for x in (_BULLET.sub("", line).strip() for line in _LINE_END.split(text)) if x]
    pieces = [[p.strip() for p in _BETWEEN.split(line) if p.strip()] for line in lines]
    facts = [bool(p) and all((m := _FACT.match(x)) and x[m.end():].strip(" :=") for x in p) for p in pieces]  # not "Prep time / cook time: 10 minutes"
    if not places or title and not _NEUTRAL.fullmatch(title) or step and not all(facts):  # a step with something to do in it has its own time
        return [], places
    found = []
    for n, line in enumerate(lines):
        before = [x for x, fact in zip(lines[:n], facts) if not fact]
        others = {m[0].lower() for x in before for m in _OTHER_WAY.finditer(x)}
        goes_on = n + 1 < len(lines) and not facts[n + 1] and _GOES_ON.match(lines[n + 1])
        goes_on = goes_on or any(_TAKES_BACK.search(x) for x, fact in zip(lines[n + 1:], facts[n + 1:]) if not fact)
        if not facts[n] or goes_on or any(_heading(x, name) for x in before) or any(o not in name.lower() for o in others):
            continue
        for piece in pieces[n]:
            if (m := _SAYS[field].match(piece)) and (minutes := _minutes(piece[m.end():])):
                found.append((minutes, piece))
    return found, places


def stated(recipe: dict, field: str) -> tuple[str, str] | None:
    """(the time as Mealie's own import writes it, the recipe's words), or None when it says none, or not for certain."""
    found, places = [], 0
    for title, text, step in _texts(recipe):
        says, some = _read(field, title, text, step, recipe.get("name") or "")
        found, places = found + says, places + some
    if len({minutes for minutes, _ in found}) != 1 or len(found) != places:
        return None
    total = durations(recipe.get("totalTime") or "")
    if total and found[0][0] > sum(total):
        return None
    return words(found[0][0] * 60), found[0][1][:SHOWN]


def to_fill(recipe: dict) -> dict[str, list[str]]:
    """{field: [time, words]} for the empty ones that the recipe says itself."""
    return {field: list(says) for field in FIELDS if missing(recipe, field) and (says := stated(recipe, field))}


def apply(client: MealieClient, store: SnapshotStore, recipe: dict, field: str, time: str, *, now: Callable = utc_now) -> WriteResult:
    """Only this one field changes; undo works. The caller looked whether it is empty and the recipe still says ``time``."""
    result = apply_change(client, store, recipe, {field: time}, feature=FEATURE, now=now)
    still_fits(SuggestionStore(store.root.parent), recipe, result)
    return result
