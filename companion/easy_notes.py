"""The small lines that Companion puts above steps of an easy copy: how long the whole recipe takes (``EASY_TIMES``),
where you can stop and go on later (``EASY_BREAKS``), what a cooking word means where it is used first (``EASY_WORDS``, ``cooking_words.py``),
and to check both the time and the sign, where a step first has the two (``EASY_CHECK``, ``until.py``).

They go in the step's ``summary``, which Mealie shows as the name of the step. So the text of the step stays as it is, and
syncing, which only reads that text, never takes such a line for an edit. Plain rules, no AI is asked: what is not
known well enough gets no line. When a step is only a wait is worked out in ``easy_waits.py``.

A line is Companion's own only when it is, to the letter, one that ``whole_recipe`` or ``break_at`` makes, or one of ``cooking_words.ALL``; anything else in a ``summary``
is a person's and stays. ``made_for`` is what the lines of a copy were made for (saved with the pair, ``easy_sync``): without
it Companion never put a line in that copy, and looks at none.

The hands-on time is the one worked out with the tags (``timing.py``), kept in ``<data>/recipe-times/<recipe id>.json`` for as long
as only Companion changes the steps.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
from collections.abc import Iterable
from pathlib import Path

from . import cooking_words, easy_waits, step_times, timing
from .log import get_logger
from .store import _SAFE_ID, read_checked, write_json

log = get_logger("easy")
TIMES, BREAKS, WORDS, CHECK = "times", "breaks", "words", "check"
BETWEEN = " · "  # more of them above one step
MOST_MINUTES = 60 * 24 * 60  # more than two months is no time of a recipe
_RANGE = re.compile(r"\d\s*(?:-|–|—|\bto\b|\bor\b)\s*\d", re.I)
_DAYS = re.compile(r"\b(?:days?|weeks?|months?)\b", re.I)
_ONLY_TIME = re.compile(r"[\s,.~]|\b(?:about|around|approximately|approx|and|total)\b", re.I)
_SHORT = re.compile(r"\s*(?:(\d{1,2})\s*h)?\s*(?:([1-5]?\d)\s*m)?\s*", re.I)  # "1h 30m", "45m"
# A wait that is long and has no number: "a couple of hours", "until tomorrow", "all day"
_LONG_WAIT = re.compile(r"\b(?:hours?|hrs?|nights?|tomorrow|morning|afternoon|evening)\b|\ball day\b", re.I)
_SLOW = re.compile(r"\b(?:stew|ferment|infus|smok|brin|cur(?:e|ing)\b|brais|steep|drain|dry\b|slow|(?:cook|leave|keep)\b[^.;]*\b(?:low|gentle))\w*", re.I)
_QUICK = re.compile(r"\b(?:cook|heat|melt|warm|stir|whisk|mix|beat|fry|saut|brown|sear|toss|knead|blend|puree|process|pulse|mash|fold|combine|cream|rub|roll|grill|toast)", re.I)


# --- the times worked out with the tags -------------------------------------------------------------------


def _steps_key(recipe: dict) -> str:
    texts = [s.get("text") or "" for s in recipe.get("recipeInstructions") or []]
    return hashlib.sha256(json.dumps(texts).encode()).hexdigest()[:32]


def _path(data_dir: Path, recipe_id: str) -> Path | None:
    return Path(data_dir) / "recipe-times" / f"{recipe_id}.json" if _SAFE_ID.match(recipe_id or "") else None


def remember(data_dir: Path, recipe: dict, times: timing.Times | None) -> None:
    path = _path(data_dir, recipe.get("id"))
    if not times or not path:
        return
    try:
        write_json(path, {"steps": _steps_key(recipe), "times": times.to_data()})
    except OSError as exc:  # never a reason for the tags to fail
        log.warning("Could not keep how long a recipe takes: %s", exc)


def _read(data_dir: Path, recipe: dict) -> dict | None:
    def fits(data: dict) -> None:
        times = timing.Times(**data["times"])
        if not all(type(n) in (int, float) and math.isfinite(n) and 0 <= n <= MOST_MINUTES for n in (times.hands_on, times.total, times.evening)):
            raise ValueError("not the times of a recipe")
    path = _path(data_dir, recipe.get("id"))
    saved = read_checked(path, fits) if path else None
    return saved if saved and saved.get("steps") == _steps_key(recipe) else None


def known_times(data_dir: Path, recipe: dict) -> timing.Times | None:
    """None: never worked out, or a person changed the steps since."""
    saved = _read(data_dir, recipe)
    return timing.Times.from_data(saved["times"]) if saved else None


def _said(recipe: dict) -> list:
    """Every time in the steps, in any order, also the waits in words ("overnight", "2 days")."""
    texts = [s.get("text") or "" for s in recipe.get("recipeInstructions") or []]
    return [*sorted(n for t in texts for n in timing.durations(t)),
            *sorted(x.lower() for t in texts for x in re.findall(r"\d+\s+(?:days?|weeks?|months?)\b|\bovernight\b", t, re.I) + _LONG_WAIT.findall(_no_times(t)))]


def _no_times(text: str) -> str:
    return step_times._TIME.sub(" ", timing._DURATION.sub(" ", " ".join(easy_waits.sentences(text))))


def own_write(data_dir: Path, before: dict, after: dict) -> None:
    """Companion itself put the steps in other words: with the same times in them the recipe takes as long as it did."""
    try:
        if _steps_key(before) != _steps_key(after) and _said(before) == _said(after) and (saved := _read(data_dir, before)):
            write_json(_path(data_dir, after["id"]), {**saved, "steps": _steps_key(after)})
    except Exception as exc:  # never a reason for what comes after it to fail
        log.warning("Could not keep how long a recipe takes: %s", exc)


# --- the whole recipe -------------------------------------------------------------------------------------


def _own_total(recipe: dict) -> float:
    """The total time the recipe gives itself, in minutes. 0: none, or it is not one plain time ("plus chilling", "1 to 2 hours", "1 hour, 1 hour")."""
    said = str(recipe.get("totalTime") or "")
    if (short := _SHORT.fullmatch(said)) and any(short.groups()):
        return 60 * int(short[1] or 0) + int(short[2] or 0)
    found = [unit[0].lower() for _, unit in timing._DURATION.findall(said)]
    return sum(timing.durations(said)) if found in (["h"], ["m"], ["h", "m"]) and not _RANGE.search(said) and not _ONLY_TIME.sub("", timing._DURATION.sub(" ", said)) else 0


def _about(minutes: float, up: bool = False) -> str:
    whole = math.ceil if up else round
    return "about " + step_times.words(60 * (5 * whole(minutes / 5) if minutes >= 10 else max(1, whole(minutes))))


_SIDES = re.compile(r"\s*(?:per|(?:on\s+)?each|on\s+(?:both|either)|a)\s+sides?\b", re.I)
_MORE_THAN_ONCE = re.compile(r"\bbatch(?:es)?\b|\brepeat\w*|\btimes\b|\btwice\b|\bone at a time\b", re.I)
_PER = re.compile(r"\b(?:minutes?|mins?|hours?|hrs?|h)\s*(?:/|(?:per|(?:for\s+)?(?:each|every)|to\s+the)\b(?!\s+(?:sides?|other)\b)|an?\s+(?:pound|lb|kilo\w*|kg|piece|inch)\b)|"
                  r"\b(?:per|(?:for\s+)?(?:each|every))\s+(?:\d+\s*)?(?:pounds?|lbs?|kilo\w*|kg|g|grams?|ounces?|oz|inch)\b", re.I)  # "20 minutes per pound"


_WHILE_DOING = re.compile(r"\bwhile\s+(?:\w+ly\s+)?\w+ing\b|\b(?:for|during|in)\s+the\s+last\b[^.;,]*?\b(?:minutes?|mins?|hours?|hrs?)\b", re.I)  # "while stirring", "basting for the last 10 minutes": the same time
_BESIDE = re.compile(r"\W*(?:meanwhile|in the meantime|at the same time|while)\b", re.I)


def _stored(s: str) -> bool:
    """How long it keeps, which is no time to wait. "Keep stirring and cook 25 minutes" is one."""
    return bool(timing._KEEPING.search(re.sub(r"\bkeep\b", " ", s, flags=re.I) if timing._WAITING.search(s) or timing._WORKING.search(s) else s))


_SMALL = set("the a an your it its they them this that these those is are be being in on of for to at and still".split())


def _stem(word: str) -> str:
    return re.sub(r"(.)\1$", r"\1", re.sub(r"(?:ing|ed|es|e|s)$", "", word))  # rises, rising, rise


def _goes_on(clause: str, rows: list[str], sides: list[str]) -> bool | None:
    """Whether "while ..." is about the timed sentence before (``rows[-1]``). False: about something that has no time. None: not certain."""
    words = [w for w in re.findall(r"[a-z]+", clause.lower()) if w not in _SMALL]
    does = {_stem(w) for w in words if timing._WAITING.search(w) or timing._WORKING.search(w)}
    things = {_stem(w) for w in words} - does

    def said(s: str) -> set[str]:
        return {_stem(w) for w in re.findall(r"[a-z]+", s.lower())}
    if not rows or "oven" in things and re.search(r"\bheat|\bpreheat|\bpre-heat", clause, re.I):
        return False
    last = said(rows[-1])
    if does & last and (things <= last or not re.search(r"\b(?:the|your)\s+\w", rows[-1], re.I)) and not any(things & said(x) for x in sides):
        return True
    return None if not things or any((does | things) & said(x) for x in rows + sides) else False


def _at_the_same_time(s: str, rows: list[str], sides: list[str]) -> bool | None:
    """Whether the time in this sentence runs during the one before. None: not certain."""
    word = timing._PARALLEL.search(s)
    if not word:
        return False
    if _BESIDE.match(s) or not re.search(r"\w", s[word.end():]):  # "Meanwhile, ...", "... in the meantime."
        return True
    time = timing._DURATION.search(s)
    timed_first = bool(time and time.start() < word.start())
    if word.group(0).lower() == "while":
        goes_on = _goes_on(re.split(r"[,.;]", s[word.end():])[0], rows, sides)
        return goes_on if timed_first or not goes_on else None
    if timed_first:  # "Bake for 30 minutes and meanwhile make the sauce."
        return False
    return None if word.group(0).lower() == "at the same time" or re.search(r"(?:[,;]|\band)\s*$", s[:word.start()], re.I) else True


def _longest_row(recipe: dict) -> float:
    """The times in the steps one after the other, in minutes, each at the upper end of its range. What goes on at the same time counts
    only for what it lasts longer than the step before. -1: not certain ("5 minutes a batch", "20 minutes per pound", "simmer for up to 40 minutes",
    "simmer for 20 minutes while the rice cooks for 10 minutes")."""
    total = before = beside = 0.0
    rows, sides = [], []  # the sentences with a time: one after the other, and beside those
    for step in recipe.get("recipeInstructions") or []:
        for s in re.split(r"(?<=[.!?;])\s+|\n", step.get("text") or ""):
            if re.match(r"\W*while\s+\w+ing\b[^,]*\d", s, re.I) and timing.durations(s):
                return -1  # "While preheating the oven for 30 minutes, shape the loaf.": during what is before?
            s = _WHILE_DOING.sub(" ", s)
            found = timing.step_times_top(s)
            if timing.durations(s) and _PER.search(s):
                return -1
            if not found:
                continue
            does = timing._WAITING.search(s) or timing._WORKING.search(s)
            if _stored(s):
                if does or re.search(r"\bkeep\b", s, re.I):
                    return -1
                continue
            if _MORE_THAN_ONCE.search(s):
                return -1
            if (m := re.match(r"\W*after\s+(?:about\s+)?", s, re.I)) and (n := timing._DURATION.match(s, m.end())) and timing.durations(n.group(0))[0] > total:
                return -1  # "After 1 hour in the fridge": nothing before says that hour
            minutes = [m * (2 if _SIDES.match(after) else 1) for m, after in found]
            if timing._PARALLEL.search(s) and (len(minutes) > 1 or re.match(r"\W*while\b[^,]*\d", s, re.I)):
                return -1  # which of them go on together?
            if (same := _at_the_same_time(s, rows, sides)) is None:
                return -1
            (sides if same else rows).append(s)
            if same:
                more = max(0.0, beside + sum(minutes) - before)
                if more and beside:
                    return -1
                total, beside = total + more, beside + sum(minutes)
            else:
                total, before, beside = total + sum(minutes), minutes[-1], 0.0
    return total


def whole_recipe(recipe: dict, times: timing.Times | None) -> str:
    """"Whole recipe: about 1 hour 30 minutes, hands-on about 25 minutes", or "" when the total is not certain: the recipe gives
    no total of its own and a wait has no time ("rise until doubled"), or its own total can't be true. One that is worked out is rounded up."""
    longest = work = 0.0
    untimed = night = False
    for step in recipe.get("recipeInstructions") or []:
        longest = max(longest, (step_times.stated(step.get("text") or "") or 0) / 60)  # it also reads "one and a half hours"
        for s in re.split(r"(?<=[.!?;])\s+|\n", step.get("text") or ""):
            s = _WHILE_DOING.sub(" ", s)
            if not s or _stored(s):
                continue
            if _DAYS.search(s) and not timing._DAY_BEFORE.search(s):
                return ""  # "ferment for 3 days": no total here counts in days
            if _LONG_WAIT.search(re.sub(r"\bhalf[- ]hours?\b", " ", timing._DAY_BEFORE.sub(" ", _no_times(s)))):
                return ""  # "for a couple of hours", "until tomorrow"
            found, waiting = timing.durations(s), timing._WAITING.search(timing._TO_BOIL.sub("", s))
            longest = max([longest, *found])
            night = night or bool(timing._OVERNIGHT.search(s) or timing._DAY_BEFORE.search(s))
            untimed = untimed or not found and bool(waiting or timing._SLOW_COOKER.search(s) or _SLOW.search(s) or re.search(r"\b(?:until|till)\b", s, re.I) and not _QUICK.search(s))
            if timing._WORKING.search(s) and not waiting and not timing._PARALLEL.search(s):
                work += sum(timing._step_times(s))
    own = total = _own_total(recipe)
    if not total and times and not (untimed or night or times.overnight):
        total = times.total
    if not total or total < max(longest, timing.OVERNIGHT_MINUTES if night else 0):
        return ""
    hands_on = max(times.hands_on, work) if times else 0
    if not own:  # worked out, so never less than the recipe's own times
        if (row := _longest_row(recipe)) < 0:
            return ""
        total = max(total, row + max(0, hands_on - work))
    return f"Whole recipe: {_about(total, up=not own)}" + (f", hands-on {_about(hands_on)}" if 0 < hands_on <= total else "")


# --- where you can sit down or stop -----------------------------------------------------------------------

# Off: "You can sit down" is never shown. Three rounds of tests kept finding steps that put something on the stove without a word of it ("Add the
# potatoes to the water"), and then that line is dangerous. The rules and their tests stay, for a way that does not guess.
OFFER_SIT = False
SIT_SECONDS = 600  # a shorter wait is no break
STOP_SECONDS = 4 * 3600  # nobody sits down for so long: with nothing hot, that is where you can stop
WARM_SECONDS = 2 * 3600  # and no longer where the recipe does not say that it is in the fridge or the oven
SIT, STOP = "You can sit down for about ", "You can stop here and go on later"


def break_at(items: list[dict], n: int, steps: list[str], *, exact: bool = True) -> str:
    """The line for step ``n`` of the copy, or "". ``items``: {"text", "from"}; ``steps``: the texts of the original. ``exact``: the original has to
    say the same time. Not when a person changed the time in one of the two: then the line is about the copy's own."""
    text, number = items[n]["text"], items[n]["from"] or 0
    if not 0 < number <= len(steps) or items[n].get("kind") not in ("action", "", None):
        return ""
    copied, original = [easy_waits.sentences(i["text"]) for i in items], [easy_waits.sentences(s) for s in steps]
    if not copied[n] or easy_waits.busy(copied[:n], copied[n][0]):
        return ""
    raw = any(easy_waits.RAW.search(x) for x in [*steps[:number], *(i["text"] for i in items[:n + 1])])
    if easy_waits.ahead(text):
        fine = easy_waits.ahead(steps[number - 1]) and not easy_waits.busy(original[:number - 1]) and (easy_waits.says_fridge(steps[number - 1]) or not raw and easy_waits.may_stay_out(steps[number - 1]))
        return STOP if fine else ""
    line, wait, tail = _line_for(copied[n], raw)
    if not line:
        return ""
    own = original[number - 1]

    def cold_too(x: easy_waits.Wait) -> bool:  # as cold as the copy says, in the recipe's own words
        return line != STOP and (wait.seconds <= WARM_SECONDS or x.oven) or x.fridge or x.keeps and not raw
    found = easy_waits.wait_in(own, lambda x: (x.seconds, x.night) == (wait.seconds, wait.night) and cold_too(x), original[:number - 1]) or (
        None if exact else easy_waits.wait_in(own, lambda x: True, original[:number - 1]))
    if not found or not easy_waits.free(found[1], original[number:], found[0]) or not easy_waits.free(tail, copied[n + 1:], wait):
        return ""
    return line


def _line_for(own: list[str], raw: bool) -> tuple[str, easy_waits.Wait | None, list[str]]:
    """(the line for a step of the copy by its own words, its wait, the sentences after that). ``raw``: meat, eggs, milk and the like are in the recipe."""
    wait = easy_waits.wait_at(own[0]) if own else None
    if not wait or wait.most or easy_waits.times_in(own) > 1 + bool(wait.night):
        return "", None, []
    tail = ([wait.tail] if wait.tail else []) + own[1:]
    if not easy_waits.free(tail, [], wait):
        return "", None, []
    safe = wait.fridge or wait.keeps and not raw
    if safe and (wait.seconds >= STOP_SECONDS or wait.night and not wait.seconds) and not any(easy_waits.hot(s) for s in tail):
        return STOP, wait, tail
    if not OFFER_SIT or wait.night or wait.seconds < SIT_SECONDS or wait.seconds > (STOP_SECONDS - 1 if safe else WARM_SECONDS) and not wait.oven:
        return "", None, []
    return SIT + step_times.words(wait.seconds), wait, tail


# --- on the steps of the copy -----------------------------------------------------------------------------


def add(items: list[dict], recipe: dict, wanted: tuple[str, ...], times: timing.Times | None) -> None:
    """``note`` on the items of a new version (``easy.assemble``)."""
    steps = [s.get("text") or "" for s in recipe.get("recipeInstructions") or []]
    first = cooking_words.first_uses([_plain(i["text"]) for i in items], WORDS in wanted, CHECK in wanted)
    for n, item in enumerate(items):
        lines = [whole_recipe(recipe, times) if TIMES in wanted and not n else "", break_at(items, n, steps) if BREAKS in wanted else "",
                 *(cooking_words.ALL[w] for w in first[n])]
        if any(lines):
            item["note"] = BETWEEN.join(x for x in lines if x)


def made_for(items: list[dict], original: dict, copied: dict) -> dict | None:
    """What the lines of a new copy were made for. None: it has none. "words": cooking words are explained in it, "check": it has the line
    about the time and the sign; without that, a line that says the same is a person's."""
    if not any(i.get("note") for i in items):
        return None
    found = _kinds(w for x in words_in([{"summary": i.get("note")} for i in items]) for w in x)
    return {"times": _said(copied), "total": _own_total(original), **{kind: True for kind in sorted(found)}}


def _kinds(words: Iterable[str]) -> set[str]:
    return {CHECK if w == cooking_words.CHECK else WORDS for w in words}


_LENGTH = r"(?:\d+ hours?(?: \d+ minutes?)?|\d+ minutes?)"
_TOTAL = re.compile(rf"Whole recipe: about {_LENGTH}(?:, hands-on about {_LENGTH})?")
_SIT = re.compile(rf"{SIT}{_LENGTH}(?: \d+ seconds?)?")


def ours(summary: str | None) -> tuple[str, str] | None:
    """(the line about the whole recipe, the others), as Companion writes them. None: a person's words."""
    found = _parts(summary)
    return (found[0], BETWEEN.join(x for x in (found[1], *(cooking_words.ALL[w] for w in found[2])) if x)) if found else None


def _parts(summary: str | None) -> tuple[str, str, list[str]] | None:
    """(the line about the whole recipe, the one about a break, the cooking words that are explained, with ``cooking_words.CHECK`` as one of them)."""
    parts = summary.split(BETWEEN) if summary else []
    total = parts.pop(0) if parts and _TOTAL.fullmatch(parts[0]) else ""
    rest = parts.pop(0) if parts and (parts[0] == STOP or _SIT.fullmatch(parts[0])) else ""
    words = cooking_words.words_of(parts)
    return None if words is None else (total, rest, words)


def lines_in(steps: list[dict]) -> list[str]:
    """Companion's own lines above these steps, "" where there is none."""
    return [(s.get("summary") or "") if ours(s.get("summary")) else "" for s in steps]


def breaks_in(steps: list[dict]) -> list[str]:
    return [found[1] for s in steps if (found := _parts(s.get("summary"))) and found[1]]


def words_in(steps: list[dict]) -> list[list[str]]:
    """The cooking words explained above each of these steps."""
    return [found[2] if (found := _parts(s.get("summary"))) else [] for s in steps]


def follow(old: list[dict], new: list[dict], came: list[int | None], numbers: list[int | None], recipe: dict, made: dict | None) -> None:
    """The copy's steps go from ``old`` to ``new`` (``came``: which old one each was; ``numbers``: its step in the original ``recipe``; ``made``: see
    ``made_for``). The line about the whole recipe stays above the first step, and goes when a time in the steps or the recipe's own total
    is another one now. The line about a break is worked out again. A step that has none gets none, so one that a person took off
    stays off; only a step that is new can get one. A cooking word that is explained goes on being explained where it is used first; another one only
    when no step used it before. Where a person's words stand above that step, they stay and there is no line."""
    has = {kind for kind in (WORDS, CHECK) if made and made.get(kind)}

    def own_parts(step: dict) -> tuple[str, str, list[str]] | None:
        found = _parts(step.get("summary"))
        return found if not found or _kinds(found[2]) <= has else None  # this copy never had such a line: a person's
    was = [own_parts(s) for s in old]
    if not made or not any(x and any(x) for x in was):
        return
    total = next((x[0] for x in was if x and x[0]), "")
    own = _own_total(recipe)
    if _said({"recipeInstructions": new}) != made["times"] or own != made["total"] and not (own and re.match(rf"Whole recipe: {_about(own)}(?:,|$)", total)):
        total = ""
    gone = [k for k in range(len(old)) if k not in came]
    fresh = any(x and x[1] for x in was) and not any(was[k] == ("", "", []) and _has_a_line(_plain(old[k].get("text") or "")) for k in gone)
    steps = [_plain(s.get("text") or "") for s in recipe.get("recipeInstructions") or []]
    items = [{"text": _plain(s.get("text") or ""), "from": n} for s, n in zip(new, numbers)]
    shown = {w for x in was if x for w in x[2]}
    before, first = (cooking_words.first_uses([_plain(s.get("text") or "") for s in some], WORDS in _kinds(shown), CHECK in _kinds(shown)) for some in (old, new))
    off = {w for x in before for w in x} - shown  # taken off by a person
    for n, step in enumerate(new):
        now = own_parts(step)
        if now is None:
            continue
        rest = break_at(items, n, steps, exact=False) if now[1] or fresh and came[n] is None else ""
        if (line := BETWEEN.join(x for x in (total if not n else "", rest, *(cooking_words.ALL[w] for w in first[n] if w not in off)) if x)) != (step.get("summary") or ""):
            step["summary"] = line


def _has_a_line(text: str) -> bool:
    return easy_waits.ahead(text) or bool(_line_for(easy_waits.sentences(text), False)[0])


def _plain(text: str) -> str:
    from .easy import plain_step  # here: it imports this module
    return plain_step(text)[0]
