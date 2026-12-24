"""The time a step says, for Mealie's own field for it (``durationSeconds``): "Bake for 25 minutes" -> 25 minutes. Plain rules, no AI.

It means what it means in Mealie's own import: the lower number of a range, and with more than one time the one a cook would set a timer
for. When that is not certain there is none: a time that is missing is seen, and a wrong one is cooked with.
"""

from __future__ import annotations

import copy
import re

from .timing import _FRACTIONS, _WAITING, _WORKING

LONGEST = 24 * 3600
_WORDS = {w: float(n) for n, w in enumerate("one two three four five six seven eight nine ten eleven twelve".split(), 1)} | {
    "fifteen": 15.0, "twenty": 20.0, "thirty": 30.0, "forty": 40.0, "forty-five": 45.0, "sixty": 60.0, "ninety": 90.0,
    "a": 1.0, "an": 1.0, "half a": 0.5, "half an": 0.5}
_UNITS = {"s": 1, "m": 60, "h": 3600}
_VULGAR = "".join(_FRACTIONS)
_NUM = (rf"(?:\d+\s+\d/\d|\d/\d|\d+\s?[{_VULGAR}]|\d+(?:[.,]\d+)?|[{_VULGAR}]|"
        rf"\b(?:{'|'.join(sorted(_WORDS, key=len, reverse=True))})\b)")
_UNIT = r"(?:seconds?|secs?|minutes?|mins?|hours?|hrs?|h)\b"
_TO = r"\s*(?:-|–|—|\bto\b|\bor\b)\s*"
_MORE = r"(?:\s+(?:more|additional|extra|full|whole))?"
_ONE = rf"{_NUM}{_MORE}[\s-]*{_UNIT}\.?"
# "1 hour 30 minutes", "1 hour and 30 minutes". Not "10 minutes 5 minutes": the second one has to be a smaller unit (see ``_seconds``).
_WHOLE = rf"{_ONE}(?:\s*(?:,|and)?\s*(?:\d+|half an)[\s-]*{_UNIT}\.?)?"
_TIME = re.compile(rf"(?<![\w.,/])(?P<low>{_NUM}(?={_TO}{_NUM}{_MORE}[\s-]*{_UNIT})|{_WHOLE})(?:{_TO}(?P<high>{_WHOLE}))?", re.I)
_PART = re.compile(rf"({_NUM}){_MORE}[\s-]*({_UNIT})", re.I)

# How long the step takes is something else: "every 10 minutes", "after 20 minutes", "for the last 5 minutes", "up to 2 hours".
_NOT_AFTER = re.compile(r"\b(?:every|each|after|last|first|final|within|up to|at most|(?:no|not) more than|less than|under|over|than|per|by|remaining)"
                        r"\s+(?:the\s+)?(?:about\s+|another\s+)?$", re.I)
# "30 minutes before baking", "5 minutes per side", "2 inches apart", "a 5-minute rice"
_NOT_BEFORE = re.compile(r"\s*(?:\(?\s*(?:per|each|a side|(?:on|for) (?:each|the (?:other|second|first)|one|both)\b|on (?:low|high)\b.*\bon (?:low|high)\b|prior|ahead|in advance|"
                         r"earlier|later|after\b|less|longer than|old|apart|into|in,|left|remain))", re.I)
_KEEPING = re.compile(r"\b(?:keeps|will (?:keep|last)|keep (?:in|for|up)|lasts|stor(?:e|es|ed|age|ing)|leftovers?)\b", re.I)
_BEFORE = re.compile(r"\s*before\b", re.I)  # "rest 5 minutes before slicing" is one, "heat the oven 30 minutes before baking" is not
_TOTAL = re.compile(r"^\s*(?:in\s+)?(?:total|all\s+together|altogether|in all)\b", re.I)
_MAYBE = re.compile(r"\b(?:if|optional(?:ly)?|alternatively|unless|instead|or overnight)\b", re.I)
_MICROWAVE_OR = re.compile(r"\bon low\b.*\bon high\b|\bon high\b.*\bon low\b", re.I | re.S)
_SENTENCE = re.compile(r"(?<=[!?;])\s+|(?<=[a-z)\d]\.)\s+(?=[A-Z\d(])|\n")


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
        if seconds is None:
            sure = False
            continue
        clause = before + re.split(r"[,.;]", after)[0]
        out.append((seconds, bool(_WAITING.search(clause)) and not _WORKING.search(clause), bool(_TOTAL.match(after))))
    return out, sure


def stated(text: str) -> int | None:
    """The time of the step in seconds, or None when it says none or it is not certain which one it is."""
    text = re.sub(r"<[^>]+>|\*\*|__", " ", (text or "").replace("⁄", "/").replace("\u00a0", " "))
    if _MICROWAVE_OR.search(text):
        return None
    found: list[tuple[float, bool, bool]] = []
    for sentence in _SENTENCE.split(text):
        if not sentence or _KEEPING.search(sentence):
            continue
        times, sure = _times(sentence)
        if not sure or times and _MAYBE.search(sentence):
            return None
        found += times
    total = [x for x in found if x[2]]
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
