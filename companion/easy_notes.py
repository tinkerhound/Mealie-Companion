"""The small lines that Companion puts above steps of an easy copy: how long the whole recipe takes (``EASY_TIMES``)
and where you can sit down or stop (``EASY_BREAKS``).

They go in the step's ``summary``, which Mealie shows as the name of the step. So the text of the step stays as it is, and
syncing, which only reads that text, never takes such a line for an edit. Plain rules, no AI is asked: what is not
known well enough gets no line.

The hands-on time is the one worked out with the tags (``timing.py``), kept in ``<data>/recipe-times/<recipe id>.json`` for as long
as only Companion changes the steps.
"""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path

from . import step_times, timing
from .log import get_logger
from .store import _SAFE_ID, read_checked, write_json

log = get_logger("easy")
TIMES, BREAKS = "times", "breaks"
BETWEEN = " · "  # two of them above one step
_TOTAL = re.compile(r"^Whole recipe: about ")
_RANGE = re.compile(r"\d\s*(?:-|–|—|\bto\b|\bor\b)\s*\d", re.I)
_DAYS = re.compile(r"\b(?:days?|weeks?|months?)\b", re.I)
_ONLY_TIME = re.compile(r"[\s,.~]|\b(?:about|around|approximately|approx|and|total)\b", re.I)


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
        if not all(type(n) in (int, float) for n in (times.hands_on, times.total, times.evening)):
            raise ValueError("not the times of a recipe")
    path = _path(data_dir, recipe.get("id"))
    saved = read_checked(path, fits) if path else None
    return saved if saved and saved.get("steps") == _steps_key(recipe) else None


def known_times(data_dir: Path, recipe: dict) -> timing.Times | None:
    """None: never worked out, or a person changed the steps since."""
    saved = _read(data_dir, recipe)
    return timing.Times.from_data(saved["times"]) if saved else None


def _said(recipe: dict) -> list:
    """Every time in the steps, in any order."""
    return sorted(n for s in recipe.get("recipeInstructions") or [] for n in timing.durations(s.get("text") or ""))


def own_write(data_dir: Path, before: dict, after: dict) -> None:
    """Companion itself put the steps in other words: with the same times in them the recipe takes as long as it did."""
    if _steps_key(before) != _steps_key(after) and _said(before) == _said(after) and (saved := _read(data_dir, before)):
        write_json(_path(data_dir, after["id"]), {**saved, "steps": _steps_key(after)})


# --- the whole recipe -------------------------------------------------------------------------------------


def _own_total(recipe: dict) -> float:
    """The total time the recipe gives itself, in minutes. 0: none, or it is not one plain time ("plus chilling", "1 to 2 hours")."""
    said = str(recipe.get("totalTime") or "")
    return 0 if _RANGE.search(said) or _ONLY_TIME.sub("", timing._DURATION.sub(" ", said)) else sum(timing.durations(said))


def _about(minutes: float) -> str:
    return "about " + step_times.words(60 * (5 * round(minutes / 5) if minutes >= 10 else max(1, round(minutes))))


def whole_recipe(recipe: dict, times: timing.Times | None) -> str:
    """"Whole recipe: about 1 hour 30 minutes, hands-on about 25 minutes", or "" when the total is not certain: the recipe gives
    no total of its own and a wait has no time ("rise until doubled"), or its own total can't be true."""
    longest = work = 0.0
    untimed = night = False
    for step in recipe.get("recipeInstructions") or []:
        longest = max(longest, (step_times.stated(step.get("text") or "") or 0) / 60)  # it also reads "one and a half hours"
        for s in re.split(r"(?<=[.!?;])\s+|\n", step.get("text") or ""):
            if not s or timing._KEEPING.search(s):
                continue
            if _DAYS.search(s) and not timing._DAY_BEFORE.search(s):
                return ""  # "ferment for 3 days": no total here counts in days
            found, waiting = timing.durations(s), timing._WAITING.search(timing._TO_BOIL.sub("", s))
            longest = max([longest, *found])
            night = night or bool(timing._OVERNIGHT.search(s) or timing._DAY_BEFORE.search(s))
            untimed = untimed or bool(waiting and not found or timing._SLOW_COOKER.search(s) and not found)
            if timing._WORKING.search(s) and not waiting and not timing._PARALLEL.search(s):
                work += sum(timing._step_times(s))
    total = _own_total(recipe)
    if not total and times and not (untimed or night or times.overnight):
        total = times.total
    if not total or total < max(longest, timing.OVERNIGHT_MINUTES if night else 0):
        return ""
    hands_on = max(times.hands_on, work) if times else 0
    return f"Whole recipe: {_about(total)}" + (f", hands-on {_about(hands_on)}" if 0 < hands_on <= total else "")


# --- where you can sit down or stop -----------------------------------------------------------------------

SIT_SECONDS = 600  # a shorter wait is no break
STOP_SECONDS = 4 * 3600  # nobody sits down for so long: with nothing hot, that is where you can stop
SIT, STOP = "You can sit down for about ", "You can stop here and go on later"
_WAITS = re.compile(r"\b(?:bake|roast|chill|refrigerate|freeze|cool|rise|proof|prove|rest|marinate|soak|stand|sit|set aside|leave)\b(?!\s+(?:soda|powder|of)\b)", re.I)
# Something has to be done during the wait. Read from the time on, so "stir in the milk" before it is none.
_DURING = re.compile(r"\b(?:stir\w*|watch\w*|turn\w*|flip\w*|bast(?:e|es|ing)|rotat\w*|toss\w*|shak\w*|check\w*|swap\w*|brush\w*|uncover\w*|keep(?:ing)? an eye|"
                     r"occasional\w*|frequent\w*|constant\w*|regular\w*|from time to time|every|once|twice|half-?\s?way|meanwhile|in the meantime|at the same time|while|"
                     r"during|last|first|final|skim\w*|spritz\w*|mist(?:s|ed|ing)?|spray\w*|batch\w*|remov\w+ the (?:foil|lid|cover)|(?:after|another)\s+(?:about\s+)?\d+)\b", re.I)
# The cook is at the stove, or the step has more to do than wait.
_AT_WORK = re.compile(r"\b(?:hot oil|simmer\w*|boil\w*|broil\w*|poach\w*|steam\w*|heat|preheat\w*|add\w*|knead\w*|press\w*|air[- ]?fr\w*)\b", re.I)
_MEANWHILE = re.compile(r"\b(?:meanwhile|in the meantime|at the same time|(?:while|as)\s+(?:the|it|they|this|that|those|these|your?))\b", re.I)
# A later step that goes back into the wait: "while the cake bakes", "10 minutes before the end"
_BACK = re.compile(r"\bwhile\b[^.;]*\b(?:bak|roast|chill|cool|ris|proof|prov|rest|marinat|soak|stand|sit)\w*|\bminutes?\s+(?:before|left|remain\w*)\b", re.I)
_NOT = re.compile(r"\b(?:not|never|no|avoid|cannot|\w+n['’]t|if|unless)\b", re.I)
_AHEAD = re.compile(r"\b(?:can|may)\b[^.;]{0,40}\b(?:made|prepared|assembled|done|refrigerated|chilled|frozen|baked|cooked|mixed)\b[^.;]{0,60}"
                    r"\b(?:ahead|in advance|(?:day|night|evening) before)\b", re.I)
_OVERNIGHT = re.compile(r"\b(?:refrigerate|chill|freeze|marinate|soak|rest|rise|proof|leave|stand|sit)\b[^.;]*\bovernight\b", re.I)
_HOT = re.compile(r"\b(?:oven|cooker|stove|heat|bake|cook|simmer|low)\b", re.I)


def _sentences(text: str) -> list[str]:
    return [s for s in step_times._SENTENCE.split(text or "") if s.strip()]


def _may_stop(text: str) -> bool:
    """The recipe itself says so. How long it keeps is not ours to say: the step does."""
    return any((_AHEAD.search(s) or _OVERNIGHT.search(s) and not _HOT.search(s)) and not _NOT.search(s) and not _DURING.search(s)
               and not timing._KEEPING.search(re.sub(r"\bup to\b", "", s)) for s in _sentences(text))


def _wait_seconds(text: str) -> int:
    """The time of a step that is only waiting. 0: it is not, or that is not certain."""
    seconds, first = step_times.stated(text) or 0, next(iter(_sentences(text)), "")
    times = list(step_times._TIME.finditer(first))
    if (seconds < SIT_SECONDS or len(times) != 1 or step_times.stated(first) != seconds or len(list(step_times._TIME.finditer(text))) != 1
            or _OVERNIGHT.search(text) or not _WAITS.search(first) or _NOT.search(first) or timing._WORKING.search(re.sub(r"\buntil\b[^.;]*", "", text)) or _AT_WORK.search(text) or _DURING.search(text)):
        return 0
    after = re.split(r"\buntil\b", first[times[0].end():], flags=re.I)[0]
    return 0 if re.search(r"\b(?:and|then)\b", after, re.I) else seconds


def _free(seconds: int, number: int, steps: list[str]) -> bool:
    """Nothing in the recipe's own step, from this time on, or in a later step has to be done during the wait."""
    if not 0 < number <= len(steps):
        return False
    own = _sentences(steps[number - 1])
    at = next((n for n, s in enumerate(own) if step_times.stated(s) == seconds), None)
    if at is None or _DURING.search(" ".join(own[at:])):
        return False
    later = steps[number:]
    return not (later and _MEANWHILE.search(later[0]) or any(_BACK.search(s) for s in later))


def break_at(items: list[dict], n: int, steps: list[str]) -> str:
    """The line for step ``n`` of the copy, or "". ``items``: {"text", "from"}; ``steps``: the texts of the original."""
    text, number = items[n]["text"], items[n]["from"] or 0
    if number < 1 or items[n].get("kind") not in ("action", "", None):
        return ""
    if _may_stop(text) and number <= len(steps) and _may_stop(steps[number - 1]):
        return STOP
    seconds = _wait_seconds(text)
    if not seconds or n + 1 < len(items) and _MEANWHILE.search(items[n + 1]["text"]) or not _free(seconds, number, steps):
        return ""
    if seconds >= STOP_SECONDS and not _HOT.search(text) and not re.search(r"\broast", text, re.I):
        return STOP
    return SIT + step_times.words(seconds)


# --- on the steps of the copy -----------------------------------------------------------------------------


def add(items: list[dict], recipe: dict, wanted: tuple[str, ...], times: timing.Times | None) -> None:
    """``note`` on the items of a new version (``easy.assemble``)."""
    steps = [s.get("text") or "" for s in recipe.get("recipeInstructions") or []]
    for n, item in enumerate(items):
        lines = [whole_recipe(recipe, times) if TIMES in wanted and not n else "", break_at(items, n, steps) if BREAKS in wanted else ""]
        if any(lines):
            item["note"] = BETWEEN.join(x for x in lines if x)


def _ours(summary: str | None) -> tuple[str, str] | None:
    """(the line about the whole recipe, the one about a break). None: someone else's words."""
    parts = (summary or "").split(BETWEEN) if summary else []
    total = next((x for x in parts if _TOTAL.match(x)), "")
    rest = [x for x in parts if x != total]
    return (total, "".join(rest)) if not rest or len(rest) == 1 and (rest[0] == STOP or rest[0].startswith(SIT)) else None


def follow(old: list[dict], new: list[dict], came: list[int | None], numbers: list[int | None], recipe: dict) -> None:
    """Syncing changes the copy's steps from ``old`` to ``new`` (``came``: which old one each was; ``numbers``: its step in the original
    ``recipe``). The line about the whole recipe stays above the first step, and goes when a time in the steps is another one now.
    The line about a break is worked out again; a step whose words stay gets no new one, so one that a person took off stays off."""
    was = [_ours(s.get("summary")) for s in old]
    total = next((x[0] for x in was if x and x[0]), "")
    if not any(x and any(x) for x in was):
        return
    breaks = any(x and x[1] for x in was)
    if _said({"recipeInstructions": old}) != _said({"recipeInstructions": new}):
        total = ""
    steps = [_plain(s.get("text") or "") for s in recipe.get("recipeInstructions") or []]
    items = [{"text": _plain(s.get("text") or ""), "from": n} for s, n in zip(new, numbers)]
    for n, step in enumerate(new):
        now = _ours(step.get("summary"))
        if now is None:
            continue
        same = came[n] is not None and (old[came[n]].get("text") or "") == step["text"]
        rest = break_at(items, n, steps) if now[1] or breaks and not same else ""
        step["summary"] = BETWEEN.join(x for x in (total if not n else "", rest) if x)


def _plain(text: str) -> str:
    from .easy import plain_step  # here: it imports this module
    return plain_step(text)[0]
