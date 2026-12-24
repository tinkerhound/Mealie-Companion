"""The small lines that Companion puts above steps of an easy copy: how long the whole recipe takes (``EASY_TIMES``).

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
TIMES = "times"
_TOTAL = re.compile(r"^Whole recipe: about ")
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
    """The total time the recipe gives itself, in minutes. 0: none, or it says more than a plain time ("plus chilling")."""
    said = str(recipe.get("totalTime") or "")
    return 0 if _ONLY_TIME.sub("", timing._DURATION.sub(" ", said)) else sum(timing.durations(said))


def _about(minutes: float) -> str:
    return "about " + step_times.words(60 * (5 * round(minutes / 5) if minutes >= 10 else max(1, round(minutes))))


def whole_recipe(recipe: dict, times: timing.Times | None) -> str:
    """"Whole recipe: about 1 hour 30 minutes, hands-on about 25 minutes", or "" when the total is not certain: the recipe gives
    no total of its own and a wait has no time ("rise until doubled"), or its own total can't be true."""
    longest = work = 0.0
    untimed = night = False
    for step in recipe.get("recipeInstructions") or []:
        for s in re.split(r"(?<=[.!?;])\s+|\n", step.get("text") or ""):
            if not s or timing._KEEPING.search(s):
                continue
            found, waiting = timing.durations(s), timing._WAITING.search(timing._TO_BOIL.sub("", s))
            longest = max([longest, *found])
            night = night or bool(timing._OVERNIGHT.search(s) or timing._DAY_BEFORE.search(s))
            untimed = untimed or bool(waiting and not found or timing._SLOW_COOKER.search(s) and not found)
            if timing._WORKING.search(s) and not waiting and not timing._PARALLEL.search(s):
                work += sum(timing._step_times(s))
    total = _own_total(recipe)
    if total:
        if total < max(longest, timing.OVERNIGHT_MINUTES if night else 0):
            return ""
    elif times and not (untimed or night or times.overnight):
        total = times.total
    if not total:
        return ""
    hands_on = max(times.hands_on, work) if times else 0
    return f"Whole recipe: {_about(total)}" + (f", hands-on {_about(hands_on)}" if 0 < hands_on <= total else "")


# --- on the steps of the copy -----------------------------------------------------------------------------


def add(items: list[dict], recipe: dict, wanted: tuple[str, ...], times: timing.Times | None) -> None:
    """``note`` on the items of a new version (``easy.assemble``)."""
    if TIMES in wanted and items and (line := whole_recipe(recipe, times)):
        items[0]["note"] = line


def follow(old: list[dict], new: list[dict]) -> None:
    """Syncing changes the copy's steps from ``old`` to ``new``: the line about the whole recipe stays above the first one, and goes
    when a time in the steps is another one now."""
    line = next((s["summary"] for s in old if _TOTAL.match(s.get("summary") or "")), "")
    for step in new:
        if _TOTAL.match(step.get("summary") or ""):
            step["summary"] = ""
    if line and new and not new[0].get("summary") and _said({"recipeInstructions": old}) == _said({"recipeInstructions": new}):
        new[0]["summary"] = line
