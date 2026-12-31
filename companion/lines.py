"""Which ingredient lines to parse, which parser results to accept, and the new list.

Pure logic: no network. The flow for one recipe is

    picks, skipped = select_lines(recipe["recipeIngredient"])
    parsed = mealie.parse_ingredients([p.sent for p in picks], parser)
    decisions = decide_lines(picks, parsed, catalog, rules)
    # create the foods in decisions' `create_food`, then
    new_list = build_ingredients(recipe["recipeIngredient"], decisions, created_foods)

Safety rules (BRIEF "Per recipe"):
- Lines that are not accepted stay exactly as they were, byte for byte.
- Every number and word of an accepted line is in its amount, unit, food or note (``line_check``).
- Only food and unit records the server returned are ever sent, never a bare name or an
  id the server did not give us (Mealie would create a row for it).
- Line order, count, `title`, `referenceId` and `originalText` are kept. One exception: a decision with a ``second`` line
  ("Salt and pepper to taste") adds exactly that one, right behind its own.
"""

from __future__ import annotations

import copy
import math
import re
import unicodedata
import uuid
from dataclasses import dataclass, field, replace

from . import food_case, food_names, line_check, spelling
from .amounts import amount
from .catalog import FRACTIONS, Catalog, normalize, phrase_in_text, word_variants
from .known_foods import Food, KnownFoods

# statuses
SKIPPED = "skipped"  # not a candidate (title only, linked recipe, already parsed ...)
ACCEPTED = "accepted"
REJECTED = "rejected"  # parsed but not safe to use: stays as text, recipe gets the review tag
UNCHANGED = "unchanged"  # parsed fine but nothing to gain (no amount, unit or known food)

# Words that describe preparation or size, not the food. A new food is never created
# with one of these in its name ("chopped onion" must not become a food), except in names of
# products such as "crushed tomatoes": see ``food_names``.
PREP_WORDS = frozenset("""
    chopped diced minced sliced grated shredded crushed mashed peeled cored seeded pitted
    halved quartered cubed julienned trimmed rinsed drained softened melted beaten whisked
    sifted packed heaping level divided optional fresh freshly finely roughly coarsely thinly
    thickly large small medium extra cold warm hot room temperature cooked uncooked toasted
    frozen thawed ripe dry dried about approximately plus more taste needed garnish serving
""".split())

# Words for a part of a plant. "basil leaves" is the food basil; the part word goes to the
# note. A new food is never created with one of these in its name, except those in _LEAVES.
PART_WORDS = frozenset("""
    leaf leaves sprig sprigs bud buds stalk stalks stem stems
""".split())
# "bay leaves", "leaf lettuce": here the leaf is the food.
_LEAVES = frozenset("bay curry lime vine grape banana pandan shiso gelatin gelatine lettuce lard".split())
_OTHER_LEAVES = frozenset("curry lime vine grape banana celery tomato fig beet radish turnip carrot".split())  # curry leaves are not curry

# Words that may come off the front of a food name: "warm water" is the food water, with
# "warm" in the note. Not all of PREP_WORDS: "crushed red pepper", "frozen yogurt", "toasted
# sesame oil" and "extra firm tofu" are other products than the name without the first word.
DETAIL_WORDS = frozenset("""
    chopped diced minced sliced grated shredded peeled cored seeded pitted halved quartered cubed
    julienned trimmed rinsed drained softened melted beaten whisked sifted packed heaping fresh
    freshly finely roughly coarsely thinly thickly large small medium cold warm room temperature
    cooked uncooked thawed ripe
""".split())
# These come off only in front of a food that ends with one of the words given. "dried
# cranberries", "dry mustard" and "hot sauce" keep their whole name.
_DRIED_FOODS = frozenset("""
    basil oregano thyme rosemary sage parsley cilantro coriander dill mint tarragon chive chives
    chervil marjoram savory lavender bay leaf leaves herb herbs seasoning
""".split())
_HOT_FOODS = frozenset("water milk coffee tea broth stock cream".split())
DETAIL_WORDS_BEFORE = {
    "dried": _DRIED_FOODS,
    "dry": _DRIED_FOODS | {"wine", "sherry", "vermouth"},
    "hot": _HOT_FOODS,
}
# "freshly ground black pepper": the word after freshly goes to the note too.
_AFTER_FRESHLY = frozenset("ground squeezed grated cracked".split())
# A first word left over that shows the name was one whole: "small curd cottage cheese",
# "medium grain rice", "cold pressed oil", "shredded wheat", "minced beef" (ground meat).
_KEEPS_WHOLE = frozenset("curd grain flake pressed brew brewed cut cuts smoked squeezed cracked wheat".split())
_MEATS = frozenset("meat beef pork lamb veal turkey chicken".split())

NUMBER_WORDS = frozenset("""
    a an one two three four five six seven eight nine ten eleven twelve half quarter dozen
    couple few several
""".split())

_NUMBER = r"(?:\d+(?:[.,/]\d+)?|[" + FRACTIONS + r"])"
_RANGE = re.compile(_NUMBER + r"\s*(?:-|–|—|to|or)\s*" + _NUMBER, re.IGNORECASE)
# Same, with groups: optional whole number before a fraction ("1 1/2-2"), low, high.
_RANGE_PARTS = re.compile(r"(?:(\d+)\s+(?=\d+/\d+|[" + FRACTIONS + r"]))?(" + _NUMBER + r")\s*(?:-|–|—|to|or)\s*("
                          + _NUMBER + r")", re.IGNORECASE)

# What to do with an amount like "4-5 cups" (Mealie stores only one number).
QTY_DECIMALS = 3  # as many as Mealie keeps
RANGE_MODES = ("text", "low", "middle", "middle-exact", "high")
_HAS_NUMBER = re.compile(r"[\d" + FRACTIONS + r"]")


@dataclass
class Rules:
    min_confidence: float = 0.85
    create_foods: bool = False
    ranges: str = "text"  # one of RANGE_MODES
    foods_per_recipe: int = 0  # with create_foods: so many new ones at most; 0 = no limit
    foods_per_day: int = 0
    split_two: bool = False  # "Salt and pepper to taste" becomes two lines
    food_names: str = food_case.AS_WRITTEN  # how the name of a new food is written
    my_food_names: str = ""
    known: KnownFoods | None = None  # the food list, his own words in it
    only_known: bool = False  # with create_foods: only foods on that list
    asking: bool = False  # only to see what a line would be with a food that a person still has to name (``Decision.wait``)


# Short forms Mealie's parser does not know, written out before the line is sent to it. Only
# right after a number and before another word, so "2 green teas" stays as it is.
_SPELLED_OUT = {
    "teaspoon": "teas teasp teaspn tspn",
    "tablespoon": "tabl tabls tablesp tablespn tbls tblsp tblspn tbspn",
}
_SHORT_FORMS = {short: full for full, shorts in _SPELLED_OUT.items() for short in shorts.split()}
_SHORT_FORM = re.compile(r"(?<=[\d" + FRACTIONS + r"])(\s*)(" + "|".join(sorted(_SHORT_FORMS, key=len, reverse=True))
                         + r")(?:\.\s*|\s+)(?=[^\W\d_])", re.IGNORECASE)


_OUNCES = re.compile(r"(?<![^\W\d_" + FRACTIONS + r"])ozs(?![^\W_])", re.IGNORECASE)


def parser_text(text: str) -> str:
    """"1 1/2 teas. salt" -> "1 1/2 teaspoon salt", "5 ozs flour" -> "5 oz flour". The recipe keeps its own words in originalText."""
    text = _OUNCES.sub("oz", text)
    return _SHORT_FORM.sub(lambda m: f"{m.group(1) or ' '}{_SHORT_FORMS[m.group(2).lower()]} ", text)


# "1 lb bread crumbs — United Kingdom": a dash with spaces around it, but not the one of a range ("1 - 2 cups").
_DASH = re.compile(r"(?<=\s)[-–—](?=\s)(?!(?<=[\d" + FRACTIONS + r"]\s.)\s*[\d" + FRACTIONS + r"])")
_STARTS_WITH_AMOUNT = re.compile(r"[\d" + FRACTIONS + r"]")
# With one of these next to the dash it stands in the middle of a name: "all - purpose flour", "sugar - free syrup".
_NAME_BEFORE_DASH = frozenset("all extra self low non semi half full reduced one two three whole multi pre".split())
_NAME_AFTER_DASH = frozenset("purpose virgin free less fat rising raising sodium skim skimmed style in grain cut sauce and or plus to x".split())
_ONLY_A_UNIT = frozenset("""
    cup tablespoon tbsp tbs tb teaspoon tsp ounce oz fl fluid pound lb gram g gr kilogram kg milliliter millilitre ml liter litre l dl pint pt quart qt gallon
    gal pinch dash can tin jar package pkg pack packet box bag bottle bunch stick slice clove piece handful of a an t c
""".split())


def _split_remark(text: str) -> tuple[str, str]:
    """(the line, the remark behind its dash): "1 lb bread crumbs — United Kingdom". The remark is "" when it is not certain that it is only a
    remark. What needs to know the foods in Mealie is looked at in ``_with_remark``."""
    m = next((m for m in _DASH.finditer(text) if text.count("(", 0, m.start()) == text.count(")", 0, m.start())), None)
    if not m:
        return text, ""
    front, remark = text[:m.start()].strip(), text[m.end():].strip()
    before, after = normalize(front).split(), normalize(remark).split()
    if not after or remark.count("(") != remark.count(")") or _HAS_NUMBER.search(remark) or set(after) & (NUMBER_WORDS - {"a", "an"}) or remark[0] in "&+":
        return text, ""
    names = [w for w in before if not w.isdigit() and w not in NUMBER_WORDS and w not in _ONLY_A_UNIT and w.removesuffix("s") not in _ONLY_A_UNIT]
    if not names or before[-1] in _NAME_BEFORE_DASH or after[0] in _NAME_AFTER_DASH:
        return text, ""
    if not _STARTS_WITH_AMOUNT.match(front) and (not set(after) <= PREP_WORDS or {"and", "or"} & set(before) or "&" in front):  # "Topping - sugar", but "butter - softened"
        return text, ""
    return front, remark


@dataclass
class Pick:
    index: int  # position in recipeIngredient
    text: str  # the line as the recipe has it

    @property
    def sent(self) -> str:
        """What the parser gets."""
        return parser_text(_split_remark(self.text)[0])

    @property
    def remark(self) -> str:
        """What stands behind a dash in the line. It goes to the note; the parser would take it for a part of the food."""
        return _split_remark(self.text)[1]


@dataclass
class Decision:
    index: int
    status: str
    reason: str
    text: str = ""
    line: dict | None = None  # new line when accepted (food may still be pending)
    create_food: str | None = None  # food name to create before saving
    fallback_line: dict | None = None  # line to use if creating the food fails
    parsed: dict | None = field(default=None, repr=False)
    review: bool = False  # accepted, but the recipe still gets the review tag (an amount was chosen)
    no_food: str = ""  # why the line got no food. Nothing is wrong with the line, so no review tag
    unknown_food: str = ""  # the name in the line that is no food in Mealie; what AI_FOODS may ask about
    wait: dict | None = field(default=None, repr=False)  # a person can say which food it is: {"word", "line": the line with that food, which is still None in it}
    learned: dict | None = None  # the food was found by what a person said about this word before: {"word", "to"}
    ai_food: dict | None = None  # the food was chosen by the AI (``ai_foods``)
    instead: tuple[str, ...] = ()  # names of the foods that the line got as substitutes
    second: dict | None = None  # a line to add right behind this one: the pepper of "Salt and pepper to taste"
    steps: int = 0  # so many steps that link to the line get a link to the second one too


# --- choosing lines ------------------------------------------------------------------


def skip_reason(line: dict) -> str | None:
    """Why a line is not sent to the parser, or None if it should be."""
    if line.get("referencedRecipe"):
        return "links to another recipe"
    if line.get("food") or line.get("unit"):
        return "already parsed"
    if not (line.get("note") or "").strip():
        return "section title only" if line.get("title") else "empty line"
    if line.get("quantity") not in (None, 0, 0.0):
        return "has an amount but no unit or food; left alone"
    return None


def parsed_line_text(line: dict) -> str:
    """An already-parsed line as Mealie shows it: "1/2 Bag Oreo Cookies (16 ounces)"."""
    unit = line.get("unit") or {}
    words = [amount(line.get("quantity"), unit), unit.get("name") or "", (line.get("food") or {}).get("name") or "",
             (line.get("note") or "").strip()]
    return " ".join(w for w in words if w)


def select_lines(lines: list[dict]) -> tuple[list[Pick], list[Decision]]:
    picks, skipped = [], []
    for i, line in enumerate(lines):
        reason = skip_reason(line)
        if reason:
            text = parsed_line_text(line) if reason == "already parsed" else line.get("note") or ""
            skipped.append(Decision(i, SKIPPED, reason, text=text))
        else:
            picks.append(Pick(i, line["note"].strip()))
    return picks, skipped


def needs_parsing(lines: list[dict]) -> bool:
    return any(skip_reason(line) is None for line in lines)


# --- judging one parser result -------------------------------------------------------


def is_range(text: str) -> bool:
    return _RANGE.search(text) is not None


def _number(token: str) -> float:
    if token in FRACTIONS:
        return unicodedata.numeric(token)
    if "/" in token:
        top, bottom = token.split("/")
        return int(top) / int(bottom)
    return float(token.replace(",", "."))


def range_amounts(text: str) -> tuple[float, float, str] | None:
    """(low, high, the range as written) for the first range in the line, or None."""
    m = _RANGE_PARTS.search(text)
    if not m:
        return None
    try:
        low = _number(m.group(2)) + (int(m.group(1)) if m.group(1) else 0)
        high = _number(m.group(3))
    except (ValueError, ZeroDivisionError):
        return None
    if m.group(1) and high < low:  # "1 1/2-2": the whole number belongs to both ends
        high += int(m.group(1))
    if high <= low:
        return None
    return low, high, m.group(0).strip()


def _round_kitchen(value: float, has_unit: bool) -> float:
    """Round to steps a cook can measure: whole items, 1/4 of a unit, whole units from 10 up."""
    if not has_unit or value >= 10:
        return float(int(value + 0.5))  # half rounds up: 2.5 eggs -> 3
    return int(value * 4 + 0.5) / 4  # half rounds up: 0.625 -> 0.75


def choose_range_amount(low: float, high: float, mode: str, has_unit: bool) -> float:
    if mode == "low":
        return round(low, QTY_DECIMALS)
    if mode == "high":
        return round(high, QTY_DECIMALS)
    middle = (low + high) / 2
    if mode == "middle-exact":
        return round(middle, QTY_DECIMALS)
    # Rounding must not leave the range ("1/16-1/8 tsp" would round to 0).
    return round(min(max(_round_kitchen(middle, has_unit), low), high), QTY_DECIMALS)


def _quantity_problem(text: str, qty) -> str | None:
    if qty is not None and not isinstance(qty, (int, float)):
        return f"quantity is not a number ({qty!r})"
    qty = qty or 0
    if qty < 0:
        return "negative quantity"
    if _HAS_NUMBER.search(text) and qty == 0:
        return "the line has a number but the parser found no amount"
    if qty > 0 and not _HAS_NUMBER.search(text) and not (set(normalize(text).split()) & NUMBER_WORDS):
        return "the parser found an amount the line does not contain"
    return None


def _new_food_problem(name: str, text: str, confidence, listed: bool = False) -> str | None:
    words = normalize(name).split()
    if not words:
        return "empty food name"
    if confidence is None:
        return "the parser did not say how sure it is of it"
    if not listed and (part := sorted(set(words) & PART_WORDS)) and not set(words) & _LEAVES:
        return f"its name has “{part[0]}” in it, a part of a plant"
    if not phrase_in_text(name, text):
        return "it is not written like that in the line"
    return None


def _food_without_part_words(name: str, text: str, catalog: Catalog) -> tuple[dict | None, str]:
    """"basil leaves" -> (the existing food basil, "leaves"), if basil exists and is in the line."""
    words = normalize(name).split()
    parts = [w for w in words if w in PART_WORDS]
    rest = [w for w in words if w not in PART_WORDS]
    if not parts or not rest or set(rest) & _OTHER_LEAVES and set(parts) & {"leaf", "leaves"} or words[0] == "stem":
        return None, ""
    food = catalog.find_food_by_name(" ".join(rest))
    if food is None or not catalog.food_in_text(food, text):
        return None, ""
    return food, " ".join(parts)


# Who made it says nothing about which food it is: "homemade lemon curd".
_MADE = re.compile(r"(?:home[- ]?made|(?:store|shop)[- ]?bought)(?![^\W_])", re.IGNORECASE)


def _without_details(name: str) -> tuple[str, str]:
    """"dried oregano" -> ("oregano", "dried"). ("", "") if nothing can safely come off."""
    if (m := _MADE.match(name)) and (more := name[m.end():].strip()):
        rest, taken = _without_details(more)
        return rest or more, " ".join(x for x in (m[0], taken) if x)
    written = name.split()
    words = [normalize(w) for w in written]
    n = 0
    while n < len(words) - 1:
        word = words[n]
        if not (word in DETAIL_WORDS or words[-1] in DETAIL_WORDS_BEFORE.get(word, ())
                or (n and words[n - 1] == "freshly" and word in _AFTER_FRESHLY)):
            break
        n += 1
    rest = words[n:]
    if (not n or set(rest) & PREP_WORDS or rest[0] in _KEEPS_WHOLE
            or (words[n - 1] == "minced" and rest[0] in _MEATS)):
        return "", ""
    return " ".join(written[n:]), " ".join(words[:n])


def _find_known_food(name: str, text: str, catalog: Catalog) -> tuple[dict | None, str]:
    """The food in Mealie that the parser's name means, and the words of the name that go to the
    note: "flour" -> (flour, ""), "dried basil leaves" -> (basil, "dried leaves")."""
    plain, details = _without_details(name)
    for shorter, taken in ((name, ""), (plain, details)):
        if not shorter:
            continue
        food = catalog.find_food_by_name(shorter)
        if food is not None and catalog.food_in_text(food, text):
            return food, taken
        food, part_words = _food_without_part_words(shorter, text, catalog)
        if food is not None:
            return food, " ".join(w for w in (taken, part_words) if w)
    return None, ""


def _on_the_list(name: str, text: str, known: KnownFoods | None) -> tuple[Food | None, str]:
    """The food on the food list that the parser's name means, found as strictly as one in Mealie, and the words that go to the note."""
    for catalog, foods in known.lists if known else ():
        food, taken = _find_known_food(name, text, catalog)
        if food is not None:
            return foods[int(food["id"])], taken
    return None, ""


def _learned(name: str, text: str, known: KnownFoods | None) -> tuple[dict | None, str]:
    """What the owner said about this name in the line, and the words that go to the note."""
    hit, taken = _find_known_food(name, text, known.learned) if known else (None, "")
    return (known.words[hit["id"]], taken) if hit else (None, "")


# "Pepper to taste", "1/2 tsp freshly ground pepper": the spice. Not "1 pepper", "fresh pepper" or "peppers", which can be the vegetable.
_THE_SPICE = re.compile(r"(?:(?:[\d\s/.,¼½¾⅛⅓⅔]+|an?\s+)?(?:teaspoons?|tsps?|tablespoons?|tbsps?|pinch(?:es)?|dash(?:es)?)\b\.?\s+(?:of\s+)?)?"
                        r"((?:(?:fresh\s+(?=ground|cracked)|freshly|ground|cracked|coarse|coarsely|fine|finely)\s*)*)pepper", re.I)


_OR_MORE = re.compile(r"[\s,(]*\b(?:(?:plus|and) (?:more|extra)|or (?:more|(?=to taste)))\b(?:\s*(?:to taste|(?:if|as) needed|for (?:serving|garnish|garnishing|seasoning|sprinkling|finishing)))?\s*\)?$", re.I)


def _black_pepper(name: str, text: str, catalog: Catalog) -> tuple[dict | None, str]:
    """(the food black pepper, "freshly ground") when the whole line is only about pepper, the spice, and Mealie has black pepper but no pepper."""
    text = _OR_MORE.sub("", " ".join(text.split()).rstrip(" .*"))
    end = _FOR_TWO.search(text)
    said = _THE_SPICE.fullmatch((text[:end.start()] if end else text).strip(" ,"))
    words = normalize(name).split()
    if not said or not words or words[-1] != "pepper" or not set(words[:-1]) <= set(normalize(said[1]).split()) or catalog.find_food_by_name("pepper"):
        return None, ""
    food = catalog.find_food_by_name("black pepper")
    return (food, " ".join(words[:-1])) if food else (None, "")


def _in_line_order(note: str, text: str) -> str:
    """The parts of a note in the order they have in the line. As it was when one of them is not in the line exactly once."""
    line = normalize(text).split()

    def places(part: str) -> list[int]:
        words = normalize(part).split()
        return [n for n in range(len(line) - len(words) + 1) if line[n:n + len(words)] == words] if words else []
    parts = []
    for part in re.split(r",\s+(?![^()]*\))", note):  # "140g or store-bought": the parser put together what is not together in the line
        parts += [part] if places(part) else re.split(r"\s+(?=or\s)(?![^()]*\))", part, maxsplit=1, flags=re.I)
    if len(parts) < 2:
        return note
    found, taken = [], set()
    for part in parts:
        at, words = places(part), normalize(part).split()
        if len(at) != 1 or taken & (place := set(range(at[0], at[0] + len(words)))):
            return note
        taken |= place
        found.append((at[0], part))
    return ", ".join(part for _, part in sorted(found))


def _join_note(*parts: str | None) -> str:
    return ", ".join(p.strip() for p in parts if p and p.strip())


def _wrong_type(result: object) -> str | None:
    """What in the parser's answer is not the kind of thing it has to be."""
    def is_number(x: object) -> bool:
        return isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(x)

    def is_record(x: object) -> bool:
        return not x or isinstance(x, dict) and all(isinstance(x.get(k) or "", str) for k in ("id", "name"))

    if not isinstance(result, dict) or not all(isinstance(result.get(k) or {}, dict) for k in ("ingredient", "confidence")):
        return "the parser's answer is not a line"
    ing, conf = result.get("ingredient") or {}, result.get("confidence") or {}
    if ing.get("quantity") is not None and not is_number(ing["quantity"]):
        return f"quantity is not a number ({ing['quantity']!r})"
    for key in ("unit", "food"):
        if not is_record(ing.get(key)):
            return f"the parser's {key} is not a {key}"
    if not isinstance(ing.get("note") or "", str):
        return "the parser's note is not text"
    if any(conf.get(k) is not None and not is_number(conf[k]) for k in ("average", "food")):
        return "the parser's confidence is not a number"
    subs = ing.get("substitutions") or []
    if not isinstance(subs, list) or not all(
            isinstance(s, dict) and is_record(s.get("substituteFood"))
            and all(isinstance(s.get(k) or "", str) for k in ("substituteFoodId", "note")) for s in subs):
        return "the parser's substitutions can't be read"
    return None


def _longer_name(text: str, names: list[str], lost: tuple[str, ...]) -> str:
    """"pure vanilla extract", when the food is vanilla extract and only "pure", right in front of it, would be lost. Else ""."""
    for name in names:
        if m := re.search(r"((?:[^\W\d_][\w'’-]*\s+)+)(" + re.escape(name.strip()) + r")(?!\w)", text, re.IGNORECASE):
            words = m.group(1).split()
            n = len(words)
            while n and set(normalize(words[n - 1]).split()) <= set(lost):
                n -= 1
            if set(normalize(" ".join(words[n:])).split()) == set(lost):
                return " ".join([*words[n:], m.group(2)])
    return ""


# Units of old recipes that Mealie and its parser do not know: "1/4 gill brandy". Without the unit the amount would be about something else.
_OLD_UNIT = re.compile(r"(?:[\W\d_" + FRACTIONS + r"]|\b(?:" + "|".join(sorted(NUMBER_WORDS)) + r"|of|and)\b)+(?<![A-Za-z])(?P<unit>(?:gill|jigger|dram|drachm|peck|bushel|"
                       r"firkin|hogshead|noggin|tea[- ]?cup(?:ful)?|wine[- ]?glass(?:ful)?|saltspoon|dessertspoon)(?:e?s)?)\b", re.IGNORECASE)


def _with_old_unit(text: str, ing: dict, catalog: Catalog) -> tuple[dict, str]:
    """(the parser's answer, why it can't be used). When Mealie has the old unit and the parser took it for a part of the food, it becomes the unit."""
    m = _OLD_UNIT.match(text)
    if not m:
        return ing, ""
    named = catalog.units_at_start(text[m.start("unit"):])
    if not named:
        return ing, f"{m['unit']!r} is a unit that Mealie does not have"
    if ing.get("unit"):
        return ing, ""  # ``line_check`` looks whether it is this one
    if len(named) > 1:
        return ing, f"Mealie has more than one unit {m['unit']!r}"
    food = ing.get("food") or {}
    first, _, rest = (food.get("name") or "").strip().partition(" ")
    if not food.get("id") and normalize(first) == normalize(m["unit"]):
        food = {**food, "name": re.sub(r"^of\s+", "", rest.strip(), flags=re.I)}
    return {**ing, "unit": named[0], "food": food or None}, ""


# "16 oz. package": the size and the package. Not "16 oz. packages": how many is not said.
_SIZE_OF_PACKAGE = re.compile(r"[\s-]*(?:fl\.? ?oz|fluid ounces?|oz|ounces?|lbs?|pounds?|g|gr|grams?|kg|kilograms?|ml|l|lit(?:er|re)s?)\b\.?[\s-]*(?P<package>package|pack|pkg)\b", re.IGNORECASE)


# "16 pack slider rolls", "12-pack rolls": one pack of 16, not 16 packs. "2 packs", "2 pkg" and "1 pack" are clear.
_PACK_OF = re.compile(r"\s*-\s*(?:pack|package|pkg)s?\b|\s+pack\b", re.IGNORECASE)


def _pack_of(text: str) -> bool:
    first = next(iter(line_check.numbers(text)), None)
    return bool(first and not text[:first.start].strip() and first.value > 1 and _PACK_OF.match(text, first.end))


def _with_size(text: str, ing: dict, catalog: Catalog) -> dict:
    """The parser's answer for "16 oz. package cookies", when it made 16 packages or 1 package of it: the amount is 16 ounces, and "package"
    goes to the note. Of 1 package, the size may be in the note already: it is the amount now, so it goes out there."""
    unit = catalog.units.get((ing.get("unit") or {}).get("id") or "")
    first, qty = next(iter(line_check.numbers(text)), None), ing.get("quantity")
    if not unit or "packages" not in catalog.unit_forms(unit) or not first or text[:first.start].strip() or not qty or not (qty == 1 or line_check.same_amount(qty, first.value)):
        return ing
    m, named = _SIZE_OF_PACKAGE.match(text, first.end), catalog.units_at_start(text[first.end:])
    if not m or len(named) != 1 or named[0]["id"] == unit["id"]:
        return ing
    note = ing.get("note") or ""
    if not line_check.same_amount(qty, first.value):
        units = "|".join(sorted((re.escape(f.strip(" .")) for f in catalog.unit_forms(named[0])), key=len, reverse=True))
        size = rf"{re.escape(text[:first.end].strip())}[\s.-]*(?:{units})\.?(?:[\s-]*{m['package']})?\.?"
        note = re.sub(rf"^\s*(?:\(\s*{size}\s*\)|{size}(?=\s*(?:,|$)))[\s,]*", "", note, flags=re.I)
    if line_check.numbers(note):
        return ing
    return {**ing, "quantity": first.value, "unit": named[0], "note": _with_words(note, [m["package"]])}


def decide_line(pick: Pick, old: dict, result: dict, catalog: Catalog, rules: Rules, *, known: tuple[dict, str] | None = None) -> Decision:
    """``known``: the food for ``Decision.unknown_food``, which these rules do not find, and the words that go to the note."""
    def decided(rules: Rules) -> Decision:
        d = _decide_line(pick, old, result, catalog, rules, known)
        return _with_remark(d, pick.remark, catalog) if d.status == ACCEPTED and pick.remark else d

    d = decided(rules)
    if d.no_food and rules.known and not known:
        again = decided(replace(rules, asking=True))
        if again.status == ACCEPTED and again.create_food:
            d.wait = {"word": again.create_food, "line": again.line}
    return d


def _with_remark(d: Decision, remark: str, catalog: Catalog) -> Decision:
    """The line with the remark behind its dash in the note, or as text when that may be (a part of) the food: "1 cup butter - peanut"."""
    food = d.line.get("food")
    names = catalog.food_names(food) if food else [n for n in (d.create_food, d.unknown_food) if n]
    words = normalize(remark).split()
    plain = " ".join(w for w in words if w not in PREP_WORDS)
    whole = [remark, plain] + [x for n in names for x in (f"{remark} {n}", f"{n} {remark}")]
    if not food:  # nothing says yet that what stands in front of the dash is a food
        whole += [" ".join(words[a:b]) for a in range(len(words)) for b in range(a + 1, len(words) + 1)]
    if not names or plain and (set(plain.split()) <= _KIND_OF - {"boneless", "skinless"} or any(catalog.find_food_by_name(x) for x in whole)):
        return Decision(d.index, REJECTED, f"“{remark}” behind the dash may belong to the food", text=d.text, parsed=d.parsed)
    for line in (d.line, d.fallback_line):
        if line:
            line["note"] = _join_note(line["note"], remark)
    return d


def _decide_line(pick: Pick, old: dict, result: dict, catalog: Catalog, rules: Rules, known: tuple[dict, str] | None) -> Decision:
    text = pick.sent
    d = Decision(pick.index, REJECTED, "", text=pick.text, parsed=result if isinstance(result, dict) else {})
    if wrong := _wrong_type(result):
        d.reason = wrong
        return d
    ing = result.get("ingredient") or {}
    conf = result.get("confidence") or {}

    average = conf.get("average")
    if not isinstance(average, (int, float)):
        d.reason = "parser gave no confidence"
        return d
    if average < rules.min_confidence:
        d.reason = f"confidence {average:.2f} is below {rules.min_confidence:.2f}"
        return d
    in_range = range_amounts(text) if is_range(text) else None
    if is_range(text) and (rules.ranges == "text" or in_range is None):
        d.reason = "amount is a range; Mealie would keep only the low number"
        return d
    problem = _quantity_problem(text, ing.get("quantity"))
    if problem:
        d.reason = problem
        return d

    if rules.split_two and not known and not ing.get("quantity") and not ing.get("unit") and not old.get("substitutions") and (two := _two_foods(text, catalog)):
        original = old.get("originalText") or old.get("note")
        same = {"quantity": 0, "unit": None, "display": "", "referencedRecipe": None, "originalText": original}
        d.line, d.second = ({**copy.deepcopy(old), **same, "food": copy.deepcopy(food), "note": note} for food, note in two)
        d.second.update(referenceId=str(uuid.uuid4()), title=None)
        d.status, d.reason = ACCEPTED, "ok: two foods, so two lines"
        return d

    ing, problem = _with_old_unit(text, ing, catalog)
    if problem:
        d.reason = problem
        return d

    if _pack_of(text):
        d.reason = "it is not certain if the number says how many packs, or how many are in one"
        return d

    ing = _with_size(text, ing, catalog)
    # unit: must be a known record, and visibly in the line
    unit = None
    parsed_unit = ing.get("unit")
    if parsed_unit:
        unit = catalog.units.get(parsed_unit.get("id") or "")
        if unit is None:
            d.reason = f"unit {parsed_unit.get('name')!r} is not a unit in Mealie (units are never created)"
            return d
        if not catalog.unit_in_text(unit, text):
            d.reason = f"matched unit {unit['name']!r} does not appear in the line"
            return d

    note = (ing.get("note") or "").strip()
    qty = ing.get("quantity") or 0
    if in_range:
        low, high, written = in_range
        qty = choose_range_amount(low, high, rules.ranges, has_unit=unit is not None)
        unit_word = ""
        if unit:
            unit_word = (unit.get("pluralName") or unit.get("name") or "") if high > 1 else unit.get("name") or ""
        note = _join_note(f"recipe says {written} {unit_word}".strip(), note)
        d.review = True

    # food
    food = None
    pending_name = None
    note_food = None  # food name kept as text in the note
    pending_note = ""  # the note once that food is created
    no_food = ""
    also: list[str] = []  # other names of the food, from the food list
    parsed_food = ing.get("food")
    if parsed_food:
        food_id = parsed_food.get("id")
        if known:
            food, taken = known
            note = _join_note(taken, note)
        elif food_id and food_id not in catalog.foods:
            d.reason = f"food {parsed_food.get('name')!r} has an id Mealie did not list"
            return d
        elif food_id and catalog.food_in_text(catalog.foods[food_id], text):
            food = catalog.foods[food_id]
        else:
            name, meant = (parsed_food.get("name") or "").strip(), ""
            if food_id:  # Mealie's parser looks past a typing mistake: "2 cups choclate"
                meant = catalog.foods[food_id]["name"]
                name = spelling.piece(text, catalog.food_names(catalog.foods[food_id])) if rules.known else ""
                if not name:
                    d.reason = f"matched food {meant!r} does not appear in the line"
                    return d
            food, taken = _find_known_food(name, text, catalog)
            if food is None:
                food, taken = _black_pepper(name, text, catalog)
            listed = said = None
            if food is None:
                said, taken = _learned(name, text, rules.known)
            if said and said["to"] and rules.asking:
                said, taken = None, ""
            if said and said["to"]:
                listed, also = rules.known.find(said["to"]), [said["word"], *rules.known.names(said["to"])]
                food = next((f for x in also[1:] if (f := catalog.find_food_by_name(x))), None)
                d.learned = {"word": said["word"], "to": said["to"]}
            elif food is None and not said and rules.only_known and not rules.asking:
                listed, taken = _on_the_list(name, text, rules.known)
                also = listed.names if listed else []
                food = next((f for x in also if (f := catalog.find_food_by_name(x))), None)  # "beetroot", and Mealie has beet
            if food is not None:
                note = _join_note(taken, note)
            elif name:
                d.unknown_food = name
                plain, taken = (listed.name, taken) if listed else (said["to"], taken) if said else _without_details(name)  # a new food gets the plain name too
                problem = _new_food_problem(next((x for x in also if phrase_in_text(x, text)), plain or name), text, conf.get("food"), listed=bool(listed))
                food_conf = conf.get("food")
                none_made = f"no food: Mealie has none called “{plain or name}”, and none was made because "
                if said and not said["to"]:
                    no_food, d.unknown_food = f"no food: you chose to keep “{said['word']}” as text", ""
                elif rules.asking and rules.known.broken:
                    no_food = "no food: your food list is damaged"
                elif rules.asking and rules.known.is_blocked(plain or name):
                    no_food = none_made + "you blocked it on the food list"
                elif rules.asking and not _new_food_problem(name, text, 1, listed=True):
                    pass
                elif meant and not listed:
                    no_food = f"no food: Mealie has none called “{plain or name}”. It may be a typing mistake for “{meant}”"
                elif not rules.create_foods:
                    no_food = none_made + ("your food list is damaged" if rules.known and rules.known.broken else "making new foods is off")
                elif rules.known and rules.known.is_blocked(plain or name):
                    no_food = none_made + "you blocked it on the food list"
                elif rules.only_known and not listed:
                    no_food = none_made + "it is not on the food list"
                elif problem:
                    no_food = none_made + problem
                elif not isinstance(food_conf, (int, float)) or food_conf < rules.min_confidence:
                    no_food = none_made + "the parser is not sure enough of the name"
                if no_food:
                    pass
                elif junk := food_names.why_not(plain or name):
                    no_food = f"{plain or name!r} does not look like the name of a food, so it was not added to Mealie: {junk}"
                elif _DASH.search(re.sub(r"\([^()]*\)", " ", text)):  # "Topping - 2 cups sugar"
                    d.reason = f"no new food {plain or name!r}: it is not certain which side of the dash names the food"
                    return d
                else:
                    pending_name = plain or name if rules.asking else food_case.styled(plain or name, rules.food_names, rules.my_food_names)
                    pending_note = _join_note(taken, note)
                note_food = name

    both = _shared_ending(text, (parsed_food or {}).get("name") or "", catalog) if (food or note_food) and not known and (unit or not qty) else None
    if both:  # "chicken or beef stock" is chicken stock, whatever part of it the parser took for the food
        food, pending_name, note_food, no_food, d.unknown_food, d.learned, also = both.food, None, None, "", "", None, []
        note = _with_words(note, [both.details])

    if not both and (food or note_food) and (whole := _part_of_a_name(text, [*catalog.food_names(food), *also] if food else [pending_name or "", note_food])):
        d.reason = f"food {food['name'] if food else note_food!r} may be only a part of the name: “or … {whole}” can belong to both"
        return d

    base = copy.deepcopy(old)
    base.update({
        "quantity": qty,
        "unit": copy.deepcopy(unit),
        "food": copy.deepcopy(food),
        "note": note,
        "display": "",
        "referencedRecipe": None,
        "originalText": old.get("originalText") or old.get("note"),
        "substitutions": copy.deepcopy(old.get("substitutions") or []),
    })
    if food or note_food:
        instead, words = (both.instead, [both.words]) if both else _alternatives(text, food, [*catalog.food_names(food), *also] if food else [pending_name or "", note_food], ing, catalog)
        note, pending_note = _with_words(note, words), _with_words(pending_note, words) if pending_name else ""
        base["note"] = note
        if (food or pending_name) and "substitutions" in old and not old["substitutions"]:  # not one that a person set, and not in a Mealie that has none
            base["substitutions"] = [{"substituteFoodId": f["id"], "note": None} for f in instead]
            d.instead = tuple(f["name"] for f in instead)

    if unit or food or qty or pending_name:  # else the line stays as text anyway
        names = [*(catalog.food_names(food) if food else [pending_name]), *also] if food or pending_name else []
        kept = pending_note if pending_name else _join_note(note_food, note)
        result_ = line_check.check(text, qty=qty, unit=unit, food_names=names,
                                   notes=[kept],
                                   catalog=catalog, food_words_from=note_food or "",
                                   range_written=in_range[2] if in_range else "")
        problem = result_.problem
        lost = " ".join(result_.lost_words)
        if lost and not problem:
            if names and _only_details(result_.lost_words, names[0]):
                # Mealie linked "large eggs" to the food egg: the word belongs in the note.
                note, pending_note = _join_note(lost, note), _join_note(lost, pending_note)
                base["note"] = note
            else:
                problem = f"{lost!r} in the line would be lost"
        if problem:
            d.reason, d.review = problem, False
            d.unknown_food = _longer_name(text, names, result_.lost_words) if food and not result_.problem else ""
            return d

    note, pending_note = _in_line_order(note, text), _in_line_order(pending_note, text)
    base["note"] = note
    if note_food:
        fallback = {**copy.deepcopy(base), "food": None, "note": _join_note(note_food, note), "substitutions": copy.deepcopy(old.get("substitutions") or [])}
        if pending_name:
            d.create_food = pending_name
            d.line = {**base, "note": pending_note}  # food filled in after it is created
            d.fallback_line = fallback
            d.status, d.reason = ACCEPTED, f"new food {pending_name!r} will be created"
            return d
        base = fallback

    if not unit and not base.get("food") and not qty:
        d.status, d.reason, d.no_food = UNCHANGED, "no amount, unit or known food found; left as text", no_food
        return d

    d.status, d.line = ACCEPTED, base
    d.reason = "food name kept in the note" if note_food else "ok"
    if in_range:
        d.reason = f"range {in_range[2]}: used {amount(qty, unit)} ({rules.ranges}); recipe gets the review tag"
    d.no_food = no_food
    return d


def _only_details(words: tuple[str, ...], food_name: str) -> bool:
    """These words only describe the food ("large", "chopped"), so they can go to the note."""
    food_words = normalize(food_name).split()
    if not food_words or ("minced" in words and food_words[0] in _MEATS):
        return False
    made = {w for some in ({"homemade"}, {"home", "made"}, {"store", "bought"}, {"shop", "bought"}) if some <= set(words) for w in some}
    words = tuple(w for w in words if w not in made)
    return all(w in DETAIL_WORDS or food_words[-1] in DETAIL_WORDS_BEFORE.get(w, ()) for w in words)


# "(or X)", "(or use X)", "(X works too)"
_OR_BRACKET = re.compile(r"\(\s*(?:or\s+(?:(?:use|try|substitute|with)\s+)?(?P<a>[^()]+?)(?:\s+instead)?|(?P<b>[^()]+?)\s+(?:(?:works?|is\s+fine|is\s+ok(?:ay)?)\s+(?:too|as\s+well)|also\s+works?))\s*[.!]?\s*\)", re.I)
# "stock or broth", "stock, broth or water": what stands behind the food, up to a comma that starts something else
_OR_BEHIND = re.compile(rf"(?:[\s,]+(?:{'|'.join(sorted(DETAIL_WORDS))})\b)*(?P<all>(?:\s*,\s*(?!or\b)[^,;()/]+?(?=\s*,|\s+or\b))*\s*,?\s*\bor\s+[^,;()]+)", re.I)
_SPLIT = re.compile(r"\s*,\s*(?:or\s+)?|\s+or\s+|\s*/\s*", re.I)
_TOKEN = re.compile(r"[^\W_]+")
# "chicken or beef stock" is not chicken, "lemon or lime juice" is no lemon. But "water or beef stock" is water.
_SHARED = "stock|broth|bouillon|juice|zest|peel|rind|wine|vinegar"
_FOR_BOTH = re.compile(rf"\s*(?:,[^,;\d]+)*,?\s*\bor\s+(?:[^\W\d_][\w'’-]*\s+){{1,2}}({_SHARED})\b", re.I)
# The same, with nothing behind it that could make it something else ("stock cubes", "stock or water").
_BOTH = re.compile(rf"(\()?\bor (?P<last>[^\W\d_][\w'’-]*(?: [^\W\d_][\w'’-]*)?) ?(?(1)\)) (?P<shared>{_SHARED})(?= ?(?:[,.;(]|$))", re.I)
# What may stand in front of both: "low sodium chicken or beef stock", "dry red or white wine". Not "cooked": then it is chicken after all.
_BEFORE_BOTH = frozenset("low reduced less sodium salt unsalted homemade store bought good quality organic warm hot cold dry fresh freshly squeezed finely grated".split())
# A part with one of these is more than the name of a food: "more", "any nut you like", "milk and water".
_MORE_THAN_A_FOOD = frozenset("""
    more less any other another some your you like favorite favourite same equal amount extra additional taste needed desired preferred whatever similar
    to as at in on for from into if with without and plus not no none nothing omit skip leave use try optional or
""".split())
_WHOLE = frozenset("water milk cream buttermilk wine beer ale cider sherry vermouth brandy rum vinegar stock broth bouillon juice zest peel rind butter margarine oil ghee lard shortening".split())
# Not a food by itself, but which kind of the food before it: "chicken, ground or turkey".
_KIND_OF = frozenset("whole ground canned salted unsalted smoked roasted boneless skinless red green black white yellow brown dark light sweet raw plain low full fat free skim".split())


def _end_of(names: list[str], text: str) -> int | None:
    """Where the food stands in the line: the end of its name, or of its first word in "red or white wine"."""
    tokens = [(normalize(m[0]), m.end()) for m in _TOKEN.finditer(text)]
    found = []
    for name in names:
        words = normalize(name or "").split()
        for n in range(len(tokens) - len(words) + 1):
            if words and all(tokens[n + k][0] in word_variants(w) for k, w in enumerate(words)):
                found.append((len(words), tokens[n + len(words) - 1][1]))
                break
    if found:
        return max(found)[1]
    first = {v for name in names if (words := normalize(name or "").split()) for v in word_variants(words[0])}
    return next((end for word, end in tokens if word in first), None)


def _part_of_a_name(text: str, names: list[str]) -> str:
    """The word behind another food that may be the end of this one's name too: "stock" in "chicken or beef stock". Else ""."""
    names = [n for n in names if n]
    if any(_WHOLE & set(normalize(n).split()) for n in names) or (end := _end_of(names, text)) is None:
        return ""
    m = _FOR_BOTH.match(re.sub(r"[()]", " ", text[end:]))
    return m[1].lower() if m else ""


@dataclass
class _Both:
    food: dict  # chicken stock
    instead: list[dict]  # beef stock, if Mealie has it
    words: str  # "or beef stock"
    details: str  # "low sodium"
    alone: str  # the line with only the first: "2 cups low sodium chicken stock"


def _shared_ending(text: str, parsed_name: str, catalog: Catalog) -> _Both | None:
    """"2 cups chicken or beef stock": the first name with the last word that both share. None unless that is exactly one food in Mealie."""
    text = " ".join(text.split())
    m = _BOTH.search(text)
    if not m or not set(normalize(parsed_name).split()) <= {v for w in normalize(text[:m.end()]).split() for v in word_variants(w)}:
        return None
    front_text = text[:m.start()].rstrip(" ,")
    first, *between = re.split(r"\s*,(?!\d)\s*(?:or\s+)?|\s+or\s+", front_text, flags=re.I)  # "chicken or beef or vegetable stock" too
    if any(set(normalize(x).split()) & (_MORE_THAN_A_FOOD | NUMBER_WORDS) or _HAS_NUMBER.search(x) or any(catalog.units_at_start(w) for w in x.split()) for x in between):
        return None
    shared, last = m["shared"], set(normalize(m["last"]).split())
    before = [w for w in _TOKEN.findall(first) if normalize(w)]
    if _WHOLE & set(normalize(first).split()) or last & (_MORE_THAN_A_FOOD | NUMBER_WORDS) or any(catalog.units_at_start(w) for w in m["last"].split()):
        return None
    # "white or red wine vinegar": "wine" belongs to both too. Without that name in Mealie, white vinegar would be a guess.
    kind, *more = m["last"].split()
    endings = [" ".join([*more, shared])] if more else [shared]
    if more and set(normalize(kind).split()) <= _BEFORE_BOTH:  # "chicken or homemade beef stock"
        endings.append(shared)
    for ending, n in ((e, n) for e in endings for n in range(len(before))):  # the longest name first
        if food := _same_food(catalog.find_food_by_name(" ".join([*before[n:], ending])), catalog):
            break
    else:
        return None
    front = [w for w in before[:n] if not (_HAS_NUMBER.search(w) or normalize(w) in NUMBER_WORDS | {"of", "about", "to"} or catalog.units_at_start(w))]
    if set(normalize(" ".join(front)).split()) - _BEFORE_BOTH or set(normalize(" ".join(before[n:])).split()) & last:  # "1 lemon or bottled lemon juice"
        return None
    others = [_one_food(f"{x} {ending}", catalog) for x in between]
    if not all(others) and "," in front_text:  # "chicken, skinless, or beef stock"
        return None
    words = " ".join([*([text[len(first):m.start()].lstrip(" ,").rstrip()] if between else []), f"or {m['last']} {shared}"])
    instead = {f["id"]: f for f in [*others, _one_food(f"{m['last']} {shared}", catalog)] if f and f["id"] != food["id"]}
    return _Both(food, list(instead.values()), words, " ".join(front), f"{first.rstrip(' ,')} {ending}{text[m.end():]}")


def _one_food(name: str, catalog: Catalog) -> dict | None:
    """The one food in Mealie that this is, found as strictly as the food of a line itself."""
    return _same_food(_find_known_food(name, name, catalog)[0], catalog)


def _same_food(food: dict | None, catalog: Catalog) -> dict | None:
    """This food, unless Mealie has another one with the same name."""
    if food is None:
        return None
    same = {normalize(n) for n in catalog.food_names(food)}
    return food if not any(f["id"] != food["id"] and same & {normalize(n) for n in catalog.food_names(f)} for f in catalog.foods.values()) else None


def _only_a_name(name: str, catalog: Catalog) -> bool:
    """Can this be just the name of a food that Mealie does not have? Not "1 cup kefir", "more", "any oil you like" or "chilled"."""
    plain = _without_details(name)[0] or name
    words = set(normalize(plain).split())
    return (bool(words) and not words <= _KIND_OF and not words & (_MORE_THAN_A_FOOD | NUMBER_WORDS | PREP_WORDS) and not _HAS_NUMBER.search(name)
            and not any(catalog.units_at_start(w) for w in name.split()))


_CLEAR_OR = re.compile(r"\s+or\s+([^\W\d_][\w'’-]*(?:\s+[^\W\d_][\w'’-]*){0,3})[\s.*]*", re.I)


def _clear_or(text: str, end: int, food: dict | None, note: str, catalog: Catalog) -> bool:
    """"1/3 cup olive oil or melted butter": is what stands behind the food surely one other food, also when the parser names none? Only right behind
    a food in Mealie, up to the end of the line, with one food in the line before it, and both with a whole name of their own. A word in front of
    the "or" may belong to both ("ground turkey or pork", "garlic powder or onion"): then one word behind it is only clear when it is such as butter or water.
    The parser has to have kept the words in its note: a line of which it lost some stays text."""
    m = _CLEAR_OR.fullmatch(text, end)
    if not m or not food or not set(normalize(m[1]).split()) <= set(normalize(note).split()) or re.search(r"[,;:()/+&]|\b(?:and|or|with|plus)\b", re.sub(r"\d\s*/\s*\d", "", text[:end]), re.I):
        return False
    words, name = normalize(m[1]).split(), normalize(food["name"]).split()
    front = [w for w in normalize(text[:end]).split() if not (_HAS_NUMBER.search(w) or w in NUMBER_WORDS | {"of", "about"} or catalog.units_at_start(w))]
    other = normalize(_without_details(m[1])[0] or m[1]).split()
    if {"spray", "vegetable", "vegetables"} & set(other[-1:]) or len(front) > 1 and len(other) == 1 and (
            other[0] not in _WHOLE or re.fullmatch(_SHARED, other[0]) or {front[-1], other[0]} == {"milk", "cream"}):  # "coconut milk or cream"
        return False
    if not words or not name or set(words) & (_MORE_THAN_A_FOOD | NUMBER_WORDS) or any(catalog.units_at_start(w) for w in m[1].split()):
        return False
    if re.fullmatch(_SHARED, name[-1]) and words[-1] not in _WHOLE:  # "lemon juice or lime": the juice of it
        return False
    same = words[-1] == name[-1] and len(words) > 1 and normalize(text[:end]).split()[-1:] == name[-1:]  # "lemon juice or lime juice"
    return same or _own_name(food["name"], m[1])


def _alternatives(text: str, food: dict | None, names: list[str], ing: dict, catalog: Catalog) -> tuple[list[dict], list[str]]:
    """What the line itself says can be used in place of its food: the foods in Mealie, and the words, which stay in the note. One that
    Mealie does not have is left out. No foods at all when a part is more than a food ("or 1 Tbsp lemon juice"), or may belong to something else in the line."""
    names, end = [n for n in names if n], None
    end = _end_of(names, text)
    said: list[tuple[str, str]] = []  # (the words, what can be used)
    m = _OR_BRACKET.search(text)
    if m:
        before = set(normalize(text[end:m.start()]).split()) if end is not None and end <= m.start() else {"?"}
        behind = text[m.end():].strip()
        fits = before <= DETAIL_WORDS and (not behind or behind[0] in ",.;")  # not "chicken (or pork) stock", "milk with butter (or margarine)"
        said.append((m[0].strip("() ").rstrip(), (m["a"] or m["b"]) if fits else ""))
    if end is not None and (ing.get("substitutions") or not said and _clear_or(text, end, food, ing.get("note") or "", catalog)) and (m := _OR_BEHIND.match(text, end)):  # the parser saw one too, or it is clear
        said.append((m["all"].strip(" ,"), re.sub(r"^\s*,?\s*(?:or\s+)?", "", m["all"], flags=re.I)))
    out: list[dict] = []
    for _, what in said:
        parts = [x for x in _SPLIT.split(what.strip()) if x.strip()]
        ending = re.search(rf"\s({_SHARED})$", parts[-1].strip(), re.I) if parts else None
        short = [len(x.split()) < len(parts[-1].split()) and not _WHOLE & set(normalize(x).split()) for x in parts]
        # "chicken or vegetable broth": that chicken is broth too. And what "turkey or pork sausage" means is not certain, so no turkey.
        foods = [None if part and not ending else _one_food(x + ending[0] if part else x, catalog) for x, part in zip(parts, short)]
        remark = "," in what and not re.search(r"\bor\b|/", what.rpartition(",")[2], re.I)  # "or milk, whole"
        if all(foods) or not remark and all(f or _only_a_name(x, catalog) for f, x in zip(foods, parts)):
            known = {f["id"]: f for f in foods if f}
            out += [f for i, f in known.items() if i not in {x["id"] for x in out} | {(food or {}).get("id")}]
    mine = {normalize(n) for n in names}
    return [f for f in out if not mine & {normalize(n) for n in catalog.food_names(f)}], [words for words, _ in said]


# Behind two foods, for both of them: "to taste", ", as needed", "(for serving)".
_FOR_TWO = re.compile(r"\s*[,(]?\s*\b((?:to taste|(?:as|if) (?:needed|desired|required)|to (?:serve|garnish|season|finish)|"
                      r"for (?:serving|garnish|garnishing|seasoning|sprinkling|finishing|dusting|frying|greasing|the pan))(?: and (?:serving|garnish))?)\s*\)?$", re.I)
# What may stand in front of salt and of pepper, and says only which kind. Not "freshly ground salt and pepper": that is about both.
_SALT_KINDS = frozenset("kosher sea table coarse fine flaky".split())
_PEPPER_KINDS = frozenset("black ground cracked fresh freshly coarse coarsely fine finely".split())
# One dish or one taste, although Mealie may have both as foods.
_ONE_THING = frozenset(frozenset(x.split()) for x in (
    "macaroni cheese", "mac cheese", "salt vinegar", "oil vinegar", "rice bean", "pork bean", "frank bean", "fish chip", "biscuit gravy", "spaghetti meatball",
    "cookie cream", "ham cheese", "bacon egg", "sausage egg", "bread butter", "chicken waffle", "chicken dumpling", "lemon pepper", "garlic herb"))


def _halves(text: str, catalog: Catalog) -> tuple[list[str], str]:
    """"Salt and pepper, to taste" -> (["Salt", "pepper"], "to taste"). Next to salt, "pepper" is black pepper when Mealie has only that one."""
    end = _FOR_TWO.search(text)
    both = re.split(r"\s+and\s+|\s*&\s*", text[:end.start()] if end else text, flags=re.I)
    last = [(normalize(x).split() or [""])[-1] for x in both]
    if sorted(last) == ["pepper", "salt"] and not catalog.find_food_by_name("pepper") and catalog.find_food_by_name("black pepper"):
        n = last.index("pepper")
        if set(words := normalize(both[n]).split()) <= _PEPPER_KINDS | {"pepper"} and "black" not in words:
            both[n] = re.sub(r"(?=pepper$)", "black ", both[n], flags=re.I)
    return both, end[1] if end else ""


def _two_foods(text: str, catalog: Catalog) -> list[tuple[dict, str]] | None:
    """"Salt and freshly ground black pepper, to taste" -> [(salt, "to taste"), (pepper, "freshly ground black, to taste")]. None unless it is
    certain: no amount, two names that are each exactly one food in Mealie, and salt is one of them or the end says that both are for the same."""
    text = " ".join(text.split()).rstrip(" .*")
    both, end = _halves(text, catalog)
    if len(both) != 2 or not all(re.fullmatch(r"[^\W\d_]+(?:[ '’-][^\W\d_]+)*", x) for x in both):
        return None
    if set(normalize(text).split()) & NUMBER_WORDS or any(catalog.units_at_start(w) for x in both for w in x.split()):
        return None
    if any(catalog.find_food_by_name(x) for whole in (text, " and ".join(both)) for x in (whole, re.sub(r" and ", " ", whole))):  # one food in Mealie
        return None
    found: list[tuple[dict, str, str]] = []
    for name in both:
        words = name.split()
        kinds = next((k for word, k in (("salt", _SALT_KINDS), ("pepper", _PEPPER_KINDS)) if normalize(words[-1]) == word), frozenset())
        for n in range(len(words)):  # the longest name first: "sea salt" may be a food of its own
            if food := catalog.find_food_by_name(" ".join(words[n:])):
                break
        else:
            return None
        if not _same_food(food, catalog) or not set(map(normalize, words[:n])) <= kinds:
            return None
        found.append((food, " ".join(words[:n]), normalize(words[-1])))
    (a, front_a, last_a), (b, front_b, last_b) = found
    if a["id"] == b["id"] or not end and "salt" not in (last_a, last_b):
        return None
    if any(all(word_variants(w) & {last_a, last_b} for w in pair) for pair in _ONE_THING):
        return None
    out = [(food, _join_note(front, end)) for food, front in ((a, front_a), (b, front_b))]
    checked = line_check.check(text, qty=0, unit=None, food_names=[*catalog.food_names(a), *catalog.food_names(b)], notes=[note for _, note in out], catalog=catalog)
    return None if checked.problem or checked.lost_words else out


def _with_words(note: str, words: list[str]) -> str:
    """The note with these words too, unless it has them already."""
    for some in words:
        if not set(normalize(some).split()) - {"or"} <= set(normalize(note).split()):
            note = _join_note(note, some)
    return note


def decide_lines(picks: list[Pick], parsed: list[dict], old_lines: list[dict],
                 catalog: Catalog, rules: Rules) -> list[Decision]:
    if len(picks) != len(parsed):
        raise ValueError(f"{len(picks)} lines sent to the parser but {len(parsed)} results")
    return [decide_line(p, old_lines[p.index], r, catalog, rules) for p, r in zip(picks, parsed)]


# --- a second proof for a line just under the limit ------------------------------------------------

NEARLY = 0.05  # so far under MIN_CONFIDENCE a second proof can still help
_LAST_OR = re.compile(r"((?:[^(),;]|\([^()]*\)|(?<=\d),(?=\d))*[^\s(,;])\s+(or\s+([^(),;/]*[^\W\d_]))[\s.*]*", re.IGNORECASE)
_LAST_BRACKET = re.compile(r"([^()]*[^()\s])\s*\(\s*([^()]*[^\W\d_][^()]*?)\s*\)[\s.,;*]*")


def without_bracket(d: Decision, result: dict, catalog: Catalog, rules: Rules) -> tuple[Pick, str] | None:
    """The line to parse once more, without the words in brackets at its end, and those words: "2 Tbsp sour cream (or Greek yogurt)". The same
    without brackets: "1/3 cup neutral oil or melted butter", when that is one other food. "3 cups chicken or beef stock" is asked as "3 cups chicken stock".
    None when a second proof can't help: only for a line that has nothing against it but a confidence just under the limit."""
    average = ((result if isinstance(result, dict) else {}).get("confidence") or {}).get("average")
    if d.status != REJECTED or _wrong_type(result) or average is None or not rules.min_confidence - NEARLY <= average < rules.min_confidence:
        return None
    if Pick(d.index, d.text).remark:
        return None
    if both := _shared_ending(d.text, ((result.get("ingredient") or {}).get("food") or {}).get("name") or "", catalog):
        return Pick(d.index, both.alone), both.words
    m = _LAST_BRACKET.fullmatch(d.text)
    if not m and (m := _LAST_OR.fullmatch(d.text)) and ({"or", "and", "plus"} & set(normalize(m[1]).split()) or re.search(r"[&+]", m[1])
                                                        or not (_one_food(m[3], catalog) or _only_a_name(m[3], catalog))):
        return None
    if not m:
        return None
    words = set(normalize(m[2]).split())
    # An amount in the bracket is one the cook needs: a person has to look at it.
    if _HAS_NUMBER.search(m[2]) or line_check.numbers(m[2]) or words & NUMBER_WORDS or any(catalog.units_at_start(w) for w in m[2].split()):
        return None
    return Pick(d.index, m[1]), m[2]


def _own_name(name: str, other: str) -> bool:
    """In "``name`` or ``other``", is the first surely a whole name? "neutral oil or melted butter", but not "almond or peanut butter", "milk or dark chocolate"."""
    if _MADE.fullmatch(other):  # "lemon curd or store-bought"
        return True
    first, then = normalize(name).split(), normalize(_without_details(other)[0] or other).split()
    if set(first) <= _KIND_OF:  # "red or white"
        return False
    if len(then) == 1:
        return True
    return first[-1] in _WHOLE and (len(first) > 1 or then[-1] in _WHOLE) and not re.fullmatch(_SHARED, then[-1])


def second_proof(d: Decision, result: dict, short: Pick, bracket: str, again: dict, old: dict, catalog: Catalog, rules: Rules) -> Decision:
    """The line as accepted when the parser is sure of it without its bracket (``again``), and both answers pass every other check with
    the same amount, unit and food. The words in brackets go to the note as they are. Else ``d``."""
    clear = decide_line(short, old, again, catalog, rules)
    ing = result.get("ingredient") or {}
    shared = _shared_ending(d.text, (ing.get("food") or {}).get("name") or "", catalog)
    bare = not shared and not _LAST_BRACKET.fullmatch(d.text)  # "neutral oil or melted butter"
    # The bracket is kept in the note anyway, so what the first answer made of it does not matter.
    unsure = {**result, "ingredient": {**ing, "note": _join_note(ing.get("note"), bracket), "substitutions": [{"note": bracket}] if bare else []}}
    first = decide_line(Pick(d.index, d.text), old, unsure, catalog, replace(rules, min_confidence=0))
    if any(x.status != ACCEPTED or x.review or not x.line["quantity"] or not (x.line["food"] or x.create_food) for x in (clear, first)):
        return d
    if any(clear.line[k] != first.line[k] for k in ("quantity", "unit", "food")) or clear.create_food != first.create_food:
        return d
    if bare and not _own_name(clear.create_food or clear.line["food"]["name"], bracket.split(None, 1)[1]):
        return d
    line = {**clear.line, "note": _in_line_order(_join_note(clear.line["note"], bracket), d.text), "substitutions": first.line["substitutions"] or clear.line["substitutions"]}
    fallback = clear.fallback_line and {**clear.fallback_line, "note": _join_note(clear.fallback_line["note"], bracket)}
    return replace(clear, text=d.text, line=line, fallback_line=fallback, instead=first.instead or clear.instead, reason=clear.reason if clear.create_food else "ok: just as clear without the alternative" if bare or shared else "ok: just as clear without the words in brackets", parsed=d.parsed)


def each_half(d: Decision, result: dict, old: dict, catalog: Catalog, rules: Rules) -> list[Pick] | None:
    """"Salt and pepper to taste", when the parser is not sure of it: "Salt to taste" and "pepper to taste", to parse each alone. How unsure it was
    does not matter: the words say that these are two foods in Mealie without an amount, and each half has to be sure by itself."""
    average = ((result if isinstance(result, dict) else {}).get("confidence") or {}).get("average")
    if d.status != REJECTED or _wrong_type(result) or average is None or average >= rules.min_confidence:
        return None
    if not decide_line(Pick(d.index, d.text), old, result, catalog, replace(rules, min_confidence=0)).second:
        return None
    both, end = _halves(" ".join(d.text.split()).rstrip(" .*"), catalog)
    return [Pick(d.index, f"{x} {end}".strip()) for x in both]


def proof_of_halves(d: Decision, result: dict, halves: list[Pick], again: list[dict], old: dict, catalog: Catalog, rules: Rules) -> Decision:
    """The line as two lines when the parser is sure of each half alone, with the food that the words say and no amount. Else ``d``."""
    two = decide_line(Pick(d.index, d.text), old, result, catalog, replace(rules, min_confidence=0))
    for half, answer, line in zip(halves, again, (two.line, two.second)):
        x = decide_line(half, old, answer, catalog, replace(rules, create_foods=False, split_two=False))
        if x.status != ACCEPTED or x.review or x.line["quantity"] or x.line["unit"] or (x.line["food"] or {}).get("id") != line["food"]["id"]:
            return d
    return two


def limit_new_foods(decisions: list[Decision], catalog: Catalog, rules: Rules, made_today: int) -> list[Decision]:
    """The lines that need more new foods than the limits allow stay as text, for a person to look at."""
    limits = [(limit - used, limit, where) for limit, used, where in ((rules.foods_per_recipe, 0, "one recipe"), (rules.foods_per_day, made_today, "24 hours")) if limit]
    if not limits:
        return decisions
    room, limit, where = min(limits)
    new = Catalog([], [])  # "shallot" and "shallots" become one food
    count = 0
    out = []
    for d in decisions:
        if d.status == ACCEPTED and d.create_food and not new.find_food_by_name(d.create_food) and not catalog.find_food_by_name(d.create_food):
            if count >= room:
                d = Decision(d.index, REJECTED, f"{d.create_food!r} was not added to Mealie: the limit is {limit} new food{'' if limit == 1 else 's'} in {where}", text=d.text, parsed=d.parsed)
            else:
                new.add_food({"id": d.create_food, "name": d.create_food})
                count += 1
        out.append(d)
    return out


# --- building the new list -----------------------------------------------------------


class BuildError(Exception):
    """The new list would break a safety rule; nothing must be written."""


def build_ingredients(old_lines: list[dict], decisions: list[Decision], catalog: Catalog,
                      created_foods: dict[str, dict] | None = None) -> list[dict]:
    """Return the full new ingredient list, or raise BuildError.

    ``created_foods`` maps a requested food name to the record Mealie returned. A line
    whose food could not be created falls back to keeping the food name in the note.
    """
    created_foods = {k: v for k, v in (created_foods or {}).items() if v}
    new = [copy.deepcopy(line) for line in old_lines]
    accepted = set()
    for d in decisions:
        if d.status != ACCEPTED:
            continue
        line = d.line
        if d.create_food:
            record = created_foods.get(d.create_food)
            line = {**line, "food": copy.deepcopy(record)} if record else d.fallback_line
        new[d.index] = copy.deepcopy(line)
        accepted.add(d.index)

    food_ids = set(catalog.foods) | {f["id"] for f in created_foods.values()}
    unit_ids = set(catalog.units)
    if len(old_lines) != len(new):
        raise BuildError(f"line count changed ({len(old_lines)} to {len(new)})")
    for i, (a, b) in enumerate(zip(old_lines, new)):
        if a.get("referenceId") != b.get("referenceId"):
            raise BuildError(f"line {i + 1}: referenceId changed")
        if a.get("title") != b.get("title"):
            raise BuildError(f"line {i + 1}: title changed")
        if i not in accepted:
            if a != b:
                raise BuildError(f"line {i + 1}: changed although it was not accepted")
            continue
        for key, allowed in (("food", food_ids), ("unit", unit_ids)):
            obj = b.get(key)
            if obj is None:
                continue
            if not obj.get("id"):
                raise BuildError(f"line {i + 1}: {key} without an id would be created by Mealie")
            if obj["id"] not in allowed:
                raise BuildError(f"line {i + 1}: {key} id {obj['id']} is not known to Mealie")
    return _with_second_lines(new, decisions, food_ids)


def _with_second_lines(new: list[dict], decisions: list[Decision], food_ids: set[str]) -> list[dict]:
    """The only way a line is ever added: one behind the line of each accepted decision that has a ``second``."""
    second = {d.index: d.second for d in decisions if d.status == ACCEPTED and d.second}
    refs = {line.get("referenceId") for line in new}
    out = []
    for i, line in enumerate(new):
        out.append(line)
        if not (more := second.get(i)):
            continue
        if not more.get("referenceId") or more["referenceId"] in refs:
            raise BuildError(f"line {i + 1}: its second line has no referenceId of its own")
        if (more.get("food") or {}).get("id") not in food_ids or not line.get("food") or more["food"]["id"] == line["food"]["id"]:
            raise BuildError(f"line {i + 1}: its second line is not another food that Mealie knows")
        if more.get("quantity") or more.get("unit") or more.get("title") or more.get("referencedRecipe") or more.get("originalText") != line.get("originalText"):
            raise BuildError(f"line {i + 1}: its second line has more than a food and a note")
        refs.add(more["referenceId"])
        out.append(copy.deepcopy(more))
    if len(out) != len(new) + len(second):
        raise BuildError(f"line count changed ({len(new)} to {len(out)})")
    return out


def link_second_lines(steps: list[dict], decisions: list[Decision]) -> list[dict]:
    """The steps, where each link to a line that became two is followed by a link to the second one. Counts them in ``Decision.steps``."""
    steps = copy.deepcopy(steps)
    for d in decisions:
        if d.status != ACCEPTED or not d.second or not d.line.get("referenceId"):
            continue
        for step in steps:
            links = step.get("ingredientReferences") or []
            at = next((n for n, x in enumerate(links) if x.get("referenceId") == d.line["referenceId"]), None)
            if at is not None:
                step["ingredientReferences"] = [*links[:at + 1], {"referenceId": d.second["referenceId"]}, *links[at + 1:]]
                d.steps += 1
    return steps


def needs_review(decisions: list[Decision]) -> bool:
    return any(d.status == REJECTED or (d.status == ACCEPTED and d.review) for d in decisions)
