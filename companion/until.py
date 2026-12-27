"""A time with a sign behind it, "25 minutes until golden": the comma between the two in a new easy copy, and where the line that says to check both
goes (``EASY_CHECK``, ``easy_notes.py``).

Only a comma, never "or": "or" says that the time alone is enough, and then beans, batter or meat can stay raw. A comma says what the recipe says.
"""

from __future__ import annotations

import re

_NUMBER = r"(?:\d|[¼½¾⅓⅔⅛]|\b(?:an?|one|two|three|four|five|six|eight|ten|twelve|fifteen|twenty|thirty|forty|few|several|couple(?:\s+of)?|half)\b)"
_TIME = (rf"{_NUMBER}[\s-]*(?:more\s+|another\s+|full\s+)?(?:seconds?|secs?|minutes?|mins?|hours?|hrs?|days?)\b\.?"
         r"(?:\s+(?:more|longer|or\s+so|total))?(?:\s+(?:(?:per|a|(?:on\s+)?each)\s+side|on\s+both\s+sides|each))?")
# Not a sign that something is done: until when, not until what
_WHEN = r"(?:needed|required|serving|(?:you|we)\b|(?:it(?:'|’)?s\s+|it\s+is\s+)?(?:time|ready)\s+(?:to|for)|ready\s+to\s+(?:serve|use|eat|bake|cook)|the\s+(?:next|end|following|timer|day)|tomorrow|morning|evening|dinner)\b"
_UNTIL = rf"(?:until|till)\s+(?!{_WHEN})(?=\w)"
_PAIR = re.compile(rf"(?P<time>{_TIME})(?P<between>,?\s+(?:or\s+)?|\s*\((?:or\s+)?){_UNTIL}", re.I)
# "every 30 minutes until icy", "for the last 5 minutes until golden", "with 10 minutes until ..." : no time after which it is done
_OTHER_TIME = re.compile(r"\b(?:every|last|final|with|there\s+(?:are|is)|there(?:'|’)s)(?:\s+(?:about|around|another|the|only))?\s*(?:[\d.,/–\s-]|\bto\b)*$", re.I)


def _pairs(text: str) -> list[re.Match]:
    return [m for m in _PAIR.finditer(text) if not _OTHER_TIME.search(text[:m.start()])]


def comma(text: str) -> str:
    """"Bake 25 minutes until golden." -> "Bake 25 minutes, until golden.". Nothing else changes."""
    for m in reversed(_pairs(text)):
        if m["between"].isspace():
            text = f"{text[:m.end('time')]}, {text[m.end('between'):]}"
    return text


def without_added_or(text: str, old: str) -> str:
    """"Bake 25 minutes, or until golden." -> "Bake 25 minutes, until golden.", when the recipe itself (``old``) does not say "or"."""
    if re.search(r"\bor\s+(?:just\s+)?(?:until|till|when|once|as\s+soon\s+as)\b", old, re.I):
        return text
    for m in reversed(_pairs(text)):
        if re.search(r"\bor\b", m["between"], re.I):
            text = f"{text[:m.end('time')]}{' (' if '(' in m['between'] else ', '}{text[m.end('between'):]}"
    return text


def has(text: str) -> bool:
    return bool(_pairs(text))
