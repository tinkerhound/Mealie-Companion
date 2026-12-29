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
_MIXED = re.compile(rf"(?<![\w.,/°º˚×-])(?<!/ )(\d{{1,2}})(\s+and\s+(?:an?\s+)?|\s*&\s*|[-–—])(?={FRACTION})", re.I)
_BETWEEN = re.compile(rf"(\bbetween\s+(?:about\s+)?(?:\d+\s+{FRACTION}|\d+\s?{V}|{FRACTION}|\d+(?:\.\d+)?)\s*(?:°|degrees)?\s+)and(?=\s+(?:\d|{V}))", re.I)
# The number is the name of something: "the dough from step 2 and 1/2 cup milk", "steps 1 and 2 and 1/2 cup milk"
_NAMED = re.compile(r"(?:\b(?:steps?|parts?|no\.?|numbers?|days?|notes?|gas|mark|levels?|settings?|speed|stages?|layers?|tips?|sections?|pages?|recipes?)|#)"
                    r"\s*(?:\d+\s*(?:,|&|\band\b|\bto\b|-)\s*)*$", re.I)
# Also names, but as often what the amount is for: "stir batch 2 and 1/2 cup milk", "grease pan 1 and 1/2 tbsp". So then it is neither. With one
# of these words in front it is no name: "each side 2 and 1/2 minutes".
_MAYBE_NAMED = re.compile(r"(?<!\beach )(?<!\bper )(?<!\bevery )(?<!\bother )(?<!\bfirst )(?<!\bsecond )(?<!\bone )(?<!\bboth )(?<!\ba )(?<!\ban )(?<!\bthe )"
                          r"\b(?:batch(?:es)?|bowls?|bags?|mixtures?|burners?|racks?|items?|groups?|pans?|trays?|shel(?:f|ves)|zones?|jars?|containers?|sides?|hal(?:f|ves))"
                          r"\s*(?:\d+\s*(?:,|&|\band\b|\bto\b|-)\s*)*$", re.I)
# "2 and 1/2 cup": one number has "cups", so with a single one it may be two things. It is one where nothing stands in front that the 2 can
# belong to, or a word that asks for an amount, or the start of a range.
_SINGLE = re.compile(rf"(?:\s*(?:-|–|—|\bto\b|\bor\b)\s*(?:\d+\s+)?(?:{FRACTION}|\d+))?[\s-]*(?:fluid\s+)?(?:cup|pint|quart|gallon|pound|ounce|inch|teaspoon|tablespoon|stick|"
                     r"gram|kilogram|kilo|(?:milli|deci)?lit(?:er|re)|(?:centi|milli)met(?:er|re)|hour|minute|second|day)\b", re.I)
_ASKS = re.compile(rf"(?:(?:^|\n)\s*(?:[-*•(]\s*|\d+[.)]\s+)?|\b(?:add|use|with|about|around|approximately|another|additional|extra|remaining|plus|an?|pour|measure|reserve|"
                   rf"bake|cook|simmer|chill|rest)\s+|(?:\d|{V})\s*(?:-|–|—|\bto\b|\bor\b)\s*|\bbetween\s+\S+(?:\s+{FRACTION})?\s+(?:and|-)\s+)$", re.I)
# "cut it in 2 and 1/2 cup of it ..." can be two things; "into 2 and 1/2 cups" can't
_LOOSE = re.compile(r"\b(?:in|into|by|for|of|serves|feeds|makes|the|these|those|first|last|other|all|both)\s+$", re.I)
_LIST = re.compile(r"(?<!\w)(?<!between )\d+\s*(?:,|\band|&)\s+$", re.I)  # "1 and 2 and 1/2 cups"
_MANY = re.compile(rf"(?:\s*(?:-|–|—|\bto\b|\bor\b)\s*(?:\d+\s+)?(?:{FRACTION}|\d+))?[\s-]*[^\W\d_]+s\b", re.I)
_AROUND = 60  # characters before a number that are looked at
# Bold, a link, an HTML tag, a character that can't be seen: they can stand between the two parts of one number.
_MARK = re.compile(r"</?[a-z][^<>]*>|\[(?=[^\[\]]*\]\([^()\s]*[/.#:])|\](?=\()(?:\([^()\s]*[/.#:][^()\s]*(?:\s+\"[^\"()]*\")?\))|[*_`]+|~~|[\u200b-\u200f\u2060\ufeff\u00ad]", re.I)


def unmarked(text: str) -> str:
    """The text with spaces for its marks, every character still in its place."""
    return _MARK.sub(lambda m: " " * len(m[0]), text)


def before(text: str, at: int) -> str:
    return re.sub(r"[^\S\n]+", " ", text[max(at - 10 * _AROUND, 0):at])[-_AROUND:]


def named(text: str, at: int) -> bool:
    """The number that starts here is the name of something, or may be: "step 2", "batch 2"."""
    return _surely_named(text, at) or bool(re.compile(r"\d(?!\d)").match(text, at) and _MAYBE_NAMED.search(before(text, at)))


def _surely_named(text: str, at: int) -> bool:
    return bool(_NAMED.search(before(text, at)))


def joined(text: str) -> str:
    text = text.translate(_SAME)

    def one(m: re.Match) -> str:
        if m[2].strip().lower()[:3] in ("and", "&"):
            behind = re.compile(FRACTION).match(text, m.end()).end()
            front = before(text, m.start())
            if re.search(r"and\s+an?\s+$", m[2], re.I) and not _MANY.match(text, behind):
                return m[0]  # "beat 2 and a 1/2 cup of milk"
            if named(text, m.start()) or _LIST.search(front) or _LOOSE.search(front) and not _MANY.match(text, behind):
                return m[0]
            if _SINGLE.match(text, behind) and not _ASKS.search(front):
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


# Another number and only this in between, "one and | 1/2", "1 adn a scant | 1/2", "3 up to | 4": the two may be one amount.
_LITTLE = r"(?:[and]{1,4}|plus|to|or|up|even|maybe|about|around|roughly|almost|nearly|just|another|scant|good|full|level|rounded|generous|heap(?:ed|ing))"
_FIRST = re.compile(rf"(?P<n>\d+|{V}|(?<![^\W_])(?:{NUMBER_WORDS}|half|quarter)(?:(?![^\W_])|(?=and(?![^\W_]))))"
                    rf"(?P<between>(?:and(?![^\W_]))?(?:[\s,&+–—-]|°|(?<![^\W\d_])(?:{_LITTLE}|degrees)(?![^\W_]))*)$", re.I)
_RANGES = re.compile(r"[+–—-]|\b(?:to|or|up|plus)\b", re.I)
_CODE = re.compile(r"&#?\w+;\s*$")  # "2 &amp; 1/2 cups", "1&nbsp;1/2 cups": left over from a web page
_LISTED = re.compile(r"(?:^|\n)\s*\d+\s*\.\s+$")  # "1. 2 cups flour"


def left_open(text: str, at: int, fraction: bool) -> bool:
    """The number at this place of a ``joined`` text may be only the end of one: "one and | 1/2 cups", "1,5 to | 2 cups", "1. | 5 cups"."""
    front = before(text, at)
    if _CODE.search(front) or re.search(rf"(?:\d|{V})\s*/\s*$", front) or re.search(r"\bbetween\s+\S+\s+and\s+$", front, re.I):
        return True
    if (m := re.search(r"(?<![\w.,])\d{1,2}\s*[.,]\s+$", front)) and not _surely_named(front, m.start()):
        return not _LISTED.search(front) or not fraction and bool(re.compile(r"(?:5|25|50|75)(?!\d|\s*[/-])").match(text, at))
    if not (m := _FIRST.search(front)):
        return False
    between = m["between"]
    if _RANGES.search(between):
        return True
    if re.search(rf"\d/\d+\s*$|{V}$", front[:m.end("n")]) and re.search(r"[a-z&]", between, re.I):  # "1/2 and | 2 cups"
        return True
    if not between.strip() and m["n"].isalpha():  # "one 1/2-inch piece", but "one 1/2 cups"
        return fraction and not re.compile(rf"{FRACTION}\s*(?:-|inch|cm\b|[\"”″])", re.I).match(text, at)
    return fraction and not (m["n"].isdigit() and _surely_named(front, m.start())) and (
        bool(re.search(r"[a-z&]", between, re.I)) or "," not in between and not m["n"].isalpha())


_MORE_TIME = re.compile(r"(?<=[\d¼½¾⅓⅔⅛])[\s-]+(?:more|additional|extra|further)\s+(?=(?:hours?|hrs?|minutes?|mins?|seconds?|secs?|days?)\b)", re.I)


def without_more(text: str) -> str:
    """"5 more minutes" -> "5 minutes", so that it is read as a time."""
    return _MORE_TIME.sub(" ", text)
