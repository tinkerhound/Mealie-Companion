"""Foods and units known to Mealie, and checks that a match really appears in the text.

Mealie's fuzzy matching is loose (unit 70, food 85), so a returned id is not proof the
parser got it right. Before a line is accepted, the matched unit's and food's names must
actually appear in the original line.
"""

from __future__ import annotations

import re
import unicodedata
from typing import Iterable

# Common short forms Mealie's seed units may not list. Short forms (two letters or fewer)
# are matched case-sensitively, so "T" (tablespoon) and "t" (teaspoon) never mix.
EXTRA_UNIT_FORMS: dict[str, tuple[str, ...]] = {
    "tablespoon": ("T", "Tb", "Tbs", "tbs", "tbsp", "Tbsp", "tbl", "tblsp"),
    "teaspoon": ("t", "ts", "tsp", "tsps"),
    "cup": ("c", "C"),
    "ounce": ("oz", "ozs"),
    "fluid ounce": ("fl oz", "fl. oz", "fl ozs", "fl. ozs"),
    "pound": ("lb", "lbs"),
    "gram": ("g", "gr", "grams"),
    "kilogram": ("kg", "kgs"),
    "milliliter": ("ml", "mL"),
    "millilitre": ("ml", "mL"),
    "liter": ("l", "L", "litre"),
    "litre": ("l", "L", "liter"),
    "pint": ("pt",),
    "quart": ("qt",),
    "gallon": ("gal",),
}
# One unit, however Mealie calls it. Not a packet: that is a small one.
EXTRA_UNIT_FORMS.update(dict.fromkeys(("package", "pack", "pkg"), ("package", "packages", "pack", "packs", "pkg", "pkgs")))

_WORD = re.compile(r"[a-z0-9]+")
FRACTIONS = "¼½¾⅐⅑⅒⅓⅔⅕⅖⅗⅘⅙⅚⅛⅜⅝⅞"


def normalize(text: str) -> str:
    """Lower case, accents removed, punctuation and hyphens become spaces."""
    text = unicodedata.normalize("NFKD", text or "")
    text = "".join(c for c in text if not unicodedata.combining(c))
    return " ".join(_WORD.findall(text.lower()))


def word_variants(word: str) -> set[str]:
    """A word and its simple English plural/singular forms."""
    out = {word, word + "s", word + "es"}
    if word.endswith("y") and len(word) > 2:
        out.add(word[:-1] + "ies")
    if word.endswith("ies") and len(word) > 4:
        out.add(word[:-3] + "y")
    if word.endswith("es") and len(word) > 3:
        out.add(word[:-2])
    if word.endswith("s") and len(word) > 2:
        out.add(word[:-1])
    # leaf/leaves, half/halves, loaf/loaves
    if word.endswith("ves") and len(word) > 4:
        out.add(word[:-3] + "f")
    if word.endswith("f") and len(word) > 2:
        out.add(word[:-1] + "ves")
    return out


def phrase_in_text(phrase: str, text: str) -> bool:
    """Every word of ``phrase`` (allowing simple plurals) is a whole word in ``text``."""
    words = normalize(phrase).split()
    if not words:
        return False
    text_words = set(normalize(text).split())
    return all(word_variants(w) & text_words for w in words)


def _form_in_raw_text(form: str, text: str) -> bool:
    form = form.strip().rstrip(".")
    if not form:
        return False
    short = len(form.replace(" ", "")) <= 2
    # A short form ("t", "g", "c") must follow a number, a space, "(" or the start, so the
    # "t" in "don't" never counts as a teaspoon.
    before = r"(?<![^\s\d(" + FRACTIONS + r"/])" if short else r"(?<![A-Za-z])"
    pattern = before + re.escape(form).replace(r"\ ", r"\s*") + r"\.?(?![A-Za-z])"
    return re.search(pattern, text, 0 if short else re.IGNORECASE) is not None


def _form_length_at_start(form: str, text: str) -> int:
    form = form.strip().rstrip(".")
    if not form:
        return 0
    short = len(form.replace(" ", "")) <= 2
    m = re.match(re.escape(form).replace(r"\ ", r"\s*") + r"(?![^\W\d_])", text, 0 if short else re.IGNORECASE)
    return m.end() if m else 0


class Catalog:
    def __init__(self, foods: Iterable[dict], units: Iterable[dict]):
        self.foods = {f["id"]: f for f in foods}
        self.units = {u["id"]: u for u in units}
        self._food_by_name: dict[str, dict] = {}
        for food in self.foods.values():
            for name in self.food_names(food):
                self._food_by_name.setdefault(normalize(name), food)

    # --- foods -----------------------------------------------------------------------

    @staticmethod
    def food_names(food: dict) -> list[str]:
        names = [food.get("name") or "", food.get("pluralName") or ""]
        names += [a.get("name") or "" for a in food.get("aliases") or []]
        return [n for n in names if n.strip()]

    def find_food_by_name(self, name: str) -> dict | None:
        """Exact match on name, plural or alias (case, accents, punctuation and simple
        plurals ignored)."""
        key = normalize(name)
        if not key:
            return None
        if key in self._food_by_name:
            return self._food_by_name[key]
        words = key.split()
        last_variants = word_variants(words[-1])
        for variant in last_variants:
            hit = self._food_by_name.get(" ".join(words[:-1] + [variant]))
            if hit:
                return hit
        return None

    def add_food(self, food: dict) -> None:
        """Add a food created during this cycle."""
        self.foods[food["id"]] = food
        for name in self.food_names(food):
            self._food_by_name.setdefault(normalize(name), food)

    def food_in_text(self, food: dict, text: str) -> bool:
        return any(phrase_in_text(n, text) for n in self.food_names(food))

    # --- units -----------------------------------------------------------------------

    @staticmethod
    def unit_forms(unit: dict) -> list[str]:
        forms = [unit.get("name"), unit.get("pluralName"), unit.get("abbreviation"), unit.get("pluralAbbreviation")]
        forms += [a.get("name") for a in unit.get("aliases") or []]
        name = (unit.get("name") or "").strip().lower()
        forms += list(EXTRA_UNIT_FORMS.get(name, ()))
        if name:
            forms += [name + "s", name + "es"]
        return [f for f in forms if f and f.strip()]

    def unit_in_text(self, unit: dict, text: str) -> bool:
        return any(_form_in_raw_text(f, text) for f in self.unit_forms(unit))

    def units_at_start(self, text: str) -> list[dict]:
        """The units a text starts with ("cups flour", "-oz can"); the longest form wins, so
        "fl oz" is not an ounce. Several, if Mealie has the same unit twice."""
        text = text.lstrip(" \t\u00a0-")
        best, out = 0, []
        for unit in self.units.values():
            length = max((_form_length_at_start(f, text) for f in self.unit_forms(unit)), default=0)
            if length and length >= best:
                out = out + [unit] if length == best else [unit]
                best = length
        return out
