"""Which ingredients a step uses: Mealie shows linked ingredients under the step, and they scale with the servings.

The AI proposes (``uses`` in its answer), plain code decides. A step that shows a wrong ingredient is worse than one that
shows none. So the words are read the other way round: a link is only made when every word around the name is one that is
known to be harmless, and one unknown word, number or amount is enough for no link. Nothing is said about it. In short:

- the AI and the words agree: the new step names the ingredient, and so does the original step it comes from
  ("the mixture" names nothing);
- the name can only mean that one line: with two lines of butter there is no link, and "peanut butter" is not butter;
- the whole amount goes in: "add the sugar" or "add 1 cup sugar" when that is the line's amount, not "enough of the sugar";
- nothing in the step can be about a part of it: "save a handful for the top";
- no other step names it, except to do something with it afterwards ("remove the chicken"): Mealie would show the full
  amount under one of two steps that each use some;
- no step uses something that it does not name in a way we know: "the dry ingredients", "top with more", "garnish with the herbs";
- the line has no note that splits it: "plus more for dusting";
- no step has a link to it already. Links that are there are never touched.

Only for lines with a food: while a line is still text, nobody knows for certain what it is.
"""

from __future__ import annotations

import re

from . import cleanup_checks as checks
from .easy_words import _VERBS


def _words(text: str) -> frozenset[str]:
    return frozenset(text.split())


# What puts all of it in, when nothing else is said. "Keep", "reserve", "divide" and "wait" are not here.
_ADD = _words("add pour sprinkle drizzle scatter tip spoon top dust put place")
_USE = _ADD | _words("""mix stir combine whisk beat blend fold toss sift rub dissolve heat warm melt fry cook boil simmer saute sauté
    roast bake brown sear grill steam poach braise toast season whip knead crack squeeze spread layer arrange coat brush grease
    dredge marinate mash crush chop cut dice slice mince scramble stir-fry peel grate shred cube wash rinse drain soak soften process pulse blitz""")
_LATER = _words("remove flip turn return carve")  # it is in already
_HOLD = _words("save saving keep keeping reserve reserving hold holding leave leaving set setting retain use using")
_BACK = _words("aside later back")  # "put a knob aside"
# How it is: before the name, or how it goes in.
_HOW = _words("""melted softened soft warm warmed cold hot cool cooled chilled thawed beaten whisked chopped diced sliced minced
    grated shredded crushed mashed peeled drained rinsed washed toasted cooked cubed halved quartered sifted large medium small fresh
    whole ripe finely roughly coarsely thinly lightly freshly slowly gradually gently carefully quickly evenly thoroughly constantly
    well just also then together""")
_THINGS = _words("""bowl pan pot saucepan frypan skillet casserole dish tin tray sheet jug mixer blender processor oven heat bottom top
    surface dough mixture batter sauce soup stew meat pasta water wok griddle vegetables""")
_AROUND = _HOW | _THINGS | _words("""the your all it them in into to with and over on onto through at for from low high while until is
    are stirring whisking mixing beating folding cool stand simmer covered pieces chunks strips bite-size bite-sized""") | {",", "&", "@", "§", "§#", ".", "!", "?", ";"}
_IN = _words("combined incorporated dissolved melted blended mixed absorbed")
# "Add milk until smooth" can leave some of it: after "add" and "stir in" only the words above.
_DONE = _IN | _words("""soft softened golden brown browned smooth fluffy creamy pale light fragrant translucent tender crisp thick stiff
    frothy firm warm hot done al dente wilted""")
_TOPS = _words("garnish sprinkle dust scatter drizzle sweeten decorate shower dot top brush")
_VERBS_ALL = "|".join(sorted(_USE | _LATER | _TOPS | frozenset(_VERBS), key=lambda v: (-len(v), v)))
_CLAUSE = re.compile(rf"\s*(?:[,;:–]|\band\b|\bthen\b|\bbut\b)\s+(?=(?:(?:and|then|but)\s+)*(?:\w+ly\s+)?(?:{_VERBS_ALL})\b)")
_VERB = re.compile(rf"(?:^|(?<=[,;:–)]\s)|(?<=\band\s)|(?<=\bthen\s)|(?<=\bbut\s)|(?<=ly\s)|(?<=\bbowl\s)|(?<=\bpan\s)|(?<=\bpot\s))({_VERBS_ALL})\b")
# "Cream the butter", but not "add the milk, cream and salt".
_TO_CREAM = re.compile(r"(^|[,;:]\s+|\b(?:and|then)\s+)cream(?=\s+(?:together|the|in|your|softened|butter|sugar|margarine|shortening)\b)")

_NUMBER = rf"{checks._MIXED}(?:\s*(?:-|–|—|to|or)\s*{checks._MIXED})?"
_HOWS = rf"(?:(?:{'|'.join(sorted(_HOW))})\s+)*"
_BRACKET = rf"(?:\(\s*{_NUMBER}\s*(?:{checks._UNIT_WORDS})\s*\)\s*)?"
_AMOUNT = rf"(?<![\w.,/])({_NUMBER}|an?)\b\s*-?\s*(?:({checks._UNIT_WORDS})\b)?\s*{_BRACKET}(?:of\s+)?"
_OWN_AMOUNT = re.compile(rf"{_AMOUNT}(?:(?:the|your)\s+)?{_HOWS}$")
_OTHER_AMOUNT = re.compile(rf"{_AMOUNT}{_HOWS}§")
_OWN_THE = re.compile(rf"\b(?:the|your|all)\s+{_HOWS}$")
_A_THING = re.compile(rf"\b(?:an?|another)\s+(?:(?:mixing|baking|serving|separate|second|clean|deep|heavy|non-stick|nonstick|wide)\s+)*(?={_HOWS}(?:{'|'.join(sorted(_THINGS))})\b)")
_SPANS = [re.compile(x) for x in (  # numbers that say nothing about an ingredient: "@"
    rf"\b(?:one|{_NUMBER}\s*(?:{checks._UNIT_WORDS}))\s+at\s+a\s+time\b|\bone\s+by\s+one\b",
    rf"\b(?:{_NUMBER}|an?|another|(?:a\s+)?few|(?:a\s+)?couple(?:\s+of)?|several)\s*(?:more\s+)?-?(?:seconds?|secs?|minutes?|mins?|hours?|hrs?|days?)\b",
    rf"\b{_NUMBER}\s*(?:°\s*[fc]?|degrees?(?:\s+[fc]\b)?)|\b\d{{2,3}}\s*[fc]\b", rf"\b{_NUMBER}\s*-?\s*(?:inch(?:es)?|cm)\b", r"\b\d+\s*x\s*\d+\b")]
_AT_A_SPAN = re.compile(r"\b(?:about|around|another|at\s+least|up\s+to)\s+(?=@)|(?<=@)\s+(?:more|longer)\b")
_INTO_PIECES = re.compile(rf"\binto\s+{_NUMBER}\s+(?:equal\s+|even\s+)?\w+")
# In the rest of the step, and in a note: an amount of something that is not named.
_SOME = (r"\w*spoons?|\w+fuls?|half|halves|thirds?|quarters?|some|the\s+rest|remaining|remainder|reserved?|bit|few|most|parts?|"
         r"portions?|more|extra|additional|little|enough|much|several|couple|excess|left|leftovers?|knobs?|scoops?|need|stop|all\s+of\s+it|it\s+all|everything")
_AN_AMOUNT = re.compile(rf"\d|\b(?:{checks._NUMWORD}|{_SOME}|cups?|tbsp|tsp|ounces?|pounds?|grams?|pinch|dash|ladles?)\b")
_MIXTURE = _words("mixture mix batter dough sauce paste blend marinade dressing filling topping glaze syrup crumbs crumb")
_SOME_OTHER = re.compile(rf"\b(?:an?\s+)?(?:{_SOME})\s+(?:of\s+)?(?:the\s+)?{_HOWS}§")
_SPLIT_LINE = re.compile(rf"\b(?:for|divided|separated|plus|use|{_SOME})\b")
# In another step: some of an ingredient that is not named there. "Sprinkle some on top", "top with another handful",
# "scatter the rest of it over"; not "some foil", "cut it in half" or "let it cool a little".
_UNNAMED = re.compile(
    rf"(?:(?<![\w-])(?:some|(?<!\bin )(?<!\bby )half|(?<!\bonce )more|extra|(?<!\bcool a )(?<!\bdown a )(?<!\bthicken a )(?<!\bsoften a )(?:little|bit)|few|another|"
    rf"(?<!\bdrop )(?<!\bheaped )(?<!\brounded )\w+fuls?|knobs?|scoops?|pinch|dash|thirds?|quarters?|most|plenty|enough|several|couple|additional|excess|leftovers?|remainder|remaining|reserved|(?:the\s+)?rest|"
    rf"what(?:ever)?(?:'s|\s+is)\s+left|(?<!\bin )(?<!\binto )(?:two|three|four|five|six))|(?<![\w.,/]){_NUMBER}\s*(?:{checks._UNIT_WORDS})\b)"
    r"(?:\s+(?:more|extra|half|spoons?|\w+fuls?|cups?|pieces?|knobs?|scoops?|left))*(?:\s+over(?=\s+(?:on|over|to|for)\b))?(?:\s+(?:of\s+)?(?:it|them|that|this))?\s*"
    r"(?:[.,;:!)]|$|(?:and|then|to|into|in|on|onto|over|for|with|until|aside|back|at|if|before|when|while|as|under|around|between|inside|through|across|"
    r"here|now|later|again|first|off|out|is|are|goes?)\b)")
_THE_REST = re.compile(r"\bingredients?\b|\b(?:everything|all)\s+else\b|\ball\s+the\s+others?\b"  # which ones? "the dry ingredients" can have some of the sugar
                       r"|\bother\s+(?:half|portion)\b|\byou\s+have\s+left\b|\bwhat\s+remains\b|\bthe\s+last\s+of\b|\brepeat(?:ed|ing)?\b(?![^.;!?]*\b(?:batter|dough|mixture|side)\b)|\bsame\s+(?:again|way|as|amount)\b|\bdo\s+the\s+same\b|\bas\s+(?:above|before)\b|\blikewise\b"
                       r"|(?:@|\b(?:second|third|another|next|last|final))\s+(?:layer|batch)\b|\blayering\b|\balternat\w+")
_MIX = "|".join(sorted(_MIXTURE))
_WET_INTO_DRY = re.compile(r"\b(?:add|pour|fold|stir|mix|whisk|tip)\b[^.;]*\b(?:wet|dry)\b[^.;]*\b(?:into|to|with|and)\b[^.;]*\b(?:wet|dry)\b(?:\s+(?:ingredients?|ones?))?")
# "Press a few chips on top": a food by a word that we do not know. Not "some foil", "another bowl".
_FEW_THINGS = re.compile(rf"\b(?:a\s+few|a\s+couple\s+of|some|extra|more|another|(?:a|the)\s+(?:last|final))\s+(?:of\s+)?(?:the\s+|your\s+)?{_HOWS}"
                         rf"(?!(?:{'|'.join(sorted(_THINGS | _HOW | _MIXTURE))}|{checks._UNIT_WORDS}|foil|paper|parchment|ice|times?|holes|slits|cuts|batches|side|towels?|space|room|heat|steam|"
                         r"than|or|if|and|then|to|into|in|on|onto|over|for|with|until|of|the|at|as|when|while|before)\b)[^\W\d_]")
_TOPPING = re.compile(r"(?<!\bthe )(?<!\ba )(?<!\bof )(?<!\bon )(?<!\bfrom )\b(garnish\w*|sprinkl\w+|dust(?:ed|ing)?|scatter\w*|drizzl\w+|sweeten\w*|decorat\w+|shower|dot|top(?:ped)?|"
                      r"brush(?:ed|ing)?|finish\w*(?:\s+off)?(?=\s+with\b))(?![\w'-])(?!\s+(?:of|rack|shelf|side|down|up)\b)")
_WITH_A_MIXTURE = re.compile(rf"\s+(?:[\w§'-]+\s+){{0,4}}?with\s+(?:[\w§'-]+\s+){{0,3}}?(?:{_MIX})\b")
_THE_MIXTURE = re.compile(rf"\s+(?:the\s+|your\s+)?(?:[\w§'-]+\s+){{0,2}}?(?:{_MIX})\b")
_PUT_IN = re.compile(r"\b(?:add|throw|pour|(?:stir|fold|mix|toss|beat|whisk|blend|tip|work|swirl)\s+(?:in|through))\b(?!-)(.*?)"
                     r"(?=[.,;:!()]|$|\b(?:in|to|into|on|onto|over|with|until|and|then|for|at|while|when|if|as|from|by|so)\b)")
_KNOWN = _THINGS | _MIXTURE | _words("it them all back water ice cubes veg veggies lid through together well again @")
_GROUPS = re.compile(r"\b(?:add|stir|top|garnish|scatter|sprinkle|finish|fold|drizzle|toss|mix|pour)\b[^.;]*\b(?:herbs|spices|seasonings|aromatics|garnishes|toppings|greens|cheeses|nuts)\b")
_EVERYTHING = re.compile(r"\beverything\b|\ball\s+of\s+it\b|\bit\s+all\b")
_SEASON = re.compile(r"\b(?:season\w*|to\s+taste)\b")  # with salt and pepper, also when it does not say so
_LINE_AMOUNT = re.compile(rf"^\W*{_NUMBER}\s*-?\s*(?:(?:heaped|heaping|level|scant|rounded|generous)\s+)?(?:{checks._UNIT_WORDS})\b")
_UNIT_DOT = re.compile(rf"\b({checks._UNIT_WORDS})\.(?=\s)", re.I)
# Words that say little: "flour" can only be the all-purpose flour when there is no other flour.
_KIND = _words("""unsalted salted all-purpose plain granulated white brown light dark caster kosher sea table olive vegetable extra
    virgin extra-virgin large medium small fresh ground black heavy whole red yellow green ripe boneless skinless frozen""")
# Two words for one food: a step can say the other one.
_ALSO = [_words(x.replace(" ", "_").replace("|", " ")) for x in (
    "green onion|scallion|spring onion", "powdered sugar|icing sugar|confectioners' sugar", "parmesan|parmesan cheese|parmigiano|parmigiano-reggiano|parm",
    "chickpea|garbanzo bean|garbanzo", "yogurt|yoghurt", "chocolate chip|choc chip", "cilantro|fresh coriander|coriander leaf", "eggplant|aubergine",
    "zucchini|courgette", "arugula|rocket", "cornstarch|cornflour|corn starch", "baking soda|bicarbonate of soda|bicarb", "shrimp|prawn", "heavy cream|double cream|whipping cream")]
_PIECE = _words("clove cloves breast breasts thigh thighs fillet fillets")  # "garlic clove" is the garlic


def _plain(text: str) -> str:
    text = re.sub(r"(?<=\d)\s*T\b", " tbsp", checks._clean(text))  # before the capital is gone: "t" is a teaspoon
    return re.sub(checks._A_UNIT + ")", "1 ", " ".join(text.replace("’", "'").lower().split()))


def _sentences(text: str) -> list[str]:
    text = _UNIT_DOT.sub(r"\1", checks._clean(text))
    return [_plain(s) for s in re.split(r"(?<=[.!?;])\s+|\n+", text) if s.strip()]


def _no_spans(text: str) -> str:
    """Without "5 minutes more", "2 more minutes"."""
    for span in _SPANS:
        text = span.sub("@", text)
    return _AT_A_SPAN.sub("", text)


def _names(line: dict) -> tuple[set[str], set[str]]:
    """How a step can name this line: by its full name, or by a shorter one ("flour")."""
    food = line.get("food") or {}
    full = {n for key in ("name", "pluralName") if re.fullmatch(r"[^\W\d_][^\d_,()/;:.]*", n := _plain(food.get(key) or ""))}
    short = set()
    for name in full:
        words = name.split()
        while len(words) > 1 and words[0] in _KIND:
            words = words[1:]
        if len(words) > 1 and words[-1] in _PIECE or words == ["vanilla", "extract"]:
            words = words[:-1]
        short.add(" ".join(words))
        for same in _ALSO:
            if same & {n.replace(" ", "_") for n in (name, name.removesuffix("s"))}:
                short |= {n.replace("_", " ") for n in same}
    return full, short - full


def _find_names(names: set[str]) -> re.Pattern | None:
    """The names as whole words, one or more of them: "egg", "eggs"; not "eggplant", "egg-free"."""
    every = names | {n[:-1] for n in names if n.endswith("s") and len(n) > 3} | {n[:-1] + "ies" for n in names if n.endswith("y")}
    if not every:
        return None
    every = "|".join(re.escape(n) for n in sorted(every, key=lambda n: (-len(n), n)))
    return re.compile(rf"(?<![\w'-])(?:{every})(?:e?s)?(?![\w'-])")


def _same(name: str, others: set[str]) -> bool:
    return any(_find_names({name}).fullmatch(o) or _find_names({o}).fullmatch(name) for o in others)


def _line_text(line: dict) -> str:
    food = line.get("food") or {}
    return _plain(" ".join(x or "" for x in (food.get("name"), food.get("pluralName"), *(line.get(k) for k in ("note", "originalText", "display")))))


def _in_parts(line: dict) -> bool:
    """"plus more for dusting", "use 1/2 in the batter". A size in brackets is the whole line again: "(240 ml)"."""
    food = line.get("food") or {}
    names = [_plain(food.get(key) or "") for key in ("name", "pluralName")]
    if any(re.search(r"\b(?:for|divided|separated|plus|more|use)\b", n) for n in names):
        return True
    for key in ("display", "originalText"):  # without "2 tablespoons" at the start, and without the name: "extra-virgin olive oil"
        text = _LINE_AMOUNT.sub("", _plain(line.get(key) or ""))
        for n in sorted(filter(None, names), key=len, reverse=True):
            text = text.replace(n, "§")
        if _SPLIT_LINE.search(re.sub(r"\bextra[ -]virgin\b", "", text)):
            return True
    note = re.sub(rf"\(\s*{_NUMBER}\s*(?:{checks._UNIT_WORDS})\s*\)", "", _plain(line.get("note") or ""))
    for span in _SPANS:
        note = span.sub("", note)
    return bool(_AN_AMOUNT.search(note) or _SPLIT_LINE.search(note))


def _in_a_mixture(after: str) -> bool:
    """"the butter and sugar mixture": that is what was made of it."""
    last = ""
    for word in re.findall(r"[\w§'-]+|[^\s\w]", after):
        if word in _MIXTURE:
            return last not in ("and", "then", "&", ",", "/")  # "add the sugar and mix"
        last = word
        if word not in ("and", "or", ",", "/", "&") and (word in checks.FILLER or not (word[0].isalpha() or word[0] == "§")):
            return False
    return False


def _harmless(text: str, more: frozenset[str] = frozenset()) -> bool:
    return all(word in _AROUND or word in more for word in re.findall(r"§#?|@|[^\W§]+(?:['-]\w+)*|[^\s\w]", text))


def _is_all(value: str, unit: str | None, line: dict) -> bool:
    quantity, own = line.get("quantity"), line.get("unit") or {}
    units = {checks._unit(u) for key in ("name", "pluralName", "abbreviation") if (u := own.get(key))}
    values = (1,) if value in ("a", "an") else checks._range_key(value)
    return bool(quantity and len(values) == 1 and values[0] is not None and abs(float(values[0]) - float(quantity)) < 0.01
                and (checks._unit(unit) in units if unit else not units))


def _all_goes_in(verb: str, before: str, after: str, line: dict) -> bool:
    """One clause: "add | the melted | BUTTER | to the pan"."""
    if re.search(r"§\s*$", before) or re.match(r"\s*§", after):
        return False  # peanuts and butter in the list, and the step says "peanut butter"
    if (word := re.match(r"\s+(\w+)", after)) and word.group(1) in _THINGS:
        return False  # "the pasta water", "the chicken soup"
    before, after = (_A_THING.sub("the ", _OTHER_AMOUNT.sub("§#", x)) for x in (before, after))
    own = _OWN_AMOUNT.search(before)
    if own and (not _is_all(own.group(1), own.group(2), line) or not own.group(2) and re.search(r"\bof\b", own.group(0))):
        return False  # "2 of the eggs" also when there are 2
    if not own and "§#" in before and not _OWN_THE.search(before):
        return False  # "2 tablespoons butter and sugar"
    adding = verb in _ADD or re.match(r"\s+in\b", before)
    words, _, until = after.partition(" until ")
    return _harmless(before[:own.start()] if own else before) and _harmless(words) and _harmless(until, _IN if adding else _DONE)


def _about_a_part(rest: str) -> bool:
    """Can anything else in the step be about some of it? "Keep a few spoons back for the top"."""
    rest = re.sub(r"\bladle\s+(?=into\b)", "pour ", rest)
    rest = _INTO_PIECES.sub("@", _SOME_OTHER.sub("§", _OTHER_AMOUNT.sub("§", rest)))
    return bool(_AN_AMOUNT.search(rest)) or any(
        set(re.findall(r"\w+", clause)) & (_HOLD | _BACK) and not _harmless(clause, _HOLD | _BACK | _DONE | _USE | _LATER | {"rest", "a"}) for clause in _CLAUSE.split(rest))


def _uses_unnamed(text: str, every: re.Pattern | None) -> bool:
    """Does this step use something that it does not name in a way we know? It can be some of any ingredient: "sprinkle some
    on top", "press a few chips in", "garnish with the herbs". Turned round like the rest: what is not known counts."""
    for sentence in _sentences(text):
        sentence = _no_spans(_TO_CREAM.sub(r"\1beat", sentence))
        sentence = _WET_INTO_DRY.sub("", every.sub("§", sentence) if every else sentence)
        if any(x.search(sentence) for x in (_THE_REST, _UNNAMED, _FEW_THINGS, _GROUPS)):
            return True
        for clause in _CLAUSE.split(sentence):
            for m in _TOPPING.finditer(clause):
                after = clause[m.end():]
                if "§" not in after and not _WITH_A_MIXTURE.match(after) and not (m.group(1)[:4] in ("spri", "scat", "driz") and _THE_MIXTURE.match(after)):
                    return True
            for m in _PUT_IN.finditer(clause):
                what = re.findall(r"[\w§@'-]+", m.group(1))
                if what and "§" not in clause[m.start():] and what[-1] not in _KNOWN and not set(what) <= _AROUND:
                    return True
    return False


def _said(text: str, name: re.Pattern, others: re.Pattern, line: dict) -> set[str]:
    """What the places in a step that name this line say: "all" of it goes in, it is in already ("later"), or "no":
    anything else."""
    food = line.get("food") or {}
    several = not line.get("unit") and line.get("quantity") not in (None, 0, 1) and food.get("pluralName")
    one = _plain(food.get("name") or "") if several and several != food.get("name") else None  # "beat the egg", and there are 3
    sentences = []
    for sentence in _sentences(text):
        sentence = _TO_CREAM.sub(r"\1beat", sentence)
        sentence = _no_spans(sentence)
        # longest first, so that "brown sugar" is not read as "sugar" when both are there
        sentence = others.sub(lambda m: m.group(0) if name.fullmatch(m.group(0)) else "§", sentence)
        sentences.append(name.sub(lambda m: "one ¤" if m.group(0) == one else "¤", sentence))
    out: list[str] = []
    for n, sentence in enumerate(sentences):
        for m in re.finditer("¤", sentence):
            before, after = sentence[:m.start()], sentence[m.end():]
            if _in_a_mixture(after):
                continue
            if not (verbs := list(_VERB.finditer(before))):
                out.append("no")  # also "butter the pan": some of it goes there
                continue
            verb, end = verbs[-1], _CLAUSE.search(after)
            inside, rest = after[:end.start()] if end else after, after[end.start():] if end else ""
            rest = " . ".join([*sentences[:n], before[:verb.start()], rest, *sentences[n + 1:]]).replace("¤", "§")
            if verb.group(1) == "grate" and re.search(r"\b(?:lemon|lime|orange)\b", _plain(food.get("name") or "")):
                out.append("no")  # that is the zest
            elif verb.group(1) in _LATER:
                out.append("later")
            elif (verb.group(1) in _USE and not checks._NOT_RE.search(before) and not re.search(r"\b(?:if|unless|optional\w*)\b", before)
                  and _all_goes_in(verb.group(1), before[verb.end():].replace("¤", "§"), inside.replace("¤", "§"), line) and not _about_a_part(rest)
                  and not _uses_unnamed(rest, None)):
                out.append("all")
            else:
                out.append("no")
            if "no" in out or out.count("all") > 1:  # sugar twice in one step: some of it each time
                return {"no"}
    return set(out)


def find(original_steps: list[dict], ingredients: list[dict], new: list[dict], lines: list[str | None]) -> list[list[str]]:
    """The links to add, for each step in ``new`` (the AI's answer, after the checks): reference ids, in the order of
    the ingredient list. ``lines``: the reference ids in the order in which the AI saw the ingredients."""
    old_texts, texts = ([s.get("text") or "" for s in steps] for steps in (original_steps, new))
    given: dict[str, set[int]] = {}
    for n, s in enumerate(new):
        uses = s.get("uses")
        for k in uses if isinstance(uses, list) else []:
            if type(k) is int and 1 <= k <= len(lines) and lines[k - 1]:
                given.setdefault(lines[k - 1], set()).add(n)
    refs = [i.get("referenceId") for i in ingredients]
    linked = {r.get("referenceId") for s in original_steps for r in s.get("ingredientReferences") or []}
    names = [_names(i) for i in ingredients]
    out: list[list[str]] = [[] for _ in new]
    old_plain, plain = ([_no_spans(_plain(t)) for t in part] for part in (old_texts, texts))
    every = _find_names({n for both in names for n in both[0] | both[1]})
    if any(_uses_unnamed(t, every) for t in old_texts + texts):  # "add the rest": of what?
        return out
    for at, (line, ref) in enumerate(zip(ingredients, refs)):
        if ref not in given or ref in linked or refs.count(ref) != 1 or _in_parts(line):
            continue
        others = [(names[k], i) for k, i in enumerate(ingredients) if k != at]
        name = _find_names({n for n in names[at][0] | names[at][1]
                            if not _could_be_another(n, others, old_texts if n in names[at][0] else [])})
        if not name:
            continue
        longer = _find_names(names[at][0] | names[at][1] | {n for both, _ in others for n in both[0] | both[1]})
        was, now = ([_said(t, name, longer, line) for t in part] for part in (old_texts, texts))
        said = [n for n in sorted(given[ref]) if now[n]]  # not a step that only has "the butter mixture"
        if len(said) != 1:
            continue
        [step] = said
        sources = checks._sources(new[step], len(old_texts))
        # "Mix everything", and sugar on top later: was some of it in there?
        if any(_EVERYTHING.search(t) for t in plain[:step] + old_plain[:min(sources, default=0)]):
            continue
        if re.search(r"\b(?:salt|pepper|seasoning)\b", _line_text(line)) and any(
                _SEASON.search(t) for part, own in ((plain, [step]), (old_plain, sources)) for k, t in enumerate(part) if k not in own):
            continue
        here, there = now[step], set().union(*(was[k] for k in sources))
        elsewhere = set().union(*now[:step], *(x - {"later"} for x in now[step + 1:]),
                                *(x - {"later"} for k, x in enumerate(was) if k not in sources))
        if here == {"all"} and "all" in there and "no" not in here | there and not elsewhere:
            out[step].append(ref)
    return out


def _could_be_another(name: str, others: list[tuple[tuple[set[str], set[str]], dict]], texts: list[str]) -> bool:
    for (full, short), line in others:
        if _same(name, full):
            return True
        ends_so = any(m.end() == len(n) for n in full for m in _find_names({name}).finditer(n))
        if (_same(name, short) or ends_so) and not any(_find_names(full).search(_plain(t)) for t in texts):
            return True  # "sugar", and the powdered sugar is not called that anywhere
        if not full and _find_names({name}).search(_line_text(line)):  # still text, or a name like "1% milk"
            return True
    return False
