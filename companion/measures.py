"""The other system of measurement, worked out here and never by the AI: "350°F" becomes "350°F (175°C)".

Only text and numbers, nothing about Mealie: ``measure_feature.py`` puts the result in a recipe.

- The original always stays, in front. When it is not certain what something means ("350 degrees", "9x13 pan",
  "1,5 kg"), or the other one is there already, nothing is added: a missing bracket is better than a wrong one.
- Teaspoons and tablespoons are the same everywhere, so they get nothing.
- Cups become millilitres, never grams: that needs the weight of each food.
- Rounded as in a kitchen: ovens to 5 degrees. Below 300°F (150°C) to 1 degree, because there it can be the inside of
  meat or a sugar syrup, where a few degrees matter.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass
from typing import Any, Mapping

METRIC, US, BOTH = "metric", "us", "both"  # which one to add; both = the other one, whichever the recipe has
DIRECTIONS = (BOTH, METRIC, US)

# unit as written (lower case) -> (kind, system, how many grams, millilitres or centimetres)
_CUP = 240.0
_OF: dict[str, tuple[str, str, float]] = {}
for _words, _what in (
        ("ounce ounces oz", ("weight", US, 28.3495)), ("pound pounds lb lbs", ("weight", US, 453.592)),
        ("gram grams gramme grammes g gr", ("weight", METRIC, 1.0)), ("kilogram kilograms kilo kilos kg", ("weight", METRIC, 1000.0)),
        ("cup cups", ("volume", US, _CUP)), ("pint pints pt", ("volume", US, 473.176)), ("quart quarts qt", ("volume", US, 946.353)),
        ("gallon gallons gal", ("volume", US, 3785.41)),
        ("milliliter milliliters millilitre millilitres ml", ("volume", METRIC, 1.0)),
        ("deciliter deciliters decilitre decilitres dl", ("volume", METRIC, 100.0)),
        ("liter liters litre litres l", ("volume", METRIC, 1000.0)),
        ("inch inches", ("length", US, 2.54)), ("centimeter centimeters centimetre centimetres cm", ("length", METRIC, 1.0)),
        ("millimeter millimeters millimetre millimetres mm", ("length", METRIC, 0.1))):
    for _w in _words.split():
        _OF[_w] = _what
for _w in ("fluid ounce", "fluid ounces", "fl oz", "fl. oz", "fl. oz.", "floz"):
    _OF[_w] = ("volume", US, 29.5735)

# Nothing to add to these, but "1 cup plus 2 tablespoons (150 g)" belongs together.
_SPOONS = {w: size for words, size in (("teaspoon teaspoons tsp tsps", 5.0), ("tablespoon tablespoons tbsp tbsps tbs", 15.0)) for w in words.split()}

# For an ingredient line: true for any number of servings.
_RULES = {("weight", 28.3495): "1 oz = 28 g", ("weight", 453.592): "1 lb = 454 g", ("weight", 1.0): "100 g = 3.5 oz",
          ("weight", 1000.0): "1 kg = 2.2 lb", ("volume", _CUP): "1 cup = 240 ml", ("volume", 473.176): "1 pint = 475 ml",
          ("volume", 946.353): "1 quart = 945 ml", ("volume", 3785.41): "1 gallon = 3.8 l", ("volume", 29.5735): "1 fl oz = 30 ml",
          ("volume", 1.0): "100 ml = 3.4 fl oz", ("volume", 100.0): "1 dl = 3.4 fl oz", ("volume", 1000.0): "1 l = 4.2 cups"}

_VULGAR = {"¼": 1 / 4, "½": 1 / 2, "¾": 3 / 4, "⅓": 1 / 3, "⅔": 2 / 3, "⅛": 1 / 8, "⅜": 3 / 8, "⅝": 5 / 8, "⅞": 7 / 8,
           "⅕": 1 / 5, "⅙": 1 / 6}
_V = "[" + "".join(_VULGAR) + "]"
_NUM = rf"(?:\d{{1,3}}(?:,\d{{3}})+(?![\d,])|\d+\s?{_V}|{_V}|\d+\s+\d+/\d+|\d+/\d+|\d+(?:\.\d+)?)"
_RANGE = rf"(?P<{{0}}1>{_NUM})(?:(?:-(?=\s*(?:to|or)\b))?\s*(?:-|–|—|\bto\b|\bor\b)\s*(?P<{{0}}2>{_NUM}))?"
_START = r"(?<![\w.,°º˚×-])(?<!\d/)"  # not inside another number, word, size or fraction
_UNITS = "|".join(sorted((re.escape(u) for u in (*_OF, *_SPOONS)), key=len, reverse=True))
_SIDE = rf"(?:{_NUM})"
_ONE = re.compile(
    rf"{_START}(?:"
    rf"{_RANGE.replace('{0}', 't')}\s*(?:[°º˚]\s*|\s?degrees?\s+|\s?deg\.?\s+)?(?P<scale>fahrenheit|celsius|centigrade|[FC])\b"
    rf"|(?P<a>{_SIDE})\s*(?P<q1>[\"”″]|-(?=\s*by\b))?\s*(?:x|×|\bby\b)\s*(?P<b>{_SIDE})(?:\s*(?P<q2>[\"”″]|-(?=\s*by\b))?\s*(?:x|×|\bby\b)\s*(?P<c>{_SIDE}))?"
    rf"(?:[\s-]*(?P<dim>inch(?:es)?|cm|centimet(?:er|re)s?|in\.)(?!\w)|\s*(?P<quote>[\"”″]))"
    rf"|{_RANGE.replace('{0}', 'n')}[\s-]*(?P<unit>{_UNITS})(?![\w°º˚])"
    rf")", re.I)
_URL = re.compile(r"(?:https?://|www\.)\S+", re.I)
_TOGETHER = re.compile(r"(?:\s|[()\[/=~≈+]|\bplus\b|\babout\b|\bapprox(?:imately)?\b\.?|\broughly\b)*", re.I)
_ABOUT = r"(?:\s|\babout\b|\bapprox(?:imately)?\b\.?|\broughly\b)*"
_TIMES = r"\s*\d+\s*[x×]\s*"  # "2 pounds (2 x 450 g)"
# "3 pounds of the beef (trimmed, 905 g)": a bracket a few words on is still about the amount, "beef and carrots (200 g)" is not
_NEAR = re.compile(rf"\.?(?:\s+(?!(?:and|or|with|plus|to|into|in|on|over|for|then)\b)[^\W\d_][\w'’-]*){{0,4}}\s*[(\[]"
                   rf"(?:\s*[^\W\d_]+,|\s*that is\b|{_TIMES})?{_ABOUT}", re.I)
_SUM = re.compile(r"\s*(?:\+|\b(?:plus|and)\b)?\s*", re.I)
# Behind a size: then it is of one piece or one pack, or the depth of a pan.
_EACH = re.compile(r"\b(?:each|per|apiece|cans?|tins?|jars?|pack(?:age|et)?s?|bags?|box(?:es)?|bottles?|containers?|cartons?|tubs?|blocks?|"
                   r"fan|deep|high|tall|thick)\b", re.I)
_MORE = re.compile(r"=|\b(?:for|more|extra|reserved|plus)\b", re.I)  # another amount, or a rule: "1 lb = 454 g"
_BETWEEN = re.compile(r"(?:\s|[(\[/,;=~≈-]|\bor\b|\babout\b|\bapprox(?:imately)?\b\.?|\broughly\b)*", re.I)


def _value(text: str) -> float:
    text = text.strip().replace(",", "")
    if text[-1] in _VULGAR:
        return (float(text[:-1]) if text[:-1].strip() else 0.0) + _VULGAR[text[-1]]
    total = 0.0
    for part in text.split():
        top, _, bottom = part.partition("/")
        if bottom and not float(bottom):
            raise ValueError("a fraction of nothing")
        total += float(top) / float(bottom) if bottom else float(top)
    return total


def _values(first: str, second: str | None) -> list[float]:
    """One number, or the two of a range. Raises ValueError when it is not clear what is meant."""
    values = [_value(first)] + ([_value(second)] if second else [])
    if len(values) == 2 and values[1] <= values[0]:
        if values[1] < 1 and values[0] == int(values[0]) and ("/" in second or second in _VULGAR):
            values = [values[0] + values[1]]  # "1-1/2 cups"
        else:
            raise ValueError("not a range")
    if not values[0] > 0:
        raise ValueError("nothing")
    return values


# --- rounding and words ------------------------------------------------------------------------------

def _near(value: float, step: float) -> float:
    return math.floor(value / step + 0.5) * step


def _plain(value: float) -> str:
    return f"{round(value, 2):g}" if value < 100000 else f"{value:.0f}"


def _fraction(value: float) -> str:
    whole = int(value + 1e-9)
    rest = value - whole
    for top, bottom in ((1, 8), (1, 4), (1, 3), (3, 8), (1, 2), (5, 8), (2, 3), (3, 4), (7, 8)):
        if abs(rest - top / bottom) < 0.001:
            return f"{whole} {top}/{bottom}" if whole else f"{top}/{bottom}"
    return _plain(value)


def _range(texts: list[str], unit: str, gap: str = " ") -> str:
    return "-".join(dict.fromkeys(texts)) + gap + unit


def _small_or_five(v: float) -> str:
    return _plain(_near(v, 1) if v >= 1 and v < 50 else _near(v, 5) if v >= 50 else round(v, 1))


def _metric(kind: str, values: list[float]) -> str:
    """``values`` in grams, millilitres or centimetres."""
    top = max(values)
    if kind == "length":
        return _range([_plain(_near(v, 1) if v >= 5 else round(v, 1)) for v in values], "cm")
    small, big = ("g", "kg") if kind == "weight" else ("ml", "l")
    if top >= 1000:
        return _range([_plain(_near(v / 1000, 0.05)) for v in values], big)
    return _range([_small_or_five(v) for v in values], small)


def _cups(ml: float) -> float | None:
    """In a measuring cup's own parts, if that is close enough."""
    best = min((int(ml / _CUP) + part for part in (0, 1 / 4, 1 / 3, 1 / 2, 2 / 3, 3 / 4, 1)), key=lambda c: abs(c * _CUP - ml))
    return best if best and abs(best * _CUP - ml) <= 0.06 * ml else None


def _us(kind: str, values: list[float]) -> str:
    top = max(values)
    if kind == "length":
        step = 0.125 if top < 1.5 else 0.25 if top < 10 else 0.5
        inches = [max(_near(v / 2.54, step), 0.125) for v in values]
        return _range([_fraction(v) for v in inches], "inch" if inches[-1] <= 1 else "inches")
    if kind == "weight":
        if top >= 453:
            return _range([_plain(round(v / 453.592, 1)) for v in values], "lb")
        return _range([_plain(_near(v / 28.3495, 0.5) if v >= 28 else round(v / 28.3495, 1)) for v in values], "oz")
    if top < 15:
        return _range([_fraction(max(_near(v / 5, 0.25), 0.25)) for v in values], "tsp")
    if top < 60:
        return _range([_fraction(max(_near(v / 15, 0.5), 0.5)) for v in values], "tbsp")
    cups = [_cups(v) for v in values]
    if all(cups):
        return _range([_fraction(c) for c in cups], "cup" if cups[-1] <= 1 else "cups")
    return _range([_plain(_near(v / 29.5735, 0.5)) for v in values], "fl oz")


def _degrees(values: list[float], scale: str) -> str:
    if scale == "f":
        out = [(v - 32) * 5 / 9 for v in values]
        return _range([_plain(_near(c, 5 if v >= 300 else 1)) for c, v in zip(out, values)], "°C", "")
    out = []
    for v in values:
        f = v * 9 / 5 + 32
        oven = _near(f, 25)  # the marks on an oven
        out.append(_near(f, 1) if v < 150 else oven if abs(oven - f) <= 6 else _near(f, 5))
    return _range([_plain(f) for f in out], "°F", "")


def _wanted(system: str, add: str) -> bool:
    return add == BOTH or add != system


# --- in a text -----------------------------------------------------------------------------------------

@dataclass(frozen=True)
class _Found:
    """A measurement in a text."""
    match: re.Match
    kind: str
    system: str
    other: str  # in the other system; "" = nothing to add (spoons)
    values: tuple[float, ...] = ()  # weight in grams, volume in millilitres

    @property
    def group(self) -> str:
        """A cup of flour and 120 g of flour can both say how much, so they count as the same."""
        return "amount" if self.kind in ("weight", "volume") else self.kind


def _look(m: re.Match) -> _Found | None:
    """None: it is not certain what it means, or it is nothing in a kitchen."""
    try:
        if m["scale"]:
            scale = m["scale"][0].lower()
            values = _values(m["t1"], m["t2"])
            if values[0] < (90 if scale == "f" else 30):  # "2 C sugar" are cups
                return None
            return _Found(m, "temperature", US if scale == "f" else METRIC, _degrees(values, scale))
        if m["a"]:
            sides = [_value(s) for s in (m["a"], m["b"], m["c"]) if s]
            metric = bool(m["dim"]) and m["dim"].lower().startswith("c")
            if min(sides) <= 0:
                return None
            if metric:
                return _Found(m, "length", METRIC, "x".join(_fraction(_near(s / 2.54, 0.5)) for s in sides) + " inches")
            return _Found(m, "length", US, "x".join(_plain(_near(s * 2.54, 1)) for s in sides) + " cm")
        unit = " ".join(m["unit"].lower().split())
        values = _values(m["n1"], m["n2"])
        if unit in _SPOONS:
            return _Found(m, "volume", US, "", tuple(v * _SPOONS[unit] for v in values))
        kind, system, size = _OF[unit]
        values = [v * size for v in values]
    except (ValueError, OverflowError, KeyError):
        return None
    return _Found(m, kind, system, _metric(kind, values) if system == US else _us(kind, values), tuple(values))


def _all(text: str) -> list[_Found | None]:
    links = [m.span() for m in _URL.finditer(text)]
    return [_look(m) for m in _ONE.finditer(text) if not any(a <= m.start() < b for a, b in links)]


@dataclass(frozen=True)
class Pair:
    """An amount in two sizes, as written: "3 pounds", "905 g"."""
    first: str
    second: str
    at: int  # where the second one starts
    other: str  # what the second one would be if it were made now


def _behind(text: str, found: _Found) -> str:
    """What a bracket says after a size in it, or else the next word."""
    before, end = text[:found.match.start()], found.match.end()
    inside = before.count("(") > before.count(")") or before.count("[") > before.count("]")
    return re.match(r"[^)\],;]*" if inside else r"\W*\w*", text[end:])[0]


def _a_few_words_on(text: str, before: _Found, this: _Found) -> bool:
    gap = text[before.match.end():this.match.start()]
    return len(gap) < 60 and bool(_NEAR.fullmatch(gap)) and not _EACH.search(gap + _behind(text, this))


def pairs(text: str) -> list[Pair]:
    """The amounts that are there in both systems. Whether the two say the same is not looked at."""
    found, out, second = _all(text), [], -1
    for i, this in enumerate(found):
        before = found[i - 1] if i else None
        if not this or not before or second == i - 1 or this.group != before.group or this.system == before.system:
            continue
        gap = text[before.match.end():this.match.start()]
        if not (len(gap) < 25 and _BETWEEN.fullmatch(gap.lstrip(".")) or _a_few_words_on(text, before, this)):
            continue
        second, start = i, i - 1
        while start and (more := found[start - 1]) and (more.group, more.system) == (before.group, before.system) \
                and _SUM.fullmatch(text[more.match.end():found[start].match.start()]):
            start -= 1  # "1 cup plus 2 tablespoons (270 ml)"
        judge = not _EACH.search(_behind(text, this)) and not re.search(rf"{_TIMES}$", gap)
        if judge and not re.search(r"(?:\bplus|\+)\s*$", text[:found[start].match.start()], re.I):
            out.append(Pair(" plus ".join(f.match.group() for f in found[start:i]), this.match.group(), this.match.start(), before.other))
    return out


def _said_twice(text: str, found: list[_Found | None]) -> set[int]:
    """Which ones have the other system beside them already: "350°F/180°C", "1 cup (120 g)", "1 cup (8 oz / 225 g)"."""
    out: set[int] = set()
    chain: list[int] = []  # what belongs together: brackets and slashes, "1 cup plus 2 tablespoons (150 g)"

    def close() -> None:
        if len({found[i].system for i in chain}) > 1:
            out.update(chain)
        chain.clear()

    for i, this in enumerate(found):
        before = found[i - 1] if i else None
        if this and before and this.group == before.group:
            gap = text[before.match.end():this.match.start()].lstrip(".")
            near = len(gap) < 25 and _BETWEEN.fullmatch(gap.lstrip(")"))
            if this.system != before.system and (near or _a_few_words_on(text, before, this)):
                out.update((i - 1, i))
            if not (_TOGETHER.fullmatch(gap) and len(gap) < 25):
                close()
        else:
            close()
        if this:
            chain.append(i)
    close()
    return out


def add_other(text: str, add: str = BOTH) -> str:
    """The text with the other system behind each measurement, in brackets."""
    found = _all(text)
    twice = _said_twice(text, found)
    out, at = [], 0
    for i, this in enumerate(found):
        if this is None or not this.other or i in twice or not _wanted(this.system, add):
            continue
        end = this.match.end()
        # "8 oz. cream cheese": the dot belongs to the unit, unless it ends the sentence.
        if this.match["unit"] and text[end:end + 1] == "." and re.match(r"\.\s+[^\sA-Z]", text[end:]):
            end += 1
        before = text[:this.match.start()]
        inside = before.count("(") > before.count(")")
        out += [text[at:end], f" / {this.other}" if inside else f" ({this.other})"]
        at = end
    return "".join(out) + text[at:]


# --- of an ingredient ----------------------------------------------------------------------------------

def _unit_of(unit: Mapping[str, Any] | None, spoons: bool = False) -> tuple[str, str, float] | None:
    for key in ("name", "pluralName", "abbreviation", "pluralAbbreviation"):
        word = " ".join(str((unit or {}).get(key) or "").lower().split())
        found = _OF.get(word) or _OF.get(word.rstrip("."))
        if spoons and word.rstrip(".") in _SPOONS:
            return "volume", US, _SPOONS[word.rstrip(".")]
        if found and found[0] != "length":
            return found
    return None


def rule_for(unit: Mapping[str, Any] | None, add: str = BOTH) -> str:
    """"1 lb = 454 g", or "" for a unit that needs nothing."""
    found = _unit_of(unit)
    return _RULES[(found[0], found[2])] if found and _wanted(found[1], add) else ""


def other_amount(quantity: Any, unit: Mapping[str, Any] | None, add: str = BOTH) -> str:
    """"905 g" for 2 pounds, or ""."""
    found = _unit_of(unit)
    if not found or not _wanted(found[1], add) or isinstance(quantity, bool) or not isinstance(quantity, (int, float)) or quantity <= 0:
        return ""
    return (_metric if found[1] == US else _us)(found[0], [quantity * found[2]])


def _on_its_own(text: str, this: _Found) -> bool:
    """"905 g", "(905 g, trimmed)", "lean, about 905 g": the amount itself. Not "plus 50 g for the top" or "or 500 g turkey"."""
    before = re.split(r"[(\[,;/]", text[:this.match.start()])[-1]
    after = re.split(r"[()\[\],;/]", text[this.match.end():])[0]
    lead = re.fullmatch(rf"{_ABOUT}(or\b)?{_ABOUT}", before, re.I)
    return bool(lead) and not (lead[1] and after.strip()) and not _EACH.search(after) and not _MORE.search(after)


def says_other(quantity: Any, unit: Mapping[str, Any] | None, *texts: str) -> str | None:
    """Do the words around an ingredient give its amount in the other system already? "900 g" with 2 pounds, "120 g" with
    1 cup, "8 g" with 1 tablespoon. Not "plus 50 g for the top" with 8 ounces: that is another amount.
    None: they don't. "": they do. Else the size they give, which is not the same amount: "905 g" with 3 pounds."""
    found = _unit_of(unit, spoons=True)
    if not found or not isinstance(quantity, (int, float)):
        return None
    kind, system, size = found
    amount, wrong = quantity * size, None
    little = max(0.15 * amount, 2 if kind == "weight" else 1)
    for text in texts:
        for this in _all(text or ""):
            if not this or this.group != "amount" or this.system == system or not this.other:
                continue
            if this.kind != kind or any(abs(v - amount) <= little for v in this.values) \
                    or re.search(rf"{_TIMES}$", text[:this.match.start()]):
                return ""
            if wrong is None and _on_its_own(text, this):
                wrong = this.match.group()
    return wrong
