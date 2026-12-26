"""Which foods or units in Mealie may be the same thing under two names. Plain rules, no AI.

Two names only count as the same when nothing but spelling differs: capitals, spaces, accents, hyphens, a plural, or two known
spellings of one word. A word more or less ("brown sugar" and "sugar") always makes another food, and so does another order of the
words ("milk chocolate"). Typing mistakes are not guessed at. A name may also be the plural or an alias that Mealie has for the other.
"""

from __future__ import annotations

import re
import unicodedata
from typing import Any, Iterable

from .writer import _LETTERS

FOOD, UNIT = "food", "unit"
KINDS = (FOOD, UNIT)

# Without the s it is something else: pepper is a spice, peppers are a vegetable. Also as the last word of a longer name (cayenne peppers) ...
_OTHER_ALONE = {"greens", "peppers", "bitters", "sweets", "mints", "peppermints", "spearmints", "shells", "spirits", "crisps", "grits", "drippings"}
# ... but not in these, where one and more are the same thing. Short on purpose: a pair that is not offered harms nobody.
_SAME_AFTER_ALL = {"bell pepper", "sweet pepper", "chili pepper", "chile pepper", "jalapeno pepper", "serrano pepper", "poblano pepper", "habanero pepper",
                   "taco shell", "tart shell", "pie shell", "potato crisp"}
_OTHER_WHOLE = {"chips", "smarties", "smartie", "mixed spices"}  # only as the whole name: chocolate chips are more than one chocolate chip
_NO_PLURAL = {"grounds", "haggis", "cassis", "anis", "pois", "oasis", "molasses", "swiss"}
_IRREGULAR = {"leaves": "leaf", "loaves": "loaf", "halves": "half", "calves": "calf", "hooves": "hoof", "geese": "goose"}
# As one word it is something else than as two.
_OTHER_JOINED = {"sweetbread", "sweetmeat", "cornflour", "groundnut", "mincemeat", "whitefish", "bluefish", "redfish", "blackfish", "ladyfinger"}
# Chilli powder is only chillies in Britain, and chili powder a mix of spices in America.
_OTHER_SPELLED = {"chili powder"}
_SPELLINGS = {"yoghurt": "yogurt", "yogourt": "yogurt", "chilli": "chili", "chilly": "chili", "chily": "chili", "doughnut": "donut",
              "omelette": "omelet", "catsup": "ketchup", "fibre": "fiber", "savoury": "savory", "houmous": "hummus", "hommus": "hummus",
              "tumeric": "turmeric", "brocolli": "broccoli", "broccolli": "broccoli", "zuchinni": "zucchini", "zuccini": "zucchini",
              "zucchinni": "zucchini", "parmesean": "parmesan", "cinammon": "cinnamon", "cinnammon": "cinnamon", "avacado": "avocado",
              "mayonaise": "mayonnaise", "lasagne": "lasagna", "barbeque": "barbecue", "whiskey": "whisky", "handfull": "handful"}
_UNITS = {  # up to two letters: exactly like this, because T is a tablespoon and t a teaspoon
    "tablespoon": "T Tb tb TB Tbs tbs tbsp tbl tbls tblsp", "teaspoon": "t ts tsp", "cup": "c C", "ounce": "oz Oz OZ",
    "fluid ounce": "floz|fl oz|fluid oz", "pound": "lb Lb LB lbs", "gram": "g gm gramme", "kilogram": "kg Kg KG kgs kilo kilogramme",
    "milligram": "mg", "milliliter": "ml mL ML mls millilitre", "centiliter": "cl cL CL centilitre", "deciliter": "dl dL DL decilitre",
    "liter": "l L ltr litre", "pint": "pt pts", "quart": "qt qts", "gallon": "gal gals", "piece": "pc pcs", "package": "pkg pkgs", "dozen": "doz"}
_UNIT_OF = {form: unit for unit, forms in _UNITS.items() for form in (unit, *(forms.split("|") if "|" in forms else forms.split()))}


def tidy(name: Any) -> str:
    """One line, single spaces, one way to write the same letters. "" when nothing is left."""
    text = unicodedata.normalize("NFKC", str(name or "")).replace("\ufe0f", "")
    text = "".join(c for c in text if unicodedata.category(c) != "Cf" or c == "\u200d")
    return " ".join(text.split()).strip(" ,;:\u200d")


def _bare(text: str) -> str:
    """Without accents, but only on Latin letters: elsewhere they make another letter."""
    out: list[str] = []
    for c in unicodedata.normalize("NFD", text.translate(_LETTERS)):
        if not (unicodedata.combining(c) and out and out[-1].isascii()):
            out.append(c)
    return unicodedata.normalize("NFC", "".join(out))


def _words(text: str) -> str:
    text = re.sub(r"\blad(?:y['’]?s|ies['’]?) (?=fingers?\b)", "okra ", text)  # lady's fingers are okra, lady fingers are biscuits
    text = re.sub(r"['’‘`´]", "", text.replace("&", " and "))
    text = re.sub(r"[-‐‑‒–—_]", " ", text)
    return " ".join(w if w[:-1].isdigit() else w.rstrip(".") for w in text.split())


def _one(word: str) -> str:
    """The word without its plural. Not always a real word: only for comparing."""
    if word in _IRREGULAR:
        return _IRREGULAR[word]
    if word == "pie":
        return "py"
    if not word.isalpha() or not word.isascii() or len(word) < 4 or word in _NO_PLURAL:
        return word
    if word.endswith("ies"):
        return word[:-3] + "y"
    if word.endswith("ie"):  # cookie, as cookies
        return word[:-2] + "y"
    if word.endswith("oes") or re.search(r"(ch|sh|x|ss|zz)es$", word):
        return word[:-2]
    if word.endswith("che"):  # quiche, as quiches
        return word[:-1]
    return word[:-1] if word.endswith("s") and not word.endswith(("ss", "us")) else word


def _other_without_s(text: str) -> bool:
    """Is this the name of something else than the same name without its s? ``text`` as ``_words`` leaves it."""
    words = text.split()
    if text in _OTHER_WHOLE or not words or words[-1] not in _OTHER_ALONE:
        return text in _OTHER_WHOLE
    return _spelled(" ".join(map(_one, words[-2:]))) not in _SAME_AFTER_ALL


def _single(text: str) -> str:
    if not _other_without_s(text):
        return " ".join(map(_one, text.split()))
    *first, last = text.split()
    return " ".join([*map(_one, first), last])


def _spelled(text: str) -> str:
    text = re.sub(r"\b5 ?spice\b", "five spice", re.sub(r"\bhand full\b", "handful", text))
    return " ".join(_SPELLINGS.get(w, w) for w in text.split())


_STEPS = (("Only capitals or spaces differ.", str.casefold), ("Only the accents differ.", _bare), ("Only hyphens or punctuation differ.", _words),
          ("One is the plural of the other.", _single), ("Two spellings of the same word.", _spelled))


def key(name: Any) -> str:
    """The same for all names that ``why_same`` could call the same."""
    text = tidy(name)
    for _, step in _STEPS:
        text = step(text)
    return text.replace(" ", "")


def why_same(a: Any, b: Any) -> str:
    """Why these two names are the same thing, in words; "" if they are not."""
    a, b = tidy(a), tidy(b)
    if not a or not b:
        return ""
    for why, step in _STEPS:
        if step is _bare:
            if {a, b} == {"rose", "rosé"}:
                return ""
            marks = [[c for c in unicodedata.normalize("NFD", x) if unicodedata.combining(c)] for x in (a, b)]
            if all(marks) and marks[0] != marks[1]:  # pâtes and pâté
                return ""
        a, b = step(a), step(b)
        if a == b:
            return why if a and not (step is _spelled and a in _OTHER_SPELLED) else ""
    joined = a.replace(" ", "")
    if joined == b.replace(" ", "") and joined not in _OTHER_JOINED and joined.isalpha():
        return "Only the spaces between the words differ."
    return ""


# --- units --------------------------------------------------------------------------------------------


def unit_of(name: Any) -> str:
    """The common unit that this is a name of; "" when it is none."""
    text = tidy(name).rstrip(".")
    if len(text) <= 2:
        return _UNIT_OF.get(text, "")
    text = _words(_bare(text.casefold()))
    return next((_UNIT_OF[x] for x in (text, _single(text), _single(text).replace(" ", "")) if x in _UNIT_OF), "")


def why_same_unit(a: Any, b: Any) -> str:
    first, second = unit_of(a), unit_of(b)
    a, b = tidy(a).rstrip("."), tidy(b).rstrip(".")
    if first or second:
        if first != second:
            return ""
        return why_same(a, b) if len(a) > 2 and len(b) > 2 and why_same(a, b) else f"Both are ways to write {first}."
    if min(len(a), len(b)) <= 2:  # capitals may matter
        return "Only capitals or spaces differ." if a and a == b else ""
    return why_same(a, b)


# --- in Mealie's lists ----------------------------------------------------------------------------------


def aliases(item: dict) -> list[str]:
    return [str(a.get("name") or "") for a in item.get("aliases") or [] if isinstance(a, dict) and tidy(a.get("name"))]


def size(unit: dict) -> tuple[float, str] | None:
    """The standard size of a unit, such as 240 milliliter."""
    if not unit.get("standardQuantity") or not unit.get("standardUnit"):
        return None
    return round(float(unit["standardQuantity"]), 6), str(unit["standardUnit"])


def sizes_differ(a: dict, b: dict) -> bool:
    return None not in (size(a), size(b)) and size(a) != size(b)


def why_pair(kind: str, a: dict, b: dict) -> str:
    """Why these two foods or units of Mealie may be the same; "" if nothing says so."""
    names, same = (tidy(a.get("name")), tidy(b.get("name"))), why_same_unit if kind == UNIT else why_same
    if not all(names):
        return ""
    if kind == UNIT and (sizes_differ(a, b) or (unit_of(names[0]) and unit_of(names[1]) and unit_of(names[0]) != unit_of(names[1]))):
        return ""
    if why := same(*names):
        return why
    for x, y in ((a, b), (b, a)):
        if tidy(y.get("pluralName")) and not _other_without_s(_words(_bare(tidy(x["name"]).casefold()))) and same(x["name"], y["pluralName"]):
            return f"“{tidy(x['name'])}” is the plural that Mealie has for “{tidy(y['name'])}”."
        if any(same(x["name"], other) for other in aliases(y)):
            return f"“{tidy(x['name'])}” is already an alias of “{tidy(y['name'])}”."
        short = tidy(y.get("abbreviation")) if kind == UNIT and not unit_of(x["name"]) and not unit_of(y["name"]) else ""
        if short and short == tidy(x["name"]):
            return f"“{short}” is the abbreviation of “{tidy(y['name'])}”."
    return ""


def pairs(kind: str, items: Iterable[dict]) -> list[tuple[dict, dict, str]]:
    """All pairs that may be the same, with the reason, in the order of the list."""
    items = list(items)
    places: dict[str, list[int]] = {}
    for n, item in enumerate(items):
        names = [item.get("name"), item.get("pluralName"), *aliases(item), *([item.get("abbreviation")] if kind == UNIT else [])]
        keys = {key(x) for x in names if tidy(x)} | ({unit_of(x) for x in names if tidy(x)} if kind == UNIT else set())
        for k in keys - {""}:
            places.setdefault(k, []).append(n)
    near = {(i, j) for found in places.values() for x, i in enumerate(found) for j in found[x + 1:]}
    return [(items[i], items[j], why) for i, j in sorted(near) if (why := why_pair(kind, items[i], items[j]))]
