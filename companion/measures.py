"""The other sizes of a measurement, worked out here and never by the AI: "350°F" becomes "350°F (175°C)".

Only text and numbers, nothing about Mealie: ``measure_feature.py`` puts the result in a recipe.

- The original always stays, in front. When it is not certain what something means ("350 degrees", "9x13 pan",
  "1,5 kg"), or the other one is there already, nothing is added: a missing bracket is better than a wrong one.
- ``What`` says which ones: the other system, a smaller unit ("1.4 kg (1400 g)") and a bigger one ("1500 g (1.5 kg)"). They do
  not depend on each other. All in one bracket, the same system first, and never the same size twice. An amount has a smaller
  or a bigger unit, not both, so there are at most two in the bracket.
- Teaspoons and tablespoons are the same everywhere, so they get nothing.
- Cups become millilitres, never grams: that needs the weight of each food (``food_weights.py``).
- Rounded as in a kitchen: ovens to 5 degrees. Below 300°F (150°C) to 1 degree, because there it can be the inside of
  meat or a sugar syrup, where a few degrees matter.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass, replace
from typing import Any, Callable, Iterable, Mapping

from .mixed_numbers import FRACTION, V as _V, VULGAR as _VULGAR, joined, left_open, named, unmarked

METRIC, US, BOTH = "metric", "us", "both"  # which one to add; both = the other one, whichever the recipe has
DIRECTIONS = (BOTH, METRIC, US)
KINDS = ("weight", "volume", "temperature", "length")


@dataclass(frozen=True)
class What:
    """Which sizes to add, and to what."""
    add: str = BOTH  # only about ``other``
    other: bool = True
    smaller: bool = False
    bigger: bool = False
    kinds: tuple[str, ...] = KINDS
    grams: bool = False  # cups of a known food, only of an ingredient: ``food_weights.py``

    @property
    def weighs(self) -> bool:
        return self.grams and "volume" in self.kinds and self.add != US

    @property
    def same(self) -> bool:
        """Also units of the same system."""
        return self.smaller or self.bigger

    @property
    def nothing(self) -> bool:
        return not (self.other and self.kinds or self.same and {"weight", "volume"} & set(self.kinds))

    def other_of(self, kind: str, system: str) -> bool:
        return self.other and kind in self.kinds and (self.add == BOTH or self.add != system)


def _as_what(what: What | str) -> What:
    return what if isinstance(what, What) else What(what)


# unit as written (lower case) -> (kind, system, how many grams, millilitres or centimetres)
_CUP = 240.0
_OF: dict[str, tuple[str, str, float]] = {}
for _words, _what in (
        ("ounce ounces oz ozs", ("weight", US, 28.3495)), ("pound pounds lb lbs", ("weight", US, 453.592)),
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
for _w in ("fluid ounce", "fluid ounces", "fl oz", "fl. oz", "fl. oz.", "floz", "fl ozs", "fl. ozs"):
    _OF[_w] = ("volume", US, 29.5735)

# Nothing to add to these, but "1 cup plus 2 tablespoons (150 g)" belongs together.
_SPOONS = {w: size for words, size in (("teaspoon teaspoons tsp tsps", 5.0), ("tablespoon tablespoons tbsp tbsps tbs", 15.0)) for w in words.split()}

# For an ingredient line: true for any number of servings.
_RULES = {("weight", 28.3495): "1 oz = 28 g", ("weight", 453.592): "1 lb = 454 g", ("weight", 1.0): "100 g = 3.5 oz",
          ("weight", 1000.0): "1 kg = 2.2 lb", ("volume", _CUP): "1 cup = 240 ml", ("volume", 473.176): "1 pint = 475 ml",
          ("volume", 946.353): "1 quart = 945 ml", ("volume", 3785.41): "1 gallon = 3.8 l", ("volume", 29.5735): "1 fl oz = 30 ml",
          ("volume", 1.0): "100 ml = 3.4 fl oz", ("volume", 100.0): "1 dl = 3.4 fl oz", ("volume", 1000.0): "1 l = 4.2 cups"}

# The next unit of the same system, where that is what people say: (kind, size) -> (how many go in it, its name, its plural,
# rounded to, from how many, up to how many). An amount is in one of the two at most. Not for cups to spoons, or for a cup of
# less than a quart: those are clutter. Temperatures and lengths have none.
_Next = tuple[float, str, str, float, float, float]
_SMALLER: dict[tuple[str, float], _Next] = {
    ("weight", 1000.0): (1000, "g", "g", 0, 0, 10), ("weight", 453.592): (16, "oz", "oz", 0.5, 0, 10),
    ("volume", 1000.0): (1000, "ml", "ml", 0, 0, 10), ("volume", 100.0): (100, "ml", "ml", 0, 0, 10),
    ("volume", 3785.41): (4, "quart", "quarts", 0.25, 0, 10), ("volume", 946.353): (4, "cup", "cups", 0.25, 0, 4),
    ("volume", 473.176): (2, "cup", "cups", 0.25, 0, 2)}
_BIGGER: dict[tuple[str, float], _Next] = {
    ("weight", 1.0): (1000, "kg", "kg", 0.05, 1000, math.inf), ("weight", 28.3495): (16, "lb", "lb", 0.25, 16, math.inf),
    ("volume", 1.0): (1000, "l", "l", 0.05, 1000, math.inf), ("volume", 100.0): (10, "l", "l", 0.05, 10, math.inf),
    ("volume", 29.5735): (8, "cup", "cups", 0.25, 8, math.inf), ("volume", _CUP): (4, "quart", "quarts", 0.5, 4, math.inf),
    ("volume", 473.176): (2, "quart", "quarts", 0.5, 2, math.inf), ("volume", 946.353): (4, "gallon", "gallons", 0.5, 4, math.inf)}

# (all of these are looked for in a ``joined`` text: there "1-1/2" and "1 and 1/2" are "1 1/2")
_NUM = rf"(?:\d{{1,3}}(?:,\d{{3}})+(?![\d,])|\d+\s*{_V}|{_V}|\d+\s+{FRACTION}|{FRACTION}|\d+\s+\d+/\d+|\d+/\d+|\d+(?:\.\d+)?)"
_SCALE = r"(?:fahrenheit|celsius|centigrade|[FC])\b"
_DEGREES = r"(?:[°º˚]|degrees?\b)"
_TO = r"(?:(?:-(?=\s*(?:to|or)\b))?\s*(?:-|–|—|\bto\b|\bor\b)\s*)"
_START = r"(?<![\w.,°º˚×-])(?<!\d/)"  # not inside another number, word, size or fraction
_UNITS = "|".join(sorted((re.escape(u) for u in (*_OF, *_SPOONS)), key=len, reverse=True))
_SIDE = rf"(?:{_NUM})"
_ONE = re.compile(
    rf"{_START}(?:"
    rf"(?P<t1>{_NUM})(?:(?:\s*{_DEGREES}?\s*(?P<s1>{_SCALE})-(?=\d)|(?:\s*{_DEGREES})?{_TO})(?P<t2>{_NUM}))?\s*(?:[°º˚]\s*|\s?degrees?\s+|\s?deg\.?\s+)?(?P<scale>{_SCALE})"
    rf"|(?P<a>{_SIDE})\s*(?P<q1>[\"”″]|-(?=\s*by\b))?\s*(?:x|×|\bby\b)\s*(?P<b>{_SIDE})(?:\s*(?P<q2>[\"”″]|-(?=\s*by\b))?\s*(?:x|×|\bby\b)\s*(?P<c>{_SIDE}))?"
    rf"(?:[\s-]*(?P<dim>inch(?:es)?|cm|centimet(?:er|re)s?|in\.)(?!\w)|\s*(?P<quote>[\"”″]))"
    rf"|(?P<n1>{_NUM})(?:(?:[\s-]*(?P<u1>{_UNITS})\.?-(?=\d|{_V})|(?P<to>{_TO}))(?P<n2>{_NUM}))?[\s-]*(?P<unit>{_UNITS})(?![\w°º˚])"
    rf")", re.I)
_UNIT_BEFORE = re.compile(rf"\b({_UNITS})\.?\s*[(\[/=][\s(\[]*(?:about\s+|approx(?:imately)?\.?\s+|roughly\s+|[~≈]\s*)?$", re.I)
_WEIGHS = re.compile(r"about \d+(?:\.\d+)? k?g")  # (``food_weights.said``)
_URL = re.compile(r"(?:https?://|www\.)\S+", re.I)
_TOGETHER = re.compile(r"(?:\s|[()\[/=~≈+]|\bplus\b|\babout\b|\bapprox(?:imately)?\b\.?|\broughly\b)*", re.I)
_ABOUT = r"(?:\s|\babout\b|\bapprox(?:imately)?\b\.?|\broughly\b)*"
_TIMES = r"\s*\d+\s*[x×]\s*"  # "2 pounds (2 x 450 g)"
# "3 pounds of the beef (trimmed, 905 g)": a bracket a few words on is still about the amount, "beef and carrots (200 g)" is not
_NEAR = re.compile(rf"\.?(?:\s+(?!(?:and|or|with|plus|to|into|in|on|over|for|then)\b)[^\W\d_][\w'’-]*){{0,4}}\s*[(\[]"
                   rf"(?:\s*[^\W\d_]+,|\s*that is\b|{_TIMES})?{_ABOUT}", re.I)
# "1 cup (2 sticks / 226 g)", "1 pound (16 ounces, 455 g)": more than one in the bracket, and the last is the one that counts
_LISTED = re.compile(rf"\.?(?:\s+[^\W\d_][\w'’-]*){{0,4}}\s*[(\[](?:{_ABOUT}{_NUM}[\s-]*[^\W\d_]+\.?(?:\s[^\W\d_]+\.?)?\s*(?:[/,;]|\bor\b)){{1,3}}{_ABOUT}", re.I)
_SUM = re.compile(r"\s*(?:\+|\b(?:plus|and)\b)?\s*", re.I)
# Behind a size: then it is of one piece or one pack, or the depth of a pan.
_EACH = re.compile(r"\b(?:each|per|apiece|cans?|tins?|jars?|pack(?:age|et)?s?|bags?|box(?:es)?|bottles?|containers?|cartons?|tubs?|blocks?|"
                   r"fan|deep|high|tall|thick)\b", re.I)
_PACK = re.compile(r"\b(?:cans?|tins?|jars?|pack(?:age|et)?s?|pkgs?|bags?|box(?:es)?|bottles?|containers?|cartons?|tubs?|blocks?|envelopes?|bars?)\b", re.I)
_MORE = re.compile(r"=|\b(?:for|more|extra|reserved|plus)\b", re.I)  # another amount, or a rule: "1 lb = 454 g"
_BETWEEN = re.compile(r"(?:\s|[(\[/,;=~≈-]|\bor\b|\babout\b|\bapprox(?:imately)?\b\.?|\broughly\b)*", re.I)


def _value(text: str) -> float:
    """Raises ValueError for what is not one number for certain: "1.500 g" can be 1500, "11/2 cups" is 1 1/2 without its space,
    "8/10 oz" is 8 to 10."""
    text = re.sub(r"\s*/\s*", "/", text.strip())
    if re.fullmatch(r"[1-9]\d{0,2}\.\d{3}", text):
        raise ValueError("a thousand or a decimal")
    text = text.replace(",", "")
    if text[-1] in _VULGAR:
        return (float(text[:-1]) if text[:-1].strip() else 0.0) + _VULGAR[text[-1]]
    total = 0.0
    for part in text.split():
        if "/" in part and not re.fullmatch(FRACTION, part):
            raise ValueError("not a fraction for certain")
        top, _, bottom = part.partition("/")
        total += float(top) / float(bottom) if bottom else float(top)
    return total


def _values(first: str, second: str | None) -> list[float]:
    """One number, or the two of a range. Raises ValueError when it is not clear what is meant."""
    values = [_value(first)] + ([_value(second)] if second else [])
    if not values[0] > 0:
        raise ValueError("nothing")
    if len(values) == 2 and values[1] <= values[0]:
        raise ValueError("not a range")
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
    if top >= 1000 and all(abs(_near(v / 1000, 0.05) * 1000 - v) <= 0.05 * v for v in values):  # 80 ml is not "0.1 l"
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


def _next(kind: str, size: float, values: list[float], what: What) -> str:
    """The amount in the next smaller or bigger unit of its own system, or "" when nobody would say it like that."""
    if kind not in what.kinds:
        return ""
    many = [round(v / size, 6) for v in values]
    for wanted, table in ((what.smaller, _SMALLER), (what.bigger, _BIGGER)):
        if not wanted or (kind, size) not in table:
            continue
        times, one, more, step, least, most = table[kind, size]
        if not least <= max(many) < most or min(many) < least / 2:
            continue
        exact = [n / times if table is _BIGGER else n * times for n in many]
        near = [_near(v, step) if step else float(_small_or_five(v)) for v in exact]
        if any(abs(a - b) > (0.02 if step >= 0.25 and table is _BIGGER else 0.04) * b for a, b in zip(near, exact)):
            return ""  # "17 oz" is not a pound
        words = _fraction if len(one) > 2 else _plain  # 1 1/2 quarts, but 1.5 kg and 1.5 lb
        return _range([words(v) for v in near], one if near[-1] <= 1 else more)
    return ""


def _both(*sizes: str) -> str:
    return " / ".join(x for x in sizes if x and not re.search(r"(?<![\d./])0(?=[ x-])", x))  # 1 g is not "0 oz"


# --- in a text -----------------------------------------------------------------------------------------

@dataclass(frozen=True)
class _Found:
    """A measurement in a text."""
    match: re.Match
    kind: str
    system: str
    other: str  # in the other system; "" = nothing to add (spoons)
    values: tuple[float, ...] = ()  # weight in grams, volume in millilitres
    size: float = 0  # one of the unit, in the same
    said: str = ""  # as written
    ends: tuple[str, ...] = ()  # of a range: the other size of each end alone

    @property
    def group(self) -> str:
        """A cup of flour and 120 g of flour can both say how much, so they count as the same."""
        return "amount" if self.kind in ("weight", "volume") else self.kind


# "1 cup and a half", "350°F to 375"
_AND_A_HALF = re.compile(rf"\.?\s*(?:\band\b|&|\bplus\b)\s+(?:(?:an?|one)[\s-]+)?(?:(?:half|quarter|third)\b|{FRACTION}(?=\s*(?:of\b|[.,;:)]|$)))", re.I)
_TO_MORE = re.compile(rf"\s*(?:-|–|—|\bto\b|\bor\b)\s*\d{{3}}\b(?!\s*(?:-|–|—|\bto\b|\bor\b)\s*\d)(?!\s*[^\W\d_°º˚])(?!\s*{_DEGREES}\s*{_SCALE})", re.I)


def _unclear(m: re.Match) -> bool:
    """The words around it make it another amount, or may do so. No bracket is better than a wrong one."""
    text, first = m.string, m["t1"] or m["a"] or m["n1"]
    behind = text[m.end():m.end() + 60]
    if left_open(text, m.start(), bool(re.match(FRACTION, first))) and not (m["a"] and not re.match(FRACTION, first)):
        return True
    if (m["t2"] or m["n2"] or re.search(rf"\d\s+{FRACTION}$", first)) and named(text, m.start()):
        return True  # "Step 1 - 2 cups flour"
    if m["scale"]:
        return bool(_TO_MORE.match(behind) or m["s1"] and m["s1"][0].lower() != m["scale"][0].lower())
    if m["a"]:
        return False
    if _AND_A_HALF.match(behind):
        return True
    pack = _PACK.search(re.split(r"[.,;()]", re.sub(r"^\s*\([^()]*\)", "", behind))[0])
    if re.fullmatch(r"\d{3}", first) and re.search(r"(?<![\w.,/])\d{1,3}\s$", text[:m.start()][-6:]) and _OF.get(m["unit"].lower(), ("", "", 0))[1:] == (METRIC, 1.0):
        return not pack  # "1 500 g" is 1500 g, or one of 500 g
    if m["to"] and m["to"].strip() in ("-", "–", "—") and first.isdigit() and 0 < int(first) <= 12:
        many = _value(m["n2"]) / int(first)  # "1 - 8 oz package", "2-15 oz cans", "1-3 lb roast". Not "90 g (1-3 oz)"
        return many > 1.5 if pack else many >= 3 and not re.search(r"[(\[/]\s*$", text[:m.start()][-6:])
    return False


def _look(m: re.Match, sure: bool = True) -> _Found | None:
    """None: it is not certain what it means, or it is nothing in a kitchen. Not ``sure``: what the words alone say."""
    try:
        if sure and _unclear(m):
            return None
        if m["scale"]:
            scale = m["scale"][0].lower()
            values = _values(m["t1"], m["t2"])
            if values[0] < (90 if scale == "f" else 30):  # "2 C sugar" are cups
                return None
            return _Found(m, "temperature", US if scale == "f" else METRIC, _degrees(values, scale), ends=_ends(values, lambda v: _degrees(v, scale)))
        if m["a"]:
            sides = [_value(s) for s in (m["a"], m["b"], m["c"]) if s]
            metric = bool(m["dim"]) and m["dim"].lower().startswith("c")
            if min(sides) <= 0:
                return None
            if metric:
                return _Found(m, "length", METRIC, "x".join(_fraction(_near(s / 2.54, 0.5)) for s in sides) + " inches")
            return _Found(m, "length", US, "x".join(_plain(_near(s * 2.54, 1)) for s in sides) + " cm")
        unit = " ".join(m["unit"].lower().split())
        one = " ".join((m["u1"] or unit).lower().split())
        if one != unit:  # "900 g-1.35 kg", "2 cups-3 cup"
            (kind, system, size), (kind1, system1, size1) = _OF[unit], _OF[one]
            if (kind, system) != (kind1, system1):
                return None
            low = _values(m["n1"], None)[0] * size1 / size
            values = [low, _value(m["n2"])]
            if values[1] <= low:
                return None
        else:
            values = _values(m["n1"], m["n2"])
        if unit in _SPOONS:
            return _Found(m, "volume", US, "", tuple(v * _SPOONS[unit] for v in values))
        kind, system, size = _OF[unit]
        values = [v * size for v in values]
    except (ValueError, OverflowError, KeyError):
        return None
    other = _metric if system == US else _us
    return _Found(m, kind, system, other(kind, values), tuple(values), size, ends=_ends(values, lambda v: other(kind, v)))


def _ends(values: list[float], other: Callable[[list[float]], str]) -> tuple[str, ...]:
    return tuple(other([v]) for v in values) if len(values) > 1 else ()


def _scan(text: str) -> list[tuple[re.Match, _Found | None]]:
    """Everything that looks like a measurement, and what it is when that is certain."""
    links = [m.span() for m in _URL.finditer(text)]
    plain, out = unmarked(text), []
    for m in _ONE.finditer(joined(plain)):
        here = slice(*m.span())
        while links and links[0][1] <= m.start():
            links.pop(0)
        if links and links[0][0] <= m.start():
            continue
        found = _look(m) if _in_one_piece(text, plain, m) else None
        out.append((m, found and replace(found, said=text[here])))
    return out


def _in_one_piece(text: str, plain: str, m: re.Match) -> bool:
    """Not "1 **and 1/2 cups**", or a number at the end of a line and one at the start of the next."""
    here = slice(*m.span())
    return text[here] == plain[here] and "\n" not in text[here]


def _all(text: str) -> list[_Found | None]:
    return [found for _, found in _scan(text)]


def _behind_unread(text: str, rows: list[tuple[re.Match, _Found | None]]) -> list[tuple[int, int]]:
    """(an amount that is not read, the size in the bracket behind it or after the slash): what is in there says nothing about it."""
    out = []
    for i, (m, found) in enumerate(rows[:-1]):
        n = i + 1
        while not found and n < len(rows):
            gap = text[m.end():rows[n][0].start()]
            if len(gap) >= 60 or not re.search(r"[(\[/=]", gap) or not (_BETWEEN.fullmatch(gap.lstrip(".")) or _NEAR.fullmatch(gap) or _LISTED.fullmatch(gap)):
                break
            out.append((i, n))
            n += 1
    return out


def _alone_in_a_bracket(text: str, found: list[_Found | None]) -> set[int]:
    """Behind a unit that no amount was read with: "two cups (480 ml)", "a scant cup (220 ml)"."""
    ends = {x.match.end() for x in found if x}
    return {n for n, x in enumerate(found) if x and (m := _UNIT_BEFORE.search(text[max(x.match.start() - 40, 0):x.match.start()]))
            and x.match.start() - len(m[0]) + len(m[1]) not in ends}


def unread_doubts(text: str) -> list[tuple[str, str]]:
    """An amount that is not read, and a size behind it that was made for only a part of it: "one and 1/2 cups (120 ml)"."""
    rows, plain, out = _scan(text), unmarked(text), []
    for i, n in _behind_unread(plain, rows):
        m, this = rows[i][0], rows[n][1]
        if not this or not (alone := _look(m, sure=False)) or alone.system == this.system:
            continue
        part = _unclear(m) and _same_words(this.said, alone.other)
        if part or not _unclear(m) and "\n" not in m[0] and alone.kind == this.kind and alone.values and this.values and not _alike(alone, this, 0.15):
            out.append((text[max(text.rfind(" ", 0, max(m.start() - 8, 0)) + 1, 0):m.end()].strip(), this.said))
    return out


def _same_words(a: str, b: str) -> bool:
    return re.sub(r"\s", "", a.lower()) == re.sub(r"\s", "", b.lower())


@dataclass(frozen=True)
class Pair:
    """An amount in two sizes, as written: "3 pounds", "905 g"."""
    first: str
    second: str
    at: int  # where the second one starts
    other: str  # what the second one would be if it were made now
    one_end: bool = False  # the first is a range, and this is only one end of it: "2 to 3 cups", "480 ml"


def _behind(text: str, found: _Found) -> str:
    """What a bracket says after a size in it, or else the next word."""
    before, end = text[:found.match.start()], found.match.end()
    inside = before.count("(") > before.count(")") or before.count("[") > before.count("]")
    return re.match(r"[^)\],;]*" if inside else r"\W*\w*", text[end:])[0]


def _alike(a: _Found, b: _Found, much: float) -> bool:
    """The same amount, as far as a kitchen cares."""
    return a.kind == b.kind and bool(a.values and b.values) and all(
        abs(x - y) <= much * max(x, y) for x, y in ((min(a.values), min(b.values)), (max(a.values), max(b.values))))


def _a_few_words_on(text: str, before: _Found, this: _Found) -> bool:
    gap = text[before.match.end():this.match.start()]
    if len(gap) >= 60:
        return False
    if _NEAR.fullmatch(gap) and not _EACH.search(gap + _behind(text, this)):
        return True
    # "8-ounce packages (225 g each)", "1 (8-ounce) package (225 g)": of one piece, and so is the first
    return bool(_NEAR.fullmatch(gap.lstrip(")"))) and _alike(before, this, 0.15)


def _listed(text: str, found: list[_Found | None], i: int) -> list[int]:
    """This one and the amount in front of the bracket, when this is in it but not the first: "1 cup (2 sticks / 226 g)"."""
    this = found[i]
    for n in range(i - 1, max(i - 4, 0) - 1, -1):
        first = found[n]
        if not this or not first or first.group != this.group:
            break
        gap = text[first.match.end():this.match.start()]
        if first.system == this.system or len(gap) >= 60 or not _LISTED.fullmatch(gap) or _EACH.search(re.split(r"[(\[]", gap)[0]):
            continue
        alone = re.match(r"\s*(?:[)\]/,;]|$)", text[this.match.end():])
        if alone or _alike(first, this, 0.15):
            return list(range(n, i + 1))
    return []


def pairs(text: str) -> list[Pair]:
    """The amounts that are there in both systems. Whether the two say the same is not looked at."""
    found, out, second = _all(text), [], -1
    text = unmarked(text)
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
            out.append(Pair(" plus ".join(f.said for f in found[start:i]), this.said, this.match.start(), before.other,
                            start == i - 1 and any(_same_words(this.said, end) for end in before.ends)))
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


def _own_system(text: str, found: list[_Found | None]) -> tuple[list[tuple[int, int]], list[tuple[int, int]]]:
    """(the same amount twice in one system: "1.4 kg (1400 g)", those that look like it but are not: "2 kg (1400 g)")."""
    alike, unlike = [], []
    for i in range(1, len(found)):
        before, this = found[i - 1], found[i]
        if not (before and this and before.other and this.other) or (before.kind, before.system) != (this.kind, this.system) \
                or before.size == this.size:
            continue
        gap = text[before.match.end():this.match.start()]
        beside = len(gap) < 25 and _BETWEEN.fullmatch(gap.lstrip(".")) and not re.fullmatch(r"[\s.,;-]*", gap)
        if (beside or _a_few_words_on(text, before, this)) and _alike(before, this, 0.06):
            alike.append((i - 1, i))
        elif beside and re.search(r"[(\[/]", gap) and re.match(r"\s*(?:[)\]/,;]|$)", text[this.match.end():]):
            unlike.append((i - 1, i))
    return alike, unlike


def _in_bracket(text: str, end: int) -> tuple[int, int] | None:
    """The writer's own bracket right behind an amount that ends here: "1 cup (8 oz)"."""
    m = re.compile(r"\s*(?:\([^()]*\)?|\[[^\[\]]*\]?)").match(text, end)
    return m.span() if m else None


def _belongs(text: str, first: _Found, this: _Found) -> bool:
    """The size in the bracket is surely the amount in front of it: "1 cup (8 oz)", "1 cup (2 sticks, 8 oz)". Not
    "(8 oz each)", "(from an 8 oz block)", or what no food weighs."""
    gap = text[first.match.end():this.match.start()]
    behind_it = _behind(text, this)
    if {first.group, this.group} != {"amount"} or first.kind == this.kind or first.system != this.system or not this.other \
            or not (re.fullmatch(rf"\.?\s*[(\[]{_ABOUT}", gap, re.I) or _LISTED.fullmatch(gap)) or _EACH.search(gap + behind_it) or _MORE.search(behind_it):
        return False
    weight, volume = (max(x.values) for x in sorted((first, this), key=lambda x: x.kind == "volume"))
    return 0.05 <= weight / volume <= 2


# A bracket of the writer that only describes the food: no size, and nothing that makes it another amount. "Scant" and "generous" do.
_HOW = r"(?:very|well|lightly|firmly|loosely|tightly|gently|slightly|finely|coarsely|roughly|thinly|thickly|freshly|heavily)"
_DESCRIBED = r"""(?:packed|heap(?:ed|ing)|level(?:l?ed)?|sifted|unsifted|soft(?:ened)?|melted|chopped|diced|minced|sliced|cubed|grated|shredded|crushed|crumbled|mashed|ground|whole|halved
|toasted|drained|rinsed|peeled|pitted|cooked|uncooked|raw|dry|dried|fresh|frozen|thawed|cold|chilled|warm|lukewarm|hot|cooled|(?:at\s+)?room[\s-]+temperature|beaten|divided|optional)""".replace("\n", "")
_DESCRIBES = re.compile(rf"\s*[(\[]\s*(?:{_HOW}[\s-]+)*{_DESCRIBED}(?:(?:\s*[,/&]\s*|\s+)(?:(?:and|or|then)\s+)?(?:{_HOW}[\s-]+)*{_DESCRIBED})*\s*[)\]]", re.I)
# "(375°F for glass)", "(fan 160°C)", "(or 325°F in a convection oven)": with # for the temperature.
_CASE = (r"(?:(?:an?|the|your)\s+)?(?:(?:dark|black|glass|pyrex|metal|ceramic|stoneware|silicone|alumini?um|non-?stick|convection|fan|electric)(?:[\s-]+(?:or|and|coated|colou?red|forced|assisted))*[\s-]*)+"
         r"(?:(?:baking|loaf|cake|pie|muffin)\s+)?(?:pans?|ovens?|dish(?:es)?|tins?|plates?|bakeware|setting|mode)?")
_FOR = r"(?:(?:for|in|with|on|(?:if|when)\s+(?:you\s+use|using)|using)\s+)"
_ANOTHER_CASE = re.compile(rf"\s*[(\[]\s*(?:(?:or|use)\s+)?(?:#\s*,?\s*{_FOR}?{_CASE}|{_FOR}?{_CASE}\s*[:,]?\s*#)\s*[)\]]", re.I)


def _apart(text: str, found: list[_Found | None], i: int, own: tuple[int, int], inside: list[int]) -> bool:
    """The bracket of the writer is surely not another size of the amount in front of it: "1 cup (packed)", "350°F (375°F for glass)"."""
    if not inside:
        return bool(_DESCRIBES.fullmatch(text, *own))
    this, other = found[i], found[inside[0]]
    if len(inside) > 1 or not this.kind == other.kind == "temperature" or this.system != other.system or this.other == other.other:
        return False
    if re.search(rf"\d\s*{_DEGREES}?\s*(?:{'[Cc](?:elsius)?' if this.system == US else '[Ff](?:ahrenheit)?'})\b", text[own[1]:own[1] + 60]):
        return False  # "180°C (160°C fan), gas 4 or 350°F": the writer has it, further on
    return bool(_ANOTHER_CASE.fullmatch(text[own[0]:other.match.start()] + "#" + text[other.match.end():own[1]]))


def _side_by_side(text: str, found: list[_Found | None], out: dict[int, tuple[int, str]], ends: dict[int, int], what: What) -> None:
    """No bracket of ours next to one of the writer, unless that is surely about something else (``_apart``). When it holds a size of the same amount, only this one gets the
    other system, "1 cup (8 oz / 225 g)"; else nothing is added there. ``ends``: where a bracket would go, also of those that have
    their other system already, so that a second time says the same."""
    for i, end in ends.items():
        if not (own := _in_bracket(text, end)):
            continue
        inside = [n for n, x in enumerate(found) if x and own[0] <= x.match.start() < own[1]]
        if any(found[n].size and found[n].size == found[i].size and re.match(r"\s*per\b", text[found[n].match.end():], re.I) for n in inside):
            continue  # "4 cups (1 cup per person)": a share of it, both keep their own
        # Read without that bracket the amount still gets its size: not "1 cup (packed) (240 ml)", "180°C (160°C fan) / 350°F".
        if _apart(text, found, i, own, inside) and all(n in out for n in inside) and end in dict(_additions(text[:own[0]] + text[own[1]:], what)):
            continue
        out.pop(i, None)
        for n in inside:
            if not _belongs(text, found[i], found[n]):
                out.pop(n, None)


def _additions(text: str, what: What, beside: bool = False) -> list[tuple[int, str]]:
    """What to put in, and where. ``beside``: also next to a bracket of the writer, to correct one that is there already."""
    rows = _scan(text)
    found, text = [x for _, x in rows], unmarked(text)
    twice = _said_twice(text, found) | {n for _, n in _behind_unread(text, rows)} | _alone_in_a_bracket(text, found)
    for i in range(1, len(found)):
        twice.update(_listed(text, found, i))
    alike, unlike = _own_system(text, found)
    if what.same:
        twice.update(i for pair in unlike for i in pair)
    for pair in (*reversed(alike), *alike):
        if twice & set(pair):  # "1 pound (16 ounces, 455 g)"
            twice.update(pair)
    said = {i for pair in alike for i in pair}  # in another unit of the same system
    first = {a for a, _ in alike}  # the other system goes behind the second one, in the same bracket
    out: dict[int, tuple[int, str]] = {}
    ends: dict[int, int] = {}
    for i, this in enumerate(found):
        if this is None or not this.other or i in first:
            continue
        other = this.other if what.other_of(this.kind, this.system) else ""
        own = "" if i in said or not this.size or _in_a_sum(text, found, i) else _next(this.kind, this.size, list(this.values), what)
        if not (new := _both(own, other)):
            continue
        end = this.match.end()
        # "8 oz. cream cheese": the dot belongs to the unit, unless it ends the sentence.
        if this.match["unit"] and text[end:end + 1] == "." and re.match(r"\.\s+[^\sA-Z]", text[end:]):
            end += 1
        before = text[:this.match.start()]
        inside = before.count("(") > before.count(")")
        if not inside:
            ends[i] = end
        if i not in twice:
            out[i] = (end, f" / {new}" if inside else f" ({new})")
    if not beside:
        _side_by_side(text, found, out, ends, what)
    return list(out.values())


def _in_a_sum(text: str, found: list[_Found | None], i: int) -> bool:
    """"1 lb 8 oz": "1 lb (16 oz) 8 oz" would only confuse."""
    this = found[i]
    return any(a and b and (a.kind, a.system) == (b.kind, b.system) and _SUM.fullmatch(text[a.match.end():b.match.start()])
               for a, b in ((found[i - 1] if i else None, this), (this, found[i + 1] if i + 1 < len(found) else None)))


def add_other(text: str, what: What | str = BOTH) -> str:
    """The text with the other sizes behind each measurement, in brackets. ``what``: only which system, or all of it."""
    out, at = [], 0
    for end, new in _additions(text, _as_what(what)):
        out += [text[at:end], new]
        at = end
    return "".join(out) + text[at:]


def _where(text: str, piece: str) -> list[int]:
    """Where a piece that was put in starts, the last one first."""
    if not _only_sizes(piece):
        return []
    out, at = [], len(text)
    while (at := text.rfind(f" {piece}", 0, at)) >= 0:
        if not piece.startswith("/") or not re.match(r"\w", text[at + len(piece) + 1:]):
            out.append(at)
    return out


def _taken_out(text: str, pieces: Iterable[str]) -> tuple[str, dict[int, str]]:
    """(the text without them, where each one was)."""
    were: dict[int, str] = {}
    for piece in sorted(pieces, key=len, reverse=True):
        for at in _where(text, piece):
            size = len(piece) + 1
            text = text[:at] + text[at + size:]
            were = {(n - size if n > at else n): x for n, x in were.items()} | {at: piece}
    return text, were


def without(text: str, pieces: Iterable[str]) -> str:
    """The text before these were put in."""
    return _taken_out(text, pieces)[0]


def put_in(was: str, now: str) -> list[str] | None:
    """What was put in a text: "(32 oz / 905 g)", or "/ 395 g" where the writer had a bracket. None: something else changed too."""
    todo: list[tuple[int, int, tuple[str, ...]]] = [(0, 0, ())]
    seen = set()
    while todo:
        i, at, pieces = todo.pop()
        while (i, at) not in seen:
            seen.add((i, at))
            if at == len(now):
                if i == len(was):
                    return list(pieces)
                break
            if now[at] == " ":
                todo += [(i, end, (*pieces, now[at + 1:end])) for end in _pieces_at(now, at)]
            if was[i:i + 1] != now[at]:
                break
            i, at = i + 1, at + 1
    return None


def _pieces_at(text: str, at: int) -> list[int]:
    """Where a piece of ours that starts here could end."""
    if bracket := re.compile(r" (\([^()]*\))").match(text, at):
        return [bracket.end()] if _only_sizes(bracket[1]) else []
    ends, end = [], at
    while len(ends) < 2 and text.startswith(" / ", end) and (size := _ONE.match(text, end + 3)):
        end = size.end()
        ends.append(end)
    return ends


def _only_sizes(piece: str) -> bool:
    """No words of the writer in it. "(1 lb = 454 g)" counts too."""
    return all(_ONE.fullmatch(size) or _WEIGHS.fullmatch(size) for size in re.split(r" / | = ", piece.strip("/ ()")))


def unmeasured(text: str) -> str:
    """The text without brackets that hold only sizes, "(905 g)", "(32 oz / 905 g)", and with "(14 oz, drained)" for
    "(14 oz / 395 g, drained)". To count its words, never to be written."""
    def bare(m: re.Match) -> str:
        if _only_sizes(m[0]):
            return ""
        first, *more = m[0].split(" / ")
        return first + "".join(x[size.end():] if (size := _ONE.match(x)) else f" / {x}" for x in more)

    return re.sub(r"\s*\([^()]*\)", bare, text)


def renewed(text: str, pieces: Iterable[str], what: What | str, stale: Callable[[str], bool]) -> str:
    """``pieces`` were put in this text before: "(1400 g / 3.1 lb)", or "/ 395 g" in a bracket of the writer. Now as ``what``
    says. Where that is nothing they stay, unless ``stale`` ("2 kg (1400 g)"): the amount in front is another one now."""
    text, were = _taken_out(text, pieces)
    new, usual = dict(_additions(text, _as_what(what))), dict(_additions(text, What(), beside=True))
    amounts = {f.match.end(): f.said for f in _all(text) if f}
    for at, piece in sorted(were.items(), reverse=True):
        put = new.get(at) or f" {piece}"
        amount = amounts.get(at) or amounts.get(at - 1)
        if at not in new and amount and stale(f"{amount} ({piece.strip('/ ()')})"):
            put = usual.get(at) or put
        text = text[:at] + put + text[at:]
    return text


@dataclass(frozen=True)
class Behind:
    """A piece that was put in a text, and the amount it stands behind (None: none that is understood)."""
    piece: str
    at: int  # in the text without the pieces
    amount: _Found | None

    @property
    def says(self) -> tuple | None:
        """The amount, however it is written: "2 lb" is "2 pounds"."""
        a = self.amount
        return (a.kind, a.system, a.other, tuple(round(v, 3) for v in a.values)) if a else None


def behind(text: str, pieces: Iterable[str]) -> list[Behind]:
    bare, were = _taken_out(text, pieces)
    amounts = {f.match.end(): f for f in _all(bare) if f}
    return [Behind(piece, at, amounts.get(at) or amounts.get(at - 1)) for at, piece in sorted(were.items())]


_NUMBER = re.compile(rf"\d+(?:[.,/]\d+)*|{_V}|\b(?:two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|dozen|half|third|quarter|couple|few|several)\b", re.I)


def _other_number(was: str, now: str) -> bool:
    """The amount at the end can't be read now, and has other numbers: "1 cup" -> "11/2 cups". Not "350" or "medium" for "350°F"."""
    numbers = [_NUMBER.findall(x[-25:]) for x in (was, now)]
    return bool(numbers[1]) and numbers[0] != numbers[1]


def followed(was: str, now: str, ours: set[tuple], what: What | str) -> tuple[str, list[str]]:
    """``now`` with each piece of ours made again where a person changed only the amount in front of it, and all pieces of
    ours in it. ``was``: the same text as Companion left it. ``ours``: which piece it put behind which amount
    (``Behind.says``, piece). A piece that is not there just as often as before is nobody's for certain: it stays."""
    pieces = {piece for _, piece in ours}
    before, after = behind(was, pieces), behind(now, pieces)
    text = _taken_out(now, pieces)[0]
    new, usual = dict(_additions(text, _as_what(what))), dict(_additions(text, What(), beside=True))
    mine: list[str] = []
    for here in reversed(after):
        put = here.piece
        then, there = ([x for x in rows if x.piece == put] for rows in (before, after))
        first = then[there.index(here)] if len(then) == len(there) else None
        if first and first.says and (first.says, put) in ours:
            if here.says != first.says and (here.says or _other_number(_taken_out(was, pieces)[0][:first.at], text[:here.at])):
                again = new.get(here.at) or usual.get(here.at)
                # "3 tablespoons (240 ml)": a spoon gets no bracket, and this one is wrong. "16 tablespoons (240 ml)" is right
                right = here.says and any(x and _alike(here.amount, x, 0.03) for x in _all(put))
                put = again.strip() if again else put if right else ""
            mine += [put] if put else []
        text = text[:here.at] + (f" {put}" if put else "") + text[here.at:]
    return text, mine


def taken_back(now: str, sent: str, old: str, pieces: Iterable[str]) -> str | None:
    """Undo for a text that was edited since: ``pieces`` went into ``old``, which made ``sent``. In ``now`` they become what
    was there before them, and the rest stays. None: that can't be told."""
    pieces = set(pieces)
    bare, were = _taken_out(sent, pieces)
    first = put_in(bare, old)
    if first is None:
        return None
    same, before = _taken_out(old, first)
    text, here = _taken_out(now, pieces)
    if same != bare:
        return None
    places = {piece: [sorted(at for at, x in rows.items() if x == piece) for rows in (were, here)] for piece in pieces}
    if any(there and len(there) != len(then) for then, there in places.values()):
        return None
    for at, piece in sorted(here.items(), reverse=True):
        then, there = places[piece]
        put = before.get(then[there.index(at)])
        text = text[:at] + (f" {put}" if put else "") + text[at:]
    return text


def wording(text: str) -> str:
    """The text without its measurements."""
    return _ONE.sub(" ", joined(unmarked(text)))


def holds(text: str, piece: str) -> int:
    """How often a piece is in a text."""
    return len(_where(text, piece))


def own_pairs(text: str) -> tuple[list[tuple[str, str]], list[tuple[str, str]]]:
    """Two sizes in one system: (those that say the same, "1.4 kg" and "1400 g", those that do not)."""
    found = _all(text)
    text = unmarked(text)
    alike, unlike = ([(found[a].said, found[b].said) for a, b in rows] for rows in _own_system(text, found))
    return alike, unlike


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


def measured(word: str) -> bool:
    """A unit of weight or volume, also one that gets no size."""
    return word in ("c", "T", "t") or word.lower() in ("stick", "sticks") or _unit_of({"name": word}, spoons=True) is not None


def rule_for(unit: Mapping[str, Any] | None, what: What | str = BOTH, quantity: Any = 0) -> str:
    """"1 lb = 454 g", or "" for a unit that needs nothing. With a smaller unit "1 lb = 16 oz = 454 g". A bigger one only if
    this ``quantity`` is enough for it: "1000 g = 1 kg = 2.2 lb"."""
    found, what = _unit_of(unit), _as_what(what)
    if not found:
        return ""
    kind, system, size = found
    one, other = _RULES[kind, size].split(" = ")
    if not what.other_of(kind, system):
        other = ""
    own = _next(kind, size, [quantity * size], what) if is_amount(quantity) else ""
    if own and what.smaller and (kind, size) in _SMALLER and quantity < _SMALLER[kind, size][5]:
        times, name, names = _SMALLER[kind, size][:3]
        return " = ".join(x for x in (one, f"{times} {names if times > 1 else name}", other) if x)
    if own:
        times, name = _BIGGER[kind, size][:2]
        word = one.split(" ", 1)[1]
        big = next(rule for (k, s), rule in _RULES.items() if k == kind and rule.startswith(f"1 {name} ="))
        many = f"{word}s" if word in ("cup", "pint", "quart") else word
        return " = ".join(x for x in (f"{times} {many}", f"1 {name}", big.split(" = ")[1] if other else "") if x)
    return f"{one} = {other}" if other else ""


def is_amount(quantity: Any) -> bool:
    return not isinstance(quantity, bool) and isinstance(quantity, (int, float)) and quantity > 0


def other_amount(quantity: Any, unit: Mapping[str, Any] | None, what: What | str = BOTH) -> str:
    """"905 g" for 2 pounds, or "". With a smaller unit "32 oz / 905 g"."""
    found, what = _unit_of(unit), _as_what(what)
    if not found or not is_amount(quantity):
        return ""
    kind, system, size = found
    values = [quantity * size]
    return _both(_next(kind, size, values, what),
                 (_metric if system == US else _us)(kind, values) if what.other_of(kind, system) else "")


def in_own_bracket(quantity: Any, unit: Mapping[str, Any] | None, note: str, what: What | str = BOTH) -> str | None:
    """A note that ends with a bracket of the writer, for an amount that would get one of ours: "(8 oz / 225 g)" with 1 cup,
    or the note as it is when that is not surely the same amount. None: ours goes behind the note."""
    if not (last := re.search(r"(?:\([^()]*\)|\[[^\[\]]*\])$", note)):
        return None
    if not is_amount(quantity) or not (found := _unit_of(unit)):
        return note
    if any(x and x.group == "amount" and x.other and x.system != found[1] for x in _all(last[0])):
        return None  # "(400 g can)", "(50 g extra for the top)": ``says_other`` found that this is another amount
    if _DESCRIBES.fullmatch(last[0]) and not any(_all(note)):
        return None  # "(packed)"
    # As it would be in a step.
    front = f"{quantity:.4f} {next(word for word, unit in _OF.items() if unit == found)} "
    new = add_other(front + last[0], what)
    return note[:last.start()] + new[len(front):] if new.startswith(front) else note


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
                wrong = this.said
    return wrong


def says_own(quantity: Any, unit: Mapping[str, Any] | None, *texts: str) -> str | None:
    """The same as ``says_other``, for another unit of the same system: "32 oz" with 2 pounds."""
    found, wrong = _unit_of(unit), None
    if not found or not is_amount(quantity):
        return None
    kind, system, size = found
    amount = _Found(None, kind, system, "", (quantity * size,), size)  # type: ignore[arg-type]
    for text in texts:
        for this in _all(text or ""):
            if this and this.other and (this.kind, this.system) == (kind, system) and this.size != size:
                if _alike(amount, this, 0.06):
                    return ""
                if wrong is None and _on_its_own(text, this):
                    wrong = this.said
    return wrong
