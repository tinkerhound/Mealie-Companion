"""How many servings a recipe says it has, in its own words: "Serves 4 to 6" -> 4. Plain rules, no AI.

For recipes without servings, which Mealie can't scale. It is only a suggestion: the page What's missing shows the words, and a
person presses the button. The lower number of a range, and none when the recipe says two different ones.
"""

from __future__ import annotations

import html
import re
from typing import Callable

from .cleanup_feature import SuggestionStore
from .measure_feature import still_fits
from .mealie import MealieClient
from .mixed_numbers import FRACTION, joined
from .store import SnapshotStore, utc_now
from .writer import WriteResult, apply_change

FEATURE = "servings"
MOST = 100
SHOWN = 80  # characters of the recipe's words
_WORDS = {w: n for n, w in enumerate("one two three four five six seven eight nine ten eleven twelve".split(), 1)}
_N = rf"(?P<n>\d+|{'|'.join(_WORDS)})(?![\d.,/]*\d|\s*[½¼¾⅓⅔]|\s+(?:and\s+)?(?:\d+\s*[/⁄]|a\s+half))"
_TO = rf"(?:\s*(?:-|–|—|to|or)\s*(?:\d+|{'|'.join(_WORDS)}))?"
_ABOUT = r"(?:\s+(?:about|around|approximately|up to|at least|roughly))?"
_PEOPLE = r"(?:people|persons?|adults|guests|servings?|portions?)"
_EATERS = r"(?:kids|child(?:ren)?|toddlers|teen(?:ager)?s|eaters?|diners|friends|men|women|persons?|folks|mouths)"
_LABEL = r"(?:prep(?:aration)?|cook(?:ing)?|total|active|ready|time|difficulty|level|course|cuisine|calories|ingredients|method|directions|instructions)"
# What may follow the number, so that it counts people: "serves 2 dozen", "serves 2 purposes" and "serving size: 1 bar" don't.
_END = (rf"(?=\s*(?:$|[.,;:!()\]|/]|[-–—]\s*[^\W\d]|(?:\w+\s+)?{_PEOPLE}\b|(?:\w+\s+)?{_EATERS}\b|{_LABEL}(?:\s+(?:time|in))?\s*:|(?:as|generously|comfortably|easily|modestly|with|for|and|"
        r"or|at|in|when|depending|hungry)\b))(?!\s*(?:\w+\s+)?(?:dozen|hundred|thousand)\b)"
        r"(?!\s*(?:-|–|—|to|or)\s*\d)")
_SAYS = [re.compile(p, re.I) for p in (
    rf"\b(?:serves|feeds)\b\s*:?{_ABOUT}\s*{_N}{_TO}\b{_END}",
    rf"\b(?:servings|portions)\s*[:=]\s*{_N}{_TO}\b{_END}",
    rf"\bserving size\s*[:=]\s*{_N}{_TO}\s+(?:people|persons?|adults|guests|servings|portions)\b",
    rf"\b(?:makes|yields?|enough for|recipe (?:is )?for)\b\s*:?{_ABOUT}\s*{_N}{_TO}\s+(?!(?:dozen|hundred|thousand|half)\b)(?:\w+\s+)?{_PEOPLE}\b",
)]
# The whole of Mealie's own field for it, "4 servings" or "4-6 people"
_YIELD = re.compile(rf"^\s*{_N}{_TO}\s+{_PEOPLE}\s*$", re.I)
_AND_A_PART = re.compile(rf"\s*(?:(?:-|–|—|to|or|and|&)\s*)?(?:an?\s+)?(?:\d+\s*)?{FRACTION}|\s+and\s+a\s+half\b", re.I)  # "Serves 1 1/2"
_OF_TWO = re.compile(rf"(?P<fraction>{FRACTION})|\d+\s*/\s*(?P<second>\d+)", re.I)  # "Serves 4 / 6", but "Serves 3 / 4" can be a part
_AND_OTHERS = re.compile(rf"(?:\s+\w+){{1,2}}\s*(?:\band\b|&|\+|\bplus\b)\s*(?:\d|(?:{'|'.join(_WORDS)})\b)", re.I)  # "Serves 2 adults and 2 kids"
_NOT = re.compile(r"\b(?:double|triple|halve|half|doubled|tripled|halved|scale|batch(?:es)?|if)\b|\bper serving\b", re.I)
_SENTENCE = re.compile(r"(?<=[.!?;])\s+|\n+")


def _texts(recipe: dict) -> list[str]:
    return [recipe.get("description") or "", *((n or {}).get(k) or "" for n in recipe.get("notes") or [] for k in ("title", "text")),
            *(s.get("text") or "" for s in recipe.get("recipeInstructions") or [])]


def missing(recipe: dict) -> bool:
    return not recipe.get("recipeServings") and not recipe.get("recipeYieldQuantity")


def stated(recipe: dict) -> tuple[int, str] | None:
    """(the number, the recipe's words), or None when it says none, or more than one."""
    found: list[tuple[int, str]] = []
    if m := _YIELD.match(recipe.get("recipeYield") or ""):
        found.append((_number(m["n"]), m[0].strip()))
    for text in _texts(recipe):
        for sentence in _SENTENCE.split(re.sub(r"<[^>]+>|\*\*|__", " ", joined(html.unescape(text)))):
            if _NOT.search(sentence):
                continue
            found += [(_number(m["n"]), " ".join(m[0].split())) for p in _SAYS for m in p.finditer(sentence)
                      if not _AND_A_PART.match(sentence, m.end("n")) and not _AND_A_PART.match(sentence, m.end()) and not _AND_OTHERS.match(sentence, m.end("n"))
                      and not ((two := _OF_TWO.match(sentence, m.start("n"))) and (two["fraction"] or int(two["second"]) <= int(m["n"])))]
    if len({n for n, _ in found}) != 1 or not 1 <= found[0][0] <= MOST:
        return None
    return found[0][0], found[0][1][:SHOWN]


def _number(text: str) -> int:
    return _WORDS.get(text.lower()) or int(text)


def apply(client: MealieClient, store: SnapshotStore, recipe: dict, number: int, *, now: Callable = utc_now) -> WriteResult:
    """Only the servings change; undo works. The caller looked whether the recipe still says ``number``."""
    result = apply_change(client, store, recipe, {"recipeServings": number}, feature=FEATURE, now=now)
    still_fits(SuggestionStore(store.root.parent), recipe, result)
    return result
