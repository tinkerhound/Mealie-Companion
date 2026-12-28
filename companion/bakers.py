"""Baker's percentages: what each ingredient of a bread dough weighs against the flour, which is 100%.

Only arithmetic, no AI: "Flour 100%, water 65%, salt 2%, yeast 1%". ``measure_feature.py`` puts it in a note under the recipe.

Nothing at all when it is not certain:

- Only a dough with wheat, rye or spelt flour, yeast or sourdough starter, and water or milk. Each flour and each liquid needs a weight: its own, or
  that of a cup from ``food_weights.py``. A line that is only text could be flour too, so then there is nothing either.
- Only one dough: no recipe with parts, a filling, a glaze or a topping.
- Any other ingredient without a certain weight is left out and named. Salt and dry yeast in spoons have their own weight here.
- A starter is not split in flour and water: it has its own percentage.
"""

from __future__ import annotations

import re
from typing import Callable, Mapping, Sequence

from . import food_weights
from .measures import _unit_of, is_amount

TITLE = "Baker's percentages"
_FLOUR_WORDS = frozenset("""flour flours all purpose ap plain white bread strong very whole wheat wholewheat wholemeal wholegrain grain rye spelt dark light medium
    cake pastry unbleached bleached organic stone stoneground ground fine extra tipo type 0 00 405 550 630 812 1050 997 1150 1370""".split())
_DURUM = {"semolina", "semolina flour", "durum flour", "durum wheat flour"}
_MEAL = re.compile(r"flour|\bmeal\b|semolina|durum|\b(?:rye|spelt|wheat|mix)\b", re.I)
_DRY_YEAST = {f"{kind}yeast" for kind in ("", "dry ", "dried ", "active dry ", "active dried ", "instant ", "instant dry ", "rapid rise ", "quick rise ", "bread machine ", "fast action dried ")}
_YEAST = _DRY_YEAST | {"fresh yeast", "cake yeast", "compressed yeast"}
_STARTER = re.compile(r"(?:(?:active|ripe|fed|bubbly|mature|sourdough|wheat|rye) )*(?:starter|levain)")
_FINE_SALT = {"salt", "table salt", "fine salt", "fine sea salt"}
_SPOON = {**dict.fromkeys(_DRY_YEAST, 3.0), **dict.fromkeys(_FINE_SALT, 6.0)}  # grams in a teaspoon
# Everything else that can be in a dough. A food that is in none of these lists can be a flour with a name of its own, or a topping: then nothing.
_IN_DOUGH = frozenset(name.strip() for name in """sugar, white sugar, granulated sugar, caster sugar, superfine sugar, brown sugar, light brown sugar, dark brown sugar, honey, molasses, maple syrup,
    malt, malt syrup, barley malt syrup, malt powder, diastatic malt powder, butter, unsalted butter, salted butter, lard, shortening, vegetable shortening, oil, olive oil,
    extra virgin olive oil, vegetable oil, canola oil, sunflower oil, neutral oil, avocado oil, egg, eggs, large egg, large eggs, egg yolk, egg yolks, egg white, egg whites, sour cream, yogurt, plain yogurt,
    milk powder, dry milk, dry milk powder, nonfat dry milk, powdered milk, potato flakes, kosher salt, sea salt, coarse salt, flaky salt, vital wheat gluten, wheat gluten, bread improver, vinegar, lemon juice,
    baking soda, baking powder, vanilla, vanilla extract, cardamom, cinnamon, ground cinnamon, seeds, mixed seeds, sesame seeds, sunflower seeds, pumpkin seeds, poppy seeds, flax seeds, flaxseed, linseed, chia seeds,
    caraway seeds, fennel seeds, nuts, walnuts, pecans, hazelnuts, raisins, dried cranberries, currants, olives, rosemary, fresh rosemary, thyme, garlic, pepper, black pepper, cornmeal""".split(","))
_TWO_JOBS = re.compile(r"\b(?:spread|roll(?:ed)? (?:it |the dough )?up|roll into a log|cinnamon rolls?|sticky buns?|babka|pizza|calzones?|stuffed|stuff|doughnuts?|donuts?|monkey bread|coffee cake)\b", re.I)
_LIQUID = re.compile(r"(?!.*\b(?:dry|dried|powdered)\b).*\b(?:water|milk|buttermilk|beer)")
_PARTS = re.compile(r"\b(?:filling|fillings|glaze|frosting|icing|toppings?|sauce|streusel|crumble|syrup for|egg wash|two doughs|second dough|other dough)\b", re.I)
_ELSEWHERE = re.compile(r"\bfor\b|\b(?:dusting|greasing|brushing|sprinkling|rolling|garnish|divided|optional)\b", re.I)
_MORE = re.compile(r"(?:,\s*)?\b(?:plus|and|with)?\s*(?:some\s+)?(?:more|extra)\b.*$", re.I)  # "plus more for dusting": the amount is that of the dough
_SAYS_FLOUR, _SAYS_LIQUID = re.compile(r"(?<!almond )(?<!coconut )\bflour\b|semolina", re.I), re.compile(r"\b(?:water|milk|buttermilk|beer)\b", re.I)
_SAYS_YEAST = re.compile(r"(?<!nutritional )\byeast\b|\bsourdough\b.*\bstarter\b|\blevain\b", re.I)
_WET = (0.3, 1.1)  # the water in a dough; outside this it is a batter, or something was read wrong


def _weight(line: Mapping, name: str) -> tuple[float, bool] | None:
    """(grams, whether that is about), or None."""
    unit, words = _unit_of(line.get("unit"), spoons=True), f"{(line.get('food') or {}).get('name') or ''}, {line.get('note') or ''}"
    if not unit or not is_amount(line.get("quantity")) or _ELSEWHERE.search(_MORE.sub("", words)) or re.search(r"\bor\b", words, re.I) \
            or food_weights.says_weight(words):
        return None
    if unit[0] == "weight":
        return line["quantity"] * unit[2], False
    if name in _SPOON:
        return (line["quantity"] * unit[2] / 5 * _SPOON[name], True) if unit[2] in (5.0, 15.0) and not (line.get("note") or "").strip() else None
    grams = food_weights.grams(line)
    return (grams, True) if grams else None


def _percent(part: float) -> str:
    return f"{part * 100:.0f}%" if part >= 0.0995 else f"{part * 100:.1f}".removesuffix(".0") + "%"


def text(recipe: Mapping, lines: Sequence[Mapping], in_two_places: Callable[[Mapping], bool]) -> str:
    """The percentages, or "". ``lines``: without what Companion put behind them. ``in_two_places``: whether a line has more of its amount
    in its words ("plus 2 tablespoons")."""
    return _work_out(recipe, lines, in_two_places)[0]


def why_not(recipe: Mapping, lines: Sequence[Mapping], in_two_places: Callable[[Mapping], bool]) -> str:
    """The line that is why there are no percentages, in words, or "". Only for what looks like a dough: flour, yeast or starter, and a liquid,
    whether these are linked to a food or only text."""
    said = [food_weights._name((x.get("food") or {}).get("name") or x.get("note") or "") for x in lines]
    dough = all(any(sign.search(x) for x in said) for sign in (_SAYS_FLOUR, _SAYS_YEAST, _SAYS_LIQUID))
    return _work_out(recipe, lines, in_two_places)[1] if dough else ""


def _work_out(recipe: Mapping, lines: Sequence[Mapping], in_two_places: Callable[[Mapping], bool]) -> tuple[str, str]:
    """(the percentages, or the one line that is why there are none). Both "": it is no dough, or not only one."""
    steps = recipe.get("recipeInstructions") or []
    foods = [food_weights._name((x.get("food") or {}).get("name") or "") for x in lines]
    if len(set(filter(None, foods))) < len([f for f in foods if f]) or _TWO_JOBS.search(" ".join([recipe.get("name") or "", *(s.get("text") or "" for s in steps)])):
        return "", ""  # butter twice, or a dough that something goes on or in: not all of it is for the dough
    if [n for n, x in enumerate(lines) if (x.get("title") or "").strip()] not in ([], [0]) or _PARTS.search(" ".join(
            [recipe.get("name") or "", *(f"{s.get('title') or ''} {s.get('text') or ''}" for s in steps),
             *(f"{x.get('title') or ''} {(x.get('food') or {}).get('name') or ''} {x.get('note') or ''}" for x in lines)])):
        return "", ""
    flour, flour_about, liquid, rises, others, left = 0.0, False, 0.0, False, {}, []
    for line in lines:
        food = ((line.get("food") or {}).get("name") or "").strip()
        if not food:
            if line.get("referencedRecipe") or line.get("unit") or line.get("quantity") or (line.get("note") or "").strip():
                words = (line.get("note") or "").strip()
                return "", f"“{words}” is not linked to a food" if words and not line.get("referencedRecipe") else ""  # it can be anything
            continue
        name = food_weights._name(food)
        weight = None if in_two_places(line) else _weight(line, name)
        if _MEAL.search(name) or name in _DURUM:
            if not weight or not (name in _DURUM or "flour" in name and set(name.replace(",", " ").split()) <= _FLOUR_WORDS):
                return "", f"it is not certain what “{food}” weighs"
            flour, flour_about = flour + weight[0], flour_about or weight[1]
            continue
        starter = name in _YEAST or bool(_STARTER.fullmatch(name))
        if not (starter or name in _FINE_SALT or name in _IN_DOUGH or _LIQUID.fullmatch(name)):
            return "", f"Companion does not know if “{food}” goes in the dough"
        rises = rises or starter
        if weight and not food_weights.only_fine(line.get("note") or ""):
            weight = None  # "in the roasting tray", "to soak the raisins"
        if _LIQUID.fullmatch(name):
            if not weight:
                return "", f"it is not certain what “{food}” weighs"
            liquid += weight[0]
        if weight:
            before = others.get(name, (0.0, False))
            others[name] = before[0] + weight[0], before[1] or weight[1]
        elif name not in left:
            left.append(name)
    if not flour or not rises or not _WET[0] <= liquid / flour <= _WET[1]:
        return "", ""
    left += [name for name, (grams, _) in others.items() if name not in left and grams / flour < 0.0005]
    parts = ["Flour 100%"] + [f"{name} {'about ' if about or flour_about else ''}{_percent(grams / flour)}"
                              for name, (grams, about) in sorted(others.items(), key=lambda x: not _LIQUID.fullmatch(x[0])) if name not in left]
    return ", ".join(parts) + "." + (f" Not counted: {', '.join(left)}." if left else ""), ""


def is_title(title: str | None) -> bool:
    return "baker's percent" in (title or "").lower().replace("’", "'")
