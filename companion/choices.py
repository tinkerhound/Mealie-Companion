"""The choices a step gives, and whether clearer steps still say each one.

"Add the milk, cream or yogurt" may not become "Add the milk or cream". Read are "a or b", "a, b or c" and "a/b/c" of foods, tools
and ways, in English. A choice counts as said wherever the new steps say it: in another order, with "/" as "or", as "loaf or cake
pan". Numbers, times, sizes, "or until", "or so" and whole clauses ("or you can chill it overnight") are not read. When it is not
certain there is no alarm.
"""

from __future__ import annotations

import re
from collections import Counter

from .cleanup_checks import MEASURE_UNITS, NUMBER_WORDS, TIME_UNITS
from .easy_words import _VERBS
from .nots import root

_TOKEN = re.compile(r"[^\W\d_]+(?:['-][^\W\d_]+)*|\d+|\S|\n")
_AND_OR = re.compile(r"\b(?:and\s?/\s?or|or\s?/\s?and)\b", re.I)
_WEB = re.compile(r"\S+")
_WORD = re.compile(r"[^\W\d_]")

_THE = frozenset("the a an your some any this that these those either another other extra additional".split())
_WHERE = frozenset("in on with at into onto over under by from inside".split())
_LEAD = _THE | _WHERE | frozenset("use using even preferably alternatively just also simply of about".split())  # before what can be chosen
# What a choice never goes on with, and never is.
_STOP = _LEAD | frozenset("""and or but then nor plus to for as if when while until till unless once before after because so than per without within through
    it its them they you we he she i his her their is are was were be been being has have had can could may might will would should must do does did
    not no never nothing none more less most else both all each every longer later shorter similar equivalent something anything someone whatever
    well too again together instead only very desired needed necessary required preferred optional needs works work like such which who whose where there here""".split())
_UNITS = (frozenset(TIME_UNITS) | frozenset(MEASURE_UNITS) - {"stick", "sticks", "can", "cans", "clove", "cloves"} | frozenset(NUMBER_WORDS)
          | frozenset("couple few half third quarter dozen mm size sizes degrees fahrenheit celsius night nights week weeks month months".split()))
# "Do not add salt or pepper" forbids both (nots.py reads that), "until brown or golden" is a sign, not a choice.
_NO_CHOICE = frozenset("not never no without avoid nor neither cannot instead rather until till when once whether".split())
_ALSO_THINGS = frozenset("whisk ladle wrap dip garnish press drizzle puree".split())  # verbs that are a tool or a food as well
_ACTIONS = frozenset(_VERBS)
# Words that only say more about a food or a tool. With another word beside them they do not prove that the choice is still there.
_LIKE = frozenset("""fresh dried dry frozen raw ripe large small medium big little hot cold warm cool heavy light thin thick soft firm sharp clean
    whole plain good nice favorite favourite regular deep shallow non""".split())
_NOT_LIKE = re.compile(r"(?:eed|bred|shred|red|pudding|icing|frosting|filling|topping|stuffing|shortening|dressing|seasoning|dumpling|ring|string|wing|king)$")
_SAME = {"yoghurt": "yogurt", "yoghourt": "yogurt", "stovetop": "stove", "cooktop": "stove", "refrigerator": "fridge", "refrigerate": "fridge", "refrigerated": "fridge",
         "freezer": "freeze", "chilli": "chili", "chile": "chili", "chillies": "chili", "chilies": "chili", "chiles": "chili"}
_MOST_WORDS, _MOST_ITEMS = 4, 12  # of one choice, of one list


def _key(word: str) -> str:
    """"Loaves" is "loaf", "cookies" is "cookie"."""
    word = _SAME.get(word.lower(), word.lower())
    word = re.sub(r"ie$", "y", word) if len(word) > 4 else word
    return re.sub(r"f$", "v", root(word))


def _clean(text: str) -> str:
    text = _WEB.sub(lambda m: " " if "://" in m[0] or m[0].startswith("www.") or re.search(r"\.[a-z]{2,6}/", m[0]) else m[0], (text or "").replace("’", "'"))
    return _AND_OR.sub("or", text)


def _parts(words: list[str]) -> list[str]:
    return [p for w in words for p in w.lower().split("-") if p]


def _describes(word: str) -> bool:
    return word in _LIKE or len(word) > 4 and word.endswith(("ly", "ed", "ing")) and not _NOT_LIKE.search(word)


class _Step:
    def __init__(self, text: str):
        self.words = _TOKEN.findall(_clean(text))
        self.low = [w.lower() for w in self.words]

    def is_word(self, i: int) -> bool:
        return 0 <= i < len(self.low) and len(self.low[i]) > 1 and bool(_WORD.match(self.low[i]))

    def goes_on(self, i: int) -> bool:
        return self.is_word(i) and self.low[i] not in _STOP and self.low[i] not in _UNITS

    def before(self, end: int, first: int) -> tuple[int, int]:
        """(start, end) of the choice whose last word is right before ``end``; empty when there is none."""
        if end > first and self.low[end - 1] == ")":  # "butter (softened) or margarine"
            back = next((i for i in range(end - 2, max(first, end - 12) - 1, -1) if self.low[i] == "("), None)
            end = end if back is None else back
        start = end
        while start > first and end - start < _MOST_WORDS and self.goes_on(start - 1) and (start == end or self.low[start - 1] not in _ACTIONS):
            start -= 1
        return start, end

    def after(self, start: int) -> tuple[int, int]:
        """The same for the choice that starts at ``start``, behind "in a", "1 cup" and "a scoop of"."""
        while start < len(self.low) and (self.low[start] in _LEAD or self.low[start] in _UNITS or self.low[start].isdigit()
                                         or self.is_word(start) and self.low[start + 1:start + 2] == ["of"]):
            start += 1
        end = start
        while end - start < _MOST_WORDS and self.goes_on(end):
            if end > start and self.low[end] in _ACTIONS and self.goes_on(end + 1):
                break  # "or cream stir well"
            end += 1
        return start, end

    def is_or(self, i: int) -> bool:
        return 0 < i < len(self.low) - 1 and (self.low[i] == "or" or self.low[i] == "/" and self.is_word(i - 1) and self.is_word(i + 1))


def _a_clause(step: _Step, left: tuple[int, int], right: tuple[int, int]) -> bool:
    """"Grill the fish or bake it" is not a choice between "fish" and "bake". "Bake or fry the fish" is one."""
    first, then = step.low[right[0]], step.low[right[1]:right[1] + 1]
    if step.low[left[1] - 1] in _ACTIONS:
        return False
    if then in (["it"], ["them"]):
        return True
    return first in _ACTIONS and (first not in _ALSO_THINGS or bool(then) and then[0] in _THE)


def _groups(step: _Step) -> list[list[tuple[int, int]]]:
    """The choices of a step: for each list of them, where each one stands."""
    out, i, first = [], 0, 0
    while i < len(step.low):
        if not step.is_or(i):
            i += 1
            continue
        comma = step.low[i - 1] in (",", "(")
        left = step.before(i - comma, first)
        if left[0] == left[1]:
            i += 1
            continue
        group, at, whole = [left], i, True
        while len(group) < _MOST_ITEMS and step.is_or(at) or len(group) < _MOST_ITEMS and step.low[at:at + 1] == [","] and step.is_or(at + 1):
            at += step.low[at] == ","
            right = step.after(at + 1)
            if right[0] == right[1]:
                whole = whole and step.low[right[0] - 1:right[0]] == ["or"] and step.low[right[0]:right[0] + 1] == ["both"]
                at += 1
                break
            if _a_clause(step, left, right):
                whole = False
                at = right[1]
                break
            group.append(right)
            at = right[1]
        start = left[0]
        if whole:
            for _ in range(_MOST_ITEMS):  # "milk, cream" before "or yogurt"
                back = start
                while back > first and step.low[back - 1] in _THE | _WHERE:
                    back -= 1
                if back <= first or step.low[back - 1] != ",":
                    break
                item = step.before(back - 1, first)
                if item[0] == item[1]:
                    break
                group.insert(0, item)
                start = item[0]
            if not _forbids(step, start, first):
                out.append(group)
        first = i = max(at, i + 1)
    return [g for g in out if len(g) > 1]


def _forbids(step: _Step, start: int, first: int) -> bool:
    for i in range(start - 1, max(first, start - 12) - 1, -1):
        word = step.low[i]
        if word in ".;:!?\n" or word in ("and", "then", "but"):
            return False
        if word in _NO_CHOICE or word.endswith("n't"):
            return True
    return False


class _Said:
    """What a text says, to look a choice up in."""

    def __init__(self, texts: list[str]):
        self.count: Counter = Counter()
        self.pairs: set[tuple[str, str]] = set()
        self.joined: set[str] = set()  # "air fryer" is "airfryer"
        for text in texts:
            words = [_parts([w]) if _WORD.match(w) else [""] for w in _TOKEN.findall(_clean(text))]
            flat = [p for some in words for p in some]
            keys = [_key(p) if p else "" for p in flat]
            self.count.update(k for k in keys if k)
            self.pairs.update(p for p in zip(keys, keys[1:]) if all(p))
            self.joined.update(_key(a + b) for a, b in zip(flat, flat[1:]) if a and b)


def _still_said(n: int, options: list[list[str]], old: _Said, new: _Said) -> bool:
    keys = [[_key(p) for p in o] for o in options]
    others = {k for m, some in enumerate(keys) if m != n for k in some}
    words = [(p, k) for p, k in zip(options[n], keys[n]) if k not in others]  # what makes it another one than the rest
    if not words:
        return True
    if all(new.count[k] for _, k in words) or _key("".join(options[n])) in new.count or all(k in new.joined for _, k in words):
        return True
    if len(words) > 1:
        ends = [some[-1] for m, some in enumerate(keys) if m < n]
        if any((end, words[-1][1]) in new.pairs for end in ends):  # "red or white wine", now "red wine": "wine" was of both
            words = words[:-1]
        elif n + 1 < len(keys) and any((k, keys[m][0]) in new.pairs for _, k in words[:-1] for m in range(n + 1, len(keys))):
            words = words[-1:]  # "vanilla yogurt or pudding", now "vanilla pudding"
        like = [w for w in words if _describes(w[0])]
        if any(all(map(_describes, o)) for m, o in enumerate(options) if m != n) and like:
            words = like  # "fresh or frozen berries"
        else:
            words = [w for w in words if w not in like] or words
    if all(new.count[k] or k in new.joined for _, k in words):
        return True
    # A part of it ("the tin" for "the muffin tin"), unless that word was there for something else: "melt the candy melt".
    return len(words) > 1 and any(new.count[k] > old.count[k] - 1 for _, k in words)


def lost(old_texts: list[str], new_texts: list[str]) -> dict[int, list[str]]:
    """Place of an old step (from 0) -> the choices it gave that no new step says."""
    out: dict[int, list[str]] = {}
    old = new = None
    for n, text in enumerate(old_texts):
        step = _Step(text)
        for group in _groups(step):
            old, new = old or _Said(old_texts), new or _Said(new_texts)
            options = [_parts(step.words[a:b]) for a, b in group]
            gone = [m for m in range(len(group)) if not _still_said(m, options, old, new)]
            if len(gone) == len(group):  # all of them: only when the rest of the step is still there, so not when it is in another language now
                inside = {i for a, b in group for i in range(a, b)}
                if not any(new.count[_key(w)] for i, w in enumerate(step.low) if i not in inside and step.goes_on(i) and len(w) > 2):
                    continue
            for m in gone:
                said = " ".join(step.words[slice(*group[m])])
                if said not in out.setdefault(n, []):
                    out[n].append(said)
    return out
