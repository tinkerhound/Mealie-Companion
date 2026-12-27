"""What else a recipe's web page says: nutrition, serving size, cuisine and diet, for what is still empty in Mealie.

It comes with the same look at the page as the author (``author.ask``), from the recipe data (schema.org) in it. ``taken`` keeps
the page's own words, only text, with that answer in ``authors.json`` ("more"):

    {"nutrition": {Mealie's key: text}, "serving": text, "cuisine": [text], "diet": [text]}

``offers`` reads those words again each time and says what a person can add to the recipe as it is now. A value is only offered when
it is one clear number in Mealie's unit, or in one that converts to it; what is not clear is named and left out. Nothing that is
there is ever replaced, and nothing is added without a person's OK.

Mealie keeps nutrition as bare numbers in text (calories in kcal, sodium and cholesterol in mg, the rest in g). It has no field for
the serving size: that goes into the recipe's ``extras``, under ``KEY``, as the page wrote it.
"""

from __future__ import annotations

import hashlib
import json
import re
import string
from datetime import datetime
from decimal import ROUND_HALF_UP, Decimal
from typing import Any, Callable

from . import author
from .cleanup_feature import SuggestionStore
from .diets import diet_problem
from .measure_feature import still_fits
from .httpclient import HttpError
from .mealie import MealieClient
from .store import SnapshotStore, utc_now
from .tag_cleanup import avoid_old, find_item
from .tagging import MAX_NEW_NAME_LEN, _names, _resolve
from .tagsettings import TagSettings, name_key
from .writer import WriteResult, _no_answer, apply_change, marker_value

FEATURE = "page"
KEY = "mealieCompanionServingSize"
NOTE_KEY = "mealieCompanionPage"  # says when, and lets undo find the change when Mealie's answer got lost
TEXT_CHARS, CUISINES, DIETS = 120, 5, 11

# Mealie's keys: the words for them, the unit, the most that can be true for one serving, and words a page may add to the number
NUTRITION: dict[str, tuple[str, str, int, str]] = {
    "calories": ("Calories", "kcal", 10_000, "calories energy"),
    "fatContent": ("Fat", "g", 2000, "total fat"),
    "saturatedFatContent": ("Saturated fat", "g", 2000, "saturated fat"),
    "unsaturatedFatContent": ("Unsaturated fat", "g", 2000, "unsaturated fat"),
    "transFatContent": ("Trans fat", "g", 2000, "trans fat"),
    "cholesterolContent": ("Cholesterol", "mg", 10_000, "cholesterol"),
    "sodiumContent": ("Sodium", "mg", 50_000, "sodium"),
    "carbohydrateContent": ("Carbohydrates", "g", 2000, "total carbohydrate carbohydrates carbs"),
    "fiberContent": ("Fiber", "g", 2000, "dietary fiber fibre"),
    "sugarContent": ("Sugar", "g", 2000, "sugar sugars"),
    "proteinContent": ("Protein", "g", 2000, "protein"),
}
_UNITS = {**dict.fromkeys(("kcal", "kcals", "cal", "cals", "calorie", "calories", "kilocalorie", "kilocalories"), "kcal"),
          **dict.fromkeys(("kj", "kilojoule", "kilojoules"), "kJ"),
          **dict.fromkeys(("g", "gram", "grams"), "g"), **dict.fromkeys(("mg", "milligram", "milligrams"), "mg")}
_TIMES = {("g", "mg"): Decimal(1000), ("mg", "g"): Decimal("0.001"), ("kJ", "kcal"): 1 / Decimal("4.184")}
_NUMBER = re.compile(r"([0-9]{1,6}(?:\.[0-9]{1,6})?|\.[0-9]{1,6})(?: ?([a-z][a-z ]*))?\.?")
_THOUSANDS = re.compile(r"[1-9][0-9]{0,2}\.[0-9]{3}")  # "1.200" is 1200 on many sites

# schema.org's RestrictedDiet, in the words of Companion's own tags (tagsettings.DEFAULT_TAGS)
_DIETS = {"glutenfree": "Gluten Free", "vegan": "Vegan", "vegetarian": "Vegetarian", "diabetic": "Diabetic", "halal": "Halal", "hindu": "Hindu", "kosher": "Kosher",
          "lowcalorie": "Low Calorie", "lowfat": "Low Fat", "lowlactose": "Low Lactose", "lowsalt": "Low Salt"}


# --- the page's own words ----------------------------------------------------------------


def _words(value: Any) -> list[str]:
    """Each text or number in it, made fit to show. Not the ones that are far too long."""
    out = []
    for one in (value if isinstance(value, list) else [value])[:50]:
        one = str(one) if isinstance(one, (int, float)) and not isinstance(one, bool) and abs(one) < 1e9 else one
        out += [t for t in map(author.clean, author._plain(one)) if 0 < len(t) <= TEXT_CHARS]
    return out


def taken(data: dict) -> dict[str, Any]:
    """What to remember of a page's recipe data, which can be anything."""
    table = data.get("nutrition")
    table = table[0] if isinstance(table, list) and len(table) == 1 else table
    table = table if isinstance(table, dict) else {}
    diets = data.get("suitableForDiet")
    diets = [x.get("@id") if isinstance(x, dict) else x for x in (diets if isinstance(diets, list) else [diets])[:50]]
    # Two different values for one thing are put side by side: that is no clear number, and it is shown as such.
    said = {key: " / ".join(dict.fromkeys(_words(table.get(key))))[:TEXT_CHARS] for key in NUTRITION}
    return {"nutrition": {k: v for k, v in said.items() if v}, "serving": next(iter(_words(table.get("servingSize"))), ""),
            "cuisine": [part.strip() for text in _words(data.get("recipeCuisine")) for part in re.split(r"[,;|]", text) if part.strip()][:50],
            "diet": _words(diets)}


def _checked(more: Any) -> dict[str, Any]:
    """What was remembered, looked at again: the file can be damaged."""
    more = more if isinstance(more, dict) else {}
    table = more.get("nutrition")
    return taken({"nutrition": {**(table if isinstance(table, dict) else {}), "servingSize": more.get("serving")}, "recipeCuisine": more.get("cuisine"),
                  "suitableForDiet": more.get("diet")})


def amount(key: str, text: str) -> tuple[str, bool] | None:
    """(the number as Mealie keeps it, whether it was converted). None: not one clear and likely number."""
    _, unit, most, more = NUTRITION[key]
    m = _NUMBER.fullmatch(text.casefold())
    if not m or _THOUSANDS.fullmatch(m[1]):
        return None
    words = (m[2] or "").split()
    given = _UNITS.get(words[0]) if words else None
    if given:
        words = words[1:]
    if not set(words) <= {*more.split(), "of", "per", "serving"} or (not given and unit == "mg"):  # a bare number there is g on one site and mg on another
        return None
    given, number = given or unit, Decimal(m[1])
    if given != unit:
        if (given, unit) not in _TIMES:
            return None
        number *= _TIMES[given, unit]
        if given == "kJ":
            number = number.quantize(Decimal(1), ROUND_HALF_UP)
    return (format(number.normalize(), "f"), given != unit) if number <= most else None


# --- for one recipe -----------------------------------------------------------------------


def _empty(value: Any) -> bool:
    return value is None or (isinstance(value, str) and not value.strip())


def _tag_offers(recipe: dict, more: dict, tags: list[dict], settings: TagSettings, own_tags: tuple[str, ...]) -> tuple[list[dict], list[str]]:
    names, left = [], []
    for text in more["cuisine"]:
        name = author._name(text)
        if name and len(name) <= MAX_NEW_NAME_LEN:
            names.append(string.capwords(name) if name.islower() else name)
        else:
            left.append(f"Cuisine “{text}”: not a name for a tag")
    names = names[:CUISINES]
    for text in more["diet"][:DIETS]:
        m = re.fullmatch(r"(?:(?:https?://)?(?:www\.)?schema\.org/|schema:)?([a-z -]+?)(?:[ -]?diet)?/?", text, re.I)
        name = _DIETS.get(re.sub(r"[ -]", "", m[1]).lower()) if m else None
        if name:
            names.append(name)
        else:
            left.append(f"Diet “{text}”: not one Companion knows")
    on = _names(recipe.get("tags"))
    has = {name_key(n) for n in on} | {name_key(c) for c in map(settings.canonical, on) if c}
    categories, own, out = {name_key(c) for c in settings.category_choices()}, {name_key(n) for n in own_tags if n}, []
    for name in names:
        name = settings.canonical(name) or name
        item = find_item(tags, name, avoid=avoid_old("tag", settings))
        name = item["name"] if item else name
        key = name_key(name)
        if key in has or name in (x["name"] for x in out):
            continue
        no = ("on your list of names that are never used" if settings.is_blocked(name) else "on your list of tags to remove" if settings.is_junk(name)
              else "a tag Companion uses for itself" if key in own else "a category in your lists, not a tag" if key in categories else "")
        if no:
            left.append(f"“{name}”: {no}")
            continue
        group = next((g for g in settings.one_of if key in {name_key(n) for n in g}), ())
        taken_by = [n for n in [*on, *(x["name"] for x in out)] if name_key(n) in {name_key(g) for g in group}]
        problem = diet_problem(name, recipe, settings)
        why = (f"Check this first: {problem}." if problem else f"You use only one of {', '.join(group)}, and there is {taken_by[0]}." if taken_by
               else "Your settings say that only people use this tag." if settings.is_by_hand(name) else "")
        out.append({"id": f"tag:{name}", "kind": "tag", "name": name, "new": item is None, "text": f"Tag: {name}", "why": why, "on": item is not None and not why})
    return out, left


def wants_tags(more: Any) -> bool:
    more = _checked(more)
    return bool(more["cuisine"] or more["diet"])


def offers(recipe: dict, more: Any, tags: list[dict], settings: TagSettings, own_tags: tuple[str, ...] = ()) -> dict[str, Any]:
    """{"list": [{"id", "kind", "text", "why", "on", ...}], "left": what is not offered and why}: only for what is empty in this recipe."""
    more, out, left = _checked(more), [], []
    now = recipe.get("nutrition")
    for key, (label, unit, _, _) in NUTRITION.items():
        text = more["nutrition"].get(key)
        # An older Mealie does not have every key: it would throw that value away.
        if not text or (now and key not in now) or not _empty((now or {}).get(key)):
            continue
        found = amount(key, text)
        if found:
            out.append({"id": key, "kind": "nutrition", "value": found[0], "text": f"{label}: {found[0]} {unit}", "why": f"The page says “{text}”." if found[1] else "", "on": True})
        else:
            left.append(f"{label} “{text}”: not one clear amount")
    size = author._name(more["serving"])
    if size and any(c.isalpha() for c in size) and _empty((recipe.get("extras") or {}).get(KEY)):
        out.append({"id": "serving", "kind": "serving", "value": size, "text": f"Serving size: {size}", "why": "", "on": True})
    elif more["serving"] and not size and _empty((recipe.get("extras") or {}).get(KEY)):
        left.append(f"Serving size “{more['serving']}”: it can't be used the way it is written")
    offered, no = _tag_offers(recipe, more, tags, settings, own_tags)
    return {"list": out + offered, "left": left + no}


def mark(recipe: dict, offered: dict[str, Any]) -> str:
    """Stands for what someone saw: this version of the recipe, and what could be added to it."""
    return hashlib.sha256(json.dumps([recipe["updatedAt"], recipe.get("orgURL"), offered]).encode()).hexdigest()[:16]


def apply(client: MealieClient, store: SnapshotStore, recipe: dict, chosen: list[dict], tags: list[dict], settings: TagSettings, *,
          now: Callable[[], datetime] = utc_now, left: list[str] | None = None) -> WriteResult:
    """Add exactly these offers in one write; undo works. A tag that Mealie does not have yet is made first. ``tags`` gets it too. When it
    goes wrong after that, ``left`` gets a line about each new tag that is in Mealie now, or may be."""
    values = {x["id"]: x["value"] for x in chosen if x["kind"] == "nutrition"}
    names = [x["name"] for x in chosen if x["kind"] == "tag"]
    note = marker_value(", ".join(x["id"] for x in chosen), now())
    extras = {**(recipe.get("extras") or {}), **{KEY: x["value"] for x in chosen if x["kind"] == "serving"}, NOTE_KEY: note}
    changes: dict[str, Any] = {"extras": extras}
    if values:
        changes["nutrition"] = {**(recipe.get("nutrition") or dict.fromkeys(NUTRITION)), **values}
    created: list[str] = []
    before, making = len(tags), bool(names)
    try:
        if names:
            found, created = _resolve(client, names, "tag", create=True, existing=tags, settings=settings)
            changes["tags"] = [dict(t) for t in recipe.get("tags") or []] + found
        making = False
        result = apply_change(client, store, recipe, changes, feature=FEATURE, note={"markerValue": note, "createdNames": created}, now=now)
    except Exception as exc:
        if left is not None:
            left += [f"The new tag “{t['name']}” is in Mealie now." for t in tags[before:]]
            if making and isinstance(exc, HttpError) and _no_answer(exc):  # it stopped at the first one that is not in the list
                name = next(n for n in names if not find_item(tags, n, avoid=avoid_old("tag", settings)))
                left.append(f"The new tag “{name}” may be in Mealie now: Mealie did not say whether it was made.")
        raise
    still_fits(SuggestionStore(store.root.parent), recipe, result)
    return result


def lines(snap: dict) -> list[str]:
    """For the History page: what a change put into the recipe."""
    old, sent = snap.get("old") or {}, snap.get("sent") or {}
    was, new = old.get("nutrition") or {}, sent.get("nutrition") or {}
    added = [f"{label} {new[key]} {unit}" for key, (label, unit, _, _) in NUTRITION.items() if not _empty(new.get(key)) and new[key] != was.get(key)]
    size = (sent.get("extras") or {}).get(KEY)
    return ([f"Nutrition: {', '.join(added)}"] if added else []) + ([f"Serving size: {size}"] if size and size != (old.get("extras") or {}).get(KEY) else [])


def changes_size(snap: dict) -> bool:
    old, sent = (((snap.get(k) or {}).get("extras") or {}).get(KEY) for k in ("old", "sent"))
    return "extras" in (snap.get("sent") or {}) and old != sent
