"""Is everything the recipe wrote still there after parsing?

``lines.decide_line`` checks that what the parser found is in the line. This module checks the
other way round: every number and every word of the line must be in the new amount, unit, food
or note. A parser can be very sure of itself and still drop "red" from "red wine vinegar", or
read "1 1/2 cups" as 1 cup. Such a line stays as text and the recipe gets the review tag.

Pure logic: no network.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass

from .amounts import amount
from .catalog import FRACTIONS, Catalog, word_variants

# Words that may disappear without changing what the line means.
IGNORED = frozenset("""
    a an the of and or plus in on for to with at from as by is x
    about approximately approx around roughly
    de du des d la le les l di del
""".split())

_WORD_VALUES = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8, "nine": 9,
                "ten": 10, "eleven": 11, "twelve": 12, "half": 0.5, "quarter": 0.25, "dozen": 12, "couple": 2, "few": 3}
_MULTIPLIERS = ("half", "quarter", "dozen")
_ARTICLES = ("a", "an")

_NUMBER = re.compile(
    r"(?P<whole>\d+)(?:\s*(?:and|&)\s*|\s*)(?P<char>[" + FRACTIONS + r"])"
    r"|(?P<whole2>\d+)(?:\s+(?:and|&)\s+|\s+)(?P<top>\d+)\s*/\s*(?P<bottom>\d+)"
    r"|(?P<top2>\d+)\s*/\s*(?P<bottom2>\d+)"
    r"|(?P<char2>[" + FRACTIONS + r"])"
    r"|(?P<thousands>\d{1,3}(?:,\d{3})+)(?!\d)"
    r"|(?P<plain>\d+(?:[.,]\d+)?|\.\d+)"
    r"|(?<![^\W_])(?P<word>" + "|".join(_ARTICLES + tuple(_WORD_VALUES)) + r")(?![^\W_])", re.IGNORECASE)
_WORD = re.compile(r"[^\W_]+")
# What stands right before a second amount: "2 cups + 2 tablespoons", "1 cup plus 1 tbsp".
_ADDED = re.compile(r"(?:\+|&|\bplus\b|\band\b)\s*(?:(?:an?\s+)?(?:about|another|additional|extra)\s*)?$", re.IGNORECASE)


@dataclass(frozen=True)
class Number:
    value: float
    start: int
    end: int
    word: str = ""  # lower case, when written as a word

    @property
    def article(self) -> bool:
        return self.word in _ARTICLES


@dataclass
class Result:
    problem: str | None = None
    lost_words: tuple[str, ...] = ()


def _plain(text: str) -> str:
    return (text or "").replace("\u2044", "/").replace("\u2215", "/")


def numbers(text: str) -> list[Number]:
    """The amounts in a text, in order; "1 1/2", "1½" and "1 and 1/2" are one number."""
    out = []
    for m in _NUMBER.finditer(_plain(text)):
        g = m.groupdict()
        word = (g["word"] or "").lower()
        try:
            if word:
                value = 1 if word in _ARTICLES else _WORD_VALUES[word]
            elif g["char"]:
                value = int(g["whole"]) + unicodedata.numeric(g["char"])
            elif g["whole2"]:
                value = int(g["whole2"]) + int(g["top"]) / int(g["bottom"])
            elif g["top2"]:
                value = int(g["top2"]) / int(g["bottom2"])
            elif g["char2"]:
                value = unicodedata.numeric(g["char2"])
            elif g["thousands"]:
                value = int(g["thousands"].replace(",", ""))
            else:
                value = float(g["plain"].replace(",", "."))
        except ZeroDivisionError:
            value = -1.0  # "1/0": matches no amount, so the line is not accepted
        out.append(Number(float(value), m.start(), m.end(), word))
    return out


def same_amount(a: float, b: float) -> bool:
    return abs(a - b) < 0.01  # Mealie may keep 1/3 as 0.333


def _words(text: str, without: list[Number]) -> list[str]:
    """The words of a text in order, lower case and without accents, leaving out some numbers."""
    text = _plain(text)
    for n in reversed(without):
        text = text[:n.start] + " " + text[n.end:]
    text = unicodedata.normalize("NFKD", text)
    text = "".join(c for c in text if not unicodedata.combining(c))
    return _WORD.findall(text.casefold())


def _digits(found: list[Number]) -> list[Number]:
    return [n for n in found if not n.word]


def _first_amount(text: str, found: list[Number]) -> Number | None:
    """The number the amount must be: the first one, one in brackets only if there is no other."""
    real = [n for n in found if not n.article]
    outside = [n for n in real if text.count("(", 0, n.start) <= text.count(")", 0, n.start)]
    return (outside or real or [None])[0]


def _used_for(qty: float, text: str, found: list[Number]) -> list[Number] | None:
    """The numbers in the line that make up the amount, or None if it is not the line's amount."""
    first = _first_amount(text, found)
    starts = [n for n in found if n is first or (n.article and (first is None or n.start < first.start))]
    for n in starts:
        at = found.index(n)
        for other in found[at + 1:at + 3]:
            between = text[n.end:other.start].casefold().split()
            if other.word in _MULTIPLIERS and between in ([], ["a"], ["of", "a"]) \
                    and same_amount(qty, n.value * other.value):
                return [n, other]
            if other.word in ("half", "quarter") and between in (["and"], ["and", "a"]) \
                    and same_amount(qty, n.value + other.value):
                return [n, other]
        if same_amount(qty, n.value):
            return [n]
    return None


def _second_amount(text: str, first_end: int, rest: list[Number], food_words: set[str]) -> str | None:
    """"2 cups + 2 tablespoons flour": Mealie keeps one amount, so 2 cups would be too little.

    "2 tablespoons butter, plus 1 tablespoon for the pan" is fine: the rest goes to the note.
    """
    for n in rest:
        if n.article or n.start < first_end:
            continue
        joined = _ADDED.search(text[:n.start])
        if not joined or joined.start() < first_end:
            continue
        between = text[first_end:joined.start()]
        cut = max(between.rfind(c) for c in ",;(")
        before_cut = set(_words(between[:cut], [])) if cut >= 0 else set()
        if not any(word_variants(w) & before_cut for w in food_words):
            return "the line adds two amounts and Mealie would keep only the first"
    return None


def check(text: str, *, qty: float, unit: dict | None, food_names: list[str], notes: list[str], catalog: Catalog,
          food_words_from: str = "", range_written: str = "") -> Result:
    """``food_names``: every name of the linked food; ``notes``: all other text the new line keeps.

    ``food_words_from``: the food's name when it is only in the note. ``range_written``: the range
    an amount was chosen from ("4-5"); the caller already keeps it in the note.
    """
    text = _plain(text)
    found = numbers(text)

    # 1. the amount
    used: list[Number] = []
    amount_end = 0
    if range_written:
        amount_end = max(text.find(_plain(range_written)), 0) + len(range_written)
    elif qty:
        match = _used_for(qty, text, found)
        if match is None:
            return Result(f"the parser's amount ({amount(qty, unit)}) is not the amount in the line")
        used, amount_end = match, match[-1].end

    # 2. the unit right after the amount
    if amount_end and not (used and used[-1].article):
        named = catalog.units_at_start(text[amount_end:])
        in_food = set()
        for name in food_names + [food_words_from]:
            in_food.update(_words(name, []))
        if named and (unit is None or unit["id"] not in {u["id"] for u in named}):
            name = named[0]["name"]
            unit_words = {w for u in named for f in catalog.unit_forms(u) for w in _words(f, [])}
            if unit is not None:
                return Result(f"the amount in the line is in {name!r}, the parser says {unit['name']!r}")
            if not unit_words & in_food:
                return Result(f"the line has the unit {name!r} but the parser found none")

    # 3. a second amount
    rest = [n for n in found if n not in used]
    food_words = {w for name in (food_names or [food_words_from]) for w in _words(name, [])}
    if amount_end:
        problem = _second_amount(text, amount_end, rest, food_words)
        if problem:
            return Result(problem)

    # 4. every other number
    unit_names = catalog.unit_forms(unit) if unit else []
    kept = [n.value for t in notes for n in _digits(numbers(t))]
    also = [n.value for t in food_names + unit_names for n in _digits(numbers(t))]
    for n in _digits(rest):
        hit = next((v for v in kept if same_amount(v, n.value)), None)
        if hit is not None:
            kept.remove(hit)
        elif not any(same_amount(v, n.value) for v in also):
            return Result(f"the number {text[n.start:n.end].strip()!r} in the line would be lost")

    # 5. every other word
    known: set[str] = set()
    for t in notes + food_names + unit_names:
        known.update(_words(t, _digits(numbers(t))))
    for n in rest:  # "one 14 oz can": the parser may write 1 in the note
        if n.word and not n.article and any(same_amount(v, n.value) for v in kept):
            known.add(n.word)
    lost = []
    for w in _words(text, used + _digits(rest)):
        if w not in IGNORED and w not in lost and not (word_variants(w) & known):
            lost.append(w)
    return Result(None, tuple(lost))
