"""The choices a step gives, and whether clearer steps still say each one.

"Add the milk, cream or yogurt" may not become "Add the milk or cream", nor "Add the milk, cream and yogurt". Read are "a or b",
"a, b or c", "a/b/c" and "do this or do that", in English. A choice counts as said in another order, with "/" as "or", as "loaf or
cake pan", and in another step when it moved there. Numbers, times, sizes, "or until" and "or so" are not read. When it is not
certain there is no alarm.
"""

from __future__ import annotations

import re
import unicodedata
from collections import Counter

from .cleanup_checks import MEASURE_UNITS, NUMBER_WORDS, TIME_UNITS
from .easy_words import _ALSO_NOUNS, _VERBS
from .nots import root

_TOKEN = re.compile(r"[^\W\d_]+(?:['-][^\W\d_]+)*|\d+|\S|\n")
_AND_OR = re.compile(r"\b(?:and\s?/\s?or|or\s?/\s?and)\b", re.I)
_WEB = re.compile(r"\S+")
_WORD = re.compile(r"[^\W\d_]")

_THE = frozenset("the a an your some any this that these those either another other extra additional".split())
_WHERE = frozenset("in on with at into onto over under by from inside".split())
_LEAD = _THE | _WHERE | frozenset("use using try substitute even preferably alternatively just also simply of about".split())  # before what can be chosen
# What a choice never goes on with, and never is.
_STOP = _LEAD | frozenset("""and or but then nor plus to for as if when while until till unless once before after because so than per without within through
    it its them they you we he she i his her their is are was were be been being has have had can could may might will would should must do does did
    not no never nothing none more less most else both all each every longer later shorter similar equivalent something anything someone whatever
    well too again together instead only very desired needed necessary required preferred optional needs works work like such which who whose where there here""".split())
_UNITS = (frozenset(TIME_UNITS) | frozenset(MEASURE_UNITS) - {"stick", "sticks", "can", "cans", "clove", "cloves"} | frozenset(NUMBER_WORDS)
          | frozenset("couple few half third quarter dozen mm size sizes degrees fahrenheit celsius night nights week weeks month months".split()))
# "Do not add salt or pepper" forbids both (nots.py reads that), "until brown or golden" is a sign, not a choice.
_NOT = frozenset("not never no without avoid nor neither cannot instead rather".split())
_SIGN = frozenset("until till when once whether".split())
_ENDS = frozenset(". ; : ! ? and then but".split()) | {"\n"}  # of what a "not" is about
_CLAUSE_ENDS = _ENDS | _SIGN | frozenset(", ( ) or for if to while so at".split())
_BEFORE_A_VERB = frozenset("now also either you can could may just simply first next".split())
_OR = frozenset("or alternatively otherwise".split())
_NOT_BOTH = _OR | frozenset("/ either both between whichever whatever choose one any optional".split())  # "milk and cream both work"
_ALSO_THINGS = frozenset("whisk ladle wrap dip garnish press drizzle puree".split())  # verbs that are a tool or a food as well
_ACTIONS, _ALSO_NOUNS = frozenset(_VERBS), frozenset(_ALSO_NOUNS)
# Words that only say more about a food or a tool. With another word beside them they do not prove that the choice is still there.
_LIKE = frozenset("""fresh dried dry frozen raw ripe large small medium big little hot cold warm cool heavy light thin thick soft firm sharp clean
    whole plain good nice favorite favourite regular deep shallow non""".split())
_NOT_LIKE = re.compile(r"(?:eed|bred|shred|red|pudding|icing|frosting|filling|topping|stuffing|shortening|dressing|seasoning|dumpling|ring|string|wing|king)$")
_SAME = {"yoghurt": "yogurt", "yoghourt": "yogurt", "stovetop": "stove", "cooktop": "stove", "refrigerator": "fridge", "refrigerate": "fridge", "refrigerated": "fridge",
         "freezer": "freeze", "chilli": "chili", "chile": "chili", "chillies": "chili", "chilies": "chili", "chiles": "chili"}
_MOST_WORDS, _MOST_ITEMS, _MOST_LISTS = 4, 12, 40  # of one choice, of one list, of one step


def _key(word: str) -> str:
    """"Loaves" is "loaf", "cookies" is "cookie"."""
    word = _SAME.get(word.lower(), word.lower())
    word = re.sub(r"ie$", "y", word) if len(word) > 4 else word
    return re.sub(r"f$", "v", root(word))


def _clean(text: str) -> str:
    text = _WEB.sub(lambda m: " " if "://" in m[0] or m[0].startswith("www.") or re.search(r"\.[a-z]{2,6}/", m[0]) else m[0], unicodedata.normalize("NFC", text or "").replace("’", "'"))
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
        """The same for the choice that starts at ``start``, behind "in a", "1 1/2 cups", "a scoop of", "you can use" and "for a vegan version,"."""
        if self.low[start:start + 1] == [","] or self.low[start:start + 1] in (["for"], ["if"]):
            start = next((i + 1 for i in range(start + 1, min(start + 10, len(self.low))) if self.low[i] == ","), start)
        if self.low[start:start + 1] == ["you"] and self.low[start + 1:start + 2] in (["can"], ["could"], ["may"], ["might"]):
            start += 2
        while start < len(self.low) and (self.low[start] in _LEAD or self.low[start] in _UNITS or self.in_number(start)
                                         or self.is_word(start) and self.low[start + 1:start + 2] == ["of"]):
            start += 1
        end = start
        while end - start < _MOST_WORDS and self.goes_on(end):
            if end > start and self.low[end] in _ACTIONS and self.goes_on(end + 1):
                break  # "or cream stir well"
            end += 1
        return start, end

    def in_number(self, i: int) -> bool:
        def digit(n: int) -> bool:
            return 0 <= n < len(self.low) and self.low[n].isnumeric()
        return digit(i) or digit(i - 1) and (self.low[i] in ("can", "cans") or self.low[i] in "/.,-–⁄" and digit(i + 1))

    def is_or(self, i: int) -> bool:
        return 0 <= i < len(self.low) - 1 and (self.low[i] == "or" or self.low[i] == "/" and self.is_word(i - 1) and self.is_word(i + 1))


def _a_clause(step: _Step, left: tuple[int, int], right: tuple[int, int]) -> bool:
    """"Grill the fish or bake it" is not a choice between "fish" and "bake". "Bake or fry the fish" is one between two words."""
    first, then = step.low[right[0]], step.low[right[1]:right[1] + 1]
    if left[0] < left[1] and step.low[left[1] - 1] in _ACTIONS:
        return False
    if then in (["it"], ["them"]):
        return True
    the = bool(then) and then[0] in _THE
    return first in _ACTIONS and (first not in _ALSO_THINGS or the) or first in _ALSO_NOUNS and the and right[1] - right[0] == 1


def _clauses(step: _Step, at: int, right: int) -> tuple[tuple[int, int], tuple[int, int]] | None:
    """Where the two things to do stand: "Grill the fish" and "bake it". ``at``: the "or"."""
    last = at - (step.low[at - 1] in (",", "(", ".", ";"))
    start = last
    while start > 0 and last - start < 20 and step.low[start - 1] not in _ENDS and step.low[start - 1] != ",":
        start -= 1
    if any(w in _NOT or w in _SIGN or w == "if" or w.endswith("n't") for w in step.low[start:last]) or any(
            a == "to" and b in _ACTIONS for a, b in zip(step.low[start:last], step.low[start + 1:last])):
        return None  # "until the edges brown or pull away"
    while start < last and (step.low[start] in _BEFORE_A_VERB or step.low[start].endswith("ly")):
        start += 1
    if start == last or step.low[start] not in _ACTIONS and step.low[start] not in _ALSO_NOUNS and step.low[start] != "use":
        return None
    end = right + 1
    while end < len(step.low) and end - right < 8 and step.low[end] not in _CLAUSE_ENDS and not step.low[end].isnumeric():
        end += 1
    return (start, next((i for i in range(start + 1, last) if step.low[i] in _CLAUSE_ENDS), last)), (right, end)


def _groups(step: _Step) -> tuple[list[list[tuple[int, int]]], list[tuple[tuple[int, int], tuple[int, int]]]]:
    """The choices of a step: (for each list of them, where each one stands; the pairs of things to do)."""
    out, clauses, i, first = [], [], 0, 0
    while i < len(step.low) and len(out) + len(clauses) < _MOST_LISTS:
        if not step.is_or(i):
            i += 1
            continue
        # "Bake in the oven. Or use an air fryer.", "knead for 10 minutes or use a mixer"
        alone = i == 0 or step.low[i] == "or" and (step.low[i - 1] in (".", ";", "\n") or step.low[i + 1] == "use")
        left = step.before(i - (i > 0 and step.low[i - 1] in (",", "(", ".", ";", "\n")), first)
        group, at, whole = [left] if left[0] < left[1] else [], i, True
        while len(group) < _MOST_ITEMS and step.is_or(at) or len(group) < _MOST_ITEMS and step.low[at:at + 1] == [","] and step.is_or(at + 1):
            at += step.low[at] == ","
            right = step.after(at + 1)
            if right[0] == right[1]:
                whole = whole and step.low[right[0] - 1:right[0]] == ["or"] and step.low[right[0]:right[0] + 1] == ["both"]
                at += 1
                break
            if _a_clause(step, group[-1] if group else left, right):
                if at and (pair := _clauses(step, at, right[0])):
                    clauses.append(pair)
                at = right[1]
                break
            if not group and not alone:  # "2 or 3 cups milk or cream"
                at += 1
                break
            group.append(right)
            at = right[1]
        if whole and group and left[0] < left[1]:
            start = left[0]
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
            whole = not _forbids(step, start, first)
        if whole and (len(group) > 1 or alone and group and left[0] == left[1]):
            out.append(group)
        i = max(at, i + 1)
        first = i if group else first
    return out, clauses


def _forbids(step: _Step, start: int, first: int) -> bool:
    """Is it "do not add a or b", or a sign: "until a or b"? Only what stands in the same part of the sentence."""
    a_verb = False
    for i in range(start - 1, max(first, start - 12) - 1, -1):
        word = step.low[i]
        if word in _ENDS or word == ",":
            return False
        if word in _NOT or word.endswith("n't") or not a_verb and (word in _SIGN or word == "if" and step.low[i + 1] in ("it", "they", "the", "too")):
            return True
        a_verb = a_verb or word in _ACTIONS  # "when the water boils add the penne or fusilli"
    return False


def _said(text: str) -> Counter:
    """What a text says, to look a choice up in: each word, each two words in a row, and "+airfryer" for "air fryer"."""
    words = [_parts([w]) if _WORD.match(w) else [""] for w in _TOKEN.findall(_clean(text))]
    flat = [p for some in words for p in some]
    keys = [_key(p) if p else "" for p in flat]
    out = Counter(k for k in keys if k)
    out.update(p for p in zip(keys, keys[1:]) if all(p))
    out.update("+" + _key(a + b) for a, b in zip(flat, flat[1:]) if a and b)
    return out


def _still_said(n: int, options: list[list[str]], old: Counter, new: Counter) -> bool:
    keys = [[_key(p) for p in o] for o in options]
    others = {k for m, some in enumerate(keys) if m != n for k in some}
    words = [(p, k) for p, k in zip(options[n], keys[n]) if k not in others]  # what makes it another one than the rest
    if not words or all(new[k] for _, k in words) or new[_key("".join(options[n]))] or all(new["+" + k] for _, k in words):
        return True
    if len(words) > 1:
        ends = [some[-1] for m, some in enumerate(keys) if m < n]
        if any(new[end, words[-1][1]] for end in ends):  # "red or white wine", now "red wine": "wine" was of both
            words = words[:-1]
        elif any(new[k, keys[m][0]] for _, k in words[:-1] for m in range(n + 1, len(keys))):
            words = words[-1:]  # "vanilla yogurt or pudding", now "vanilla pudding"
        like = [w for w in words if _describes(w[0])]
        if any(all(map(_describes, o)) for m, o in enumerate(options) if m != n) and like:
            words = like  # "fresh or frozen berries"
        else:
            words = [w for w in words if w not in like] or words
    if all(new[k] or new["+" + k] for _, k in words):
        return True
    # A part of it ("the tin" for "the muffin tin"), unless that word was there for something else: "melt the candy melt".
    return len(words) > 1 and any(new[k] > old[k] - 1 for _, k in words)


def _clause_gone(step: _Step, pair: tuple[tuple[int, int], tuple[int, int]], old: Counter, new: Counter) -> int | None:
    """Which of two things to do is not said any more: 0, 1 or None."""
    words = [[_key(p) for i in range(*part) if i == part[0] or step.goes_on(i) for p in _parts([step.words[i]])] for part in pair]
    if {"it", "them"} & set(step.low[slice(*pair[1])]):  # "grill the fish or bake it": the fish is in both
        words[0] = words[0][:1]
    own = [{k for k in some if k not in words[1 - n]} for n, some in enumerate(words)]
    gone = [n for n, some in enumerate(own) if some and not any(new[k] > old[k] - 1 for k in some)]
    return gone[0] if len(gone) == 1 else None


def _around(old_texts: list[str], new_texts: list[str], froms: list[list[int]] | None):
    """For each old step with a choice: (its place, the step, its choices, what it says, the new steps made of it, what the new steps say of it).
    Another new step counts only for what it says more than the other old steps did: "Grease the pan with oil" is not the "oil" of "butter or oil"."""
    now = now_all = was = was_all = None
    for n, text in enumerate(old_texts):
        step = _Step(text)
        groups, clauses = _groups(step)
        if not groups and not clauses:
            continue
        if now is None:
            now, was = [_said(t) for t in new_texts], [_said(t) for t in old_texts]
            now_all, was_all = (_sum(some) for some in (now, was))
        mine = [i for i in range(len(new_texts)) if froms is None or n + 1 in froms[i]]
        here = _sum([now[i] for i in mine])
        yield n, step, groups, clauses, was[n], [new_texts[i] for i in mine], here + ((now_all - here) - (was_all - was[n]))


def _sum(some: list[Counter]) -> Counter:
    out: Counter = Counter()
    for one in some:
        out.update(one)
    return out


def _ors(step: _Step) -> int:
    return sum(w in _OR or w == "/" and step.is_or(i) for i, w in enumerate(step.low))


def lost(old_texts: list[str], new_texts: list[str], froms: list[list[int]] | None = None) -> dict[int, list[str]]:
    """Place of an old step (from 0) -> the choices it gave that the new steps do not say. ``froms``: the numbers (from 1) of the
    old steps that each new step is made of; None when that is not known."""
    out: dict[int, list[str]] = {}
    for n, step, groups, clauses, old, mine, new in _around(old_texts, new_texts, froms):
        found = []
        fewer = sum(_ors(_Step(t)) for t in mine) < _ors(step)  # else something to do can be said with another verb: "or keep it for later"
        for group in groups:
            options = [_parts(step.words[a:b]) for a, b in group]
            gone = [m for m in range(len(group)) if not _still_said(m, options, old, new)]
            if len(gone) == len(group):  # all of them: only when the rest of the step is still there, so not when it is in another language now
                inside = {i for a, b in group for i in range(a, b)}
                if not any(new[_key(w)] for i, w in enumerate(step.low) if i not in inside and step.goes_on(i) and len(w) > 2):
                    continue
            found += [group[m] for m in gone if fewer or len(group) > 2 or step.low[group[m][0]] not in _ACTIONS]
        if fewer:
            found += [pair[m] for pair in clauses if (m := _clause_gone(step, pair, old, new)) is not None]
        if found:
            out[n] = list(dict.fromkeys(" ".join(step.words[slice(*part)]) for part in found))
    return out


def only_change(old_texts: list[str], new_texts: list[str], gone: list[str]) -> bool:
    """Do the new steps say the same in the same order, but for these choices? Capitals, points and words like "the" are no change."""
    if len(old_texts) != len(new_texts):
        return False
    less = {_key(p) for x in gone for p in _parts(_Step(x).words)}

    def rest(texts: list[str]) -> list[list[str]]:
        return [[k for w in _Step(t).words if _WORD.match(w) and w.lower() not in _THE | _OR | {"and", "both"} for p in _parts([w]) if (k := _key(p)) not in less] for t in texts]
    return rest(old_texts) == rest(new_texts)


def _keys(step: _Step, part: tuple[int, int]) -> set[str]:
    return {_key(p) for p in _parts(step.words[slice(*part)])}


def _ands(step: _Step) -> list[tuple[set[str], set[str], str, bool]]:
    """Each "milk and cream": (words before it, words behind it, as written, does the sentence say that it is a choice)."""
    out, start = [], 0
    for end in range(len(step.low) + 1):
        if end < len(step.low) and step.low[end] not in (".", "!", "?", ";", "\n"):
            continue
        a_choice = bool(_NOT_BOTH & set(step.low[start:end]))
        for i in range(start + 1, end - 1):
            if step.low[i] in ("and", "&"):
                left, right = step.before(i - (step.low[i - 1] == ","), start), step.after(i + 1)
                if not (right[1] < end and step.low[right[1]] in _THE):  # "add the milk and cream the butter"
                    out.append((_keys(step, left), _keys(step, right), " ".join(step.words[left[0]:right[1]]), a_choice))
        start = end + 1
    return out


def joined(old_texts: list[str], new_texts: list[str], froms: list[list[int]] | None = None) -> dict[int, list[str]]:
    """Place of an old step -> what was a choice there and is now both: "milk or cream", now "milk and cream"."""
    out: dict[int, list[str]] = {}
    for n, step, groups, _, _, mine, _ in _around(old_texts, new_texts, froms):
        new = [_Step(t) for t in mine]
        now, before = [x for s in new for x in _ands(s) if not x[3]], _ands(step)
        there = [[_keys(s, part) for part in g] for s in new for g in _groups(s)[0]] if now else []
        for group in groups if now else ():
            keys = [_keys(step, part) for part in group]
            keys = [some - set().union(*(x for m, x in enumerate(keys) if m != i)) for i, some in enumerate(keys)]

            def both(ands: list) -> str:
                for left, right, said, _ in ands:
                    a, b = ({m for m, some in enumerate(keys) if some & side} for side in (left, right))
                    if a and b and not a & b:
                        return said
                return ""
            if any(sum(any(k & x for x in g) for k in keys) > 1 for g in there) or both(before):
                continue
            if (said := both(now)) and said not in out.setdefault(n, []):
                out[n].append(said)
    return {n: some for n, some in out.items() if some}
