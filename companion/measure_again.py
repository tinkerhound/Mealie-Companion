"""Renews a bracket of Companion's own when a person changed only the amount in front of it: "375°F (175°C)" becomes
"375°F (190°C)". No AI, and what a person typed stays.

A bracket is Companion's own when the undo data says that it put exactly this one behind exactly that amount, in this step
or ingredient. In a recipe with an Easy to follow copy that may also be the step or ingredient of the other one it belongs
to (the saved pair knows which): the copy got its brackets from the original. It is renewed when the last text Companion
wrote had it there and the text now has it unchanged behind another amount. Anything else stays for a person: a bracket of
the writer, one a person changed, an amount that is gone, a step that can't be recognised, undo data that was thrown away.
"""

from __future__ import annotations

import copy
import re
from dataclasses import dataclass, field, replace
from datetime import datetime
from pathlib import Path
from typing import Callable

from . import food_weights, step_times
from .cleanup_feature import SuggestionStore
from .easy_sync import CLEAR, SOURCE, TARGET, _alike, _by_text, line_facts, step_facts
from .log import get_logger
from .mealie import MealieClient
from .measure_feature import (FEATURE, NOTE_TITLES, ONLY_GRAMS, TITLES, MeasureSettings, _percents, Wrote, _bare, _done_by_us, _line, _notes, _put_in, _with_comma, _words,
                              as_read, marker, still_fits, wrote)
from .measures import behind, followed, holds, is_amount, taken_back, unmeasured, wording
from .store import FAILED, PENDING, WRITTEN, SnapshotStore, trimmed, utc_now
from .writer import WORDS, WriteResult, apply_change, marker_value, with_marker

log = get_logger("measure")
STEPS, LINES, NOTES = "recipeInstructions", "recipeIngredient", "notes"
_TIME = "durationSeconds"
_OTHER = {SOURCE[way]: TARGET[way] for way in SOURCE}


@dataclass
class Known:
    """What Companion wrote in a recipe."""
    steps: dict[str, set[tuple]] = field(default_factory=dict)  # the words of a step -> (amount, the piece behind it)
    lines: dict[str, list[tuple[dict, set[str]]]] = field(default_factory=dict)  # by id: the line and the pieces in it
    notes: list[tuple[str, str]] = field(default_factory=list)
    times: set[int] = field(default_factory=set)  # the times it gave to steps, in seconds
    last: dict[str, list[dict]] = field(default_factory=dict)  # the steps and lines as it left them, also for another reason


@dataclass
class Again:
    changes: dict = field(default_factory=dict)
    ours: dict[str, list[list[str]]] = field(default_factory=dict)  # the pieces in each step and line that is sent
    said: list[str] = field(default_factory=list)


def _text(item: dict, key: str = "text") -> str:
    return item.get(key) or ""


def _note(line: dict) -> str:
    """With a space in front, where a piece starts."""
    return f" {_text(line, 'note')}" if _text(line, "note") else ""


def known(store: SnapshotStore, recipe: dict) -> Known:
    out, ours = Known(), wrote(store, recipe)
    try:
        history = store.history(recipe["id"])
    except (OSError, ValueError) as exc:
        log.warning("Can't see what Companion wrote in %r (%s)", recipe.get("name"), exc)
        return out
    there = (recipe.get("extras") or {}).values()
    for _, snap in history:
        if snap.get("status") != WRITTEN and not (snap.get("status") == PENDING and snap.get("markerValue") in there):
            continue
        old, sent = snap.get("old") or {}, snap.get("sent") or {}
        out.last.update({kind: sent[kind] for kind in (STEPS, LINES) if sent.get(kind)})
        if snap.get("feature") not in (FEATURE, WORDS) or not _done_by_us(recipe):
            continue
        out.times |= {new[_TIME] for before, new in zip(old.get(STEPS) or [], sent.get(STEPS) or [])
                      if new.get(_TIME) and new[_TIME] != before.get(_TIME)}
        for step in sent.get(STEPS) or []:
            words = _words(_text(step))
            out.steps.setdefault(words, set()).update(
                (x.says, x.piece) for x in behind(_text(step), ours.steps.get(words, ()))
                if x.says and not any(holds(text, x.piece) for text in ours.texts.get(words, ())))  # also the writer's
        for line in sent.get(LINES) or []:
            pieces = {x for x in ours.lines.get(line.get("referenceId"), ()) if holds(_note(line), x)}
            if pieces:
                out.lines.setdefault(line["referenceId"], []).append((line, pieces))
        out.notes += [(n["title"], _text(n)) for n in sent.get(NOTES) or []
                      if n not in (old.get(NOTES) or []) and _text(n, "title").startswith(sum(NOTE_TITLES, ()))]
    return out


def _facts(steps: list[dict]) -> list[dict]:
    return [step_facts({"text": _text(s)}) for s in steps]


def _matched(was: list[dict], now: list[dict]) -> dict[int, int]:
    """new position -> old position, of the steps that are surely the same."""
    return {n: k for n, k in enumerate(_by_text(_facts(was), _facts(now))) if k is not None and _alike(
        *({"text": wording(_text(x))} for x in (was[k], now[n]))) >= CLEAR}


def _rewritten(was: list[dict], now: list[dict], same: dict[int, int], times: set[int]) -> dict[int, int]:
    """new position -> old position, of steps with such new words that only the time Companion gave it still says which one it
    was. Only for that time: "Bake 25 minutes" became "Add the sugar", and 25 minutes would stay with it. Also when the new words
    look like those of another step: that one had another time."""
    same = {n: k for n, k in same.items() if now[n].get(_TIME) == was[k].get(_TIME)}
    left = [k for k in range(len(was)) if k not in same.values() and was[k].get(_TIME) in times and step_times.says_so(was[k])]
    out = {}
    for n, step in enumerate(now):
        found = [k for k in left if was[k][_TIME] == step.get(_TIME)] if n not in same else []
        if found:
            out[n] = min(found, key=lambda k: abs(k - n))
            left.remove(out[n])
    return out


def _linked_steps(base: dict, side: str, last: list[dict], there: Known) -> list[set]:
    """For each of these steps, what Companion wrote in the steps of the other recipe it belongs to."""
    mine, theirs = base[side]["steps"], base[_OTHER[side]]["steps"]
    left = there.last.get(STEPS) or []
    their_last = _by_text(_facts(left), theirs)
    out = []
    for k in _by_text(mine, _facts(last)):
        found: set = set()
        for step, m in zip(theirs, their_last) if k is not None else ():
            of_copy, of_original = (mine[k], step) if side == "copy" else (step, mine[k])
            if of_copy.get("from") and of_copy["from"] == of_original["uid"]:
                for text in {step["raw"], *([_text(left[m])] if m is not None else [])}:
                    found |= there.steps.get(_words(text), set())
        out.append(found)
    return out


def _steps(recipe: dict, settings: MeasureSettings, mine: Known, there: Known, base: dict | None, side: str, out: Again) -> None:
    was, now = mine.last.get(STEPS) or [], recipe.get(STEPS) or []
    linked = _linked_steps(base, side, was, there) if base else [set()] * len(was)
    same, steps, ours = _matched(was, now), copy.deepcopy(now), [[] for _ in now]
    for n, k in same.items():
        before, pieces = _text(was[k]), mine.steps.get(_words(_text(was[k])), set()) | linked[k]
        if settings.steps:
            text, ours[n] = followed(before, _text(now[n]), pieces, settings.what)
        else:
            text, ours[n] = _text(now[n]), sorted({x for _, x in pieces if holds(_text(now[n]), x)})
        if text != _text(now[n]):
            steps[n]["text"] = text
            out.said.append(f"Step {n + 1}: {text}")
        time = now[n].get(_TIME)
        if settings.times and time in mine.times and time == was[k].get(_TIME) and step_times.says_so(was[k]) and step_times.stated(text) != time:
            steps[n][_TIME] = step_times.stated(text)  # "25 minutes" became "30 minutes", or "until golden"
            out.said.append(f"Step {n + 1}, its time: {step_times.words(steps[n][_TIME]) if steps[n][_TIME] else 'none'}")
    for n in _rewritten(was, now, same, mine.times) if settings.times else ():
        steps[n][_TIME] = step_times.stated(_text(now[n]))
        if steps[n][_TIME] != now[n][_TIME]:
            out.said.append(f"Step {n + 1}, its time: {step_times.words(steps[n][_TIME]) if steps[n][_TIME] else 'none'}")
    if steps != now:
        out.changes[STEPS], out.ours[STEPS] = steps, ours


def _states(recipe: dict, mine: Known, there: Known, base: dict | None, side: str) -> dict[str, tuple[dict, set[str]]]:
    """By the line's id: the line as Companion left it, and the pieces of its own in it."""
    def says(facts: dict) -> tuple:
        return facts["amount"], facts["unit"], facts["note"]

    left = {i.get("referenceId"): line_facts(i) for i in mine.last.get(LINES) or []}
    refs: dict = {}
    if base:
        left = {**{x["ref"]: x for x in base[side]["lines"]}, **left}  # making the copy wrote no lines of its own
        refs = base.get("refs") or {}
        refs = refs if side == "original" else {b: a for a, b in refs.items()}
    out = {}
    for line in recipe.get(LINES) or []:
        ref = line.get("referenceId")
        states = mine.lines.get(ref, []) + there.lines.get(refs.get(ref), [])
        found = next((x for x in reversed(states) if ref in left and says(line_facts(x[0])) == says(left[ref])), None)
        if found:
            out[ref] = found
    return out


def _line_again(was: dict, now: dict, pieces: set[str], settings: MeasureSettings) -> tuple[dict, list[str]]:
    """The line, and the pieces of ours in it."""
    mine = {x for x in pieces if holds(_note(was), x) == holds(_note(now), x)}
    if not mine:
        return now, []

    def made(line: dict, how: MeasureSettings) -> tuple[dict, set[str]]:
        plain = _bare(line, True, Wrote(lines={line.get("referenceId"): mine}))
        new = _line(plain, how, False)
        return new, _put_in(_text(plain, "note"), _text(new, "note"), set())

    # As set now; as usual, when that says nothing. Always: it is there, so it has to be right, also when Mealie converts the line.
    ways = replace(settings, always=True), MeasureSettings(lines=settings.lines, always=True)
    if weighed := [x for x in mine if re.search(food_weights.SAYS, x)]:  # it can be wrong now by another food too, also when it was switched off since
        ways = ways[0], replace(ways[1], lines="amount", grams=True)
    if weighed and all(ONLY_GRAMS.fullmatch(x) for x in mine):  # Mealie converts this line: no other size
        ways = tuple(replace(how, other=False, smaller=False, bigger=False) for how in ways)
    then = [made(was, how)[1] for how in ways]
    # "(8 oz) (240 ml)", from before ``measures.in_own_bracket``: made again it is not there, and it can be wrong now
    beside = any(x.startswith("(") and not any(x in y for y in then) for x in mine)
    same = is_amount(now.get("quantity")) and (now["quantity"], line_facts(now)["unit"]) == (was.get("quantity"), line_facts(was)["unit"])
    if then == [made(now, how)[1] for how in ways] and (same or any(then) and not beside):
        return now, sorted(mine)
    if not is_amount(now.get("quantity")):  # the amount in front is gone: whose size is it now?
        return now, []
    new, put = next((x for x in (made(now, how) for how in ways) if x[1]), (made(now, ways[0])[0], set()))
    return ({**copy.deepcopy(now), "note": _text(new, "note"), "display": ""} if _text(new, "note") != _text(now, "note") else now), sorted(put)


def _notes_again(recipe: dict, settings: MeasureSettings, notes: list[tuple], lines: list[dict]) -> list[dict]:
    """The note under the recipe, when it is just as Companion wrote it and an ingredient in it is not. ``lines``: without
    the pieces of ours."""
    old = recipe.get(NOTES) or []
    at = [n for n, x in enumerate(old) if (_text(x, "title"), _text(x)) in notes and _text(x, "title").startswith(tuple(TITLES.values()))]
    if len(at) != 1:
        return old
    there = {unmeasured(as_read(_with_comma(x))) for x in lines}
    if all(unmeasured(row) in there for row in _text(old[at[0]]).split("\n\n")):
        return old
    return old[:at[0]] + _notes(recipe, lines, [], settings.what, False) + old[at[0] + 1:]


def _percents_again(recipe: dict, notes: list[tuple], lines: list[dict]) -> list[dict]:
    """The same for baker's percentages. When they are not certain any more, the note goes."""
    old = recipe.get(NOTES) or []
    at = [n for n, x in enumerate(old) if (_text(x, "title"), _text(x)) in notes and _text(x, "title") in NOTE_TITLES[1]]
    new = _percents(recipe, lines) if len(at) == 1 else None
    if len(at) != 1 or new and new["text"] == _text(old[at[0]]):
        return old
    return old[:at[0]] + ([new] if new else []) + old[at[0] + 1:]


def plan(recipe: dict, settings: MeasureSettings, mine: Known, there: Known | None = None, pair: dict | None = None,
         side: str = "original") -> Again:
    """``there`` and ``pair`` (its saved facts, ``pair["sync"]``): of the other recipe, when there is an easy copy."""
    out, there = Again(), there or Known()
    if not settings.on or "undone" in marker(recipe):
        return out
    settings = settings.that_work
    base = pair if pair and there else None
    now = recipe.get(LINES) or []
    states = _states(recipe, mine, there, base, side)
    if settings.lines != "off":
        rows = [_line_again(*(states[x["referenceId"]][0], x, states[x["referenceId"]][1]), settings)
                if x.get("referenceId") in states else (x, []) for x in now]
        if any(new != old for (new, _), old in zip(rows, now)):
            out.changes[LINES], out.ours[LINES] = [x for x, _ in rows], [x for _, x in rows]
            out.said += [as_read(new) for (new, _), old in zip(rows, now) if new != old]
    if settings.in_steps:
        _steps(recipe, settings, mine, there, base, side, out)
    if settings.note or settings.bakers:
        bare = [_bare(x, True, Wrote(lines={x.get("referenceId"): states.get(x.get("referenceId"), (None, set()))[1]})) for x in now]
        written = mine.notes + there.notes
        notes = _notes_again(recipe, settings, written, bare) if settings.note else recipe.get(NOTES) or []
        if settings.bakers:
            notes = _percents_again({**recipe, NOTES: notes}, written, bare)
        if notes != (recipe.get(NOTES) or []):
            out.changes[NOTES] = notes
            out.said.append("The note with the measurements")
    return out


def renew(client: MealieClient, store: SnapshotStore, suggestions: SuggestionStore, recipe: dict, settings: MeasureSettings, *,
          other: dict | None = None, pair: dict | None = None, side: str = "original",
          now: Callable[[], datetime] = utc_now) -> WriteResult | None:
    """Do it for one recipe. None: nothing to renew."""
    todo = plan(recipe, settings, known(store, recipe), known(store, other) if other else None, pair, side)
    if not todo.changes:
        return None
    changes = {**todo.changes, "extras": with_marker(recipe.get("extras"), FEATURE, marker_value(f"{len(todo.said)} renewed", now()))}
    result = apply_change(client, store, recipe, changes, feature=FEATURE, note={"renewed": todo.ours}, now=now)
    still_fits(suggestions, recipe, result)
    log.info("%r was edited: what Companion added itself is right again (undo with: undo %s): %s", recipe.get("name"), recipe["slug"],
             "; ".join(todo.said))
    return result


# --- undo ------------------------------------------------------------------------------------------------


class Unclear(Exception):
    """What a person changed since can't be told apart from what is undone."""


def undo_around(store: SnapshotStore, recipe: dict, path: Path, snap: dict) -> dict | None:
    """What to write to undo ``snap`` where a person edited the recipe between that and a renewal: only the sizes go back, and
    the edit stays. None: there was no such edit."""
    if snap.get("feature") != FEATURE or trimmed(snap):
        return None
    later = [x for _, x in store.since(recipe["id"], path) if x["status"] != FAILED]
    if not any("renewed" in x for x in later) or all(
            a.get("updatedAtAfter") == b.get("updatedAtBefore") for a, b in zip(later, later[1:])):
        return None
    ours, out = wrote(store, recipe, undone=True), {}
    old, sent = snap["old"], snap["sent"]
    for kind, read, put_with in ((STEPS, _text, ours.steps), (LINES, _note, ours.lines)):
        if kind not in sent:
            continue
        now, was = recipe.get(kind) or [], sent[kind]
        at = {x.get("referenceId"): k for k, x in enumerate(was)}
        same = _matched(was, now) if kind == STEPS else {n: at[x["referenceId"]] for n, x in enumerate(now) if x.get("referenceId") in at}
        items = copy.deepcopy(now)
        for k, item in enumerate(was):
            key = _words(_text(item)) if kind == STEPS else item.get("referenceId")
            pieces = {x for x in put_with.get(key, ()) if holds(read(item), x)}
            here = [n for n, m in same.items() if m == k]
            if pieces and not here and any(holds(read(x), p) for n, x in enumerate(now) if n not in same for p in pieces):
                raise Unclear()
            for n in here if pieces else ():
                text = taken_back(read(now[n]), read(item), read(old[kind][k]), pieces)
                if text is None:
                    raise Unclear()
                if text != read(now[n]):
                    items[n].update({"text": text} if kind == STEPS else {"note": text.removeprefix(" "), "display": ""})
            for n in here if kind == STEPS else ():
                if item.get(_TIME) != old[kind][k].get(_TIME) and now[n].get(_TIME) == item.get(_TIME):
                    items[n][_TIME] = old[kind][k].get(_TIME)
        if kind == STEPS:
            given = {x[_TIME] for x, before in zip(was, old[kind]) if x.get(_TIME) and x[_TIME] != before.get(_TIME)}
            for n, k in _rewritten(was, now, same, given).items():
                items[n][_TIME] = old[kind][k].get(_TIME)
            refs = lambda s: {r.get("referenceId") for r in s.get("ingredientReferences") or []}  # noqa: E731
            put = [refs(x) - refs(before) for x, before in zip(was, old[kind])]
            for n, x in enumerate(items):  # in a step that is not one of these any more: every link that was put in
                gone = put[same[n]] if n in same else set().union(*put)
                if gone & refs(x):
                    x["ingredientReferences"] = [r for r in x["ingredientReferences"] if r.get("referenceId") not in gone]
        out[kind] = items
    if NOTES in sent:
        out[NOTES] = copy.deepcopy(recipe.get(NOTES) or [])
    for titles in NOTE_TITLES if NOTES in sent else ():
        now = out[NOTES]
        put, back = ([x for x in rows if (_text(x, "title"), _text(x)) not in {(_text(y, "title"), _text(y)) for y in others}
                      and _text(x, "title").startswith(titles)]
                     for rows, others in ((sent[NOTES], old.get(NOTES) or []), (old.get(NOTES) or [], sent[NOTES])))
        said = [(_text(x, "title"), _text(x)) for x in now]
        at = next((said.index((_text(x, "title"), _text(x))) for x in put if (_text(x, "title"), _text(x)) in said), None)
        if at is not None:
            out[NOTES] = now[:at] + copy.deepcopy(back) + now[at + 1:]
        elif back and not put:  # the renewal took the note away
            out[NOTES] = now + copy.deepcopy(back)
    if "extras" in old:
        out["extras"] = copy.deepcopy(old["extras"])
    return out
