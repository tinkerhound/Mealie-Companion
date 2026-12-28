"""The choices a step gives, and whether clearer steps still say each one.

"Add the milk, cream or yogurt" may not become "Add the milk or cream", nor "Add the milk, cream and yogurt". Read are "a or b",
"a, b or c", "a/b/c" and "do this or do that", in English. A choice counts as said in another order, with "/" as "or", as "loaf or
cake pan", and in another step when it moved there. Numbers, times, sizes, "or until" and "or so" are not read. When it is not
certain there is no alarm.

Also read: "one or two eggs", "or nothing at all", "(honey works as well)" and "until a toothpick or knife comes out clean".

``put_right`` is stricter, for CLEANUP_KEEP_CLEAR: there a choice stays word for word, also "2 hours or overnight" and "swap a for b".
"""

from __future__ import annotations

import re
import unicodedata
from collections import Counter
from dataclasses import dataclass

from .cleanup_checks import _MIXED, MEASURE_UNITS, NUMBER_WORDS, TIME_UNITS, _range_key, _whole, times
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
    """Without web addresses, and "and/or" is "or". Every letter that stays keeps its place."""
    text = _WEB.sub(lambda m: " " * len(m[0]) if "://" in m[0] or m[0].startswith("www.") or re.search(r"\.[a-z]{2,6}/", m[0]) else m[0], unicodedata.normalize("NFC", text or "").replace("’", "'"))
    return _AND_OR.sub(lambda m: "or".ljust(len(m[0])), text)


def _parts(words: list[str]) -> list[str]:
    return [p for w in words for p in w.lower().split("-") if p]


def _describes(word: str) -> bool:
    return word in _LIKE or len(word) > 4 and word.endswith(("ly", "ed", "ing")) and not _NOT_LIKE.search(word)


class _Step:
    def __init__(self, text: str):
        found = list(_TOKEN.finditer(_clean(text)))
        self.words, self.at = [m[0] for m in found], [m.span() for m in found]  # and where each one stands in the text
        self.low = [w.lower() for w in self.words]

    def is_word(self, i: int) -> bool:
        return 0 <= i < len(self.low) and len(self.low[i]) > 1 and bool(_WORD.match(self.low[i]))

    def goes_on(self, i: int) -> bool:
        return self.is_word(i) and self.low[i] not in _STOP and self.low[i] not in _UNITS

    def goes_on_after(self, i: int) -> bool:
        """Does something to choose stand here, maybe behind "the"?"""
        while i < len(self.low) and self.low[i] in _THE:
            i += 1
        return self.goes_on(i)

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
            if not whole and (end := _things_of_a_sign(step, group)):
                group[-1], whole = (group[-1][0], end), True
        if whole and (len(group) > 1 or alone and group and left[0] == left[1]):
            out.append(group)
        i = max(at, i + 1)
        first = i if group else first
    return out, clauses


_SIGN_VERBS = frozenset("is are has have can comes come looks look feels feel turns turn reaches reach reads registers starts start begins begin runs run slides slide".split())


def _things_of_a_sign(step: _Step, group: list[tuple[int, int]]) -> int:
    """"until a toothpick or knife inserted into the center comes out clean": two things in front of the verb, so a choice. Where the last
    one ends ("knife"), or 0. Not for "until soft or tender" or "until golden or 5 minutes"."""
    sign, (start, end) = group[0][0] - 1, group[-1]
    if sign < 1 or step.low[sign] not in ("a", "an", "the", "your") or step.low[sign - 1] not in _SIGN:
        return 0
    verb = next((i for i in range(start, min(end + 8, len(step.low))) if step.low[i] in _SIGN_VERBS or i >= end and step.low[i] in _CLAUSE_ENDS - {"at", "to"} | {")"}), start)
    if verb == start or step.low[verb] not in _SIGN_VERBS:
        return 0
    end = min(end, verb)
    while end - start > 1 and _describes(step.low[end - 1]):
        end -= 1
    return end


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
            need_not = any(_NEED_NOT.search(t) for t in mine)  # "or leave it out", now "optional"
            found += [pair[m] for pair in clauses if (m := _clause_gone(step, pair, old, new)) is not None
                      and not (need_not and _OR_NOT.fullmatch("or " + " ".join(step.words[slice(*pair[m])])))]
        if found:
            out[n] = list(dict.fromkeys(" ".join(step.words[slice(*part)]) for part in found))
    for n, more in _others_lost(old_texts, new_texts, froms).items():
        out[n] = list(dict.fromkeys([*out.get(n, []), *more]))
    return out


# "or nothing at all": leaving it out is a choice too. And what says the same.
_OR_NOT = re.compile(r"\bor\s+(?:just\s+|simply\s+)?((?:nothing|none)(?:\s+at\s+all)?|leave\s+(?:it|them|that|this)\s+(?:out|off)|(?:skip|omit)\s+(?:it|them|that|this))"
                     r"(?=\s*(?:[.,;:!?)\n]|$|(?:if|altogether|completely|entirely)\b))", re.I)
_NEED_NOT = re.compile(r"\b(?:nothing|none|skip\w*|omit\w*|(?:leav\w+|left)\s+(?:\w+\s+){0,4}(?:out|off)|optional\w*|or\s+(?:\w+\s+){0,3}(?:without|no)|(?:don't|do\s+not)\s+(?:add|use)\s+(?:any|it|them)|plain|as\s+is|or\s+not"
                       r"|if\s+(?:desired|(?:you\s+|you'd\s+)?(?:like|want|wish|prefer|using)))\b", re.I)
_WORKS_TOO = re.compile(r"\(\s*(?:or\s+)?([^\W\d_][^().;:!?\n]{1,40}?)\s+(?:also\s+works?|works?\s+(?:just\s+)?(?:as\s+well|too|also|fine|great|well)(?:\s+too)?"
                        r"|(?:will|would)\s+(?:also\s+work|(?:work|do)\s+(?:as\s+well|too|fine))|(?:is|are)\s+(?:fine|ok|okay|good|great)\s+(?:as\s+well|too|also))\s*[.!]?\s*\)", re.I)
_STILL_A_CHOICE = re.compile(r"\b(?:or|works?|instead|substitut\w*|swap\w*|replac\w*|too|also|well|fine|okay|ok|can|could|may|might|optional\w*|if|alternativ\w*)\b|/", re.I)
_NO_THING = frozenset("it this that they these those which both either one you we i".split())
_TO = r"[\s,(]*(?:(?:-|–|—|\b(?:to|or|maybe|perhaps|even|up)\b)[\s,]*){1,3}"
_ONE_OR_TWO = re.compile(rf"(?<![\w.,/-])({_MIXED}){_TO}({_MIXED})(?![\d/])", re.I)
# "a tablespoon or two", but not "a banana or two eggs"
_A_FEW_OR_TWO = re.compile(rf"\b(?:an?|one|1)\s+([^\W\d_]+)[\s,(]+(?:or|maybe|perhaps)(?:\s+even)?\s+(two|three|2|3)(?=\s*(?:[^\w\s]|$|(?:{'|'.join(sorted(_STOP))})\b))", re.I)
_ONE_AMOUNT = re.compile(rf"(?<![\w.,/-])({_MIXED}|an?\b)(?![\d/])", re.I)
_NO_COUNT = frozenset(TIME_UNITS) | frozenset("degree degrees night nights week weeks month months".split())
_NEXT_WORDS = re.compile(r"[\s-]*((?:[^\W\d_]+[\s-]*){1,3})")


def _others_lost(old_texts: list[str], new_texts: list[str], froms: list[list[int]] | None) -> dict[int, list[str]]:
    """As ``lost``, for the choices that are not "a or b" between two things."""
    out: dict[int, list[str]] = {}
    old = [_clean(t) for t in old_texts]
    if not any(p.search(t) for t in old for p in (_OR_NOT, _WORKS_TOO, _ONE_OR_TWO, _A_FEW_OR_TWO)):
        return out
    new = [_clean(t) for t in new_texts]
    was, now = [_said(t) for t in old], [_said(t) for t in new]
    was_all, now_all, ranges = _sum(was), _sum(now), None
    for n, text in enumerate(old):
        mine = [i for i in range(len(new)) if froms is None or n + 1 in froms[i]]
        here = _sum([now[i] for i in mine])
        said, found = here + ((now_all - here) - (was_all - was[n])), []
        if (m := _OR_NOT.search(text)) and not any(_NEED_NOT.search(new[i]) for i in mine) and sum(bool(_OR_NOT.search(t)) for t in new) < sum(bool(_OR_NOT.search(t)) for t in old):
            found.append(m[1])
        parts = None
        for m in {m[0]: m for m in _WORKS_TOO.finditer(text)}.values():
            words = [p for p in _parts(m[1].split()) if p not in _STOP]
            keys = [_key(p) for p in words if not _describes(p)] or [_key(p) for p in words]
            if len(words) > 4 or not keys or _NO_THING & set(m[1].lower().split()):
                continue
            if any(said[k] > was[n][k] - 1 for k in keys):
                parts = parts or [(set(_said(x)), bool(_STILL_A_CHOICE.search(x))) for i in mine for x in re.split(r"[.;!?\n]", new[i])]
                if not _now_a_must({_key(p) for p in words}, was[n], parts):
                    continue
            found.append(m[1])
        if _ONE_OR_TWO.search(text) or _A_FEW_OR_TWO.search(text):
            ranges = ranges or ([_amounts(t) for t in old], [_amounts(t) for t in new])
            both, ones = ranges[0][n]
            left = _sum([ranges[1][i][1] for i in mine])
            for values, words, written in both:
                there, before = (sum(values == v and bool(words & w) for some, _ in side for v, w, _ in some) for side in (ranges[1], ranges[0]))
                if there < before and not any(values == v and words & w for i in mine for v, w, _ in ranges[1][i][0]) and any(left[v, w] > ones[v, w] for v in values for w in words):
                    found.append(next((m[0] for m in _A_FEW_OR_TWO.finditer(text) if _key(m[1]) in words), written))
        if found:
            out[n] = found
    return out


def _now_a_must(keys: set[str], old: Counter, parts: list[tuple[set, bool]]) -> bool:
    """Do the new steps say "Add a fresh chili." for "(a fresh chili works too)"? Not when the step asks for one as well. ``parts``: what each
    new sentence says, and whether it still sounds like a choice."""
    there = [i for i, (said, _) in enumerate(parts) if keys <= said]
    return bool(there) and any(old[k] < 2 for k in keys) and not any(choice for i in there for _, choice in parts[i:i + 2])


def _amounts(text: str) -> tuple[list[tuple[frozenset, set[str], str]], Counter]:
    """(Each "one or two eggs": its numbers, what it is of, as written; how often each other number stands before each thing). Without times
    and temperatures: cleanup_checks looks after those."""
    text = _whole(_A_FEW_OR_TWO.sub(r"one or \2 \1", text))
    both, ones, taken = [], Counter(), []

    def of(end: int) -> list[str]:
        words = _NEXT_WORDS.match(text, end)
        words = re.findall(r"[^\W\d_]+", words[1].lower()) if words else []
        words = words[:next((i for i, w in enumerate(words) if w in _STOP), len(words))]
        return [] if words and words[0] in _NO_COUNT else words

    def things(words: list[str]) -> set[str]:
        return {_key(w) for w in words if not _describes(w)}

    for m in _ONE_OR_TWO.finditer(text):
        taken.append(m.span())
        words, values = of(m.end()), frozenset(_range_key(m[1]) + _range_key(m[2]))
        if things(words) and len(values) == 2 and len(both) < _MOST_LISTS:
            both.append((values, things(words), f"{m[0]} {' '.join(words)}"))
    at = 0
    for m in _ONE_AMOUNT.finditer(text):
        while at < len(taken) and taken[at][1] <= m.start():
            at += 1
        if at < len(taken) and taken[at][0] <= m.start():
            continue
        value = 1 if m[1].lower() in ("a", "an") else _range_key(m[1])[0]
        ones.update((value, w) for w in things(of(m.end())))
    return both, ones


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


def made_a_choice(old_texts: list[str], new_texts: list[str], froms: list[list[int]] | None = None) -> dict[int, list[str]]:
    """The other way round than ``joined``: place of an old step -> what was both there and is a choice now, "salt and pepper", now "salt or pepper"."""
    out: dict[int, list[str]] = {}
    new = [_Step(t) for t in new_texts]
    groups = [[[s, g, [_keys(s, part) for part in g]] for g in _groups(s)[0] if len(g) > 1] for s in new]
    if not any(groups):
        return out
    old = [_Step(t) for t in old_texts]
    choice = [_keys(s, part) for s in old for g in _groups(s)[0] for part in g]
    for n, step in enumerate(old):
        still = [x[:2] for i, s in enumerate(new) if froms is None or n + 1 in froms[i] for x in _ands(s)]  # "salt and pepper. Add more salt or pepper if needed"
        ands = [x for x in _ands(step) if not x[3] and x[:2] not in still]
        for s, group, keys in (g for i, some in enumerate(groups) if froms is None or n + 1 in froms[i] for g in some) if ands else ():
            if (_NOT | _SIGN | {"if", "any", "whether"}) & set(s.low[max(0, group[0][0] - 8):group[0][0]]):
                continue  # "if you see lumps or bubbles"
            for left, right, *_ in ands:
                a, b = ([m for m, some in enumerate(keys) if some == side] for side in (left, right))
                if a and b and a != b and not any(left & x or right & x for x in choice):
                    out.setdefault(n, []).append(" ".join(s.words[group[0][0]:group[-1][1]]).replace(" ,", ","))
                    break
    return {n: list(dict.fromkeys(x)) for n, x in out.items()}


# --- word for word -------------------------------------------------------------------------

_A_TIME = (rf"(?:\d[\d.,/]*|a\s+few|an?|several|{'|'.join(map(re.escape, NUMBER_WORDS))})(?:\s*(?:-|–|to)\s*\d+)?\s*-?\s*"
           r"(?:seconds?|secs?|minutes?|mins?|hours?|hrs?|days?|nights?|weeks?|months?)")
_TIME_CHOICE = re.compile(rf"\b(?P<a>{_A_TIME}|overnight),?\s+or\s+(?:(?:up\s+to|even|at\s+least|for|as\s+long\s+as|preferably|better|better\s+yet)\s+){{0,2}}"
                          rf"(?P<b>{_A_TIME}|overnight|longer|more)\b", re.I)
# What says when the second one is meant: "or margarine for a vegan version", "or stock if you have it".
_FOR_WHOM = re.compile(r",?\s+(?:for\s+(?:an?\s+)?(?:[\w'-]+\s+){0,3}(?:version|option|diet|alternative|taste|flavou?r|result|texture|crust|twist|kick|meal|dish|dessert)"
                       r"|to\s+(?:make|keep)\s+(?:it|this|them)\s+[\w'-]+|if\s+(?:desired|preferred|needed|(?:you\s+)?(?:like|want|prefer|wish|using|have)(?:\s+(?:it|one|some|that|them))?))\b", re.I)
_SWAPS = {"substitute": ("for", "with", "by"), "swap": ("for", "with"), "replace": ("with", "by")}
FILLER = frozenset("ok okay now just here please though first today right really next okey alright yeah lol".split())
_COUNTS = frozenset(NUMBER_WORDS) | frozenset("some any your my this that these those another extra additional each both".split())  # these belong to one of the things
_NO_OPTION = _THE | _OR | {"and", "either", "both", "/"}


@dataclass
class _Phrase:
    """A choice as it is written: where it starts and ends, and the things to choose from. Only a "list" ("a, b or c") may be put back in its place."""
    start: int
    end: int
    parts: list[str]
    before: str  # the word before it
    kind: str  # list, alone, time or swap
    tail: str = ""  # "for a vegan version"


def _phrases(text: str) -> list[_Phrase]:
    step, clean = _Step(text), _clean(text)

    def phrase(first: int, last: int, parts: list[tuple[int, int]], kind: str) -> _Phrase:
        a, b = parts[-1]
        while b - a > 1 and b == last and (step.low[b - 1] in FILLER or step.low[b - 1].endswith("ly")):
            b = last = b - 1  # "or yogurt ok"
        parts = [*parts[:-1], (a, b)]
        start, end = step.at[first][0], step.at[last - 1][1]
        more = _FOR_WHOM.match(clean, end)
        end = _closed(clean, start, more.end() if more else end)  # "cream (or milk)"
        return _Phrase(start, end, [" ".join(step.words[a:b]) for a, b in parts], step.low[first - 1] if first else "", kind, more[0] if more else "")

    groups, clauses = _groups(step)
    out = []
    for g in groups:
        first = g[0][0]
        if len(g) == 1:  # "Or use an air fryer."
            first = next((i for i in range(first, max(-1, first - 8), -1) if step.low[i] == "or"), first)
        out.append(phrase(first, g[-1][1], g, "list" if len(g) > 1 else "alone"))
    out += [phrase(a[0], b[1], [a, b], "alone") for a, b in clauses]
    out += [_Phrase(*m.span(), [m["a"], m["b"]], "", "time") for m in _TIME_CHOICE.finditer(clean)]
    for i, word in enumerate(step.low):
        if word == "instead" and step.low[i + 1:i + 2] == ["of"] and step.goes_on_after(i + 2):
            left, right = step.before(i, 0), step.after(i + 2)
            if left[0] < left[1]:
                out.append(phrase(left[0], right[1], [left, right], "swap"))
            elif step.low[right[1]:right[1] + 1] == [","] and step.low[right[1] + 1:right[1] + 2] and right[1] + 2 < len(step.low):  # "Instead of beef, use lentils"
                other = step.after(right[1] + 2)
                if other[0] < other[1]:
                    out.append(phrase(i, other[1], [right, other], "swap"))
        elif word in _SWAPS and step.goes_on_after(i + 1):
            a = step.after(i + 1)
            if a[0] < a[1] and step.low[a[1]:a[1] + 1] and step.low[a[1]] in _SWAPS[word] and step.goes_on_after(a[1] + 1):
                b = step.after(a[1] + 1)
                out.append(phrase(i, b[1], [a, b], "swap"))
    return out


def _closed(text: str, start: int, end: int) -> int:
    """``end``, or behind the ")" that comes next when it belongs to a "(" in between."""
    more = re.compile(r"\s*\)").match(text, end) if text.count("(", start, end) > text.count(")", start, end) else None
    return more.end() if more else end


def options(text: str) -> list[str]:
    """What a step gives to choose from: "milk", "cream", "yogurt"."""
    return [p for phrase in _phrases(text) for p in phrase.parts]


def whole(text: str, part: str) -> str:
    """The choice that ``part`` belongs to, as the step writes it: "milk, cream or yogurt" for "yogurt"."""
    clean = _clean(text)
    if found := next((clean[p.start:p.end] for p in _phrases(text) if any(part.startswith(x) for x in p.parts)), ""):
        return found
    end = clean.find(part) + len(part)  # "top it with nuts or nothing at all"
    start = max(clean.rfind(sign, 0, end - len(part)) + 1 for sign in ".;!?\n")
    if clean.count("(", start, end) > clean.count(")", start, end):
        end = max(end, clean.find(")", end, end + 40) + 1)  # "(honey works as well)"
    return clean[start:end].strip() if part in clean and end - start < 120 else part


def slashes(text: str) -> int:
    """How many choices are written with "/": one for "milk/cream/yogurt"."""
    step = _Step(text)
    return sum(w == "/" and step.is_or(i) and not (i > 1 and step.low[i - 2] == "/") for i, w in enumerate(step.low))


def cut_up(text: str, new_texts: list[str]) -> list[str]:
    """The "a, b or c" of a step that no new text gives as a whole, while its parts stand in more than one: "Add the milk." and "Add the cream
    or yogurt." reads as if the milk always goes in. For "grill the fish or bake it" two texts are fine."""
    step, found = _Step(text), []
    groups = [g for g in _groups(step)[0] if len(g) > 1 and not {".", "!", "?", "\n"} & set(step.low[g[0][0]:g[-1][1]])]  # not over two sentences
    said = [_said(t) for t in new_texts] if groups else []
    for group in groups:
        words = [_parts(step.words[a:b]) for a, b in group]
        once, everything = _said(" ".join(p for some in words for p in some)), _sum(said)
        there = [m for m in range(len(group)) if _still_said(m, words, once, everything)]  # the others are for ``lost``
        if len(there) > 1 and not any(all(_still_said(m, words, once, one) for m in there) for one in said):
            found.append(whole(text, " ".join(step.words[slice(*group[0])])))
    return found


def _tokens(text: str) -> list[tuple[str, int, int]]:
    return [(m[0].lower(), *m.span()) for m in _TOKEN.finditer(text.replace("’", "'")) if m[0] != "\n"]


def _stands_in(phrase: str, text: str, commas: bool = True) -> bool:
    """Word for word: only capitals and spaces may differ, and without ``commas`` those as well."""
    want, there = ([t[0] for t in _tokens(x) if commas or t[0] != ","] for x in (phrase, text))
    return any(there[i:i + len(want)] == want for i in range(len(there) - len(want) + 1))


def _is_there(phrase: _Phrase, words: str, text: str) -> bool:
    """A comma more or less is the same choice, and so is "If you want, swap a for b" for "swap a for b if you want"."""
    if _stands_in(words, text, False):
        return True
    front = phrase.kind == "swap" and phrase.tail.strip(" ,").lower().startswith("if ") and words.endswith(phrase.tail)
    return front and any(_stands_in(f"{phrase.tail} {can} {words.removesuffix(phrase.tail)}", text, False) for can in ("", "you can"))


def _bag(phrase: str) -> Counter:
    return Counter(_key(p) for w, *_ in _tokens(_clean(phrase)) if w not in _NO_OPTION and w not in ",()" for p in (_parts([w]) if _WORD.match(w) else [w]))


def _places(words: str, tail: str, text: str) -> list[tuple[int, int, str]]:
    """Where a text gives the same choice in another order, or with "/" as "or": (start, end, the word before it). Nothing but the words of
    the choice may stand in between, and ``tail`` ("for a vegan version") still belongs to the last one."""
    clean = _clean(text)
    want, there, end = _bag(words), _tokens(clean), [t[0] for t in _tokens(tail) if t[0] not in ",()"]
    out = []
    for i, (word, start, _) in enumerate(there):
        if not _bag(word):
            continue
        some, an_or = Counter(), False
        for j in range(i, min(len(there), i + 40)):
            bag = _bag(there[j][0])
            an_or = an_or or there[j][0] in ("or", "/")
            some += bag
            if some - want or not bag and there[j][0] not in _NO_OPTION and there[j][0] not in ",()":
                break
            if some == want:
                said = [t[0] for t in there[i:j + 1] if t[0] not in ",()"]
                if an_or and (not end or said[-len(end):] == end):  # also "butter or margarine (for a vegan version)"
                    out.append((start, _closed(clean, start, there[j][2]), there[i - 1][0] if i else ""))
                break
    return out


def _in_its_place(old: str, phrase: _Phrase, new: str, there: tuple[int, int, str]) -> str | None:
    """``new`` with the old words of the choice where it has its own. None when the sentence might not be right then."""
    a = ("a", "an")
    start, end, before = there
    words, now = old[phrase.start:phrase.end], new[start:end]
    if any(t.count("(") != t.count(")") for t in (words, now)):
        return None
    if before != phrase.before and (_COUNTS & {before, phrase.before} or phrase.before in a and _WORD.match(before) and before not in (*a, "the") or _COUNTS.union(a) & {t[0] for t in _tokens(words)}):
        return None  # "a lid or some foil", "one large dish or two small ones"
    if before != phrase.before and (before in a or before in _NOT_BOTH or _WORD.match(before) and before not in _STOP | _ACTIONS | _ALSO_NOUNS):
        return None  # "in an oiled muffin tin or loaf pan"
    step = _Step(new)
    if (after := next((i for i, (at, _) in enumerate(step.at) if at >= end), None)) is not None and step.goes_on(after) and not _describes(step.low[after]) and step.low[after] not in FILLER or re.match(r"\s*(?:ones?|\d)\b", new[end:], re.I):
        return None  # "beef or chicken broth" for "chicken or beef"
    at_start = not new[:start].strip() or new[:start].rstrip()[-1] in ".!?:"
    if at_start:
        words = words[:1].upper() + words[1:]
    elif words[0].isupper() and phrase.before in ("", ".", "!", "?", ":", "\n"):  # it was the first word of a sentence: is it a name?
        if not re.search(rf"(?<!\w){re.escape(words.split()[0].strip(',').lower())}\b", now):
            return None
        words = words[0].lower() + words[1:]
    if phrase.tail and re.search(r",\s*or\b", words) and old[phrase.end:phrase.end + 1] == "," and re.match(r"\s+\w", new[end:]):
        words += ","  # "the butter, or margarine for a vegan version, and mix"
    return new[:start] + words + new[end:]


def put_right(old_texts: list[str], new_texts: list[str], froms: list[list[int]]) -> tuple[list[str], dict[int, list[str]]]:
    """(The new steps with each choice in the old words again, where it is only written differently and stands in one clear place;
    place of an old step -> the parts that are gone, for one whose choice is still not there word for word. An empty list: nothing is
    gone, it only is written in another way)."""
    new, wrong = [unicodedata.normalize("NFC", t) for t in new_texts], {}
    for n, text in enumerate(old_texts):
        text = unicodedata.normalize("NFC", text)
        mine = [i for i in range(len(new)) if n + 1 in froms[i]]
        if any(new[i].strip() == text.strip() for i in mine):
            continue
        phrases = _phrases(text)
        for phrase in phrases:
            words = text[phrase.start:phrase.end]
            if phrase.kind != "list" or any(_stands_in(words, new[i]) for i in mine):
                continue
            there = [(i, at) for i in mine for at in _places(words, phrase.tail, new[i])]
            if len(there) == 1 and (better := _in_its_place(text, phrase, new[there[0][0]], there[0][1])):
                new[there[0][0]] = better
        for phrase in phrases:
            words = text[phrase.start:phrase.end]
            if not any(_is_there(phrase, words, new[i]) for i in mine) and not 0 < sum(_is_there(phrase, words, t) for t in old_texts) <= sum(_is_there(phrase, words, t) for t in new):  # it moved
                wrong.setdefault(n, []).extend(_missing(phrase, " ".join(new[i] for i in mine)))
    return [now if now != unicodedata.normalize("NFC", t) else t for now, t in zip(new, new_texts)], {n: list(dict.fromkeys(x)) for n, x in wrong.items()}


def _missing(phrase: _Phrase, new: str) -> list[str]:
    """The parts of "2 hours or overnight" or "swap a for b" that are not said any more. For the other kinds ``lost`` knows that."""
    if phrase.kind == "time":
        return [p for p in phrase.parts if (not times(p) <= times(new) if times(p) else not re.search(rf"\b{re.escape(p)}\b", new, re.I))]
    said = _said(new)
    return [p for p in phrase.parts if not all(said[_key(w)] for w in _parts(p.split()))] if phrase.kind == "swap" else []
