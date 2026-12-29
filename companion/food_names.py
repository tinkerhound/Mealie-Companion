"""Is this the name of a food, or a piece of an ingredient line that the parser took for one? Only for foods that Companion would make.

Plain rules. After a wrong "no" the name only stays in the note, a wrong "yes" leaves junk in Mealie's food list. Words that say how something is
prepared are only fine in names of products: "crushed tomatoes" and "hot sauce", but not "crushed cookies".
"""

from __future__ import annotations

import re

from .catalog import FRACTIONS, normalize

MOST_WORDS, MOST_LETTERS = 6, 50
_SIGNS = re.compile(r"[(),;/:*?!=+_<>\[\]{}|]")
_NUMBER = re.compile(r"[\d" + FRACTIONS + "]")
_NUMBER_IN_NAME = re.compile(r"^(?:0{1,2}(?= flour)|1[ -]to[ -]1\b|7[ -]?up\b|v8\b|\d{1,3}(?:\.\d)?%(?= ))", re.I)  # "2% milk"
_COUNTS = frozenset("a an one two three four five six seven eight nine ten eleven twelve half quarter dozen couple few several".split())
_AFTER_COUNT = frozenset("and n half percent fat cream sour pounder pounders spice spices cheese cheeses grain grains bean beans seed seeds pepper".split())  # "half and half", "five spice"
# Never in the name of a food, in any place.
_SENTENCE = frozenset("""
    or is weight well ingredients you your if then until for into about approximately enough preferably depending following such optional divided needed taste garnish
    serving plus more very room temperature removed discarded reserved torn patted tightly loosely roughly coarsely thinly thickly finely freshly
    homemade bought level heaping sifted softened melted beaten whisked drained rinsed thawed trimmed halved quartered julienned
""".split())
_UNITS = frozenset("""
    teaspoon tsp tablespoon tbsp tbs cup ounce oz pound lb gram kilogram kg milliliter millilitre ml liter litre pint quart gallon pinch dash handful
    gill jigger dram drachm peck bushel firkin hogshead noggin teacup teacupful wineglass wineglassful saltspoon dessertspoon
    package pkg packet can tin jar bunch slice splash drizzle knob glug box bag bottle container inch cm
""".split())
_UNIT_NAMES = frozenset({("pound", "cake"), ("cup", "noodle"), ("cup", "noodles"), ("cup", "cakes"), ("cup", "cake"), ("tin", "loaf"), ("box", "cake"),
                         ("pound", "cakes"), ("gram", "flour"), ("bottle", "gourd")})
_LOOSE = frozenset("and or to of in with for as".split())  # a name does not begin or end with one of these
_NOT_ALONE = frozenset("the serve boneless skinless organic".split())
_COLORS = frozenset("red green".split())  # "crushed red" is the start of "crushed red pepper"
_WHOLE = frozenset("curd grain flake pressed brew brewed cut cuts".split())  # "small curd cottage cheese", "cold cuts"
_MEATS = frozenset("meat beef pork lamb veal turkey chicken steak mutton".split())
_CANNED = frozenset("tomato tomatoes".split())
# A word about preparation -> the words that may come after it, next to it or at the end of the name. None: any.
_PRODUCTS: dict[str, frozenset[str] | None] = {
    "dried": None, "dry": None, "frozen": None,
    "fresh": frozenset("cheese pasta mozzarella yeast".split()),
    "extra": frozenset("virgin firm soft silken sharp lean dark light fine wide long creamy crunchy thick old mature hot".split()),
    "hot": frozenset("""
        sauce dog dogs pepper peppers paprika chocolate chili chilli chile chilies chillies italian cocoa mustard honey fudge cherry curry salsa
        giardiniera banana sausage sausages bean madras hungarian green red smoked pickled roll rolls cross
    """.split()),
    "cold": frozenset("smoked foam".split()) | _WHOLE,
    "warm": frozenset(),
    "small": _WHOLE, "medium": _WHOLE | {"egg", "sharp", "firm", "roast", "cheddar"}, "large": _WHOLE | {"flakes"},
    "toasted": frozenset("sesame wheat coconut rice nori onion corn oat muesli".split()),
    "crushed": frozenset("red pineapple ice chili chilli chile chilies chillies aleppo pepper".split()) | _CANNED,
    "diced": frozenset("ham pancetta".split()) | _CANNED, "chopped": frozenset("clams spinach".split()) | _CANNED,
    "peeled": frozenset("shrimp prawns".split()) | _CANNED, "cubed": frozenset("steak".split()),
    "sliced": frozenset("almonds olives bread beets mushrooms cheese ham jalapenos".split()),
    "shredded": frozenset("wheat coconut cheese cheddar mozzarella hash".split()), "grated": frozenset("cheese parmesan coconut".split()),
    "minced": _MEATS, "mashed": frozenset("potato potatoes".split()), "seeded": frozenset("bread rye crackers mustard loaf bun buns".split()),
    "pitted": frozenset("olives dates cherries prunes".split()), "cooked": frozenset("ham shrimp prawns bacon sausage sausages chicken salami".split()),
    "packed": frozenset("tuna tomatoes anchovies sardines artichokes salmon".split()), "ripe": frozenset("plantain plantains".split()),
    "uncooked": frozenset(), "cored": frozenset(),
}


def _unit(word: str) -> bool:
    return word in _UNITS or word.removesuffix("s") in _UNITS or word.removesuffix("es") in _UNITS


def why_not(name: str) -> str:
    """Why no food gets this name; "" if it looks like one."""
    words = normalize(name).split()
    if len("".join(words)) < 2:
        return "it is not a word"
    if _SIGNS.search(name):
        return "it has brackets or other signs in it"
    if _NUMBER.search(_NUMBER_IN_NAME.sub("", name.strip())):
        return "it has an amount in it"
    if all(_unit(w) or w in _COUNTS for w in words) and words != ["half", "half"]:
        return "it is only an amount or a unit"
    if words[0] in _LOOSE or words[-1] in _LOOSE or len(words) == 1 and words[0] in _NOT_ALONE:
        return "it is a piece of a line"
    first = normalize(name.split()[0]).split()
    in_name = len(first) > 1 and not _unit(first[1])  # "half-fat milk", "one-minute rice", but not "two-inch piece"
    if words[0] in _COUNTS and words[1] not in _AFTER_COUNT and not in_name or _unit(words[0]) and tuple(words[:2]) not in _UNIT_NAMES or words[0] in ("clove", "cloves") and words[1:2] in (["garlic"], ["of"]):
        return "it has an amount in it"
    if len(name.split()) > MOST_WORDS or len(name) > MOST_LETTERS:
        return "it is too long"
    if odd := next((w for w in words if w in _SENTENCE), ""):
        return f"“{odd}” is not part of a name"
    for at, word in enumerate(words):
        if word in _PRODUCTS and not (rest := words[at + 1:]) or word in _PRODUCTS and _PRODUCTS[word] is not None and (not {rest[0], rest[-1]} & _PRODUCTS[word] or rest[-1] in _COLORS):
            return f"“{word}” says how it is prepared"
    return ""
