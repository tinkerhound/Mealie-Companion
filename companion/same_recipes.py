"""Which recipes are possibly the same? Plain rules, no AI, and nothing is changed: a person looks at the pairs.

Compared are the source address, the name, and the ingredients with their amounts; never the steps. Not every recipe is compared with every
other one: only those that share an address, a name, or one of their rarest ingredients (two lists that are 80% the same always do).

Few wrong pairs matter more than finding all, and nothing may be said of a pair that is not so: a person may delete one of the two. So the
ingredients alone only count when the amounts are the same too: waffles and pancakes are made of the same things. The same name or address with
other ingredients is a pair of the weak kind, and so are two recipes for the same dish from two web pages, and two that differ in a food (beef or
turkey) and not only in an amount. "Exactly the same" is only said when all words and numbers of the lines are, see ``mark``.
"""

from __future__ import annotations

import hashlib
import html
import json
import re
import unicodedata
from collections import Counter, defaultdict
from itertools import dropwhile
from math import ceil
from typing import Any, Callable, Iterable
from urllib.parse import parse_qsl, unquote, urlencode, urlsplit

from .catalog import FRACTIONS, normalize
from .easy_values import UNITS, _SPOONS
from .lines import DETAIL_WORDS, NUMBER_WORDS, PREP_WORDS
from .mixed_numbers import _COUNTS, spoken
from .source_links import _front, address
from .step_links import _stem
from .titles import _RECIPE_WORDS

LIKELY, WEAK = "", "weak"
ALIKE = 0.8  # so much of two ingredient lists together is in both
SIMILAR = 0.5  # the same for their words: enough when the name or address is the same
SAME_AMOUNTS = 0.7  # of the ingredients in both, so many have the same amount
FOODS, AMOUNTS = 5, 4  # a shorter list, or fewer equal amounts, says too little without a name or address
CROWD = 4  # an address that more recipes have is that of a site or a book: it says nothing by itself
NEAR = 50  # of recipes that all have the same name or address, each is compared with so many next ones
MOST = 500  # pairs of a kind
LONG = 6  # letters a word needs before a typing mistake in it is looked for: beef and beet are two things
WHOLE = 200  # a name with more letters than this is only compared as it is
NAMED = 3  # so many foods that only one of the two has are named
NAME_LENGTH = 40

_COPY = re.compile(r"\s*(?:\(\s*copy(?:\s+\d+)?\s*\)|\s-?\s*copy(?:\s+\d+)?)\s*$|^copy of\s+", re.I)
_COUNTED = re.compile(r"\s*\(\s*\d{1,2}\s*\)\s*$")  # "Stew (1)" is a copy, "Pizza dough (12)" can be for twelve
_FILLER = _RECIPE_WORDS | set("a an the my our your and with best ever easy simple quick homemade perfect classic delicious ultimate favorite favourite".split())
_TRACKING = re.compile(r"utm_\w+|fbclid|gclid|msclkid|srsltid|igshid|igsh|mibextid|epik|mc_cid|mc_eid|smid", re.I)
_MAYBE_TRACKING = re.compile(r"si|ref", re.I)  # "?ref=12" can also be the recipe
_NO_SCHEME = re.compile(r"(?:[a-z0-9-]+\.)+[a-z]{2,}(?::\d+)?/\S+", re.I)  # "example.com/pie"
_ALSO_HOST = re.compile(r"^(?:(?:www|m|mobile|amp)\.)+(?=[^.]+\.)")
_ALSO_PATH = re.compile(r"(?<=[^/])/+(?:amp|print)/*$", re.I)
_ANY_PAGE = re.compile(r"(?:view|show|page|index|default|recipes?|read|details?|item|app|r)?(?:\.\w{2,5})?", re.I)  # the end of a path that does not say which recipe

_NUMBER = re.compile(rf"(?:(\d+)\s+)?(\d+) ?/ ?(\d+)|(?:(\d+)\s*)?([{FRACTIONS}])|(\d+(?:[.,]\d+)*)")
_NO_ZERO = re.compile(r"(?<!\d)\.(?=\d)|(?<![^\W_]),(?=\d)")  # ".5 tsp", ",5 dl", but not "tomatoes,400 g"
_BRACKET = re.compile(r"\(([^()]*)\)")
_MEASURES = set("cup tbsp tsp g kg ml l oz lb".split())  # the others, like a can, can have any size
_NOT_FOOD = set(UNITS) | DETAIL_WORDS | NUMBER_WORDS | set("of to about approximately roughly plus more x skinless boneless".split())
# Words that don't say what the food is: in "lean, organic beef" it is behind the comma, in "ground cloves" and "half-and-half" it looks like a unit.
_DESCRIBES = _NOT_FOOD | PREP_WORDS | set("and or but not very well good quality ground whole lean organic raw smoked canned plain light dark unsalted salted "
                                          "unsweetened sweetened unbleached free range low reduced fat sodium skin on bone in boiling".split())
# What is done with it. Other words behind the food can make it another one: "beans, black" and "beans, kidney".
_DONE = _NOT_FOOD | PREP_WORDS | set("and or but not very well on in skin bone for as at if with without into until then each per such cut torn crumbled squeezed juiced zested separated removed discarded washed scrubbed "
                         "pounded reserved desired lightly lengthwise crosswise thick thin inch cm piece pieces chunk chunks cube cubes strip strips ring rings "
                         "wedge wedges round rounds half bite size sized".split())


def _words(text: str) -> list[str]:
    """Without capitals and accents. The marks of other scripts stay, there they are letters: without them dal is dil in Hindi."""
    plain = re.sub(r"[\u0300-\u036f'’]", "", unicodedata.normalize("NFKD", text))
    kinds = [(c, unicodedata.category(c)) for c in unicodedata.normalize("NFC", plain).casefold()]
    return "".join(c if c.isalnum() or kind in ("Mn", "Mc") and not "\ufe00" <= c <= "\ufe0f" else " " for c, kind in kinds if kind != "Cf").split()


def _plain(name: str) -> str:
    return " ".join(html.unescape(name).split())


_UNITS = {word: unit for name, unit in UNITS.items() for word in _words(name)}


def name_words(name: str, counted: bool = False) -> tuple[str, ...]:
    """What is left of a name without the mark of a copy, "The best ... recipe" and plurals. The order counts: chicken chili is not chili chicken.
    ``counted``: "(1)" at the end is the mark of a copy too."""
    name = _plain(name)
    words = _words(_COPY.sub("", _COUNTED.sub("", name) if counted else name)) or _words(name)
    return tuple(_stem(w) or w for w in [w for w in words if w not in _FILLER] or words)


def page_key(recipe: dict) -> str:
    """The source address without what can differ for the same page (also its version for phones or to print); "" when there is none, or only
    that of a whole site."""
    text = str(recipe.get("orgURL") or "").strip()
    try:
        url = urlsplit(address({"orgURL": f"https://{text}" if _NO_SCHEME.fullmatch(text) else text}))
        host = _ALSO_HOST.sub("", url.hostname or "") + (f":{url.port}" if url.port not in (None, 80, 443) else "")
    except ValueError:
        return ""
    path = _ALSO_PATH.sub("", url.path)
    route = re.search(r"#(!?/.+)", text)  # "#/recipe/12" is a page of its own, "#comments" is not
    query = [(k, v) for k, v in parse_qsl(url.query, keep_blank_values=True)
             if not _TRACKING.fullmatch(k) and not (k.lower() in ("amp", "print") and v.lower() in ("", "1", "true", "yes"))]
    sure = [(k, v) for k, v in query if v.isdecimal() or not _MAYBE_TRACKING.fullmatch(k)]
    if sure or route or not _ANY_PAGE.fullmatch(path.rstrip("/").rpartition("/")[2]):
        query = sure
    if not host or not query and not route and len(path) < WHOLE and _front(f"https://{host}{path}"):
        return ""
    return f"{host}{unquote(path).rstrip('/')}?{urlencode(sorted(query))}" + (f"#{route[1].strip()}" if route else "")


def _even(text: str) -> str:
    """With its numbers and spoons written in one way: "1-1/2 T" as "1 1/2 tbsp", ".5" as "0.5"."""
    text = _NO_ZERO.sub("0.", text)
    return re.sub(r"(?<![^\W\d_])(?<!['’])([Tt])(?![\w'’-])", lambda m: _SPOONS[m[1]], spoken(text).replace("×", "x"))


def _counted(text: str) -> str:
    """"Two eggs" and "a pinch of salt" with a number."""
    if m := re.match(rf"\s*([^\W\d_]+)\s+(?![\d{FRACTIONS}])([^\W\d_]*)", text):  # not "one 1/2-inch piece"
        word = m[1].lower()
        if number := _COUNTS.get(word) or ("1" if word in ("a", "an") and m[2].lower() in UNITS else ""):
            text = number + text[m.end(1):]
    return text


def _figure(number: float) -> str:
    return f"{number:.2f}" if number >= 0.1 else f"{number:.2g}"


def _read_number(m: re.Match) -> str:
    """What can't be read, or in two ways ("1.500 g"), stays as it is written, so it is only the same as itself."""
    whole, top, bottom, before, sign, plain = m.groups()
    try:
        if top:
            return _figure(int(whole or 0) + int(top) / int(bottom))
        if sign:
            return _figure(int(before or 0) + unicodedata.numeric(sign))
        if re.fullmatch(r"[1-9]\d{0,2}(?:,\d{3})+", plain):
            return _figure(float(plain.replace(",", "")))
        if re.fullmatch(r"[1-9]\d{0,2}\.\d{3}|0\d+", plain):
            return plain
        return _figure(float(plain.replace(",", ".")))
    except (ValueError, ArithmeticError):
        return m[0]


def _parts(text: str, start: Iterable[str] = ()) -> list[list[str]]:
    """The words and numbers of a line; a part ends where the next number begins: "1 cup milk or 2 eggs" is [1.00 cup milk or] [2.00 eggs]."""
    parts, at = [list(start)], 0

    def add(between: str) -> None:
        parts[-1] += [w for w in _words(between) if w != "of"]
        parts[-1] += [c for c in between if c in '%/&"#' or unicodedata.category(c)[0] == "S"]  # they can say something, a dot or comma does not

    for m in _NUMBER.finditer(text):
        add(text[at:m.start()])
        if at and re.search(r"[-–—]\s*$", text[at:m.start()]):
            parts[-1].append("-")
        if parts[-1]:
            parts.append([])
        parts[-1].append(_read_number(m))
        at = m.end()
    add(text[at:])
    return parts


def _unit(words: list[str]) -> str:
    """Only units that are known: another one is not told from the food in a line that is still text."""
    return _UNITS.get(next((w for w in words if w not in DETAIL_WORDS and w != "x"), ""), "")


def _amount(parts: list[list[str]]) -> str:
    """"1.50 cup", or "2.00 can (400.00 g)" for "2 x 400 g cans", "2 cans (400 g)" and the like. "" if the line has none."""
    first, others = parts[0], parts[1:]
    if not first or not first[0][0].isdigit():
        return ""
    unit, sizes = _unit(first[1:]), []
    if others and first[1:] and set(first[1:]) <= {"-", "to", "or"} and _unit(others[0][2:]) in {"", *_MEASURES}:  # "2-3 cups", but not "1 - 28 oz can"
        unit, others = _unit(others[0][1:]), others[1:]
    if unit not in _MEASURES:
        for part in others:
            if (size := _unit(part[1:2])) in _MEASURES:
                sizes.append(f" ({part[0]} {size})")
                if not unit and (holder := _unit(part[2:])) not in _MEASURES:
                    unit = holder
    return f"{first[0]} {unit}".strip() + "".join(sizes)


def _food(text: str) -> list[str]:
    """The words that say what it is."""
    words: list[str] = []
    for piece in re.split(r",(?!\d)", _BRACKET.sub(" ", text)):  # not in "2,5 dl"
        words += [w for w in _words(piece) if not w[0].isdigit()]
        if set(words) - _DESCRIBES or words and _UNITS.get(words[-1], "l") not in _MEASURES:  # "3 cloves, crushed" has no other food
            break
    food = [w for w in words if w not in _NOT_FOOD]
    return food if set(food) - _DESCRIBES else list(dropwhile(_UNITS.__contains__, words)) or words


def _one_line_again(lines: list[dict]) -> list[dict]:
    """The lines with "salt" and "pepper" as "salt and pepper to taste" again, where Companion made two of one (SPLIT_TWO_FOODS). Only when the two
    say the words of that line and no other, and have no amount: else a person changed them, and they are not the same any more.
    "black pepper" may stand for "pepper" next to salt, as ``lines._halves`` makes it when Mealie has only that one."""
    out, i = [], 0
    while i < len(lines):
        first, second = lines[i], lines[i + 1] if i + 1 < len(lines) else {}
        text = " ".join(str(first.get("originalText") or "").split())
        if (text and text == " ".join(str(second.get("originalText") or "").split()) and not second.get("title")
                and all((x.get("food") or {}).get("name") and not x.get("quantity") and not x.get("unit") and not x.get("substitutions") and not x.get("referencedRecipe") for x in (first, second))):
            both = [_words(f"{x['food']['name']} {x.get('note') or ''}") for x in (first, second)]
            said, names = set(_words(text)) - {"and"}, {normalize(x["food"]["name"]) for x in (first, second)}
            if "black pepper" in names and {"salt", "pepper"} <= said:
                said.add("black")
            if both[0] != both[1] and {*both[0], *both[1]} == said:
                out.append({"note": text, "title": first.get("title")})
                i += 2
                continue
        out.append(first)
        i += 1
    return out


def is_split(first: dict, second: dict) -> bool:
    """Companion made these two lines of one, and nobody changed them since."""
    return len(_one_line_again([first, second])) == 1


def ingredients(recipe: dict) -> dict[str, Any]:
    """What ``_read`` gives, and with "joined" the same for the recipe before "salt and pepper to taste" became two lines."""
    lines = recipe.get("recipeIngredient") or []
    joined = _one_line_again(lines)
    return {**_read(lines), **({"joined": _read(joined)} if len(joined) < len(lines) else {})}


def _read(lines: list[dict]) -> dict[str, Any]:
    """{"foods": {ingredient: its amounts, "" if none}, "names": {ingredient: to show}, "notes": {ingredient: words behind it}, "mark"}.
    A line that is only text gives the same as when it was read into amount, unit and food. ``mark`` stands for every word and number of all lines: when two recipes have the same foods and
    the same mark, only the spelling and the order differ."""
    amounts, names, notes, marks = defaultdict(list), {}, defaultdict(list), []
    for line in lines:
        food = (line.get("food") or {}).get("name") or (line.get("referencedRecipe") or {}).get("name") or ""
        unit, note = (line.get("unit") or {}).get("name") or "", line.get("note") or ""
        quantity = float(line.get("quantity") or 0)
        if food or unit:
            text = _even(f"{unit} {food}, {note}" if food else f"{unit} {note}")
        else:
            text = _counted(_even(note or line.get("display") or "")).strip()
            if quantity == 1 and _NUMBER.match(text):  # Mealie gives lines that are only text the quantity 1
                quantity = 0
        sizes = [x for x in _BRACKET.findall(text) if _NUMBER.search(x)]
        parts = _parts(_BRACKET.sub(lambda m: " " if _NUMBER.search(m[0]) else m[0], text), [_figure(quantity)] if quantity else [])
        parts += [part for x in sizes for part in _parts(x) if part]
        mark = [sorted(_UNITS.get(w) or _stem(w) or w for w in part) for part in parts]
        mark = [mark[0], *sorted(mark[1:]), *([["title", *_words(line["title"])]] if line.get("title") else []), *([[repr(line["substitutions"])]] if line.get("substitutions") else [])]
        if any(mark):
            marks.append(mark)
        words = _food(food or text)
        if key := " ".join(_stem(w) or w for w in words):
            amounts[key].append(_amount(parts))
            name = " ".join(words)
            names.setdefault(key, name if len(name) <= NAME_LENGTH else name[:NAME_LENGTH] + "…")
            notes[key] += [w for part in parts for w in part if w[0].isalpha() and w not in _DONE and w not in words]
    return {"foods": {key: " + ".join(sorted(filter(None, x))) for key, x in amounts.items()}, "names": names, "notes": {key: " ".join(x) for key, x in notes.items() if x},
            "mark": hashlib.sha256(json.dumps(sorted(marks)).encode()).hexdigest() if marks else ""}


def _shared(a: set, b: set) -> float:
    return len(a & b) / len(a | b) if a and b else 0.0


class _Recipe:
    def __init__(self, item: dict, name: tuple[str, ...]):
        self.id, self.page, self.name, self.foods, self.names, self.mark = item["id"], item["page"], name, item["foods"], item["names"], item["mark"]
        self.notes = {key: {_stem(w) or w for w in x.split()} for key, x in item["notes"].items()}
        self.shown_notes = item["notes"]
        self.keys = set(self.foods)
        self.lines = frozenset(self.foods.items())
        self.words = {w for key in self.keys for w in key.split()}
        self.joined = _Recipe({**item, "joined": None, **item["joined"]}, name) if item.get("joined") else None
        self.one_line = self.joined.keys - self.keys if self.joined else set()  # "salt and pepper"


def _side_by_side(a: _Recipe, b: _Recipe) -> tuple[_Recipe, _Recipe]:
    """With "salt and pepper to taste" as one line in both, when one of them has it so and in the other it became two."""
    return a.joined if a.one_line & b.keys else a, b.joined if b.one_line & a.keys else b


def _alike(a: _Recipe, b: _Recipe) -> bool:
    """Almost the same ingredients and amounts."""
    same = a.lines & b.lines
    return (len(same) >= AMOUNTS and min(len(a.keys), len(b.keys)) >= FOODS and _shared(a.keys, b.keys) >= ALIKE
            and sum(1 for _, amount in same if amount) >= AMOUNTS and len(same) >= SAME_AMOUNTS * len(a.keys & b.keys))


def _kinds(a: _Recipe, b: _Recipe) -> set[str]:
    """The foods that are of another kind in each: "beans, black" and "beans, kidney"."""
    return {key for key in a.notes.keys() & b.notes.keys() if a.notes[key] - b.notes[key] and b.notes[key] - a.notes[key]}


def _only_here(a: _Recipe, b: _Recipe, kinds: set[str]) -> str:
    """"; only here: ground beef / ground turkey": the foods that one of the two has, first those of the first one."""
    def named(x: _Recipe, y: _Recipe) -> str:
        names = [name if key not in kinds else f"{name} ({x.shown_notes[key][:NAME_LENGTH]})" for key, name in x.names.items() if key not in y.keys or key in kinds]
        return ", ".join(names[:NAMED]) + (f" and {len(names) - NAMED} more" if len(names) > NAMED else "")

    first, second = named(a, b), named(b, a)
    return f"; only here: {first} / {second}" if first and second else f"; only in the {'first' if first else 'second'}: {first or second}"


def _judge(a: _Recipe, b: _Recipe, near: bool, crowd: bool) -> dict[str, Any] | None:
    """How these two are alike: {"level", "why": in words, "copy"}. ``near``: their names differ by one typing mistake at most."""
    known = len(a.keys) > 1 and len(b.keys) > 1
    page, name = bool(a.page) and a.page == b.page, bool(a.name) and a.name == b.name
    link = page and not crowd
    similar = known and _shared(a.words, b.words) >= SIMILAR
    near = near and not name and (similar or not known)
    exact, alike = known and a.foods == b.foods and a.mark == b.mark, _alike(a, b)
    if not (alike or name or near or link):
        return None
    says = [*(["the same web address"] if page else []), *(["the same name"] if name else ["nearly the same name"] if near else [])]
    kinds = _kinds(a, b)
    other_food = a.keys != b.keys or bool(kinds)
    swapped = bool(kinds) or not (a.keys <= b.keys or b.keys <= a.keys)  # beef in one and turkey in the other, not only a line that is missing
    if exact:
        says.append("exactly the same ingredients")
    elif alike:
        says.append("almost the same ingredients" if other_food else "almost the same ingredients and amounts")
    elif similar:
        says.append("similar ingredients")
    why = " and ".join([", ".join(says[:-1]), says[-1]] if len(says) > 1 else says)
    versions = similar and not (alike or exact or page) and bool(a.page and b.page)
    likely = (alike or similar) and (link or not versions and not (swapped if name else other_food)) or link and not known
    if not known:
        why += ", but the ingredients could not be compared"
    elif not alike and not similar:
        why += ", but other ingredients, so these are probably two recipes"
    else:
        if versions:
            why += ", but from two web pages, so these may be two recipes for the same dish"
        if other_food:
            why += _only_here(a, b, kinds)
    return {"level": LIKELY if likely else WEAK, "why": why[0].upper() + why[1:] + ".", "copy": exact and (name or near or alike)}


def _typing(words: tuple[str, ...]) -> Iterable[tuple]:
    """The name with one letter left out of a long word: two names that differ by one letter have one of these in common."""
    if sum(map(len, words)) > WHOLE:
        return
    for i, word in enumerate(words):
        if len(word) >= LONG and word.isalpha() and max(word) < "\u0590":  # in Chinese one other letter is another dish
            for k in range(len(word)):
                yield (*words[:i], word[:k] + word[k + 1:], *words[i + 1:])
            yield words


def pair_key(a: str, b: str) -> str:
    return "|".join(sorted((a, b)))


def compare(items: list[dict], hidden: Iterable[str] = (), each: Callable[[], object] = lambda: None) -> tuple[list[dict], list[str]]:
    """(pairs, the levels that have more than these). ``items``: {"id", "name", "page"} with their ``ingredients``, the oldest first. A pair is
    {"a", "b", "level", "why", "copy"}.

    ``hidden``: keys of pairs that a person put away. They are given as well, but take no place of another one. ``each`` is called for every
    recipe; what it raises ends this."""
    written = {name_words(x["name"]) for x in items}
    names_of = [(name_words(x["name"], counted=True), name_words(x["name"])) for x in items]
    recipes, hidden = [_Recipe(x, short if short in written else name) for x, (short, name) in zip(items, names_of)], set(hidden)
    pages, names, typed, rare = defaultdict(list), defaultdict(list), defaultdict(list), defaultdict(list)
    often = Counter(line for r in recipes for line in (r.lines | r.joined.lines if r.joined else r.lines))
    for i, r in enumerate(recipes):
        each()
        if r.page:
            pages[r.page].append(i)
        if r.name:
            names[r.name].append(i)
        for key in set(_typing(r.name)):
            typed[key].append(i)
    found, seen, count, more = [], set(), Counter(), set()

    def look(i: int, j: int, near: bool = False) -> None:
        if i > j:
            i, j = j, i
        if (i, j) in seen:
            return
        a, b = _side_by_side(recipes[i], recipes[j])
        got = _judge(a, b, near, len(pages.get(a.page, ())) > CROWD)
        if got is None:
            return
        seen.add((i, j))
        if pair_key(a.id, b.id) not in hidden:
            if count[got["level"]] >= MOST:
                more.add(got["level"])
                return
            count[got["level"]] += 1
        found.append({"a": a.id, "b": b.id, **got})

    # Typing first: only there it is known that two names are nearly the same.
    for groups, near in ((typed, True), (names, False), (pages, False)):
        for group in groups.values():
            if groups is pages and len(group) > CROWD:  # says nothing by itself, and with something else the pair is found by that
                continue
            if len(group) > NEAR + 1:
                more.add("name")
            for n, i in enumerate(group):
                each()
                for j in group[n + 1:n + 1 + NEAR]:
                    look(i, j, near)
    for i, r in enumerate(recipes):
        each()
        if len(r.keys) < FOODS:  # (joined it has fewer)
            continue
        first = {}
        for x in filter(None, (r, r.joined)):
            order = sorted(x.lines, key=lambda line: (often[line], line))
            first |= dict.fromkeys(order[:len(order) - ceil(ALIKE * SAME_AMOUNTS * len(order) - 1e-9) + 1])  # two lists that are ``_alike`` have one of these in common
        for j in sorted({j for line in first for j in rare[line]}):
            # Such a pair is weak when it differs in a food; one with the same address was looked at above. A full level needs no more of them.
            a, b = recipes[j], r
            if a.joined or b.joined:  # millions of pairs: no call for those without
                a, b = _side_by_side(a, b)
            level = WEAK if a.keys != b.keys else LIKELY if a.notes == b.notes else None
            if level not in more and _alike(a, b):
                look(j, i)
        for line in first:
            rare[line].append(i)
        if {LIKELY, WEAK} <= more:
            break
    return found, sorted(more)
