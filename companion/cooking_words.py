"""What a cooking word means, for the line above the step of an easy copy that uses it first (``EASY_WORDS``, ``easy_notes.py``).

A fixed list in our own words, no AI. A wrong explanation is worse than none: a word only counts where it is an instruction and its other meanings are
ruled out ("fold the towel", "reduce the heat", "add the whipping cream", "do not simmer"). What is not certain gets no line.

An explanation says nothing about amounts, times, temperatures, or whether something is done or safe to eat. The lines are found again in Mealie to the
letter: when one gets other words here, the copies that have the old one keep it, as if a person wrote it.
"""

from __future__ import annotations

import html
import re

from . import until

MOST = 2  # above one step

# Where an instruction starts: "Dice the onion", "Peel and finely dice the onion", "Once hot, dice". So not "the dice", "with a whisk", "no-knead".
_START = (r"(?:^|[,:(]\s*|\b(?:and|but|then|to|or|now|next|first|also|just|again|start|begin|keep|continue|by|while|before|after|when)\s+)"
          r"(?:(?:gently|lightly|finely|carefully|quickly|slowly|briefly|well|very|thinly|coarsely|roughly|generously|evenly)\s+)*")
_THE = r"(?:(?:the|your|each|both|all|some|any|of|remaining|rest|fresh|cold|cool|chilled|softened|soft|room[- ]temperature|unsalted|salted|heavy|large|small|whole|peeled|\d+)\s+)*"
_ONION = r"(?:\w+ )?(?:onions?|shallots?|leeks?)\b"
_LIQUID = r"(?:\w+ )?(?:sauce|liquids?|wine|stock|broth|glaze|syrup|marinade|vinegar|juices?|gravy)\b"
_FOLDED = (r"(?:whites?|meringue|cream|flour|chips|chocolate|\w*berries|nuts|walnuts|pecans|almonds|cheese|zucchini|carrots?|raisins|cranberries|"
           r"dry ingredients|dry mixture|flour mixture|bananas?|apples?|coconut|oats)\b")
# Things that are folded like paper, or a fold that is a shape
_LIKE_PAPER = (r"\b(?:towels?|napkins?|cloth|foil|paper|parchment|pastry|phyllo|filo|edges?|corners?|sides?|ends?|flaps?|tortillas?|wraps?|wrappers?|crusts?|crepes?|crêpes?|"
               r"pancakes?|omelett?es?|wontons?|dumplings?|gyozas?|bread|pitas?|naan|sheets?|slices?|bacon|ham|half|thirds|quarters|over|under|envelope|letter|triangles?|squares?)\b"
               r"|(?<!into the )(?<!through the )\bdough\b")
_MACHINE = r"\b(?:mixer|machine|processor|blender|hook|speed|electric|attachment|thermomix)\b"
# Kneading is "with your hands", so not in a recipe that has a machine for it, also when that is said in another step
_KNEADS = re.compile(r"\b(?:hook|stand mixer|bread[- ]?(?:maker|machine)|thermomix)\b", re.I)
_POT = r"\b(?:instant pot|pressure|multi-?cooker|air[- ]?fryer|mode|function|setting|button|press|select)\b"

# (word, what it means, how a sentence uses it, what the same sentence must not say, what the sentence says when it explains the word itself)
_WORDS: tuple[tuple[str, str, str, str, str], ...] = (
    ("Al dente", "still a little firm when you bite it", r"\bal dente\b", "", r"\b(?:firm|bite)\b"),
    ("Baste", "spoon or brush liquid over the food while it cooks", _START + r"bast(?:e|ing)\b(?! (?:stitch|brush))", "", r"\b(?:spoon|brush)(?:ing)?\b"),
    ("Blanch", "put in boiling water for a short time", _START + r"blanch(?:ing)?\b(?=\s+\w)", r"\b(?:oil|fr(?:y|ies|yer)|steam\w*|microwave)\b", r"\bboiling\b"),
    ("Braise", "cook slowly in a little liquid", _START + r"brais(?:e|ing)\b(?!\s+(?:liquid|pan|pot|sauce|dish|beef|steak|meat|greens))", _POT, ""),
    ("Broil", "cook under the top heat of the oven", _START + r"broil(?:ing)?\b(?=\s+(?!setting|mode|pan|and\b|or\b|if\b)\w)", rf"\b(?:set|turn|switch|heat|preheat)\b.*\bto broil\b|\bgrill\b|{_POT}", r"\bunder the\b"),
    ("Butterfly", "cut almost through and open flat like a book", _START + rf"butterfly\s+{_THE}(?:\w+ )?(?:breasts?|loins?|tenderloins?|shrimps?|prawns?|steaks?|fillets?)\b", "", r"\b(?:book|open)\b"),
    ("Caramelize", "cook slowly until soft and brown", _START + rf"carameli[sz](?:e|ing)\s+{_THE}{_ONION}", rf"\bsugar\b|{_POT}", r"\bbrown(?:ed)?\b"),
    ("Cream", "beat until soft and smooth", _START + rf"cream(?:ing)?\s+(?:together\s+)?{_THE}(?:butter|margarine|shortening|cream cheese)\b", "", r"\b(?:smooth|fluffy)\b"),
    ("Crimp", "press or pinch along the edge", _START + rf"crimp(?:ing)?\s+{_THE}(?:\w+ )?(?:edges?|crusts?|rims?|borders?)\b", r"\bfoil\b", r"\b(?:press|pinch|fork)\w*\b"),
    ("Cut in", "work the fat into the flour in small bits", _START + rf"cut(?:ting)?\s+(?:in\s+{_THE}(?:butter|shortening|lard|margarine)\b|(?:in\s+)?{_THE}(?:butter|shortening|lard|margarine)\s+into\s+the\s+(?:flour|dry)\b)", "", r"\b(?:rub|crumb\w*)\b"),
    ("Deglaze", "add liquid and scrape loose the brown bits", _START + r"deglaz(?:e|ing)\b", "", r"\bscrap(?:e|ing)\b"),
    ("Devein", "take out the dark line along the back", _START + r"devein\b", "", r"\b(?:vein|line)\b"),
    ("Dice", "cut into small cubes", _START + rf"dic(?:e|ing)\s+(?!(?:is|are|on|in|with|from|to|for)\b){_THE}\w", r"\b(?:roll|dice into|dice and)\b", r"\b(?:cubes?|pieces|inch|cm)\b"),
    ("Dredge", "turn in a dry mix until covered all over", _START + r"dredg(?:e|ing)\b(?=.*\b(?:flour|cornstarch|crumbs|breadcrumbs|panko)\b)", "", r"\bcoat(?:ed|ing)?\b"),
    ("Drizzle", "pour in a thin stream", _START + r"drizzl(?:e|ing)\b(?=\s+(?!of\b)\w)", "", r"\bstream\b"),
    ("Fold in", "mix in gently from the bottom up", _START + rf"fold(?:ing)?\s+(?:(?:gently\s+)?in\s+{_THE}(?:\w+ )?{_FOLDED}|{_THE}(?:\w+ )?{_FOLDED}.*\b(?:into|through)\s+the\b)"
     rf"|\b(?:until|once|when|after)\s+{_THE}(?:\w+ )?{_FOLDED}\s+(?:is|are)\s+(?:just\s+)?folded in\b", _LIKE_PAPER, r"\bbottom\b"),
    ("Hull", "take out the green top", _START + rf"hull(?:ing)?\s+(?:and \w+ )?{_THE}strawberries\b", "", r"\b(?:green|tops?|stems?)\b"),
    ("Julienne", "cut into thin sticks", _START + rf"julienn(?:e|ing)\s+(?!peeler|blade|strips|cut|slicer){_THE}\w", "", r"\b(?:sticks|strips)\b"),
    ("Knead", "press, fold and push with your hands", _START + r"knead(?:ing)?\b", rf"{_MACHINE}|\b(?:butter|kale|meat|bag|pouch)\b", r"\b(?:push|press|fold)\w*\b"),
    ("Macerate", "leave fruit to soak, often with sugar", _START + r"macerat(?:e|ing)\b", "", r"\bsoak\b"),
    ("Marinate", "leave in a seasoned mix or liquid", _START + r"marinat(?:e|ing)\b", "", ""),
    ("Mince", "chop into very small pieces", _START + rf"minc(?:e|ing)\s+(?:the|your|fresh|\d+|garlic|shallots?|onions?|ginger|parsley|herbs)\b(?!\s*(?:minutes?|mins?|g|kg|lb|hours?)\b)", r"\b(?:beef|pork|lamb|turkey|chicken|meat|mince in|mincer)\b", r"\b(?:pieces|tiny)\b"),
    ("Parboil", "boil only part of the way", _START + r"par-?boil(?:ing)?\b", "", r"\b(?:partly|partially)\b"),
    ("Poach", "cook gently in hot liquid", _START + r"poach(?:ing)?\b(?!\s+(?:liquid|pan|water))", _POT + r"|\bmicrowave\b", ""),
    ("Proof", "leave the dough alone so it can rise", _START + rf"proof(?:ing)?\s+{_THE}(?:\w+ )?(?:dough|loaf|loaves|rolls|buns|bread)\b|\blet\s+(?:the|your)\s+(?:dough|loaf|loaves|rolls|buns)\s+proof\b", r"\byeast\b", r"\brise\b"),
    ("Punch down", "press the air out of the dough", _START + r"punch(?:ing)?\s+(?:down\s+(?:the\s+)?dough|(?:the\s+)?dough\s+down)\b", "", r"\bair\b"),
    ("Reduce", "let some of the liquid cook away", _START + rf"reduc(?:e|ing)\s+{_THE}{_LIQUID}|\b(?:let|allow)\s+(?:it|the\s+{_LIQUID})\s+(?:to\s+)?reduce\b(?!\s+(?:to|in)\b)"
     rf"|\buntil\s+(?:(?:it|the\s+{_LIQUID})\s+(?:is|has)\s+)?(?:slightly\s+)?reduced\b(?!-|\s+to\s+(?:low|medium|a simmer))", r"\b(?:pressure|next time|too|less|if)\b", r"\bevaporat\w*\b"),
    ("Render", "cook slowly so the fat melts out", _START + rf"render(?:ing)?\s+{_THE}(?:\w+ )?(?:fat|bacon|lard|pancetta)\b|\buntil\s+(?:the|its)\s+fat\s+(?:is|has)\s+rendered\b", "", r"\bmelt(?:s|ed)?\b"),
    ("Roux", "flour cooked in fat, used to thicken", r"\b(?:a|the)\s+(?:\w+\s+)?roux\b", r"\b(?:cornstarch|gluten|store-bought|cubes?|blocks?|curry)\b", r"\bflour\b"),
    ("Sauté", "fry in a little fat, stirring often", _START + r"saut(?:é(?:ing)?|e(?:ing)?)\b(?=\s+(?!pan\b|and\b|or\b|on (?:high|low|normal|more|less)\b)\w)", rf"{_POT}|\bin (?:the |some |a little )?(?:\w+ )?(?:water|broth|stock)\b", ""),
    ("Score", "cut shallow lines in the surface", _START + rf"scor(?:e|ing)\s+{_THE}(?:\w+ )?(?:fat|skin|dough|loaf|loaves|tops?|surface|rind|ham|breasts?|squid)\b", "", r"\b(?:shallow|slash\w*|slits?|cuts?)\b"),
    ("Sear", "brown the outside with high heat", _START + r"sear(?:ing)?\b(?=\s+(?!and\b|or\b)\w)", rf"\b(?:low|medium)\b|{_POT}", r"\bbrown(?:ed)?\b"),
    ("Sift", "put through a fine sieve", _START + r"sift(?:ing)?\b(?=\s+(?!through\b)\w)", "", r"\b(?:sieve|strainer)\b"),
    ("Simmer", "small bubbles, not a full boil", _START + r"simmer(?:\b(?!\s+(?:setting|burner|mode|sauces?\b))|ing\b(?=\s*(?:[,.;)]|$|for|until|over|on|gently|uncovered|covered)))|\b(?:to|at|into)\s+an?\s+(?:\w+\s+)?simmer\b", _POT, r"\bbubbl\w+\b"),
    ("Skim", "take off what floats on top", _START + rf"skim(?:ming)?\s+(?:off\s+)?(?:(?:any|excess|away)\s+)*{_THE}(?:\w+ )?(?:fat|foam|scum|froth|grease|surface)\b", "", r"\bfloat\w*\b"),
    ("Spatchcock", "cut out the backbone and press the bird flat", _START + r"spatchcock(?:ing)?\b(?=\s+\w)", "", r"\bbackbone\b"),
    ("Soft peaks", "the tips bend over when you lift the whisk", r"\bsoft peaks\b", "", r"\b(?:tips?|bend|fold|droop|flop)\b"),
    ("Stiff peaks", "the tips stand up when you lift the whisk", r"\bstiff peaks\b", "", r"\b(?:tips?|stand|upright)\b"),
    ("Sweat", "cook gently without letting it brown", _START + rf"sweat(?:ing)?\s+{_THE}(?:{_ONION}|(?:\w+ )?(?:vegetables|celery|garlic)\b)", r"\bhigh\b", r"\bbrown(?:ing)?\b"),
    ("Whisk", "stir with a wire whisk", _START + r"whisk(?:ing)?\b(?=\s+(?!and\b|or\b|attachment|beaters?\b)\w)", rf"{_MACHINE}|\b(?:fork|spatula)\b", ""),
)
LINES = {word: f"{word}: {means}" for word, means, *_ in _WORDS}
# Not a word: the line above the first step with a time and a sign (``EASY_CHECK``). It goes along with the step just like the others.
CHECK = "Check both"
ALL = {CHECK: "Check both before you go on: the time, and what comes after “until”", **LINES}
_BY_LINE = {line: word for word, line in ALL.items()}
_RULES = [(word, *(re.compile(x, re.I) if x else None for x in rest)) for word, _, *rest in _WORDS]

_SENTENCE = re.compile(r"(?<=[.!?;])\s+|\n+")
_LIST = re.compile(r"(?:take out|you need|you will need|equipment|tools)\b", re.I)  # "Take out: a bowl, a whisk."
# "Do not cover, stir or simmer": all that comes after it in the sentence is left out, up to a "but"
_NOT = re.compile(r"\b(?:not|never|without|avoid\w*|cannot|\w+n't|instead of|rather than|no need|stop|skip)\b(?:(?!\bbut\b).)*", re.I)
_EXPLAINS = re.compile(r"\b(?:that is,|that means|which means|meaning|in other words|i\.e\.)", re.I)


def _used(text: str) -> dict[str, bool]:
    """The words that a step uses, in the order of the step -> does the step explain it itself?"""
    found: list[tuple[int, int, str, bool]] = []
    for k, s in enumerate(_SENTENCE.split(html.unescape(text).replace("’", "'").replace("\u00a0", " "))):
        s = s.strip()
        if _LIST.match(s):
            continue
        said = _NOT.sub(lambda m: "." * len(m[0]), s)
        for word, uses, never, own in _RULES:
            if (m := uses.search(said)) and not (never and never.search(s)):
                found.append((k, m.end(), word, bool(_EXPLAINS.search(s) or own and own.search(s))))
    out: dict[str, bool] = {}
    for _, _, word, own in sorted(found):
        out[word] = out.get(word, False) or own
    return out


def first_uses(steps: list[str], explain: bool = True, check: bool = False) -> list[list[str]]:
    """For each step the words to explain above it (``explain``): those that no earlier step used, at most ``MOST``. One too many comes at its next use.
    ``check``: ``CHECK`` comes before them at the first step that has a time and a sign."""
    out = _first_words(steps) if explain else [[] for _ in steps]
    if check and (n := next((n for n, text in enumerate(steps) if until.has(text)), None)) is not None:
        out[n].insert(0, CHECK)
    return out


def _first_words(steps: list[str]) -> list[list[str]]:
    had: set[str] = {"Knead"} if any(_KNEADS.search(text) for text in steps) else set()
    out = []
    for text in steps:
        used = {word: own for word, own in _used(text).items() if word not in had}
        here = [word for word, own in used.items() if not own][:MOST]
        had |= {*here, *(word for word, own in used.items() if own)}
        out.append(here)
    return out


def words_of(lines: list[str]) -> list[str] | None:
    """The words that these lines explain. None: one of them is not, to the letter, a line of this list."""
    words = [_BY_LINE.get(x, "") for x in lines]
    return words if all(words) and len([w for w in words if w != CHECK]) <= MOST and CHECK not in words[1:] else None
