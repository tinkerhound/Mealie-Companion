"""Which food in Mealie may a longer name in an ingredient line stand for? The rules around the answer of the AI (``ai_foods``).

"dry lavender buds" may be the food lavender, with "dry, buds" in the note. The whole name of the food has to be in the line, at the end
of the name there (only a word for a part of a plant may follow), and no other word may make it another product: coconut milk is not milk.
A wrong link is worse than none, so what these rules do not trust is not even asked. Pure logic: no network.
"""

from __future__ import annotations

import re

from . import same_names
from .catalog import Catalog, normalize, word_variants
from .line_check import IGNORED
from .lines import (_AFTER_FRESHLY, _KEEPS_WHOLE, _LEAVES, _MEATS, ACCEPTED, DETAIL_WORDS, DETAIL_WORDS_BEFORE, NUMBER_WORDS, PART_WORDS, PREP_WORDS,
                    Decision, Pick, Rules, _join_note, decide_line)

MOST = 8  # foods to choose from, for one line
_ODD = re.compile(r"[^\w\s'’.-]|\d")  # "basil/parsley", "2% milk"
_CONNECTS = IGNORED | {"but", "no", "non", "not", "without", "free", "per", "style", "flavored", "flavoured", "flavor", "flavour"}  # cream of tartar
# With one of these in front of the name it is a second food: "neutral oil or melted butter". Not between numbers: "1 or 2 cups".
_SECOND = re.compile(r"\b(?:or|and|plus|substitutes?|instead|alternatively|like)\b|[&+]|[^\d\s]\s*/", re.I)
_NUMBERS = re.compile(r"(?<=\d)\s*(?:or|and|&|\+)\s*(?=\d)", re.I)
_AFTER = PART_WORDS | {"floret", "florets"}
# These words in front change nothing about which food it is.
_HARMLESS = frozenset("pure homemade store bought organic natural raw boneless skinless jumbo big tiny huge good quality best favorite favourite".split())
# With one of these in front it is another product: "brown sugar", "smoked salmon", "baby corn", "ground ginger".
_OTHER = frozenset("""
    red green black white yellow brown blue purple pink golden dark light sweet sour bitter spicy salty salted unsalted smoked roasted pickled cured
    candied fermented preserved canned jarred bottled instant condensed evaporated powdered ground cracked baking cooking corned spring star wild mock
    vegan vegetarian imitation artificial substitute plant low reduced fat nonfat skim skimmed lite whole half heavy double single clotted whipped rolled
    steel puffed popped malted fried baked boiled poached grilled braised steamed marinated seasoned stuffed breaded prepared dehydrated sun air liquid
    self rising raising all purpose virgin baby mini young old aged jerusalem canadian rotisserie deli sea rock bell hot snow snap split passion
    dragon custard horse string runner winter summer
""".split())
# And with these it is another plant or a substitute, or a sweet: "Chinese parsley", "Impossible beef", "tree tomato", "crystallized ginger".
_MISLEADING = frozenset("""
    chinese welsh malabar zealand cuban vietnamese husk tree thorn rose water monk impossible beyond meatless tofurky quorn omni gardein veggie seitan
    tempeh tofu jackfruit date agave tinned crystallized crystallised glace glacé sushi stem
""".split())
_NOT_WITH = {("japanese", "ginger"), ("butternut", "squash"), ("spaghetti", "squash")}
# In what the AI says that it is: then it is not the food itself.
_NOT_ITSELF = frozenset("substitute imitation alternative vegan meatless candied crystallized pickled canned powdered not like similar resembling".split())
# Foods whose name says so little that nearly any other word in front makes them something else: milk, sauce, seeds ...
_KINDS = frozenset("""
    milk butter oil sauce flour sugar vinegar cream cheese pepper soda powder paste juice stock broth seed bread wine water salt noodle bean rice tea
    syrup extract chip cracker cake nut fruit berry leaf root spice seasoning mix dressing jam jelly ice chocolate coffee beer bun roll dough pasta egg meat
    sausage mustard yogurt yoghurt pea corn starch meal fat lard sprout green herb salad soup gravy liqueur bitter steak rib vegetable food concentrate puree
    toast muffin cookie biscuit pie candy cocoa crumb flake grain cereal chestnut spray essence zest peel skin rind bone ball stick cube
""".split())
# Foods that make another food together with the next word: "coconut milk", "lemon thyme", "tomato paste".
_FOODS = frozenset("""
    coconut almond peanut cashew hazelnut walnut pecan pistachio soy soya oat rice corn wheat rye barley potato tomato onion garlic ginger lemon lime orange
    grapefruit apple banana cherry grape plum pear peach apricot mango pineapple strawberry raspberry blueberry cranberry pumpkin chicken beef pork turkey
    lamb veal duck goose fish shrimp crab lobster clam oyster anchovy vegetable mushroom bacon ham sausage egg butter cream milk cheese honey maple vanilla
    chocolate cocoa coffee tea wine beer cider vinegar mustard pepper chili chilli chile chipotle sesame olive sunflower canola avocado celery fennel dill
    mint caraway anise horseradish wasabi truffle curry taco pizza pasta burger hamburger
""".split())


def _in(word: str, words: frozenset[str]) -> bool:
    return bool(word_variants(word) & words)


def _fits(before: list[str], food: list[str], after: list[str], catalog: Catalog) -> bool:
    head = food[-1]
    if head in PART_WORDS or food[0] in _KEEPS_WHOLE:
        return False
    if any(w not in _AFTER and not (head == "garlic" and w in ("clove", "cloves")) for w in after):
        return False
    for n, word in enumerate(before):
        if word == "minced" and food[0] in _MEATS:  # ground meat
            return False
        if (word in DETAIL_WORDS or word in _HARMLESS or head in DETAIL_WORDS_BEFORE.get(word, ())
                or n and before[n - 1] == "freshly" and word in _AFTER_FRESHLY):
            continue
        if (word in PREP_WORDS or word in _OTHER or word in _MISLEADING or any((word, x) in _NOT_WITH for x in word_variants(head)) or word in _KEEPS_WHOLE or word in NUMBER_WORDS or _in(word, _FOODS) or _in(word, _KINDS)
                or _in(head, _KINDS) or catalog.find_food_by_name(word)):
            return False
    return True


def says_same(said: str, food: dict, catalog: Catalog) -> bool:
    """Do the AI's own words for what the ingredient is name this food? "cilantro", for Chinese parsley, is not parsley."""
    return catalog.food_in_text(food, said) and not set(normalize(said).split()) & _NOT_ITSELF


def _first_in(name: str, text: str) -> bool:
    """The name is in the line, it is not the second food there, and no word right after it makes it something else ("Thai basil paste")."""
    text = _NUMBERS.sub(" ", text)
    at = text.casefold().find(name.casefold())
    after = re.match(r"\s+([^\W\d_]+)", text[at + len(name):])
    return at >= 0 and not _SECOND.search(text[:at]) and not (after and (_in(after[1].casefold(), _KINDS) or _in(after[1].casefold(), _FOODS)))


def foods_for(name: str, text: str, catalog: Catalog) -> list[tuple[dict, str]]:
    """The foods in Mealie that ``name`` in the line ``text`` may stand for, each with the words that go to the note. Only those with the
    longest name: with "sea salt" in Mealie, "salt" is not the one."""
    written, words = name.split(), normalize(name).split()
    if (_ODD.search(name) or set(words) & _CONNECTS or set(words) & PART_WORDS and set(words) & _LEAVES  # grape leaves
            or not _first_in(name, text)):
        return []
    known: dict[str, list[tuple[str, dict]]] = {}
    for food in catalog.foods.values():
        for one in catalog.food_names(food):
            known.setdefault(same_names.key(one), []).append((one, food))
    for size in range(len(written) - 1, 0, -1):
        out: dict[str, tuple[dict, str]] = {}
        for at in range(len(written) - size + 1):
            middle, before, after = " ".join(written[at:at + size]), " ".join(written[:at]), " ".join(written[at + size:])
            for one, food in known.get(same_names.key(middle), ()):
                if (normalize(middle) and same_names.why_same(middle, one) and catalog.food_in_text(food, text)
                        and _fits(normalize(before).split(), normalize(middle).split(), normalize(after).split(), catalog)):
                    out.setdefault(food["id"], (food, _join_note(before, after)))
        if out:
            return list(out.values())[:MOST]
    return []


def use(chosen: list[dict], decisions: list[Decision], picks: list[Pick], parsed: list[dict], old_lines: list[dict], catalog: Catalog,
        rules: Rules) -> list[Decision]:
    """The decisions with the foods that the AI chose before (``ai_foods.choose``). One that does not fit the line, or Mealie, any more is not used."""
    by_line = {c["line"]: c for c in chosen}
    out = []
    for d, pick, result in zip(decisions, picks, parsed):
        c = by_line.get(d.index)
        if c and d.unknown_food and (c["text"], c["name"]) == (d.text, d.unknown_food):
            found = next((x for x in foods_for(d.unknown_food, pick.sent, catalog) if (x[0]["id"], x[0]["name"]) == (c["id"], c["food"])), None)
            new = decide_line(pick, old_lines[d.index], result, catalog, rules, known=found) if found else d
            if found and new.status == ACCEPTED:
                new.ai_food = c
                d = new
        out.append(d)
    return out
