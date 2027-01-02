"""Is this recipe badly imported, and what would repair it? The text under a video often ends up as a recipe with the first ingredient as its title,
the whole method in one step, and that step a second time as its own name.

    look(recipe)                      ->  a list of ``Change``: each one separate, with a reason in plain English. Empty: nothing looks wrong
    repaired(recipe, keys, ...)       ->  a copy of the recipe with only the chosen changes in it. Nothing is written to Mealie here

Plain rules, no AI, for English. A good recipe must give no change at all, so a sign that good recipes show too ("Serve with rice.", a few things to do in one
step, "ketchup, mustard and relish") only counts next to one that they do not: a lost first ingredient, or a step whose name is its whole text. Only a line with a few foods to put on top is offered by itself: nothing is wrong with the
recipe then (``only_garnish``). The words of the recipe stay as they are: they are
moved, never rewritten, and ``_lost`` compares them before and after. An amount, a time or a number of servings is never made up.

What an AI could add later, behind the same checks: a better title; an ingredient that is only named in the steps, in any wording; steps in other languages or
without full stops; what "a few toppings" are. It should only propose more ``Change``s, not get another way to write.
"""

from __future__ import annotations

import copy
import re
import uuid
from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass, replace
from typing import Any

from . import step_links
from .catalog import FRACTIONS, Catalog, normalize, word_variants
from .clear_steps import _STARTS, MOST_WORDS_IN_ALL, is_clear, points_back
from .easy_words import is_warning, sentences
from .known_foods import KnownFoods
from .lines import _FOR_TWO, _ONE_THING, _OR_BRACKET, DETAIL_WORDS, NUMBER_WORDS, PREP_WORDS, skip_reason
from .step_names import without_doubled

LOST, TITLE, DOUBLED, TWICE, SPLIT_STEP, SPLIT_LINE, SUBSTITUTE, BESIDE = "lost", "title", "doubled", "twice", "split-step", "split-line", "substitute", "beside"


@dataclass(frozen=True)
class Change:
    key: str  # "split-step 1": the same as long as the recipe is
    kind: str
    why: str
    before: str
    after: tuple[str, ...]  # the new texts. For TITLE () when a person has to give one; for SUBSTITUTE (the food, "if you don't like curry")
    at: int = 0  # which line or step, from 0
    needs: str = ""  # the key of a change that has to be made too


def look(recipe: dict, known: KnownFoods | None = None, *, again: bool = False) -> list[Change]:
    """What looks wrong, and the repair. ``known``: the food list with the owner's own foods. ``again``: it was repaired before, so it was a bad import
    also when the strong signs are gone: what was left out then is found too."""
    known = known or KnownFoods()
    lines, steps = recipe.get("recipeIngredient") or [], recipe.get("recipeInstructions") or []
    if not steps or any(not isinstance(x.get("text") or "", str) for x in steps):
        return []
    found = [*_lost_food(recipe, lines, steps, known), *_doubled(steps), *_twice(steps)]
    if again and all(c.kind != LOST for c in found):
        found += _title_left(recipe, lines, steps, known)
    strong = again or any(c.kind == LOST or c.kind == DOUBLED and _all_of_it(steps[c.at]) for c in found)
    found += _split_steps(steps, found, strong)
    found += _split_lines(lines, known, strong)
    if strong:
        found += [*_substitutes(lines, known), *_beside(recipe, lines, steps, known)]
    return [c for c in found if _fits(recipe, c, found)]


def only_garnish(kinds: Iterable[str]) -> bool:
    """Nothing looks wrong: there is only a line that could be a few lines."""
    return set(kinds) == {SPLIT_LINE}


def _fits(recipe: dict, change: Change, every: list[Change]) -> bool:
    chosen = [c for c in every if c is change or c.key == change.needs]
    return not _lost(recipe, _apply(recipe, chosen, "", {}), chosen)


def repaired(recipe: dict, keys: Iterable[str] | None = None, *, title: str = "", foods: dict[str, dict] | None = None, known: KnownFoods | None = None, again: bool = False) -> dict:
    """The recipe with these changes; None: all that need nothing from a person. ``title``: his own words for the title. ``foods``: the food in Mealie
    ({"id", "name"}) for the name of a substitute; without it that change can't be made, and the words stay in the line. ValueError, to show as it is,
    when a change can't be made: then none is."""
    foods, title = foods or {}, " ".join(title.split())
    changes = {c.key: c for c in look(recipe, known, again=again)}

    def ready(c: Change) -> bool:
        if c.kind == SUBSTITUTE:
            food = foods.get(c.after[0]) or {}
            return bool(food.get("id")) and any(Catalog([food], []).find_food_by_name(x) for x in (known or KnownFoods()).names(c.after[0]))
        return c.kind != TITLE or bool(c.after or title)

    chosen = [k for k, c in changes.items() if ready(c)] if keys is None else list(dict.fromkeys(keys))
    if any(k not in changes for k in chosen):
        raise ValueError("The recipe has changed since. Look at it again.")
    for c in (changes[k] for k in chosen):
        if not ready(c):
            raise ValueError("The recipe needs a title." if c.kind == TITLE else f"Mealie does not have the food “{c.after[0]}” yet.")
        if c.needs and c.needs not in chosen:
            raise ValueError(f"“{c.why}” only works together with “{changes[c.needs].why}”")
    some = [c for k, c in changes.items() if k in chosen]
    new = _apply(recipe, some, title, foods)
    if lost := _lost(recipe, new, some):
        split = lost == _A_LINK and {SPLIT_STEP, SPLIT_LINE} <= {c.kind for c in some}
        raise ValueError(f"The repair would lose words ({lost}), so nothing is changed." +
                         (" Take off the tick at the change that splits the ingredient line, or at the one that splits its step." if split else ""))
    return new


# --- the title is an ingredient --------------------------------------------------------

_UNIT = r"(?:cups?|tbsps?|tablespoons?|tsps?|teaspoons?|lbs?|pounds?|oz|ounces?|g|grams?|kg|ml|bags?|cans?|tins?|jars?|packs?|packages?|packets?|pkgs?|box(?:es)?|blocks?|bunch(?:es)?|tubs?|cartons?|sheets?|heads?|sticks?|slices?)"
_AMOUNT = re.compile(rf"(?:[\d{FRACTIONS}][\d\s/.,{FRACTIONS}-]*|(?:an?|one|two|three|four|half\s+an?)\s+){_UNIT}\b\.?\s+(?:of\s+)?", re.I)
_BOUGHT = re.compile(r"(?:frozen|shelf[- ]stable|store[- ]?bought|pre[- ]?cooked|leftover|canned|tinned)\s+", re.I)
# A bracket about buying this very thing, and nothing else: "(better than store-bought)" and "(I use canned chickpeas)" are said of a dish.
_FROM_A_SHOP = re.compile(r"""\(\s*(?:
    (?:i|we)\s+(?:got|get|buy|bought|found)\s+mine\b[^()]*
    |(?:i|we)\s+(?:got|get|buy|bought|found)\s+(?:it|them|this|these)\s+(?:at|from|in)\s+[^(),;]*\b(?:store|shop|market|supermarket|freezer|aisle|costco|aldi|lidl|walmart|trader\s+joe['’]?s)\b[^()]*
    |(?:i|we)\s+(?:use|used|like|buy|bought|got|get|found)\s+(?:the|a|some)\s+(?:[^\W\d_]+\s+){0,3}(?:ones?|kind|brand)
    |(?:any\s+brand|store[- ]?bought|from\s+(?:the\s+)?(?:[^\W\d_]+\s+)?(?:store|shop|market|freezer))(?:\s+(?:is|are)\s+(?:fine|ok|okay|good)|\s+works)?
    )\s*[.!]?\s*\)""", re.I | re.X)
_PUT_IN = r"(?:add|stir\s+in|toss\s+in|mix\s+in|pour\s+in|drop(?:\s+in)?|layer|arrange|place|put|lay|nestle|tip|scatter|crumble|season|cook|brown|sear|fry|boil)"
_MADE_HERE = re.compile(r"\b(?:dough|batter|shape|form|roll|knead|fill|filling|wrap|wrappers?|fold|assemble|make|stuff|freez\w*|crimp|seal)\b", re.I)
_PANTRY = frozenset("salt pepper oil water garlic butter sugar flour sauce onion egg milk vinegar powder juice broth stock starch extract".split())
_MARKS = re.compile(r"\([^()]*\)")
# "2 chicken breasts": with only a number it has to be a piece of meat or fish as a shop sells it. "24 meatballs" and "12 dinner rolls" are what is made.
_COUNT = re.compile(r"\d{1,2}\s+(?=[^\W\d_])")
_PIECES = frozenset("breast thigh drumstick leg wing tender chop cutlet steak fillet filet shank".split())
_RAW = frozenset(("Meat", "Poultry", "Fish and seafood"))
# Bought pastry is rolled out too. Who makes it has flour.
_PASTRY = frozenset(("puff pastry", "frozen puff pastry", "phyllo dough", "pie crust", "pizza dough", "shortcrust pastry"))
_ROLL_OUT = r"(?:unroll|unfold|roll\s+out|thaw|cut)"
# "Canned Tomato Sauce" and "Hummus (...)" can be the dish. After other work, "season the sauce" is then about what was made; only "add the sauce" is not.
_ADDED = r"(?:add|stir\s+in|toss\s+in|mix\s+in|pour\s+in|drop\s+in|tip)"
_WORK = re.compile(r"\b(?:mix|combine|blend|whisk|stir|pur[eé]e|mash|everything|ingredients)\b", re.I)
_KEPT = re.compile(r"\b(?:jars?|canner|water\s+bath|ice\s+cube|mou?lds?|containers?|freez\w*|ice\s+cream\s+maker)\b", re.I)
_INTO = r"(?!\s+(?:back\s+)?(?:in)?to\s+(?:[^\W\d_]+\s+){0,3}(?:bowls?|bags?|trays?|bottles?|plates?|platter|dish)\b)"
_NOT_WORK = frozenset("oil butter salt pepper water".split())
_MADE_OF_MEAT = frozenset("meatball sausage patty burger".split())
_AS_IT_GROWS = _RAW | {"Vegetables", "Fruit"}
_FIRST_PREPARED = r"(?:press|drain|rinse|pat|trim|thaw|cut|slice|cube|dice|chop|peel)"
_ANOTHER_THING = re.compile(r"\bmake\s+(?:the|a|your)\s+(?:marinade|sauce|glaze|dressing|rub|gravy|slurry)\b", re.I)


def _line_words(lines: list[dict]) -> set[str]:
    text = " ".join([*(step_links._line_text(x) for x in lines), *(x.get("title") or "" for x in lines)])
    return {v for w in normalize(text).split() for v in word_variants(w)}


def _is_food(name: str, known: KnownFoods) -> bool:
    return bool(name.strip()) and known.find(name) is not None


def _piece(name: str, known: KnownFoods) -> str:
    """"chicken" for "chicken breasts", "salmon" for "salmon fillets". "" for anything else."""
    *front, last = normalize(name).split() or [""]
    food = known.find(" ".join(front)) if front and word_variants(last) & _PIECES else None
    return " ".join(front) if food and food.group in _RAW else ""


def _lost_food(recipe: dict, lines: list[dict], steps: list[dict], known: KnownFoods) -> list[Change]:
    title = " ".join((recipe.get("name") or "").split())
    if not lines or not title:
        return []
    plain = " ".join(_MARKS.sub(" ", title).split())
    amount, bought = _AMOUNT.match(plain), _BOUGHT.match(plain)
    count = None if amount or bought else _COUNT.match(plain)
    rest = plain[m.end():] if (m := amount or bought or count) else plain
    if amount and (more := _BOUGHT.match(rest)):
        rest = rest[more.end():]
    if not (amount or bought or count or _FROM_A_SHOP.search(title)) or re.search(r"[:&+|!?]|\b(?:and|with|or|in|on)\b", rest, re.I):
        return []
    words = rest.split(",")[0].split()

    def is_it(name: str) -> bool:  # "feta" is on the list as "feta cheese"
        return bool(_piece(name, known)) if count else _is_food(name, known) or _is_food(f"{name} cheese", known) or bool(_piece(name, known))

    start = next((n for n in range(len(words)) if is_it(" ".join(words[n:]))), None)
    if start is None or not all(normalize(w) in DETAIL_WORDS | PREP_WORDS or _is_food(w, known) for w in words[:start]):
        return []
    name = " ".join(words[start:])
    heads = {v for n in [name, *known.names(name)] for v in word_variants(normalize(n).split()[-1])}
    if heads & _line_words(lines):
        return []
    if (animal := _piece(name, known)) and not word_variants(animal.split()[-1]) & _line_words(lines):  # "Season the chicken", and no other chicken in the recipe
        heads |= word_variants(animal.split()[-1])
    food = known.find(name)
    pastry = bool(food and food.name in _PASTRY) and not word_variants("flour") & _line_words(lines)
    put_in = rf"(?:{_PUT_IN}|{_ROLL_OUT})" if pastry else _PUT_IN
    text = " ".join(s.get("text") or "" for s in steps)
    if animal:  # nobody makes a chicken thigh: "To make the marinade, ..." is about something else
        text = _ANOTHER_THING.sub("", text)
    any_head = rf"(?:{'|'.join(map(re.escape, sorted(heads, key=len, reverse=True)))})\b"
    others = {v for w in _line_words(lines) if len(w) > 2 for v in word_variants(w)} - {v for w in _NOT_WORK for v in word_variants(w)} - DETAIL_WORDS - PREP_WORDS

    def worked(before: str) -> bool:  # something was done with the other ingredients
        return bool(_WORK.search(before)) or bool(set(normalize(before).split()) & others)

    grows = bool(animal) or bool(food and food.group in _AS_IT_GROWS and not word_variants(normalize(name).split()[-1]) & _MADE_OF_MEAT)
    if (amount or count) and (grows or food and food.group == "Tofu and such"):  # "Press the tofu and cut into cubes." comes before it is used
        first = re.search(rf"\b{_FIRST_PREPARED}\s+(?:dry\s+)?(?:the\s+|your\s+)?{any_head}(?:\s+{any_head})*", text, re.I)
        if first and not worked(text[:first.start()]) and not re.search(rf"\b{any_head}", text[:first.start()], re.I) and not _MADE_HERE.search(text[:first.end()]):
            text = text[first.end():]
    used = re.search(rf"\b{put_in}\b(?:\s+[^\W\d_]+){{0,4}}?\s+{any_head}", text, re.I)
    named = re.search(rf"\b{any_head}", text, re.I)
    if used and not (amount or count) and not pastry and _KEPT.search(text):  # canned or frozen here
        return []
    if used and not grows and not pastry and (not amount or food and food.group == "Sauces and condiments") and worked(text[:named.start()]):
        used = re.search(rf"\b{_ADDED}\s+(?:(?!(?:and|to|into|in|on|over|with|for|of)\b)[^\W\d_]+\s+){{0,3}}?{any_head}{_INTO}", text, re.I)
    if not used or named.start() < used.start() or _MADE_HERE.search(text[:used.start() if pastry else used.end()]):  # "fill the dumplings": they are what is made
        return []
    lost = Change(LOST, LOST, f"The title is an ingredient, and the steps use it: “{name}” is in no ingredient line.", title, (title,))
    dish = _title_of(" ".join(words), lines, known)
    why = "The title is an ingredient. This one is only a suggestion, made of the recipe's own words." if dish else "The title is an ingredient. The recipe needs a title."
    return [lost, Change(TITLE, TITLE, why, title, (dish,) if dish else (), needs=LOST)]


def _title_left(recipe: dict, lines: list[dict], steps: list[dict], known: KnownFoods) -> list[Change]:
    """The title is still the ingredient, which an earlier repair put in the lines."""
    title = _plain(recipe.get("name"))
    rest = [x for x in lines if not title or title not in (_plain(x.get("originalText")), _plain(x.get("note")))]
    return [replace(c, needs="") for c in _lost_food(recipe, rest, steps, known) if c.kind == TITLE] if len(rest) < len(lines) else []


def _title_of(food: str, lines: list[dict], known: KnownFoods) -> str:
    """"Chicken Potstickers with Coconut Milk and Red Curry Paste". "" unless two lines surely have something that says what the dish is."""
    names = []
    for line in lines:
        text = (line.get("food") or {}).get("name") or _AMOUNT.sub("", _MARKS.sub(" ", line.get("note") or ""), count=1)
        name = " ".join(text.split(",")[0].split())
        if len(_BETWEEN.split(text)) > 2 or _FOR_TWO.search(text):  # what goes on top
            continue
        if len(name.split()) <= 4 and _is_food(name, known) and (normalize(name) == "coconut milk" or not any(set(normalize(name).split()) & word_variants(w) for w in _PANTRY)):
            names.append(name)
    return " ".join(w if w in ("with", "and", "of") else w[:1].upper() + w[1:] for w in f"{food} with {names[0]} and {names[1]}".split()) if len(names) > 1 else ""


# --- steps ----------------------------------------------------------------------------


def _plain(text: str) -> str:
    return " ".join((text or "").split()).casefold().rstrip(" .!?:;,…")


def _all_of_it(step: dict) -> bool:
    """Its name is the whole step, of more than one sentence or a long one: nobody writes that."""
    text = step.get("text") or ""
    return len(text.split()) > 8 and _plain(text) in (_plain(step.get("summary")), _plain(step.get("title")))


def _doubled(steps: list[dict]) -> list[Change]:
    return [Change(f"{DOUBLED} {n + 1}", DOUBLED, f"The name of step {n + 1} is the text of the step a second time.",
                   next(old[k] for k in ("title", "summary") if old.get(k) != new.get(k)), ("",), n)
            for n, (old, new) in enumerate(zip(steps, without_doubled(steps))) if old != new]


# Work that is really done twice: "Brush with butter and fold in thirds.", "Add one egg and beat well.", "Pour in half of the milk."
_AGAIN = re.compile(rf"""\b(?:fold|stretch|turn|flip|knead|roll|brush|coat|rest|rise|chill|layer|repeat|spread|dip|baste|dredge|again|another|more|stir|whisk|punch|rinse|sprinkle|beat
    |one|each|half|halves|(?:a|one|two)[- ](?:third|quarter|fourth)s?|third|quarter|remaining|other|next|second|some|few|little|bit|part|portion|batch(?:es)?|at\s+a\s+time|alternat\w*|gradually)\b
    |\b(?:add|mix\s+in|pour(?:\s+in)?|crack|drop|place|put|lay|take|ladle|spoon|scoop)\s+(?:in\s+)?(?:an?\b|two\b|three\b|[\d{FRACTIONS}])""", re.I | re.X)


def _twice(steps: list[dict]) -> list[Change]:
    return [Change(f"{TWICE} {n + 1}", TWICE, f"Step {n + 1} is the same as step {n}.", b["text"], (), n)
            for n, (a, b) in enumerate(zip(steps, steps[1:]), 1)
            if len((b.get("text") or "").split()) > 5 and _plain(a.get("text")) == _plain(b["text"]) and not _AGAIN.search(b["text"])
            and not any((b.get(k) or "") not in ("", a.get(k)) and _plain(b[k]) != _plain(b["text"]) for k in ("title", "summary"))]


_FIRST_WORD = re.compile(r"^(?:(?:and\s+)?then|next|now|finally|lastly|after\s+that)\b,?\s+", re.I)
_STAGES = [(name, re.compile(pattern, re.I)) for name, pattern in (
    ("heat", r"(?:pre-?\s?heat|(?:heat|turn\s+on)\b[^.]*\boven)\b"),
    ("serve", r"(?:to\s+serve|serve|enjoy)\b"),
    ("top", r"(?:garnish|top|sprinkle|drizzle|decorate|finish)\b"),
    ("cook", r"(?:(?:cover|return|transfer)\b[^.]*\b(?:and|then)\s+)?(?:bake|roast|grill|broil|fry|air\s?-?fry|heat|warm|melt|simmer|boil|microwave|cook|saut[eé]|sear|brown|bring|steam|slow\s+cook|pressure\s+cook)\b"),
    ("wait", r"(?:let|allow|chill|refrigerate|cool|rest|marinate|freeze)\b"),
    ("mix", r"(?:mix|whisk|stir|combine|beat|blend|toss|season)\b"),
    ("put", r"(?:add|pour|place|put|spread|layer|arrange|lay|transfer|spoon|line|grease|spray|divide|fold|drain|remove|cut|chop|slice|dice|mince)\b"))]
_LEAD_IN = re.compile(r"(?:in|into|on|using|with|for)\s+[^,.]+,\s+", re.I)
_BESIDE_IT = re.compile(r"\b(?:meanwhile|while|halfway|during|the\s+last|every|occasionally|if|be\s+careful|careful|again|repeat)\b", re.I)
_NOT_PLAIN = re.compile(r"[<>*_|#\[\]{}]|://|www\.|^\s*(?:\d+\s*[.):]|[-–•])", re.M)


def _stage(sentence: str) -> str:
    """"mix" for "In a bowl, whisk the eggs". "" when it does not start with something to do."""
    text = _FIRST_WORD.sub("", sentence)
    text = text[m.end():] if (m := _LEAD_IN.match(text)) else text
    text = re.sub(r"^(?:\w+ly|just)\s+", "", text, flags=re.I)
    return next((name for name, start in _STAGES if start.match(text)), "do" if _STARTS.match(text) else "")


def _goes_with(sentence: str, stage: str) -> bool:
    """It stays with the sentence before it: "Whisk together.", "It should bubble.", "Do not let it burn."."""
    few = len(sentence.split())
    return (not stage or is_warning(sentence) or bool(_BESIDE_IT.search(sentence)) or few <= 2 or few <= 6 and stage in ("mix", "wait")
            or few <= 6 and stage not in ("heat", "serve") and points_back(_FIRST_WORD.sub("", sentence)))


def _parts(text: str) -> list[tuple[str, str]]:
    """(its stage, the words) of each step that this one could be. Only cut at the end of a sentence."""
    out: list[tuple[str, str]] = []
    waiting = ""  # "Careful, the pan is hot.": in front of what it is about
    for line in filter(str.strip, text.splitlines()):
        whole: list[str] = []
        for part in sentences(line):
            if whole and not re.search(r"[.!?][\"')]*$", whole[-1]):
                whole[-1] += f" {part}"
            else:
                whole.append(part)
        for sentence in whole:
            stage = _stage(sentence)
            if not out and not stage:
                waiting = f"{waiting} {sentence}".strip()
            elif out and _goes_with(sentence, stage) and not (out[-1][0] == "heat" and stage in ("mix", "put", "do")):
                out[-1] = (out[-1][0], f"{out[-1][1]} {sentence}")
            else:
                out.append((stage, f"{waiting} {sentence}".strip()))
                waiting = ""
    return out


def _split_steps(steps: list[dict], found: list[Change], strong: bool) -> list[Change]:
    out = []
    names = {c.at: c.key for c in found if c.kind == DOUBLED}
    again = {c.at for c in found if c.kind == TWICE} | {c.at - 1 for c in found if c.kind == TWICE}
    for n, step in enumerate(steps):
        text = step.get("text") or ""
        if n in again or step.get("noteReferences") or step.get("durationSeconds") or _NOT_PLAIN.search(text):
            continue
        parts = _parts(text)
        stages = {stage for stage, _ in parts}
        # The whole method in one step is a sign by itself. Else a step with a few things to do is how many good recipes are written.
        crammed = len(steps) <= 2 and len(parts) >= 4 and len(text.split()) > MOST_WORDS_IN_ALL and "cook" in stages and len(stages) >= 3 and stages & {"heat", "serve", "top"}
        if len(parts) > 1 and (crammed or strong and (len(stages) > 1 or not is_clear(text))):
            out.append(Change(f"{SPLIT_STEP} {n + 1}", SPLIT_STEP, f"Step {n + 1} has several things to do in one: one step for each is easier to follow. The words stay the same.",
                              text, tuple(words for _, words in parts), n, names.get(n, "")))
    return out


# --- ingredient lines -------------------------------------------------------------------

_BETWEEN = re.compile(r"\s*,\s*(?:and\s+|&\s*)?|\s+and\s+|\s*&\s*", re.I)


# Of a good recipe only these lines: "Salt and pepper to taste" and "butter and flour for the pan" are one line in most good recipes.
_ON_TOP = re.compile(r"\b(?:for\s+(?:garnish(?:ing)?|topping|serving|sprinkling)|to\s+(?:garnish|serve))(?:\s+and\s+(?:serving|garnish))?\s*\)?$", re.I)


def _split_lines(lines: list[dict], known: KnownFoods, strong: bool) -> list[Change]:
    out = []
    for n, line in enumerate(lines):
        if skip_reason(line) or line.get("substitutions"):
            continue
        text = " ".join(line["note"].split()).rstrip(" .")
        if (strong or _ON_TOP.search(text)) and (parts := _foods_in(text, known)):
            out.append(Change(f"{SPLIT_LINE} {n + 1}", SPLIT_LINE, f"Ingredient {n + 1} is {len(parts)} foods in one line.", text, tuple(parts), n))
    return out


def _food_or_cheese(name: str, known: KnownFoods) -> Any:
    """The food on the list: "cheddar" is there as "cheddar cheese"."""
    return known.find(name) or known.find(f"{name} cheese") if name.strip() else None


def _foods_in(text: str, known: KnownFoods) -> list[str]:
    """"Chili crisp, green onions & sesame seeds for garnish" -> one line each, all "for garnish". [] when it is not certain."""
    end = _FOR_TWO.search(text) or re.search(r"\s*,?\s*for\s+topping$", text, re.I)
    front = text[:end.start()] if end else text
    names = [x.strip() for x in _BETWEEN.split(front)]
    if len(names) < (2 if end else 3) or not all(re.fullmatch(r"[^\W\d_]+(?:[ '’-][^\W\d_]+)*", x) for x in names):
        return []
    words = [normalize(x).split() for x in names]
    # An amount can be for all of them, and so can a word in front of the first: "chopped basil, mint and parsley".
    if any(set(w) & (NUMBER_WORDS | {"or", "with", "pinch", "dash", "handful", "drizzle", "splash", "bunch"}) for w in words) or words[0][0] in DETAIL_WORDS | PREP_WORDS:
        return []
    if _is_food(front, known) or not all(_food_or_cheese(" ".join(x[k:]), known) for x in words for k in [next((k for k, w in enumerate(x) if w not in DETAIL_WORDS), 0)]):
        return []
    if len({_food_or_cheese(" ".join(w for w in x if w not in DETAIL_WORDS), known) for x in words}) < len(names):
        return []
    # "onion and garlic powder", "salt and vinegar chips": the last word can be for both
    if any(len(b) > 1 and len(a) == 1 and _is_food(f"{a[0]} {b[-1]}", known) for i, a in enumerate(words) for b in words[i + 1:]):
        return []
    last = [w[-1] for w in words]
    if any(all(word_variants(w) & {a, b} for w in pair) for pair in _ONE_THING for a, b in zip(last, last[1:])):
        return []
    return [f"{x}{text[end.start():] if end else ''}" for x in names]


_USE_INSTEAD = re.compile(r"\s*\(\s*(?:or\s+)?(?:you\s+can\s+(?:also\s+)?|(?=[^()]*\bif\s))(?:use|sub(?:stitute)?|swap)\s+(?:in\s+)?(?P<food>[^\W\d_][^(),;.\d]*?)(?:\s+instead)?"
                          r"(?:,?\s+(?P<why>(?:if|when)\s+you\b[^()\d]*))?\s*[.!]?\s*\)", re.I)
_FILLER = Counter("or you can also use sub substitute swap in instead".split())


def _substitutes(lines: list[dict], known: KnownFoods) -> list[Change]:
    out = []
    for n, line in enumerate(lines):
        # Without the key this Mealie has no substitutes. And what _OR_BRACKET finds is read when the line is parsed.
        if skip_reason(line) or line.get("substitutions", True) or _OR_BRACKET.search(line["note"]):
            continue
        found = list(_USE_INSTEAD.finditer(line["note"]))
        if len(found) != 1 or not (food := known.find(name := found[0]["food"].strip())):
            continue
        m, rest = found[0], line["note"][:found[0].start()]
        own = {v for w in normalize(rest).split() for v in word_variants(w)}
        if m.end() < len(line["note"].rstrip(" .")) or set(normalize(food.name).split()) <= own:  # "(you can use curry if ...)" of curry paste
            continue
        out.append(Change(f"{SUBSTITUTE} {n + 1}", SUBSTITUTE, f"Ingredient {n + 1} says what can be used in its place: that can be a substitute in Mealie.",
                          line["note"], (name, (m["why"] or "").strip()), n))
    return out


# --- what is served with it ---------------------------------------------------------------

_SERVE = re.compile(r"^(?:to\s+serve,\s+)?serve\s+(?:(?:it|them|this|hot|warm|immediately|right\s+away)\s+)*(?:with|over|on\s+top\s+of|alongside)\s+(?P<what>[^.;:()]+)[.!]?$", re.I)
_TO_MAKE = frozenset("""rice pasta noodle spaghetti potato quinoa couscous bulgur polenta grits orzo farro broccoli broccolini cauliflower asparagus salad slaw coleslaw
    cornbread fries mash risotto""".split())
_BEFORE_IT = frozenset("some a the steamed cooked roasted white brown jasmine basmati mashed baked green side of fluffy boiled hot warm fried egg sweet simple grilled your favorite".split())


def _beside(recipe: dict, lines: list[dict], steps: list[dict], known: KnownFoods) -> list[Change]:
    """"Serve with rice and broccoli.": it is on no list, and it takes longer than the last step says."""
    have, said = _line_words(lines), []
    text = " ".join(s.get("text") or "" for s in steps)
    for n, step in enumerate(steps):
        for m in filter(None, map(_SERVE.match, sentences(step.get("text") or ""))):
            if re.search(r"\b(?:or|if|optional|leftover)\b|\d", m["what"], re.I):
                continue
            for name in _BETWEEN.split(m["what"]):
                *front, head = normalize(name).split() or [""]
                kind = next((w for w in _TO_MAKE if w in word_variants(head)), "")
                every = re.compile(rf"\b(?:{'|'.join(word_variants(head))})\b", re.I)
                if (kind and set(front) <= _BEFORE_IT and head not in have and len(every.findall(text)) == 1 and not every.search(recipe.get("description") or "")
                        and not every.search(recipe.get("name") or "")):
                    said.append((re.sub(r"^(?:some|a|the|your)\s+", "", name.strip(), flags=re.I), n))
    if not said:
        return []
    names = [x for x, _ in said]
    all_names = " and ".join([", ".join(names[:-1]), names[-1]]) if len(names) > 1 else names[0]
    sentence = f"Served with {all_names}: not in the ingredients, so make {'that' if len(names) == 1 else 'those'} before the recipe is finished."
    return [Change(BESIDE, BESIDE, f"The last step needs {all_names}, and nothing says so before.", recipe.get("description") or "", (sentence,), said[0][1])]


# --- making the changes -------------------------------------------------------------------


def _apply(recipe: dict, changes: list[Change], title: str, foods: dict[str, dict]) -> dict:
    new = copy.deepcopy(recipe)
    by = {kind: {c.at: c for c in changes if c.kind == kind} for kind in (LOST, TITLE, DOUBLED, TWICE, SPLIT_STEP, SPLIT_LINE, SUBSTITUTE, BESIDE)}
    lines, more = [], {}
    for n, line in enumerate(new.get("recipeIngredient") or []):
        if c := by[SPLIT_LINE].get(n):
            for k, text in enumerate(c.after):
                lines.append({**copy.deepcopy(line), "note": text, "display": text, "originalText": line.get("originalText") or c.before,
                              **({"title": None, "referenceId": str(uuid.uuid4())} if k else {})})
                if k and line.get("referenceId"):
                    more.setdefault(line["referenceId"], []).append(lines[-1]["referenceId"])
            continue
        if (c := by[SUBSTITUTE].get(n)) and (food := foods.get(c.after[0])):
            note = _USE_INSTEAD.sub("", line["note"]).strip()
            line |= {"note": note, "display": note, "originalText": line.get("originalText") or c.before,
                     "substitutions": [{"substituteFoodId": food["id"], "note": c.after[1] or None}]}
        lines.append(line)
    if c := by[LOST].get(0):
        lines.insert(0, _new_line(c.after[0], lines[0]))
    if (c := by[TITLE].get(0)) and (title or c.after):
        new["name"] = title or c.after[0]
    if c := by[BESIDE].get(next(iter(by[BESIDE]), 0)):
        new["description"] = "\n\n".join(x for x in ((new.get("description") or "").rstrip(), c.after[0]) if x)
    new["recipeIngredient"] = lines

    steps: list[dict] = []
    for n, step in enumerate(new.get("recipeInstructions") or []):
        if n in by[DOUBLED]:
            step = without_doubled([step])[0]
        if n in by[TWICE]:
            have = {x.get("referenceId") for x in steps[-1].get("ingredientReferences") or []}
            steps[-1]["ingredientReferences"] = [*(steps[-1].get("ingredientReferences") or []), *(x for x in step.get("ingredientReferences") or [] if x.get("referenceId") not in have)]
            continue
        links = [y for x in step.get("ingredientReferences") or [] for y in [x, *({"referenceId": r} for r in more.get(x.get("referenceId"), []))]]
        if links:
            step["ingredientReferences"] = links
        if c := by[SPLIT_STEP].get(n):
            where = _places(c.after, lines, [x["referenceId"] for x in links if x.get("referenceId")]) if links else {}
            for k, text in enumerate(c.after):
                own = [x for x in links if k in where.get(x.get("referenceId"), ())]  # one that no part surely has is lost: then ``_lost`` keeps the step whole
                steps.append({**step, "text": text, "ingredientReferences": own} if not k else
                             {**{key: copy.deepcopy(v) for key, v in step.items() if key != "id"}, "title": "", "summary": "", "text": text, "ingredientReferences": own})
        else:
            steps.append(step)
    new["recipeInstructions"] = steps
    return new


_FOR_WHAT = re.compile(r"(?<=\w),?\s+(?:for|to)\s+(?:garnish(?:ing)?|topping|top|serving|serve|seasoning|sprinkling|drizzling)\b.*$", re.I)


def _places(texts: tuple[str, ...], lines: list[dict], linked: list[str]) -> dict[str, list[int]]:
    """Under which of the new steps each link goes. The whole name of a line is surer than ``places``, which can take "the sauce" for the soy sauce."""
    lines = [x if x.get("food") else {**x, **{k: _FOR_WHAT.sub("", x.get(k) or "") for k in ("note", "display", "originalText")}} for x in lines]  # a step says "cilantro"
    out = step_links.places(list(texts), lines, linked)
    for line in lines:
        if (ref := line.get("referenceId")) in out and (name := step_links._find_names(step_links._written_names(line)[0])):
            here = next((n for n, text in enumerate(texts) if name.search(step_links._plain(text))), None)
            if here is not None and here not in out[ref]:
                out[ref] = [here]
    return out


def _new_line(text: str, like: dict) -> dict:
    """A line of text as Mealie gives one, with no amount."""
    empty = {"quantity": None, "unit": None, "food": None, "referencedRecipe": None, "title": None, "substitutions": []}
    return {**{k: v for k, v in empty.items() if k in like}, "note": text, "display": text, "originalText": text, "referenceId": str(uuid.uuid4())}


# --- the last check -----------------------------------------------------------------------


def _count(*texts: str | None) -> Counter:
    return Counter(re.findall(r"[^\W_]+", " ".join(x or "" for x in texts).casefold()))


def _line_count(recipe: dict) -> Counter:
    out = _count(recipe.get("name"))
    for x in recipe.get("recipeIngredient") or []:
        out += _count(str(x.get("quantity") or ""), (x.get("unit") or {}).get("name"), (x.get("food") or {}).get("name"), x.get("note"), x.get("title"),
                      *(y for s in x.get("substitutions") or [] for y in ((s.get("substituteFood") or {}).get("name"), s.get("note"))))
    return out


_A_LINK = "a link to an ingredient"


def _lost(old: dict, new: dict, changes: list[Change]) -> str:
    """The words that the changes would lose, or ""."""
    gone = {c.at for c in changes if c.kind == TWICE}
    before = " ".join(" ".join(s.get("text") or "" for n, s in enumerate(old.get("recipeInstructions") or []) if n not in gone).split())
    after = " ".join(" ".join(s.get("text") or "" for s in new.get("recipeInstructions") or []).split())
    if before != after:
        return "in the steps"
    may_go = Counter()
    for c in changes:
        if c.kind == SUBSTITUTE:
            may_go += _FILLER + _count(c.after[0])  # the food is a link now, and ``repaired`` saw that it is the right one
        if c.kind == SPLIT_LINE:
            may_go += Counter(["and"] * len(c.after))
        if c.kind == TITLE and not c.needs:  # ``_title_left``: an ingredient line came from these very words
            may_go += _count(old.get("name"))
    lost = _line_count(old) - _line_count(new) - may_go
    lost += _count(old.get("description")) - _count(new.get("description"))
    links = [{x.get("referenceId") for s in r.get("recipeInstructions") or [] for x in s.get("ingredientReferences") or []} for r in (old, new)]
    return ", ".join(sorted(lost)) or (_A_LINK if links[0] - links[1] else "")
