"""Which recipes are possibly the same? Plain rules, no AI, and nothing is changed: a person looks at the pairs.

Compared are the source address, the name, and the ingredients with their amounts; never the steps. Not every recipe is compared with every
other one: only those that share an address, a name, or one of their rarest ingredients (two lists that are 80% the same always do).

Few wrong pairs matter more than finding all. So the ingredients alone only count when the amounts are the same too: waffles and pancakes are
made of the same things. The same name or address with other ingredients is a pair of the weak kind, and so are two recipes for the same dish from
two web pages.
"""

from __future__ import annotations

import html
import re
import unicodedata
from collections import Counter, defaultdict
from fractions import Fraction
from math import ceil
from typing import Any, Iterable
from urllib.parse import parse_qsl, unquote, urlencode, urlsplit

from .catalog import FRACTIONS
from .easy_values import UNITS
from .lines import DETAIL_WORDS, NUMBER_WORDS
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

_COPY = re.compile(r"\s*(?:\(\s*(?:\d{1,2}|copy(?:\s+\d+)?)\s*\)|\s-?\s*copy(?:\s+\d+)?)\s*$|^copy of\s+", re.I)
_FILLER = _RECIPE_WORDS | set("a an the my our your and with best ever easy simple quick homemade perfect classic delicious ultimate favorite favourite".split())
_TRACKING = re.compile(r"utm_\w+|fbclid|gclid|msclkid|srsltid|igshid|igsh|mibextid|epik|mc_cid|mc_eid|smid|si|ref", re.I)
_AMOUNT = re.compile(rf"\s*(?:(\d+)\s+)?(\d+/\d+)|\s*(\d+(?:[.,]\d+)?)?\s*([{FRACTIONS}])|\s*(\d+(?:[.,]\d+)?)")
_NOT_FOOD = set(UNITS) | DETAIL_WORDS | NUMBER_WORDS | set("of about approximately roughly plus more".split())


def _words(text: str) -> list[str]:
    """Without capitals and accents. The marks of other scripts stay, there they are letters: without them dal is dil in Hindi."""
    plain = re.sub(r"[\u0300-\u036f'’]", "", unicodedata.normalize("NFKD", text))
    kinds = [(c, unicodedata.category(c)) for c in unicodedata.normalize("NFC", plain).casefold()]
    return "".join(c if c.isalnum() or kind in ("Mn", "Mc") and not "\ufe00" <= c <= "\ufe0f" else " " for c, kind in kinds if kind != "Cf").split()


def _plain(name: str) -> str:
    return " ".join(html.unescape(name).split())


def name_words(name: str) -> tuple[str, ...]:
    """What is left of a name without the mark of a copy, "The best ... recipe" and plurals. The order counts: chicken chili is not chili chicken."""
    name = _plain(name)
    words = _words(_COPY.sub("", name)) or _words(name)
    return tuple(_stem(w) or w for w in [w for w in words if w not in _FILLER] or words)


def page_key(recipe: dict) -> str:
    """The source address without what can differ for the same page; "" when there is none, or only that of a whole site."""
    try:
        url = urlsplit(address(recipe))
        host = (url.hostname or "").removeprefix("www.") + (f":{url.port}" if url.port not in (None, 80, 443) else "")
    except ValueError:
        return ""
    query = urlencode(sorted((k, v) for k, v in parse_qsl(url.query, keep_blank_values=True) if not _TRACKING.fullmatch(k)))
    route = re.search(r"#(!?/.+)", str(recipe.get("orgURL") or ""))  # "#/recipe/12" is a page of its own, "#comments" is not
    if not host or not query and not route and _front(url.geturl().partition("?")[0]):
        return ""
    return f"{host}{unquote(url.path).rstrip('/')}?{query}" + (f"#{route[1].strip()}" if route else "")


def _amount(number: float, unit: str) -> str:
    """"1.50 cup". Only units that are known: another one is not told from the food in a line that is still text."""
    return f"{number:.2f} {UNITS.get(unit.lower().rstrip('.'), '')}".strip()


def _said(text: str) -> str:
    """The amount at the start of a line of text."""
    m = _AMOUNT.match(text)
    if not m:
        return ""
    whole, part, before, sign, plain = m.groups()
    try:
        if part:
            value = int(whole or 0) + float(Fraction(part))
        else:
            value = float((plain or before or "0").replace(",", ".")) + (unicodedata.numeric(sign) if sign else 0)
    except (ValueError, ArithmeticError):
        return ""
    unit = next((w for w in re.findall(r"[^\W\d_]+", text[m.end():]) if w.lower() not in DETAIL_WORDS), "")
    return _amount(value, unit) if value else ""


def foods(recipe: dict) -> dict[str, str]:
    """{ingredient: its amount, "" if none}. A line that is only text gives the same as when it was read into amount, unit and food."""
    out: dict[str, str] = {}
    for line in recipe.get("recipeIngredient") or []:
        food = (line.get("food") or {}).get("name") or ""
        text = re.sub(r"\([^)]*\)", " ", food or line.get("note") or line.get("display") or "")
        amount = "" if food else _said(text)  # first: Mealie gives lines that are only text the quantity 1
        if not amount and line.get("quantity"):
            amount = _amount(float(line["quantity"]), (line.get("unit") or {}).get("name") or "")
        text = re.split(r",(?!\d)", text)[0]  # not in "2,5 dl"
        words = [w for w in _words(text) if not re.match(r"\d", w)]
        key = " ".join(_stem(w) or w for w in [w for w in words if w not in _NOT_FOOD] or words)
        if key:
            out.setdefault(key, amount)
    return out


def _shared(a: set, b: set) -> float:
    return len(a & b) / len(a | b) if a and b else 0.0


class _Recipe:
    def __init__(self, item: dict):
        self.id, self.page, self.name, self.foods = item["id"], item["page"], name_words(item["name"]), item["foods"]
        self.is_copy = bool(_COPY.search(_plain(item["name"])))
        self.keys = set(self.foods)
        self.words = {w for key in self.keys for w in key.split()}


def _judge(a: _Recipe, b: _Recipe, near: bool, crowd: bool) -> dict[str, Any] | None:
    """How these two are alike: {"level", "why": in words, "copy"}. ``near``: their names differ by one typing mistake at most."""
    known = len(a.keys) > 1 and len(b.keys) > 1
    page, name = bool(a.page) and a.page == b.page, bool(a.name) and a.name == b.name
    similar = known and _shared(a.words, b.words) >= SIMILAR
    near = near and not name and (similar or not known)
    both = a.keys & b.keys
    amounts = sum(a.foods[k] == b.foods[k] != "" for k in both)
    exact = known and a.foods == b.foods
    alike = (min(len(a.keys), len(b.keys)) >= FOODS and _shared(a.keys, b.keys) >= ALIKE and amounts >= AMOUNTS
             and sum(a.foods[k] == b.foods[k] for k in both) >= SAME_AMOUNTS * len(both))
    if not (alike or name or near or page and not crowd):
        return None
    says = [*(["the same web address"] if page else []), *(["the same name"] if name else ["nearly the same name"] if near else [])]
    if exact:
        says.append("exactly the same ingredients")
    elif alike:
        says.append("almost the same ingredients and amounts")
    elif similar:
        says.append("similar ingredients")
    why = " and ".join([", ".join(says[:-1]), says[-1]] if len(says) > 1 else says)
    versions = similar and not (alike or exact or page) and bool(a.page and b.page)
    likely = alike or similar and not versions or page and not crowd and not known
    if not known:
        why += ", but the ingredients could not be compared"
    elif not alike and not similar:
        why += ", but other ingredients, so these are probably two recipes"
    elif versions:
        why += ", but from two web pages, so these may be two recipes for the same dish"
    copy = exact and (name or near or alike) or (a.is_copy or b.is_copy) and name and (similar or not known)
    return {"level": LIKELY if likely else WEAK, "why": why[0].upper() + why[1:] + ".", "copy": bool(copy)}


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


def compare(items: list[dict], hidden: Iterable[str] = ()) -> tuple[list[dict], bool]:
    """(pairs, are there more than these?). ``items``: {"id", "name", "page", "foods"}, the oldest first. A pair is {"a", "b", "level", "why", "copy"}.

    ``hidden``: keys of pairs that a person put away. They are given as well, but take no place of another one."""
    recipes, hidden = [_Recipe(x) for x in items], set(hidden)
    pages, names, typed, rare = defaultdict(list), defaultdict(list), defaultdict(list), defaultdict(list)
    often = Counter(k for r in recipes for k in r.keys)
    for i, r in enumerate(recipes):
        if r.page:
            pages[r.page].append(i)
        if r.name:
            names[r.name].append(i)
        for key in set(_typing(r.name)):
            typed[key].append(i)
    found, seen, count, more = [], set(), Counter(), False

    def look(i: int, j: int, near: bool = False) -> None:
        nonlocal more
        if i > j:
            i, j = j, i
        if (i, j) in seen:
            return
        a, b = recipes[i], recipes[j]
        got = _judge(a, b, near, len(pages.get(a.page, ())) > CROWD)
        if got is None:
            return
        seen.add((i, j))
        if pair_key(a.id, b.id) not in hidden:
            if count[got["level"]] >= MOST:
                more = True
                return
            count[got["level"]] += 1
        found.append({"a": a.id, "b": b.id, **got})

    # Typing first: only there it is known that two names are nearly the same.
    for groups, near in ((typed, True), (names, False), (pages, False)):
        for group in groups.values():
            if groups is pages and len(group) > CROWD:  # says nothing by itself, and with something else the pair is found by that
                continue
            more = more or len(group) > NEAR + 1
            for n, i in enumerate(group):
                for j in group[n + 1:n + 1 + NEAR]:
                    look(i, j, near)
    for i, r in enumerate(recipes):
        if len(r.keys) < FOODS:
            continue
        order = sorted(r.keys, key=lambda k: (often[k], k))
        for key in order[:len(order) - ceil(ALIKE * len(order) - 1e-9) + 1]:  # two lists that are ALIKE have one of these in common
            for j in rare[key]:
                if _shared(r.keys, recipes[j].keys) >= ALIKE:
                    look(j, i)
            rare[key].append(i)
        if count[LIKELY] >= MOST and more:
            break
    return found, more
