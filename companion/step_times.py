"""The time a step says, for Mealie's own field for it (``durationSeconds``): "Bake for 25 minutes" -> 25 minutes. Plain rules, no AI.

It means what it means in Mealie's own import: the lower number of a range, and with more than one time the one a cook would set a timer
for. When that is not certain there is none: a time that is missing is seen, and a wrong one is cooked with.
"""

from __future__ import annotations

import copy
import html
import re

from .mixed_numbers import FRACTION, NUMBER_WORDS, joined, left_open, named, unmarked
from .timing import _FRACTIONS, _WAITING, _WORKING

LONGEST = 24 * 3600
_WORDS = {w: float(n) for n, w in enumerate("one two three four five six seven eight nine ten eleven twelve".split(), 1)} | {
    "fifteen": 15.0, "twenty": 20.0, "thirty": 30.0, "forty": 40.0, "forty-five": 45.0, "sixty": 60.0, "ninety": 90.0,
    "a": 1.0, "an": 1.0, "half a": 0.5, "half an": 0.5}
_UNITS = {"s": 1, "m": 60, "h": 3600}
_VULGAR = "".join(_FRACTIONS)
_NUM = (rf"(?:\d+\s+\d/\d|\d/\d|\d+\s*[{_VULGAR}]|\d+(?:[.,]\d+)?|[{_VULGAR}]|"
        rf"\b(?:{'|'.join(sorted(_WORDS, key=len, reverse=True))})\b)")
_UNIT = r"(?:seconds?|secs?|minutes?|mins?|hours?|hrs?|h)\b"
_TO = r"\s*(?:-|–|—|\bto\b|\bor\b)\s*"
_MORE = r"(?:\s+(?:more|additional|extra|further|full|whole))?"
_ONE = rf"{_NUM}{_MORE}[\s-]*{_UNIT}\.?"
# "1 hour 30 minutes", "1 hour and 30 minutes". Not "10 minutes 5 minutes": the second one has to be a smaller unit (see ``_seconds``).
_WHOLE = rf"{_ONE}(?:\s*(?:,|and|&)?\s*(?:\d+|half an)[\s-]*{_UNIT}\.?)?"
_TIME = re.compile(rf"(?<![\w.,/])(?<!\d:)(?P<low>{_NUM}(?={_TO}{_NUM}{_MORE}[\s-]*{_UNIT})|{_WHOLE})(?:{_TO}(?P<high>{_WHOLE}))?", re.I)
_PART = re.compile(rf"({_NUM}){_MORE}[\s-]*({_UNIT})", re.I)

# How long the step takes is something else: "every 10 minutes", "after 20 minutes", "for the last 5 minutes", "up to 2 hours".
_NOT_AFTER = re.compile(r"\b(?:every|each|after|last|first|final|within|up to|at most|(?:no|not) more than|less than|under|over|than|per|by|remaining)"
                        r"\s+(?:the\s+)?(?:about\s+|another\s+)?$", re.I)
# "30 minutes before baking", "5 minutes per side", "2 inches apart", "a 5-minute rice"
_NOT_BEFORE = re.compile(r"\s*(?:\(?\s*(?:per|each|a side|(?:on|for) (?:each|the (?:other|second|first)|one|both)\b|on (?:low|high)\b.*\bon (?:low|high)\b|prior|ahead|in advance|"
                         r"/\s*side\b|earlier|later|after\b|less|longer than|old|apart|into|in,|left|remain))", re.I)
# A time on top of another one, "5 more minutes", "another 5 minutes", "a few minutes longer", and what says that the step had one before it.
_LONGER = r"(?:more|additional|extra|further)"
_SOME = rf"(?:{_NUM}|\bfew\b|\bseveral\b|\bcouple(?:\s+of)?\b)"
_ADDED = re.compile(rf"{_SOME}[\s-]+{_LONGER}[\s-]+{_UNIT}|\b(?:another|{_LONGER})\s+(?:(?:about|a)\s+)?(?:{_SOME}[\s-]*)?{_UNIT}|\b{_UNIT}\.?\s+(?:{_LONGER}|longer)\b(?!\s+than)", re.I)
_BEFORE_IT = re.compile(rf"\b(?:until|till|few|several|couple|side|then|while|bit|briefly)\b|{_ONE}", re.I)
_KEEPING = re.compile(r"\b(?:keeps|will (?:keep|last)|keep (?:in|for|up)|lasts|stor(?:e|es|ed|age|ing)|leftovers?)\b", re.I)
_BEFORE = re.compile(r"\s*before\b", re.I)  # "rest 5 minutes before slicing" is one, "heat the oven 30 minutes before baking" is not
_TOTAL = re.compile(r"^\s*(?:in\s+)?(?:total|all\s+together|altogether|in all)\b", re.I)
_MAYBE = re.compile(r"\b(?:if|optional(?:ly)?|alternatively|unless|instead|or overnight)\b", re.I)
_MICROWAVE_OR = re.compile(r"\bon low\b.*\bon high\b|\bon high\b.*\bon low\b", re.I | re.S)
_SENTENCE = re.compile(r"(?<=[!?;])\s+|(?<=[a-z)\d]\.)\s+(?=[A-Z\d(])|\n")

# Said in words, or short: as a number and a unit.
_H, _M = r"(?:hours?|hrs?)", r"(?:minutes?|mins?)"
_FROM = r"(?<![\w.,/:])(?<!\d\s)(?<!\d/\s)"
_IN_WORDS = [(re.compile(pattern, re.I), plain) for pattern, plain in (
    (rf"{_FROM}(\d+|{NUMBER_WORDS})\s+and\s+(?:a|one)[\s-]+half\s+(?={_H}\b|{_M}\b)", lambda m: f"{_number(m[1]) + 0.5:g} "),
    (rf"{_FROM}(\d+|an?|{NUMBER_WORDS})\s+({_H}|{_M})\s+and\s+(?:(?:a|one)[\s-]+)?(half|(?:three\s+)?quarters?|1/[24]|3/4|[¼½¾])(?!\w|/|\s*(?:an?\s+|of\s+an?\s+)?(?:{_H}|{_M})\b)",
     lambda m: f"{_number(m[1]) + _PART_OF.get(' '.join(m[3].lower().split()), 0):g} {m[2]}"),
    (r"\b(?:three[\s-]+quarters|3/4)\s+of\s+an\s+hour\b", lambda m: "45 minutes"),
    (r"\b(?:(?:an?|one)\s+)?quarter\s+(?:of\s+an\s+)?hour\b", lambda m: "15 minutes"),
    (r"\b(?:(?:an?|one)\s+)?half\s+(?:an?\s+)?(hour|minute)\b", lambda m: "30 minutes" if m[1].lower() == "hour" else "30 seconds"),
    (rf"{_FROM}(\d+)\s*(?:h|{_H})\.?\s*(\d{{1,2}})\s*(?:m|{_M})\b", lambda m: f"{m[1]} hours {m[2]} minutes"),
    (rf"{_FROM}(\d+)\s*h([0-5]\d)\b", lambda m: f"{m[1]} hours {m[2]} minutes"))]
_PART_OF = {"half": 0.5, "1/2": 0.5, "½": 0.5, "quarter": 0.25, "1/4": 0.25, "¼": 0.25, "three quarters": 0.75, "3/4": 0.75, "¾": 0.75}
# "1:30 hours", "1.30 hours", "11/2 hours", "1. 5 hours"
_NOT_READ = re.compile(rf"(?<![\w.,/])\d{{1,2}}\.\s+(?:5|25|50|75)[\s-]*{_UNIT}|\d:\d\d\s*{_UNIT}|\d\.[1-5]0\s*h|(?:\d\d/\d+|\d/\d\d+)[\s-]*{_UNIT}", re.I)
# What stands before or behind a time and makes it another one: "2 days and 3 hours", "3 x 20 minutes", "1 hour, plus 20 minutes".
_ADDS_BEFORE = re.compile(rf"(?:\b(?:days?|nights?|weeks?)\s*,?|\b{_UNIT}\.?)\s*(?:\band\b|&|\bplus\b|\+)?\s*$|(?:\d|\b(?:{NUMBER_WORDS}))\s*(?:[x×&+]|\btimes\b)\s*$", re.I)
_ADDS_BEHIND = re.compile(rf"\s*,?\s*(?:(?:\band\b|&|\bplus\b|\+)\s*(?:(?:an?|one)[\s-]+)?(?:half|(?:three\s+)?quarters?|{FRACTION})\b(?!\s*[^\W\d_])|(?:\band\b|&)?\s*\d{{1,2}}\s*(?:[.,;)]|$)|"
                          rf"(?:\bplus\b|\+)\s+(?:about\s+|another\s+|an?\s+additional\s+)*(?:overnight\b|{_NUM}{_MORE}[\s-]*{_UNIT}))", re.I)


def _number(text: str) -> float:
    text = " ".join(text.lower().split())
    if text in _WORDS:
        return _WORDS[text]
    total = 0.0
    if text[-1] in _FRACTIONS:
        total, text = _FRACTIONS[text[-1]], text[:-1].strip()
    for part in text.split():
        top, _, bottom = part.partition("/")
        total += float(top.replace(",", ".")) / (float(bottom) or 1 if bottom else 1)
    return total


def _seconds(text: str) -> float | None:
    """"1 hour 30 minutes". None: two times that are not one."""
    parts = [(_number(n), _UNITS[unit[0].lower()]) for n, unit in _PART.findall(text)]
    if len(parts) == 2 and parts[0][1] <= parts[1][1]:
        return None
    return sum(n * unit for n, unit in parts) if parts else None


def _times(sentence: str) -> tuple[list[tuple[float, bool, bool]], bool]:
    """(seconds, is it waiting, "in total") for each time in it that is how long the step takes, and whether all of it was understood."""
    out, sure, end = [], True, 0
    for m in _TIME.finditer(sentence):
        before, after = sentence[end:m.start()], sentence[m.end():]
        end = m.end()
        low = m["low"]
        if not _PART.search(low):  # "25 to 30 minutes": the unit is behind the second one
            low = f"{low} {_PART.search(m['high'])[2]}"
        seconds = _seconds(low)
        if _NOT_AFTER.search(before) or _NOT_BEFORE.match(after) or (_BEFORE.match(after) and not _WAITING.search(before)) or re.search(r"-\s*(?:minute|min|hour|second)$", m[0], re.I):
            continue
        high, number = m["high"] and _seconds(m["high"]), re.match(_NUM, m["low"], re.I)[0]
        if seconds is None or high is not None and high <= seconds or _ADDS_BEHIND.match(after) or _ADDS_BEFORE.search(sentence[:m.start()]) \
                or left_open(sentence, m.start(), bool(re.match(FRACTION, number))) or (m["high"] or "/" in number) and named(sentence, m.start()):
            sure = False
            continue
        clause = before + re.split(r"[,.;]", after)[0]
        out.append((seconds, bool(_WAITING.search(clause)) and not _WORKING.search(clause), bool(_TOTAL.match(after))))
    return out, sure


def stated(text: str) -> int | None:
    """The time of the step in seconds, or None when it says none or it is not certain which one it is."""
    text = joined(unmarked(html.unescape(text or "")).replace("\u00a0", " "))
    if _MICROWAVE_OR.search(text) or _NOT_READ.search(text):
        return None
    for pattern, plain in _IN_WORDS:
        text = pattern.sub(plain, text)
    found: list[tuple[float, bool, bool]] = []
    for sentence in _SENTENCE.split(text):
        if not sentence or _KEEPING.search(sentence):
            continue
        times, sure = _times(sentence)
        if not sure or times and _MAYBE.search(sentence):
            return None
        found += times
    total = [x for x in found if x[2]]
    if (added := _ADDED.search(text)) and not total and (len(found) > 1 or _BEFORE_IT.search(text[:added.start()])):
        return None  # "Cook 5 minutes, turn, cook 5 more minutes": each is only a part
    if len(found) > 1:
        waits = [x for x in found if x[1]]
        found = total if len(total) == 1 else waits if len(waits) == 1 and waits[0][0] == max(x[0] for x in found) else []
    seconds = round(found[0][0]) if len(found) == 1 else 0
    return seconds if 1 <= seconds <= LONGEST else None


def says_so(step: dict) -> bool:
    """The step's time is the one in its text, so it goes where that text goes."""
    return bool(step.get("durationSeconds")) and step["durationSeconds"] == stated(step.get("text") or "")


def fill(steps: list[dict]) -> list[dict]:
    """The steps with a time where they lack one. A Mealie from before this field does not send it: then nothing is filled."""
    return [{**copy.deepcopy(s), "durationSeconds": stated(s.get("text") or "")}
            if "durationSeconds" in s and not s["durationSeconds"] and stated(s.get("text") or "") else s for s in steps]


def follow(old: list[dict], new: list[dict]) -> list[dict]:
    """``new`` has other words than ``old``: a time that was in the words goes along with them."""
    said = {s["durationSeconds"] for s in old if says_so(s)}
    return [{**s, "durationSeconds": stated(s.get("text") or "")} if s.get("durationSeconds") in said and s.get("durationSeconds") else s for s in new]


def words(seconds: int) -> str:
    """5400 -> "1 hour 30 minutes"."""
    parts = [(seconds // 3600, "hour"), (seconds % 3600 // 60, "minute"), (seconds % 60, "second")]
    return " ".join(f"{n} {unit}{'' if n == 1 else 's'}" for n, unit in parts if n)
