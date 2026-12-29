"""What a cup of a food weighs, for "2 cups flour (about 250 g)". Only a table and arithmetic: no AI, nothing about Mealie.

A missing weight is better than a wrong one:

- A food counts only by its whole name. "almond flour" is not flour and "peanut butter" is not butter: a word that is not in
  the table means no weight.
- Only foods for which the usual kitchen charts agree, within about 15% of the number here. Flour is as spooned in the cup and leveled. Where
  packing matters (brown sugar) the line has to say so. Left out because charts differ: spelt flour, salt, nuts, cheese, potato starch.
- The other words of the line (its note) have to be known too: "softened" is fine, "cooked", "heaping" or "or almond flour" is not.
- A line that says a weight already gets none, and neither does an amount below ``LEAST`` grams.

``measure_feature.py`` puts them in a recipe, ``bakers.py`` counts with them.
"""

from __future__ import annotations

import re
from typing import Any, Mapping

from .measures import _unit_of, is_amount

LEAST = 9.5
_US_CUP = 236.588
# grams in a US cup: the names, with a comma between them
CUPS: dict[float, str] = {
    125: "flour, all purpose flour, plain flour, white flour, unbleached flour, unbleached all purpose flour, ap flour",
    130: "bread flour, strong flour, strong white flour, strong bread flour, strong white bread flour, white bread flour, unbleached bread flour",
    120: "whole wheat flour, wholewheat flour, wholemeal flour, white whole wheat flour, cake flour, self rising flour, self raising flour, "
         "cornstarch, corn starch",
    112: "rye flour",
    165: "semolina flour",
    140: "cornmeal, corn meal, yellow cornmeal",
    115: "powdered sugar, confectioners sugar, confectioner's sugar, confectioners' sugar, icing sugar, tapioca flour, tapioca starch",
    200: "sugar, white sugar, granulated sugar, granulated white sugar, white granulated sugar, cane sugar, arborio rice",
    215: "packed brown sugar, packed light brown sugar, packed dark brown sugar, "
         "vegetable oil, canola oil, olive oil, extra virgin olive oil, sunflower oil, neutral oil, cooking oil, oil",
    227: "butter, unsalted butter, salted butter, sour cream",
    218: "coconut oil",
    195: "shortening, vegetable shortening",
    88: "cocoa powder, unsweetened cocoa powder, unsweetened cocoa, rolled oats, old fashioned oats, old fashioned rolled oats, oats, quick oats",
    340: "honey, molasses",
    315: "maple syrup, pure maple syrup",
    325: "corn syrup, light corn syrup, dark corn syrup",
    240: "milk, whole milk, skim milk, low fat milk, buttermilk, yogurt, yoghurt, plain yogurt, plain yoghurt, pumpkin puree, ricotta, ricotta cheese",
    235: "water, warm water, lukewarm water, cold water, hot water, boiling water, heavy cream, whipping cream, heavy whipping cream, half and half",
    225: "mayonnaise",
    230: "cream cheese",
    185: "long grain rice, long grain white rice, uncooked rice, uncooked white rice, basmati rice, jasmine rice",
    170: "chocolate chips, semisweet chocolate chips, semi sweet chocolate chips",
    150: "raisins",
    245: "applesauce, unsweetened applesauce",
}
_GRAMS = {name.strip(): grams for grams, names in CUPS.items() for name in names.split(",")}
# Words in the note that do not change how much is in the cup.
_FINE = frozenset("""softened melted cold chilled warm warmed lukewarm hot room temperature at and cooled slightly divided cubed cut into small cubes
    pieces organic unsalted salted optional plus more extra for dusting the pan surface work rolling greasing brushing kneading as needed if
    good quality full fat whole freshly plain about approximately bowl to taste""".split())
_WEIGHT = re.compile(r"\d\s*-?\s*(?:g|gr|grams?|grammes?|kgs?|kilos?|kilograms?|ozs?|ounces?|lbs?|pounds?)\b", re.I)
# The parser leaves these out of the note at times. "1-1/2 cups" is one number.
_UNSURE = re.compile(r"\b(?:heap\w*|scant|rounded|generous|sifted|cooked)\b|\d\s*(?:[-–]|to)\s*\d+(?![\d/])", re.I)
SAYS = r"about \d+(?:\.\d+)? k?g"
_OURS = re.compile(rf" / {SAYS}(?=\))|\s*\({SAYS}\)")


def _name(text: str) -> str:
    return " ".join(re.sub(r"[-‐-–]", " ", text.lower().replace("’", "'")).split())


def cup_of(food: str, note: str = "") -> float | None:
    """Grams in a US cup of it, or None. ``note``: the other words of the line."""
    name, words = _name(food), re.findall(r"[^\W_]+(?:'\w+)?|[%+&/]", _name(note))
    if words.count("packed") == 1 and not name.startswith("packed ") and f"packed {name}" in _GRAMS:
        name = f"packed {name}"
        words = [w for w in words if w not in ("packed", "firmly")]
    return _GRAMS.get(name) if set(words) <= _FINE else None


def only_fine(note: str) -> bool:
    return set(re.findall(r"[^\W_]+(?:'\w+)?|[%+&/]", _name(note))) <= _FINE


def says_weight(*texts: str | None) -> bool:
    return any(_WEIGHT.search(x or "") for x in texts)


def grams(line: Mapping[str, Any]) -> float | None:
    """What the amount of an ingredient line weighs, from the table. ``line``: without a bracket of ours."""
    unit, food, note = _unit_of(line.get("unit"), spoons=True), (line.get("food") or {}).get("name") or "", line.get("note") or ""
    if not unit or unit[0] != "volume" or not is_amount(line.get("quantity")) or says_weight(food, note, line.get("originalText")) \
            or _UNSURE.search(line.get("originalText") or ""):
        return None
    cup = cup_of(food, note)
    # Companion's cup is 240 ml and has 16 tablespoons; the other units have their own exact size
    return cup and line["quantity"] * unit[2] / (240 if unit[2] in (240.0, 15.0, 5.0) else _US_CUP) * cup


def about(line: Mapping[str, Any]) -> str:
    """"about 250 g", or ""."""
    weight = grams(line)
    return said(weight) if weight and weight >= LEAST else ""


def said(weight: float) -> str:
    if weight >= 997.5:
        return f"about {round(weight / 50) * 50 / 1000:g} kg"
    step = 1 if weight < 50 else 5
    return f"about {int(weight / step + 0.5) * step} g"


def _any_weight(texts: dict[str, str], line: dict) -> bool:
    """Is the weight in it the one this table gives? Another one is the writer's own, and that is an amount of the recipe."""
    ours = {about({**line, "note": note}) for note in (texts.get("note", line.get("note")), "", "packed")} - {""}  # (someone can have added a word since)
    return any(all(x in line[k] for k in texts) for x in ours)


def unweighed(line: dict) -> dict:
    """The line without "about 250 g", for the AI and the checks of what it wrote: a rounded weight from a table is no amount of
    the recipe, and must not get in a step as one."""
    texts = {k: _OURS.sub("", line[k]) for k in ("note", "display") if isinstance(line.get(k), str) and _OURS.search(line[k])}
    if not texts or (_unit_of(line.get("unit"), spoons=True) or ("",))[0] != "volume":
        return line
    weight, bare = _any_weight(texts, line), {**line, **texts}
    return bare if weight else line
