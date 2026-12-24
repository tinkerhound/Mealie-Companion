"""Which ingredients a step uses: Mealie shows linked ingredients under the step, and they scale with the servings.

The AI proposes (``uses`` in its answer), plain code decides. A step that shows a wrong ingredient is worse than one that
shows none, so a link is only made when all of this is true, and dropped without a word when not:

- the AI and the words agree: the new step names the ingredient, and so does the original step it comes from
  ("the mixture" names nothing);
- the name can only mean that one line: with two lines of butter there is no link, and "peanut butter" is not butter;
- the whole amount goes in at once: not "half of the sugar", "the remaining flour", "divided", or an amount that is not the
  line's. Mealie would show the full amount under the step;
- it is the only step the AI gives it to, and the first one that names it;
- it is not "without the sugar" or "do not add the salt yet";
- no step has a link to it already. Links that are there are never touched.

Only for lines with a food: while a line is still text, nobody knows for certain what it is.
"""

from __future__ import annotations

import re

from . import cleanup_checks as checks
from .easy_words import _VERBS


def _words(text: str) -> frozenset[str]:
    return frozenset(text.split())


# What may stand in front of a name. Any other word can make it something else: "peanut butter", "cream cheese".
_BEFORE = (checks.FILLER - _words("up out over")) | frozenset(_VERBS) | _words("""mix heat warm coat all everything plus about also
    slowly gradually gently carefully lightly finely roughly coarsely freshly quickly thinly just now cold hot cool cooled chilled
    thawed melted softened soft beaten whisked chopped diced sliced minced grated shredded crushed mashed peeled drained rinsed
    washed toasted cooked cubed halved quartered large medium small fresh whole ripe prepared""")
# What may come after it. Not "stock", "juice", "powder" and so on.
_AFTER = (checks.FILLER - _words("a an the your this that these those its")) | _words("""together if while when before after first
    through back gradually slowly evenly gently lightly one two pieces slices cubes cloves chunks halves wedges strips cubed
    sliced diced chopped minced melted softened crushed grated""")
_OWN = _words("a an the your this that these those its both each")  # "butter the pan": there it is something to do
# Words that say little: "flour" can only be the all-purpose flour when there is no other flour.
_KIND = _words("""unsalted salted all-purpose plain granulated white brown light dark caster kosher sea table olive vegetable extra
    virgin extra-virgin large medium small fresh ground black heavy whole red yellow green ripe boneless skinless frozen""")
_PIECE = _words("clove cloves breast breasts thigh thighs fillet fillets")  # "garlic clove" is the garlic
_MIXTURE = _words("mixture mix batter dough sauce paste blend marinade dressing filling topping glaze syrup crumbs crumb")
_PART = (r"half|third|quarter|some|remaining|remainder|rest|reserved|leftover|left|little|bit|few|most|part|more|extra|additional|"
         r"another|other|divided|portion|handfuls?|pinch|splash|dash")
_PART_BEFORE = re.compile(rf"\b(?:{_PART})\b")
_PART_AFTER = re.compile(r"\b(?:reserving|leaving|saving|keeping|holding)\b|^[^,]*\b(?:divided|aside|remaining|the rest)\b")
_NOT_USED = re.compile(r"\b(?:except|besides|apart from|other than|but not|all but|omit|skip|leave|set|save|reserve|hold|keep|"
                       r"instead|if you (?:have|use|are using))\b")
_LINE_IN_PARTS = re.compile(r"\bdivided\b|\bseparated\b|\bplus\s+(?:\w+\s+)?(?:more|extra|some)\b")
# Something new starts: "cook the onions a few minutes, then | add the butter".
_NEW_START = re.compile(rf"(?:[,:]|\band\b|\bthen\b)\s+(?=(?:(?:and|then)\s+)*(?:{'|'.join([*_VERBS, 'mix', 'heat', 'melt'])})\b)")
_AMOUNT = rf"({checks._MIXED}(?:\s*(?:-|–|—|to|or)\s*{checks._MIXED})?)\s*-?\s*"
_BETWEEN = "|".join([*sorted(checks.FILLER), *checks.TIME_UNITS, "degrees", *_VERBS])
_AMOUNT_BEFORE = re.compile(rf"(?<![\w.,/]){_AMOUNT}(?:({checks._UNIT_WORDS})\b)?\s*(?:\([^)]*\)\s*)?(?:of\s+)?(?:(?:the|your)\s+)?"
                            rf"(?:(?!(?:{_BETWEEN})\b)[a-z-]+\s+){{0,2}}$")
_AMOUNT_AFTER = re.compile(rf"\s*[(,]?\s*{_AMOUNT}({checks._UNIT_WORDS})\b(?!\s+at\s+a\s+time)")
_UNIT_DOT = re.compile(rf"\b({checks._UNIT_WORDS})\.(?=\s)", re.I)


def _plain(text: str) -> str:
    text = re.sub(r"(?<=\d)\s*T\b", " tbsp", checks._clean(text))  # before the capital is gone: "t" is a teaspoon
    return re.sub(checks._A_UNIT + ")", "1 ", " ".join(text.replace("’", "'").lower().split()))


def _sentences(text: str) -> list[str]:
    text = _UNIT_DOT.sub(r"\1", checks._clean(text))
    return [_plain(s) for s in re.split(r"(?<=[.!?;])\s+|\n+", text) if s.strip()]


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


def _in_a_mixture(after: str) -> bool:
    """"the butter and sugar mixture": that is what was made of it."""
    for word in re.findall(r"[\w§'-]+|[^\s\w]", after):
        if word in _MIXTURE:
            return True
        if word not in ("and", "or", ",", "/", "&") and (word in checks.FILLER or not (word[0].isalpha() or word[0] == "§")):
            return False
    return False


def _same_amount(m: re.Match, line: dict) -> bool:
    quantity, unit = line.get("quantity"), line.get("unit") or {}
    units = {checks._unit(u) for key in ("name", "pluralName", "abbreviation") if (u := unit.get(key))}
    values = checks._range_key(m.group(1))
    return bool(quantity and len(values) == 1 and values[0] is not None and abs(float(values[0]) - float(quantity)) < 0.01
                and (checks._unit(m.group(2)) in units if m.group(2) else not units))


def _said(text: str, name: re.Pattern, others: re.Pattern | None, line: dict) -> set[str]:
    """What the places in a step that name this line say: "all" of it goes in, only a "part", or "no"."""
    out = set()
    for sentence in _sentences(text):
        if others:  # longest first, so that "brown sugar" is not read as "sugar" when both are there
            sentence = others.sub(lambda m: m.group(0) if name.fullmatch(m.group(0)) else "§" * len(m.group(0)), sentence)
        for m in name.finditer(sentence):
            before, after = sentence[:m.start()], sentence[m.end():]
            here = _NEW_START.split(before)[-1]
            last, following = re.search(r"([\w§'-]+)\s*$", before), re.match(r"\s*([\w§'-]+)", after)
            word = last.group(1) if last else ""
            if not word and before.strip() and before.rstrip()[-1] not in ",()&/:\"“”–—-":  # "1% milk"
                continue
            if word and not (word in _BEFORE or word[0].isdigit() or word in checks.MEASURE_UNITS or word in checks.NUMBER_WORDS
                             or _PART_BEFORE.fullmatch(word) or before.strip() == "cream" and m.group(0) != "cheese"):
                continue
            if following and following.group(1) in _OWN and word in ("", "and", "then", "to", "lightly", "or"):
                continue
            if following and not (following.group(1) in _AFTER or following.group(1)[0].isdigit()) or _in_a_mixture(after):
                continue
            amounts = [a for a in (_AMOUNT_BEFORE.search(before), _AMOUNT_AFTER.match(after)) if a]
            if (checks._NOT_RE.search(before) or _NOT_USED.search(here)
                    or re.match(r"\s+(?:is|are)\s+(?:not|optional)\b", after)):
                out.add("no")
            elif (_PART_BEFORE.search(here) or _PART_AFTER.search(after)
                    or not all(_same_amount(a, line) for a in amounts)):
                out.add("part")
            else:
                out.add("all")
    return out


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
    for at, (line, ref) in enumerate(zip(ingredients, refs)):
        if ref not in given or ref in linked or refs.count(ref) != 1 or _LINE_IN_PARTS.search(_line_text(line)):
            continue
        others = [(names[k], i) for k, i in enumerate(ingredients) if k != at]
        name = _find_names({n for n in names[at][0] | names[at][1] if not _could_be_another(n, others, old_texts)})
        if not name:
            continue
        longer = _find_names(names[at][0] | {n for (full, _), _ in others for n in full})
        was, now = ([_said(t, name, longer, line) for t in part] for part in (old_texts, texts))
        said = [n for n in sorted(given[ref]) if now[n]]  # not a step that only has "the butter mixture"
        if len(said) != 1:
            continue
        [step] = said
        if (not any("part" in s for s in was + now) and now[step] == {"all"} and not any("all" in s for s in now[:step])
                and any("all" in was[k] for k in checks._sources(new[step], len(old_texts)))):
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
