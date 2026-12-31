"""Which name did someone mean who wrote "oerio" or "cinamon"? By the letters only: no AI, and no network.

It only makes a guess for a person to look at. The shorter a word, the less may be different, because short names are close to each other by
chance: beet, beer and beef.
"""

from __future__ import annotations

import re
from typing import Iterable

from .catalog import normalize

MOST = 3  # names that are equally close
_WORDS = re.compile(r"[^\W\d_]+(?:['’-][^\W\d_]+)*")


def _distance(a: str, b: str, most: int) -> int:
    """Letters to add, leave out, change, or swap with the next one. ``most`` + 1: more than that."""
    before, row = [], list(range(len(b) + 1))
    for i, x in enumerate(a, 1):
        last, before, row = before, row, [i]
        for j, y in enumerate(b, 1):
            cost = min(before[j] + 1, row[j - 1] + 1, before[j - 1] + (x != y))
            if i > 1 and j > 1 and x == b[j - 2] and a[i - 2] == y:
                cost = min(cost, last[j - 2] + 1)
            row.append(cost)
        if min(row) > most:
            return most + 1
    return row[-1]


def _hard(name: str) -> str:
    return re.sub("[aeiouy ]", "", name)


def apart(a: str, b: str) -> int | None:
    """How far these two are from each other (both as ``normalize`` gives them), or None: too far to be a typing mistake."""
    if not a or not b or a[0] != b[0] and sorted(a[:2]) != sorted(b[:2]):
        return None
    letters = min(len(a.replace(" ", "")), len(b.replace(" ", "")))
    most = 0 if letters < 4 else 1 if letters < 6 else 2 if letters < 10 else 3
    if most == 1 and _hard(a) == _hard(b):  # "oerio": only its vowels are wrong
        most = 2
    if abs(len(a) - len(b)) > most:
        return None
    n = _distance(a, b, most)
    return n if n <= most else None


_ALIKE = (("ph", "f"), (r"c(?=[eiy])", "s"), ("z", "s"), ("ck|c|q", "k"), ("j", "g"), ("m", "n"))  # written for one another


def _sounds(name: str) -> str:
    for these, one in _ALIKE:
        name = re.sub(these, one, name)
    return re.sub(r"(.)\1+", r"\1", _hard(name))


def _slip(a: str, b: str) -> bool:
    """These two, close to each other, differ as by a typing mistake: in the vowels, a doubled letter, two that changed places, one consonant more
    or less, or one that sounds the same. Another consonant instead makes another word (bran and bean, cloves and chives), but in a long one."""
    a, b = sorted((a, b), key=len)
    x, y = _sounds(a), _sounds(b)
    if x == y or len(b) > len(a) and len(y) == len(x) + 1 and any(y[:n] + y[n + 1:] == x for n in range(len(y))):
        return True
    if len(x) == len(y) and any(x[:n] + x[n + 1:n + 2] + x[n:n + 1] + x[n + 2:] == y for n in range(len(x) - 1)):
        return True
    return min(len(a), len(b)) >= 7 and _distance(a, b, 1) == 1


def near(word: str, names: Iterable[tuple[str, str]]) -> list[str]:
    """``names``: (a name, what it stands for). What the closest ones stand for: more than one when they are equally close, [] when none is close."""
    mine, best, out = normalize(word), None, []
    for name, means in names:
        n = apart(mine, normalize(name))
        if n is None or n and not _slip(mine, normalize(name)) or best is not None and n > best:
            continue
        if best is None or n < best:
            best, out = n, []
        if means not in out:
            out.append(means)
    return out if len(out) <= MOST else []  # close to everything says nothing


def piece(text: str, names: Iterable[str]) -> str:
    """The words in the line that are one of these names with a typing mistake, just as they stand there, or "" when that is not certain."""
    words, found = list(_WORDS.finditer(text)), {}
    for name in names:
        n = len(normalize(name).split())
        for k in range(len(words) - n + 1 if n else 0):
            part = text[words[k].start():words[k + n - 1].end()]
            if len(normalize(part).split()) == n and (far := apart(normalize(part), normalize(name))) is not None:
                found[part] = min(far, found.get(part, far))
    best = [x for x, far in found.items() if far == min(found.values())]
    return best[0] if len(best) == 1 else ""
