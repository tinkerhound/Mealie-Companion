""""Get ready" lines from the ingredient lines, by code, for English recipes: "1 onion, chopped" -> "Chop the onion."

The small model often leaves these out, so a table of preparation words decides. When a line is doubtful (it may
describe something that is bought that way, or happens after cooking) there is no line.
"""

from __future__ import annotations

import re

# word in the ingredient line -> what to do ("{}" is the food)
_DO = {
    "chopped": "chop", "diced": "dice", "minced": "mince", "sliced": "slice", "grated": "grate", "shredded": "shred",
    "peeled": "peel", "crushed": "crush", "melted": "melt", "beaten": "beat", "drained": "drain", "rinsed": "rinse",
    "cubed": "cube", "halved": "halve", "quartered": "quarter", "zested": "zest", "juiced": "juice",
    "toasted": "toast", "mashed": "mash", "trimmed": "trim", "cored": "core", "seeded": "seed", "deseeded": "seed",
    "pitted": "pit", "julienned": "julienne", "thawed": "thaw", "sifted": "sift", "separated": "separate",
    "crumbled": "crumble", "deveined": "devein",
}
_STATES = ("softened", "at room temperature", "room temperature")
VERBS = set(_DO.values()) | {"soften"}
_HOW = ("finely", "roughly", "coarsely", "thinly", "thickly", "lightly", "well")
# Said before the food these mean "do this"; the others may describe what is bought ("shredded cheese").
_BEFORE = {"melted", "softened", "beaten", "chopped", "diced", "minced"}
_PACKED = re.compile(r"\b(?:cans?|canned|tins?|tinned|jars?|packages?|packets?|pkg|bags?|containers?|cartons?|bottles?|"
                     r"frozen|store-bought)\b", re.I)
_NUTS = re.compile(r"\b(?:nuts?|walnuts?|pecans?|almonds?|hazelnuts?|peanuts?|cashews?|pistachios?|chocolate|ginger)\b",
                   re.I)
_DOUBT = re.compile(r"\b(?:optional|or|cooked|boiled|baked|roasted|fried|grilled|steamed|reserv\w*|if)\b", re.I)
_WORD = re.compile(r"\b(" + "|".join(sorted(list(_DO) + list(_STATES), key=len, reverse=True)) + r"|cooled)\b", re.I)
_UNITS = (r"cups?|c|tablespoons?|tbsps?|teaspoons?|tsps?|grams?|g|kg|ml|cl|dl|l|liters?|litres?|ounces?|oz|pounds?|"
          r"lbs?|sticks?|cloves?(?=\s+\w)|cans?|tins?|jars?|packages?|packets?|pkg|bunch(?:es)?|handfuls?|pinch(?:es)?|"
          r"sprigs?|slices?|pieces?|heads?(?=\s+of)|knobs?|dash(?:es)?")
_AMOUNT = re.compile(r"^(?:(?:about|approximately|roughly)\s+)?(?:[\d¼½¾⅓⅔⅛.,/\s-]+|(?:a|an|one|two|three|four)\s+)?"
                     rf"(?:(?:{_UNITS})\b\.?\s*)?(?:of\s+)?(?:(?:extra[- ])?(?:small|medium|large|big|ripe)\b\s*)*", re.I)


def _food_of(head: str) -> str:
    """The food in the part of a line before the comma, without the amount and preparation words."""
    text = re.sub(r"\([^)]*\)", " ", head)
    text = _AMOUNT.sub("", " ".join(text.split()), count=1)
    text = _WORD.sub(" ", text)
    text = re.sub(r"\b(?:" + "|".join(_HOW) + r"|fresh|and)\b", " ", text, flags=re.I)
    text = " ".join(text.split()).strip(" .-")
    return text if 0 < len(text.split()) <= 4 and not re.search(r"\d", text) else ""


def _parts(ingredient: dict) -> tuple[str, str, str]:
    """(the food, what stands before it, what stands after it)."""
    food = ((ingredient.get("food") or {}).get("name") or "").strip()
    note = " ".join(str(ingredient.get("note") or "").split())
    if food:
        original = " ".join(str(ingredient.get("originalText") or "").split())
        head = original.split(",")[0] if original else ""
        before = head[:head.casefold().find(food.casefold())] if food.casefold() in head.casefold() else ""
        return food, before, f"{note}, {original.partition(',')[2]}".strip(", ")
    line = note or " ".join(str(ingredient.get("originalText") or ingredient.get("display") or "").split())
    outside = re.sub(r"\([^)]*\)", " ", line)
    head, _, after = outside.partition(",")
    inside = " ".join(re.findall(r"\(([^)]*)\)", line))
    return _food_of(head), head, f"{after} {inside}".strip()


_PAST = re.compile(r"^(" + "|".join(_DO) + r")(?=\s+(?:the|your|an?)\s)", re.I)


def as_instruction(action: str) -> str:
    """"Minced the garlic." -> "Mince the garlic." (the small model sometimes writes it as done already)."""
    def verb(m: re.Match) -> str:
        said = _DO[m.group(1).lower()]
        return said.capitalize() if m.group(1)[0].isupper() else said

    return _PAST.sub(verb, action)


def to_do(line: str) -> str:
    """"Minced garlic." -> "Mince garlic.": the AI's line for "Get ready"."""
    first, _, rest = " ".join(str(line).split()).partition(" ")
    return f"{_DO[first.lower()].capitalize()} {rest}" if first.lower() in _DO and rest else str(line)


_ABOUT = re.compile(r"(?<!\w)(about |approximately |approx\.? |roughly |around |~ ?)"
                    r"(\d[\d./]*(?: \d+/\d+)?(?: ?(?:-|–|to) ?\d[\d./]*(?: \d+/\d+)?)? ?[a-z]+)\b", re.I)


def keep_about(text: str, actions: list[str]) -> list[str]:
    """Put back an "about" that the AI left out: "about 8 minutes" in the step, "for 8 minutes" in the action.

    Only for exactly the same amount, and only if the step never says that amount without it."""
    for said, amount in dict.fromkeys(m.groups() for m in _ABOUT.finditer(text)):
        same = r"(?<![\w./-])" + re.escape(amount) + r"\b"
        if len(re.findall(same, text, re.I)) != len(re.findall(re.escape(said) + re.escape(amount) + r"\b", text, re.I)):
            continue
        bare = re.compile(r"((?:\b(?:for|until|with|in|to|add|cook|bake|simmer|boil|fry|roast|stir|rest|chill) |, ))("
                          + same + ")", re.I)
        if any(re.search(r"\d ?(?:-|–|to|or) ?" + re.escape(amount), a, re.I) for a in actions):
            continue  # part of a range there
        actions = [bare.sub(lambda m: m.group(1) + said.lower() + m.group(2), a) for a in actions]
    return actions


def _does(action: str, verb: str, food: str) -> bool:
    """The action does this already."""
    words = re.findall(r"[a-z]+", action.lower())
    head = re.findall(r"[a-z]+", food.lower())[-1:]
    if not head or not any(w.rstrip("s") == head[0].rstrip("s") or w == head[0] + "es" for w in words):
        return False
    if verb == "room":
        return "room temperature" in action.lower()
    # only as something to do ("Zest the lemon", "peel and chop"), not as a thing ("the lemon zest")
    return bool(re.search(rf"(?:^|[.,:;]\s*|\b(?:and|then)\s+){verb}s?\b", action.strip(), re.I))


def _line(ingredient: dict, actions: list[str]) -> str:
    food, before, after = _parts(ingredient)
    text = f"{before} {after}"
    if not food or _DOUBT.search(text) or not _WORD.search(text):
        return ""
    packed = bool(_PACKED.search(f"{text} {food}"))
    found: list[tuple[str, str]] = []  # (preparation word, how)
    for side, part in (("before", before), ("after", after)):
        for m in _WORD.finditer(part):
            word = m.group(1).lower()
            if side == "before" and word not in _BEFORE:
                continue
            if side == "before" and (packed or (word == "chopped" and _NUTS.search(food))):
                continue
            if word != "cooled":
                how = re.search(r"\b(" + "|".join(_HOW) + r")\s+$", part[:m.start()], re.I)
                found.append((word, how.group(1).lower() if how else ""))
    name = food[:1].lower() + food[1:] if food[1:] == food[1:].lower() else food
    for word, _ in found:
        if word in _STATES:
            if word == "softened" and not any(_does(a, "soften", name) for a in actions):
                return f"Let the {name} soften."
            if word != "softened" and not any(_does(a, "room", name) for a in actions):
                return f"Let the {name} come to room temperature."
            return ""
    verbs: list[str] = []
    for word, how in found:
        verb = _DO.get(word)
        if verb and not any(_does(a, verb, name) for a in actions):
            said = f"{how} {verb}".strip()
            if said not in verbs:
                verbs.append(said)
    if not verbs:
        return ""
    doing = " and ".join(verbs)
    cool = " and let it cool" if any(w == "cooled" for w, _ in found) or re.search(r"\bcooled\b", after, re.I) else ""
    return f"{doing[:1].upper()}{doing[1:]} the {name}{cool}."


def table_lines(ingredients: list[dict], actions: list[str], order: list[str] = ()) -> list[str]:
    """One line for every ingredient that asks for preparation and that no action prepares already. In the order of
    ``order`` (the AI's own lines, which know what takes longest) where that names the same food."""
    out: list[str] = []
    for ingredient in ingredients:
        line = _line(ingredient, actions)
        if line and line not in out:
            out.append(line)

    def place(line: str) -> int:
        food = re.findall(r"[a-z]+", line.lower())[-1]
        return next((n for n, x in enumerate(order) if food in re.findall(r"[a-z]+", str(x).lower())), len(order))

    return sorted(out, key=place)


def known(line: str) -> bool:
    """A line the table decides about, so the AI's own version of it is not used."""
    words = re.findall(r"[a-z]+", line.lower())
    words = words[1:] if words[:1] and words[0] in _HOW else words
    return bool(words) and (words[0] in VERBS or bool(re.search(r"\broom temperature\b|\bsoften\b", line, re.I)))
