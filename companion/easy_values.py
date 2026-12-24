"""The amounts, times and temperatures in a text, for Easy to follow (``easy_sync.py``).

Many amounts are given in two sizes: "2 pounds (905 g)", "350°F/175°C", "2 cups flour (250 g)". The second one belongs to
the first and goes with it. Two sizes that say different things are never written: ``mismatch`` finds them.
"""

from __future__ import annotations

import re
import unicodedata
from collections import Counter
from dataclasses import dataclass, field, replace
from typing import NamedTuple

from . import cleanup_checks as checks
from . import easy, measures
from .mixed_numbers import spoken

UNIT_WORDS = {
    "cup": "cup cups c", "tbsp": "tbsp tbsps tablespoon tablespoons tbs el", "tsp": "tsp tsps teaspoon teaspoons tl",
    "g": "g gram grams gramm", "kg": "kg kilogram kilograms", "ml": "ml milliliter milliliters millilitre millilitres",
    "l": "l liter liters litre litres", "oz": "oz ounce ounces", "lb": "lb lbs pound pounds", "clove": "clove cloves",
    "can": "can cans tin tins", "pack": "package packages packet packets pkg", "stick": "stick sticks",
    "pinch": "pinch pinches prise", "bunch": "bunch bunches", "sprig": "sprig sprigs", "slice": "slice slices",
    "piece": "piece pieces stück", "dash": "dash dashes", "head": "head heads", "handful": "handful handfuls",
}
UNITS = {word: unit for unit, words in UNIT_WORDS.items() for word in words.split()}
_SPOONS = {"T": "tbsp", "t": "tsp"}  # the only units where a capital says something
_LENGTHS = {"inch": "inch inches", "cm": "cm centimeter centimeters centimetre centimetres",
            "mm": "mm millimeter millimeters millimetre millimetres"}
# in a step also these; for an ingredient line they are part of the words
_STEP_UNITS = {**UNITS, **{word: unit for unit, words in {
    **_LENGTHS, "pint": "pint pints pt", "quart": "quart quarts qt", "gallon": "gallon gallons gal", "dl": "dl",
    "fl oz": "floz", "kg": "kilo kilos"}.items() for word in words.split()}, '"': "inch", "”": "inch", "″": "inch"}

_ONE_BY_ONE = re.compile(r"\s*(?:[^\W\d_]+\s+)?(?:at a time|by one)\b", re.I)  # "one spoon at a time": no amount
_FRACTION = re.compile(r"(?:(\d+)\s+)?(\d+)\s*[/⁄]\s*$")
_N = r"(?:\d{1,3}(?:,\d{3})+(?!\d)|\d+-\d+/\d+|\d+(?:[.,]\d+)?(?:\s*/\s*\d+)?(?:\s+\d+\s*/\s*\d+)?)"
_FROM = r"(?<![\d.,])(?<!\d/)(?<!\d\s/)(?<!\d/\s)"  # not inside another number; "2 lb/900 g" is two
_LENGTH = r"(?:inch(?:es)?\b|cm\b|mm\b|in\.|[\"”″])"
_NUMBER = re.compile(
    rf"{_FROM}(?:(?P<sides>{_N}(?:\s*-?\s*{_LENGTH})?(?:\s*-?\s*(?:x|×|\bby\b)\s*{_N}(?:\s*-?\s*{_LENGTH})?){{1,2}})"
    rf"|(?P<range>{_N}(?:-(?=\s*(?:to|or)\b))?\s*(?:-|–|—|\bto\b|\bor\b|\bbis\b)\s*{_N})|(?P<one>{_N}))(?!\d)"
    rf"|\b(?P<word>{checks._NUMWORD})\b", re.I)
_UNIT = re.compile(r"[ \t-]*(fl\.?\s*oz|fluid\s+ounces?|[^\W\d_]+)|\s?([\"”″])(?!\w)", re.I)
_ONE_TEMP = re.compile(easy._ONE_TEMP, re.I)
_BRACKET = re.compile(r"\((?<!\]\()[^()]*\)|\[[^\[\]]*\](?!\()")
_FILLER = re.compile(r"\b(?:about|approx(?:imately)?|roughly|around|circa|ca|etwa|or|oder|plus|and|und|fan|total)\b|"
                     r"[\s.,;:/=~≈+()\[\]-]", re.I)
_EACH = re.compile(r"\b(?:each|per|apiece|a piece|je|pro)\b", re.I)
_THINGS = re.compile(r"\b(?:cans?|tins?|jars?|pack(?:age|et)?s?|bags?|box(?:es)?|bottles?|containers?|cartons?|tubs?|"
                     r"envelopes?|blocks?|sachets?|dos(?:e|en)|gläser|glas|päckchen|tüten?)\b", re.I)
# "2 pounds beef and the onions (300 g)": the bracket is about the onions
_ELSE = re.compile(r"(?<![\w-])(?:and|or|with|plus|to|into|in|on|onto|over|for|then|und|oder|mit|in|auf|für)\b|[,;:]", re.I)
_SLASH = re.compile(r"\s*[/=≈~]\s*")
_ALSO = re.compile(r"\s*(?:\+|\b(?:plus|and|und)\b)?\s*", re.I)
_DOT = re.compile(r"\.(?=\s*[(\[/,;]|\s+[^\sA-Z])")  # "8 oz. cream cheese"


def unit_of(word: str) -> str:
    """The unit a word stands for, or "": "T" is a tablespoon and "t" a teaspoon."""
    word = word.rstrip(".")
    return _SPOONS.get(word) or UNITS.get(word.casefold(), "")


class Size(NamedTuple):
    """How much it is, to compare two: in grams, millilitres, centimetres, degrees Celsius or seconds."""
    kind: str
    low: float
    high: float
    unit: str = ""


@dataclass(frozen=True)
class Second:
    """The second size of an amount: "(905 g)"."""
    key: str
    start: int  # with the space before it
    end: int
    spans: tuple[tuple[int, int], ...]  # each size in it
    sizes: tuple[Size | None, ...]
    pure: bool  # it says nothing else
    each: bool  # "(14 oz)" of a can: it stays the same with more cans
    text: str = ""  # as written, with the space before it


@dataclass(frozen=True)
class Value:
    key: object  # what is compared: "2 lb", (seconds, seconds), "350"
    said: str  # as written, with its second size
    start: int  # without its second size
    end: int
    size: Size | None = None
    second: Second | None = None
    parts: tuple[str, ...] = ()  # "2 cup", "3 cup" of "2-3 cups"
    unit: str = field(default="", compare=False)

    @property
    def row(self) -> list:
        """What is saved: [key, as written, the second size]."""
        key = list(self.key) if isinstance(self.key, tuple) else self.key
        return [key, self.said, self.second.key if self.second else ""]


def _readable(text: str) -> tuple[str, list[int]]:
    """The text with "½" as " 1/2" and "1 and 1/2" as "1 1/2", and the place in ``text`` of each of its characters."""
    out, at = [], []
    for n, char in enumerate(spoken(text)):
        plain = unicodedata.normalize("NFKC", char).replace("⁄", "/")
        if "/" in plain and char != "/" and len(plain) > 1:
            plain = f" {plain}"
        out.append(plain)
        at += [n] * len(plain)
    return "".join(out), at + [len(text)]


# --- the parts of a text ------------------------------------------------------------------------------


def _times_in(text: str) -> list[Value]:
    out = []
    for m in easy._WAIT.finditer(text):
        value, start = easy._times(m.group(0))[0], m.start()
        part = _FRACTION.search(text[:start])
        if part and float(m.group(1).replace(",", ".")):  # "1/2 hour", "1 1/2 hours"
            number = float(m.group(1).replace(",", "."))
            low = (int(part.group(1) or 0) + int(part.group(2)) / number) * value[0] / number
            value, start = (low, value[1] if m.group(2) else low), part.start()
        out.append(Value(value, "", start, m.end(), Size("time", *value), unit=m.group(3)[:1].lower()))
    out += [Value((28800.0, 28800.0), "", m.start(), m.end(), Size("time", 28800.0, 28800.0))
            for m in easy._NIGHT.finditer(text)]
    out.sort(key=lambda v: v.start)
    for n in range(len(out) - 1, 0, -1):  # "1 hour and 30 minutes"
        a, b = out[n - 1], out[n]
        single = a.key[0] == a.key[1] and b.key[0] == b.key[1] and not a.key[0] % 60  # no ranges
        if single and a.key[0] >= 3600 > b.key[0] >= 60 \
                and re.fullmatch(r"\s*(?:\b(?:and|und)\b)?\s*", text[a.end:b.start]):
            total = a.key[0] + b.key[0]
            out[n - 1:n + 1] = [Value((total, total), "", a.start, b.end, Size("time", total, total))]
    return out


def _temps_in(text: str) -> list[Value]:
    out = []
    for m in _ONE_TEMP.finditer(text):
        head = m.group(0)
        celsius = bool(re.search(r"(?:\d\s*|[°º]\s*|degrees?\s*|grad\s*)(?:C\b|celsius)", head, re.I))
        fahrenheit = bool(re.search(r"(?:\d\s*|[°º]\s*|degrees?\s*)(?:F\b|fahrenheit)", head, re.I))
        numbers = [int(x) for x in re.findall(r"\d+", head)]
        size = None
        if celsius or fahrenheit or min(numbers) > 260:
            size = Size("heat", *[x if celsius else (x - 32) * 5 / 9 for x in (numbers[0], numbers[-1])],
                        "C" if celsius else "F")
        end = m.start() + len(head.rstrip())
        out.append(Value("-".join(map(str, numbers)) + (" C" if celsius else ""), "", m.start(), end, size,
                         unit=size.unit if size else ""))
    return out


def _size(numbers: list[float], unit: str) -> Size | None:
    spoon = measures._SPOONS.get(unit)
    kind, _, factor = measures._OF.get(unit) or ("volume" if spoon else "", measures.US, spoon or 0)
    return Size(kind, min(numbers) * factor, max(numbers) * factor, unit) if kind and numbers else None


def _system(unit: str) -> str:
    return measures._OF[unit][1] if unit in measures._OF else measures.US


def _numbers(text: str, unit: str) -> list[float]:
    """The numbers of an amount. "1,000 g" is a thousand, "1,500 kg" is not."""
    if unit in ("g", "ml", ""):
        text = re.sub(r"(?<=\d),(?=\d{3}(?!\d))", "", text)
    found = [checks._value(re.sub(r"\s*/\s*", "/", x).replace("-", " ")) for x in re.findall(_N, text)]  # "1-1/2"
    return [float(x) for x in found if x is not None]


def _amounts_in(text: str, taken: list[tuple[int, int]]) -> list[Value]:
    out, at = [], 0
    while m := _NUMBER.search(text, at):
        start, end, shape = m.start(), m.end(), m.lastgroup
        at = end
        if any(a <= start < b for a, b in taken):
            continue
        word = _UNIT.match(text, end)
        said = " ".join((word.group(1) or word.group(2)).casefold().replace(".", " ").split()) if word else ""
        unit = "fl oz" if said.startswith(("fl oz", "fluid")) else \
            _SPOONS.get((word.group(1) or "") if word else "") or _STEP_UNITS.get(said, "")
        if shape == "word":
            if checks._value(m.group()) is None or _ONE_BY_ONE.match(text, end):
                continue
            numbers = [float(checks._value(m.group()))]
        else:
            other = unit and unit not in _LENGTHS
            if shape != "one" and (any(start < b and a < end for a, b in taken) or shape == "sides" and other):
                m = re.compile(_N).match(text, start)  # "2 x 400 g", "2 or 30 minutes": only the first number
                end = at = m.end()
                shape, word, unit = "one", None, ""
            numbers = _numbers(m.group(), unit)
            if not numbers:
                continue
        inside = re.search(_LENGTH, m.group(), re.I) if shape == "sides" else None
        if unit:
            end = at = word.end()
            if dot := _DOT.match(text, end):
                end = at = dot.end()
        elif shape == "sides" and text[end:end + 4].lower().lstrip(" -").startswith("in."):
            unit, end = "inch", text.index(".", end) + 1
            at = end
        elif inside:
            unit = _STEP_UNITS.get(inside.group().casefold().rstrip("."), "inch")
        many = [f"{x:g}" for x in numbers]
        if shape == "sides":
            size = _size(numbers, unit)
            key, parts = f"{'x'.join(many)} {unit}".strip(), ()
            size = Size("pan" if size else "sides", *(size[1:] if size else (min(numbers), max(numbers))))
        else:
            size, key = _size(numbers, unit), f"{'-'.join(many)} {unit}".strip()
            parts = tuple(f"{x} {unit}".strip() for x in many)
        out.append(Value(key, "", start, end, size, None, parts, unit))
    for n in range(len(out) - 1, 0, -1):  # "1 cup plus 2 tablespoons"
        a, b = out[n - 1], out[n]
        if a.size and b.size and a.size.kind == b.size.kind in ("weight", "volume") and b.size.high < a.size.low \
                and _system(a.unit) == _system(b.unit) and _ALSO.fullmatch(text[a.end:b.start]):
            size = Size(a.size.kind, a.size.low + b.size.low, a.size.high + b.size.high)
            out[n - 1:n + 1] = [Value(f"{a.key}+{b.key}", "", a.start, b.end, size, None, a.parts + b.parts, a.unit)]
    return out


# --- what belongs together ------------------------------------------------------------------------------


def agree(a: Size | None, b: Size | None, much: float = 0.15) -> bool | None:
    """Do two sizes say the same, roughly as a cookbook rounds? None: that can't be known (a cup of flour in grams)."""
    if not a or not b or a.kind != b.kind or a.kind == "sides" or (a.unit and a.unit == b.unit):
        return None  # also "200°C (180°C fan)", "400 g (240 g drained)"
    if a.kind == "heat":
        return abs(a.low - b.low) <= 10 and abs(a.high - b.high) <= 10
    little = {"length": 0.3, "pan": 0.3, "volume": 1.0, "weight": 2.0}.get(a.kind, 0)
    much = min(much, 0.08) if a.kind in ("length", "pan") else much

    def near(x: float, y: float) -> bool:
        return abs(x - y) <= max(much * max(x, y), little)

    if a.kind != "pan" and (a.low == a.high) != (b.low == b.high):  # one of them is a range
        return near(min(max(a.low, b.low), a.high, b.high), max(a.low, b.low))
    return near(a.low, b.low) and near(a.high, b.high)


def _how_much(a: Value, b: Value) -> bool:
    """One is a weight and the other a volume: a cup of flour in grams."""
    return bool(a.size and b.size) and {a.size.kind, b.size.kind} == {"weight", "volume"}


def _only(text: str, start: int, end: int, rows: list[Value]) -> bool:
    """Nothing but these values and words such as "about" is there."""
    rest, at = "", start
    for v in rows:
        rest, at = rest + text[at:v.start] + " ", v.end
    return not _FILLER.sub("", rest + text[at:end])


def _with(host: Value, start: int, end: int, rows: list[Value], *, pure: bool = True, each: bool = False) -> Value:
    return replace(host, second=Second("|".join(str(v.row[0]) for v in rows), start, end,
                                       tuple((v.start, v.end) for v in rows), tuple(v.size for v in rows), pure, each))


def _paired(text: str, amounts: list[Value], times: list[Value], temps: list[Value]) -> tuple[list[Value], ...]:
    """The rows of each kind, with the second sizes put with their first."""
    kinds = [sorted(rows, key=lambda v: v.start) for rows in (amounts, times, temps)]
    brackets = [m.span() for m in _BRACKET.finditer(text)]

    def within(v: Value) -> tuple[int, int] | None:
        return next(((a, b) for a, b in brackets if a < v.start < b), None)

    drop: set[int] = set()
    pairs: dict[int, Value] = {}
    outside = sorted((v for rows in kinds for v in rows if not within(v)), key=lambda v: v.start)
    for start, end in brackets:
        before = [v for v in outside if v.end <= start]
        host = before[-1] if before else None
        for n, rows in enumerate(kinds):
            inner = [v for v in rows if within(v) == (start, end)]
            if not inner:
                continue
            rule = "=" in text[start:end]  # "1 lb = 454 g" is true for any amount
            words = text[start + 1:end - 1]
            counts = n != 0 or bool(re.match(rf"(?:{_FILLER.pattern})*{_N}(?:\s+[^\W\d_]+){{0,2}}\s*$", words, re.I))
            if rule or not any(v.size for v in inner) and not counts:
                drop |= {id(v) for v in inner}
                continue
            if n == 2:  # "(175°C, gas 4)"
                inner = sorted(inner + [v for v in kinds[0] if within(v) == (start, end)], key=lambda v: v.start)
            bare = n == 0 and not any(v.size for v in inner)
            fits = host and (any(host is v for v in rows) or bare and any(host is v for v in kinds[2]))
            if fits:
                gap = text[host.end:start]
                close = not gap.strip(" \t.-")
                near = close or (len(gap.split()) <= 4 and not _ELSE.search(gap) and not re.search(r"[.!?]\s", gap))
                pure = _only(text, start, end, inner)
                known = [agree(host.size, v.size) for v in inner]
                a_thing = not host.size and (any(v.size and v.size.kind in ("length", "pan", "sides") for v in inner)
                                             or bool(_THINGS.search(f"{text[host.start:start]}"))
                                             or close and not host.unit)
                each = bool(_EACH.search(words)) or a_thing
                same = any(known) and False not in known
                other = re.match(r"\s*(?:or|oder|not|nicht)\b", words, re.I)  # "(or one 9x13-inch pan)"
                if not other and (same and near or close and pure or n != 1 and near and set(known) == {None}
                                  and (not host.size or all(not v.size or _how_much(host, v) for v in inner))):
                    pairs[id(host)] = _with(host, host.end + len(gap.rstrip()), end, inner, pure=pure, each=each)
                    drop |= {id(v) for v in inner}
                    continue
            drop |= {id(v) for v in inner if n == 0 and not v.size}  # "(see step 3)"
    out = []
    for rows in kinds:
        rows = [pairs.get(id(v), v) for v in rows if id(v) not in drop]
        for n in range(len(rows) - 1, 0, -1):  # "350°F/175°C"
            a, b = rows[n - 1], rows[n]
            if a.second or not (b.size or b.unit):
                continue
            gap, alike = text[a.end:b.start], agree(a.size, b.size)
            if not a.size:
                if a.unit or not re.fullmatch(r"(?:\s+[^\W\d_]+){1,3}(?:\s*[/=≈~]\s*|\s+(?:or|oder)\s+)", gap):
                    continue
                gap = "/"  # "3 onions/450 g"
            if _SLASH.fullmatch(gap) or (  # "2 pounds or 905 g", "2 pounds, 905 g,"
                    re.fullmatch(r"\s+(?:(?:or|oder)\s+)?|,\s*", gap) and a.unit != b.unit
                    and (alike or alike is None and _how_much(a, b))):
                last = b.second.end if b.second else b.end
                inner = [b] if not b.second else [b, *(Value(k, "", s, e, z) for k, (s, e), z in zip(
                    b.second.key.split("|"), b.second.spans, b.second.sizes))]
                start = a.end + re.search(r"\s*(?:[/=≈~,]|\b(?:or|oder)\b|$)", text[a.end:b.start]).start()
                rows[n - 1:n + 1] = [_with(a, start, last, inner)]
        out.append(rows)
    return tuple(out)


def values(text: str) -> dict[str, list[Value]]:
    """The amounts, times and temperatures of a text, in order. An amount goes with its unit and with its second size,
    and a fraction of an hour is one time."""
    plain, at = _readable(text)
    times, temps = _times_in(plain), _temps_in(plain)
    amounts = _amounts_in(plain, [(v.start, v.end) for v in times + temps])

    def there(start: int, end: int) -> tuple[int, int]:
        return at[start], at[end - 1] + 1 if end > start else at[start]

    def placed(v: Value) -> Value:
        start, end = there(v.start, v.end)
        start += len(text[start:end]) - len(text[start:end].lstrip())
        second, said = v.second, text[start:end]
        if second:
            a, b = there(second.start, second.end)
            second = replace(second, start=a, end=b, spans=tuple(there(*x) for x in second.spans), text=text[a:b])
            said = text[start:b] if not v.size else said + text[a:b]  # "3 onions (450 g)"
        return replace(v, start=start, end=end, second=second, said=said)

    return {kind: [placed(v) for v in rows]
            for kind, rows in zip(("amounts", "times", "temps"), _paired(plain, amounts, times, temps))}


# --- compared --------------------------------------------------------------------------------------------


def _wording(a: str, b: str) -> bool:
    """Two second sizes of the same amount, "32 oz|905 g" and "905 g": one only gives more of them. "" is none."""
    one, two = ({k for k in x.split("|") if k} for x in (a, b))
    return one <= two or two <= one


def left(these: list, those: list) -> list[str]:
    """As written: the saved rows of ``these`` that ``those`` don't have as often. A second size that only one of the
    two gives is wording."""
    rest, others = list(these), list(those)
    for same in (lambda a, b: a[2] == b[2], lambda a, b: _wording(a[2], b[2])):
        for row in list(rest):
            found = next((x for x in others if x[0] == row[0] and same(row, x)), None)
            if found is not None:
                others.remove(found)
                rest.remove(row)
    return [row[1] for row in rest]


def same(these: list, those: list) -> bool:
    return not left(these, those) and not left(those, these)


# Where the words about one value end and those about the next begin.
_NEXT = re.compile(r"[;:!?\n]|[.,](?!\d)|\b(?:and|then|or|plus|after|before|und|dann|oder|nach|vor)\b", re.I)
_TIME_WORD = re.compile(r"(?:sec|min|hour|hr|day|degree|fahrenheit|celsius|sekunde|stunde|tag|grad|overnight)", re.I)


def placed(texts: list[str], kind: str, near: bool = True) -> list[tuple[Value, set[str], int, int]]:
    """The values of a kind in these steps, in order: (value, what it is about, which text, which one there). It is about
    the words beside it and, with ``near``, about the time or temperature beside it."""
    out, rows, at = [], {}, 0
    for t, text in enumerate(texts):
        for k, some in values(text).items():
            rows.setdefault(k, []).extend((v, v.start + at, (v.second or v).end + at, t, i) for i, v in enumerate(some))
        at += len(text) + 1
    whole, mine = "\n".join(texts), rows.get(kind, [])
    others = [(k, v, a, b) for k in rows if {k, kind} == {"times", "temps"} for v, a, b, _, _ in rows[k]]
    for n, (v, start, end, t, i) in enumerate(mine):
        first = max((m.end() for m in _NEXT.finditer(whole, 0, start)), default=0)
        last = min([len(whole), *(m.start() for m in _NEXT.finditer(whole, end))][:2])
        first = max(first, mine[n - 1][2] if n else 0)
        last = min(last, mine[n + 1][1] if n + 1 < len(mine) else last)
        about = _about(whole[end:last]) if kind == "amounts" else set()
        about = about or _about(f"{whole[first:start]} {whole[end:last]}")
        if near and others:
            k, other, _, _ = min(others, key=lambda o: max(o[2] - end, start - o[3]))
            about = about | {f"{k} {other.key}"}
        out.append((v, about, t, i))
    return out


_NOTHING = {"until", "done", "ready", "well", "about"}  # they stand beside any time


def _about(text: str) -> set[str]:
    return {w.rstrip("s") for w in re.findall(r"[^\W\d_]{3,}", text.casefold())
            if w not in _STEP_UNITS and w not in easy._STOP | easy._ARTICLES | _NOTHING and not _TIME_WORD.match(w)}


def beside(text: str, value: Value, kind: str) -> set[str]:
    """What this value of the text is about: the words beside it."""
    return next((x[1] for x in placed([text], kind, near=False) if x[0].start == value.start), set())


def subject(text: str) -> set[str]:
    """What a whole step is about, without its amounts, times and temperatures."""
    return _about(text)


def _shared(a: tuple, b: tuple) -> int:
    return len(a[1] & b[1])


def shuffled(these: list[tuple], those: list[tuple]) -> bool:
    """As many values (both as ``placed``), but the words beside them changed places: "2 cups milk and 1 cup cream" and
    "2 cups cream and 1 cup milk"."""
    return len(these) == len(those) and any(
        _shared(these[i], those[j]) + _shared(these[j], those[i]) > _shared(these[i], those[i]) + _shared(these[j], those[j])
        for j in range(len(these)) for i in range(j) if not these[i][0].key == these[j][0].key or not those[i][0].key == those[j][0].key)


def astray(these: list[tuple], those: list[tuple]) -> dict[int, bool]:
    """Which values of ``these`` stand in another order in ``those`` without it being clear that they are about the same
    there (both as ``placed``): the number -> True when they clearly changed places, False when it can't be told."""
    keys = [[str(x[0].row[0]) for x in rows] for rows in (these, those)]
    if keys[0] == keys[1]:
        return dict.fromkeys(range(len(these)), True) if shuffled(these, those) else {}

    def alike(i: int, j: int) -> int:
        return _shared(these[i], those[j])

    at: dict[int, int] = {}
    for i, key in enumerate(keys[0]):
        free = [j for j, k in enumerate(keys[1]) if k == key and j not in at.values()]
        if free:
            at[i] = max(free, key=lambda j: (alike(i, j), -abs(i - j)))
    out: dict[int, bool] = {}
    for i in at:
        for j in at:
            if i < j and at[i] > at[j] and keys[0][i] != keys[0][j]:
                stay, swap = alike(i, at[i]) + alike(j, at[j]), alike(i, at[j]) + alike(j, at[i])
                if stay <= swap:
                    out.update({n: out.get(n, False) or stay < swap for n in (i, j)})
    return out


def of_another(i: int, these: list[tuple], j: int, those: list[tuple]) -> bool:
    """The words beside another value fit better: "fry the onion 2 minutes until done" is not "rest the dough 2 minutes until done"."""
    return max(_shared(x, y) for x, y in [(x, those[j]) for x in these] + [(these[i], y) for y in those]) > _shared(these[i], those[j])


def unplaced(these: list[tuple], those: list[tuple]) -> set[int]:
    """Which values of ``these`` have no certain place in ``those`` (both as ``placed``): in another order there, about
    something else there, or the two differ already, so that the same number can be: 10 and 20 minutes here, 20 and 30 there."""
    keys = [[str(x[0].row[0]) for x in rows] for rows in (these, those)]
    out = set(astray(these, those))
    if keys[0] != keys[1]:
        out |= {i for i, key in enumerate(keys[0]) if (at := [j for j, k in enumerate(keys[1]) if k == key])
                and all(of_another(i, these, j, those) for j in at)}
    if all(Counter(a) - Counter(b) for a, b in (keys, keys[::-1])):
        out |= {i for i, key in enumerate(keys[0]) if key in keys[1] and (len(keys[0]) != len(keys[1]) or keys[1][i] != key
                                                                      or keys[0].count(key) + keys[1].count(key) > 2)}
    return out


def in_order(these: list, those: list) -> bool:
    """Two lists of saved rows: the same values, each in the same place?"""
    return len(these) == len(those) and all(a[0] == b[0] and _wording(a[2], b[2]) for a, b in zip(these, those))


def _how_many(rows: list[Value]) -> int:
    return sum(1 + (len(v.second.spans) if v.second else 0) for v in rows)


def _each_key(rows: list[Value]) -> list[str]:
    return [str(v.row[0]) for v in rows] + [k for v in rows if v.second for k in v.second.key.split("|")]


def differ(a: Value, b: Value) -> bool:
    return a.key != b.key or bool(a.second and b.second and not _wording(a.second.key, b.second.key))


def mismatch(before: str, after: str) -> str:
    """The first amount of ``after`` whose two sizes say different things, as written, or "". ``before`` is the same
    text before it was changed: what was wrong there already is not this change's fault, and when only one of the two
    sizes became another, the other one is old."""
    old, new = values(before), values(after)
    wording = [[w for w in re.findall(r"[^\W\d_]{3,}", re.sub(r"\([^)]*\)", " ", t).casefold()) if w not in _STEP_UNITS]
               for t in (before, after)]
    for kind, rows in new.items():
        was = old[kind]
        there = {(v.key, v.second.key if v.second else "") for v in was}
        keys = {v.key for v in rows}
        had, said = _each_key(was), _each_key(rows)
        as_many = _how_many(rows) >= _how_many(was)
        right = [v for v in rows if v.second and all(agree(v.size, size, 0.08) for size in v.second.sizes)]
        # they did not match, and changing one of the two put that right
        mended = {id(u) for u in was if u.second and any(agree(u.size, size) is False for size in u.second.sizes)
                  and any((u.key == v.key) != (u.second.key == v.second.key) for v in right)}

        def lost(key: str, had: list = had, said: list = said) -> int:
            return max(had.count(key) - said.count(key), 0)

        for n, v in enumerate(rows):
            if not v.second or v.second.each or (v.key, v.second.key) in there:
                continue
            # only one of the two was changed: then it has to come closer than two new ones
            one = any(u.second and (u.key == v.key) != (u.second.key == v.second.key) for u in was)
            if any(agree(v.size, size, 0.08 if one else 0.15) is False for size in v.second.sizes):
                return v.said
            parts = set(v.second.key.split("|"))
            if any(id(u) not in mended and u.key != v.key and u.second and not u.second.each
                   and parts & set(u.second.key.split("|"))
                   and (u.key not in keys or u.second.key == v.second.key) for u in was):
                return v.said
            u = was[n] if len(was) == len(rows) else None  # a cup of flour in grams: as many times as before
            if u and u.second and id(u) not in mended and wording[0] == wording[1]:
                more = v.size.low / u.size.low if u.size and v.size and u.size.kind == v.size.kind and u.size.low else 0
                for a, b in zip(u.second.sizes, v.second.sizes):
                    if more and a and b and a.kind == b.kind and a.low and not 0.8 <= b.low / a.low / more <= 1.25:
                        return v.said
        for u in was:  # one of the two is another now, and they are too far apart to be read as a pair
            if id(u) in mended:
                continue
            key, parts = str(u.row[0]), u.second.key.split("|") if u.second and not u.second.each else []
            first, other = lost(key), any(map(lost, parts))
            if parts and first and (not other or key in parts and lost(key) == 1 and as_many):  # "2 hours, 60 minutes"
                return before[u.second.start:u.second.end].strip(" ,()[]/")
            if parts and other and u.key in keys and not first and as_many and not any(
                    v.key == u.key and v.second and (v.key, v.second.key) not in there for v in rows):
                return next(v.said for v in rows if v.key == u.key)
            if not first:
                continue
            for w in was:  # "3 pounds beef, that is 905 g": the second size stands on its own
                if w.unit != u.unit and w.key in keys and u.size and w.size and u.size.kind == w.size.kind \
                        and abs(u.size.low - w.size.low) <= 0.06 * u.size.low:
                    return w.said
    return ""


def is_size(text: str) -> bool:
    """"905 g", "(about 8 oz / 225 g)": an amount and nothing else."""
    rows = [v for v in values(re.sub(r"[()\[\]]", " ", text))["amounts"] if v.size or v.second]
    whole = [replace(v, end=v.second.end if v.second else v.end) for v in rows]
    return bool(rows) and "=" not in text and _only(text, 0, len(text), whole)


def amounts_said(text: str) -> set[str]:
    """Every amount in a text, each end of a range and each second size on its own."""
    rows = values(text)["amounts"]
    return {*_each_key(rows), *(part for v in rows for part in v.parts)}
