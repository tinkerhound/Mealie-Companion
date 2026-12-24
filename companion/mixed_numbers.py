"""One and a half, however it is written: "1 1/2", "1-1/2", "1 and 1/2", "1 & ½", "1⁄2" with the slash of a printed fraction.

``joined`` gives the text with all of these as "1 1/2", every character still in its place, so that what is found in it can be
pointed at in the text itself. For ``measures``, ``step_times``, ``easy_values`` and ``servings``: they have to read the same number.
Where it is not certain that the two belong together ("step 2 and 1/2 cup") the text stays as it is, and ``left_open`` says so.
"""

from __future__ import annotations

import re

VULGAR = {"¼": 1 / 4, "½": 1 / 2, "¾": 3 / 4, "⅓": 1 / 3, "⅔": 2 / 3, "⅛": 1 / 8, "⅜": 3 / 8, "⅝": 5 / 8, "⅞": 7 / 8, "⅕": 1 / 5, "⅖": 2 / 5,
          "⅗": 3 / 5, "⅘": 4 / 5, "⅙": 1 / 6, "⅚": 5 / 6}
V = "[" + "".join(VULGAR) + "]"
_PARTS = {2: (1,), 3: (1, 2), 4: (1, 3), 5: (1, 2, 3, 4), 6: (1, 5), 8: (1, 3, 5, 7), 16: (1, 3, 5, 7, 9, 11, 13, 15)}
FRACTION = rf"(?:(?:{'|'.join(rf'{top}[ ]?/[ ]?{bottom}' for bottom, tops in _PARTS.items() for top in tops)})(?![\d/]|\.\d)|{V})"
NUMBER_WORDS = "one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve"

_SAME = str.maketrans({"⁄": "/", "∕": "/", "‐": "-", "‑": "-", "−": "-"})
_MIXED = re.compile(rf"(?<![\w.,/°º˚×-])(?<!/ )(\d{{1,2}})(\s+and\s+|\s*&\s*|[-–—])(?={FRACTION})", re.I)
_BETWEEN = re.compile(rf"(\bbetween\s+(?:about\s+)?(?:\d+\s+{FRACTION}|\d+\s?{V}|{FRACTION}|\d+(?:\.\d+)?)\s*(?:°|degrees)?\s+)and(?=\s+(?:\d|{V}))", re.I)
# The number is the name of something: "the dough from step 2 and 1/2 cup milk", "steps 1 and 2 and 1/2 cup milk"
_NAMED = re.compile(r"(?:\b(?:steps?|parts?|no\.?|numbers?|days?|notes?|gas|mark|levels?|settings?|speed|stages?|layers?|tips?|sections?|pages?|recipes?)|#)"
                    r"\s*(?:\d+\s*(?:,|&|\band\b|\bto\b|-)\s*)*$", re.I)
# "cut it in 2 and 1/2 cup of it ..." can be two things; "into 2 and 1/2 cups" can't
_LOOSE = re.compile(r"\b(?:in|into|by|for|of|serves|feeds|makes|the|these|those|first|last|other|all|both)\s+$", re.I)
_LIST = re.compile(r"(?<!\w)(?<!between )\d+\s*(?:,|\band|&)\s+$", re.I)  # "1 and 2 and 1/2 cups"
_MANY = re.compile(rf"(?:\s*(?:-|–|—|\bto\b|\bor\b)\s*(?:\d+\s+)?(?:{FRACTION}|\d+))?[\s-]*[^\W\d_]+s\b", re.I)
_AROUND = 60  # characters before a number that are looked at


def before(text: str, at: int) -> str:
    return text[max(at - _AROUND, 0):at]


def named(text: str, at: int) -> bool:
    """The number that starts here is the name of something: "step 2"."""
    return bool(_NAMED.search(before(text, at)))


def joined(text: str) -> str:
    text = text.translate(_SAME)

    def one(m: re.Match) -> str:
        if m[2].strip().lower() in ("and", "&"):
            behind = re.compile(FRACTION).match(text, m.end()).end()
            front = before(text, m.start())
            if named(text, m.start()) or _LIST.search(front) or _LOOSE.search(front) and not _MANY.match(text, behind):
                return m[0]
        return m[1] + " " * len(m[2])

    return _BETWEEN.sub(r"\1 - ", _MIXED.sub(one, text))


_COUNTS = {w: str(n) for n, w in enumerate(NUMBER_WORDS.split("|"), 1)}
_AND_A_HALF = r"\s+(?:and|und|&)\s+(?:an?|one)[\s-]half\b"
_SPOKEN = re.compile(rf"(?<![\w.,/-])(\d+|an?|{NUMBER_WORDS})(?:{_AND_A_HALF}|(\s+(?:hours?|hrs?|minutes?|mins?|days?)){_AND_A_HALF}"
                     r"(?=\s*(?:$|[.,;:!?)]|(?:until|at|or|on|in|over|then|more|longer|to|while|before|with|if|per|and)\b)))", re.I)


def spoken(text: str) -> str:
    """``joined``, and also "1 and a half hours", "one and a half cups" and "1 hour and a half" as "1 1/2". For ``easy_values``, which has
    to see that such a number was changed; the others have rules of their own for it (``measures`` gives it no size)."""
    text = joined(text)

    def one(m: re.Match) -> str:
        count, unit = m[1].lower(), m[2] or ""
        if named(text, m.start()) or not unit and count in ("a", "an"):
            return m[0]
        said = f"{_COUNTS.get(count, '1' if count in ('a', 'an') else count)} 1/2"
        return said + " " * (len(m[0]) - len(said) - len(unit)) + unit

    return _SPOKEN.sub(one, text)


_ENDS = rf"(?P<n>\d+|{V}|\b(?:{NUMBER_WORDS}|half|quarter)\b)[*_]*"
_AND = re.compile(rf"{_ENDS}\s*(?:\band\b|&|\+|\bplus\b|[-–—])\s*$", re.I)
_PLUS = re.compile(rf"(?:{_ENDS}\s*(?:\+|\bplus\b)|(?:\d/\d+|{V})\s*(?:\band\b|&))\s*$", re.I)
_BESIDE = re.compile(rf"(?:\d|{V})[*_]*\s*$")
_CODE = re.compile(r"&#?\w+;\s*$")  # "2 &amp; 1/2 cups", "1&nbsp;1/2 cups": left over from a web page
_TO = re.compile(rf"{_ENDS}\s*(?:°|\bdegrees\b)?\s*(?:\bto\b|\bor\b|[-–—])\s*$", re.I)


def left_open(text: str, at: int, fraction: bool) -> bool:
    """The number at this place of a ``joined`` text may be only the end of one: "one and | 1/2 cups", "1,5 to | 2 cups"."""
    front = before(text, at)
    if _CODE.search(front):
        return True
    if fraction and (_BESIDE.search(front) or (m := _AND.search(front)) and not (m["n"].isdigit() and named(front, m.start()))):
        return True
    return bool(_TO.search(front) or _PLUS.search(front) or re.search(rf"(?:\d|{V})\s*/\s*$", front) or re.search(r"\bbetween\s+\S+\s+and\s+$", front, re.I))
