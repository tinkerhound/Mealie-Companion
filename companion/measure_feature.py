"""Puts the other system of measurement in a recipe: in the steps, the ingredient lines and a note.

Each of the three has its own setting. The numbers come from ``measures.py``. Everything goes in one write, on the
usual way (``writer``), so there is one backup and one undo for it.

The usual order is "2 pounds (905 g) beef", and that is how it is in the steps and the note. An ingredient line can't
have it there: Mealie always shows amount, unit, food and then the line's note, on a row of its own under it. So there
it goes in the note, and the amount, unit and food stay what they are: Mealie needs them when the servings change and
for the shopping list. Mealie does not recalculate a note: that is why there is the choice between the
amount and the rule. A line that is only text (never parsed) gets nothing.
"""

from __future__ import annotations

import copy
import re
from dataclasses import dataclass, field
from datetime import datetime
from typing import Callable

from .cleanup_feature import SuggestionStore, ingredient_line
from .config import Config
from .log import get_logger
from .mealie import MealieClient
from .measures import BOTH, METRIC, US, add_other, other_amount, rule_for, says_other
from .store import SnapshotStore, utc_now
from .writer import MARKERS, WriteResult, apply_change, marker_value, with_marker

log = get_logger("measure")
FEATURE = "measure"
TITLES = {METRIC: "Ingredients in metric", US: "Ingredients in US measures", BOTH: "Ingredients in the other measurements"}
# What this wrote behind a line before: replaced when it is done again, with another setting or other amounts.
_OURS = re.compile(r"\s*\((?:[\d./ ]+ (?:g|kg|ml|l|oz|lb|fl oz|cups?|tsp|tbsp)|1(?:00)? (?:oz|lb|g|kg|cup|pint|quart|gallon|fl oz|ml|dl|l) = "
                   r"[\d.]+ (?:g|ml|l|oz|lb|fl oz|cups))\)$")


@dataclass(frozen=True)
class MeasureSettings:
    steps: bool = False
    lines: str = "off"
    note: bool = False
    add: str = BOTH

    @classmethod
    def of(cls, config: Config) -> "MeasureSettings":
        return cls(config.measure_steps, config.measure_lines, config.measure_note, config.measure_add)

    @property
    def on(self) -> bool:
        return self.steps or self.lines != "off" or self.note


@dataclass
class MeasurePlan:
    changes: dict = field(default_factory=dict)  # the fields to send, without the marker
    said: list[str] = field(default_factory=list)  # each new text, for people

    @property
    def empty(self) -> bool:
        return not self.changes


def marker(recipe: dict) -> str:
    """Set when it was done before, or undone: then what is there now is the owner's choice."""
    return str((recipe.get("extras") or {}).get(MARKERS[FEATURE]) or "")


def _done_by_us(recipe: dict) -> bool:
    """What looks like ours is ours. Without this, "(227 g)" or a note is the writer's own, and stays."""
    return bool(marker(recipe)) and "undone" not in marker(recipe)


def plan(recipe: dict, settings: MeasureSettings) -> MeasurePlan:
    out = MeasurePlan()
    ours = _done_by_us(recipe)
    old_steps, old_lines, old_notes = (recipe.get(k) or [] for k in ("recipeInstructions", "recipeIngredient", "notes"))
    if settings.lines != "off":
        lines = [_line(x, settings, ours) for x in old_lines]
        changed_lines = [new for old, new in zip(old_lines, lines) if new != old]
        if changed_lines:
            out.changes["recipeIngredient"] = lines
            out.said += [as_read(x) for x in changed_lines]
    if settings.steps:
        steps = [{**copy.deepcopy(s), "text": add_other(s.get("text") or "", settings.add)} for s in old_steps]
        changed = [(n, new["text"]) for n, (old, new) in enumerate(zip(old_steps, steps), 1) if new["text"] != (old.get("text") or "")]
        if changed:
            out.changes["recipeInstructions"] = steps
            out.said += [f"Step {n}: {text}" for n, text in changed]
    if settings.note:
        notes = _notes(recipe, old_lines, old_notes, settings.add, ours)
        if notes != old_notes:
            out.changes["notes"] = notes
            if len(notes) >= len(old_notes):
                out.said.append(f"Note “{notes[-1]['title']}”: " + "; ".join(notes[-1]["text"].split("\n\n")))
    return out


def as_read(line: dict, other: str = "") -> str:
    """"2 pounds beef" (with ``other``: "2 pounds (905 g) beef", the usual order), put together the way Mealie shows it. What Mealie made of it (``display``) is there only after
    a save, so with it the same line would read differently before and after."""
    unit, quantity = line.get("unit") or {}, line.get("quantity")
    if not unit or not quantity:
        return ingredient_line(line, fractions=True)
    many = isinstance(quantity, (int, float)) and quantity > 1
    short = unit.get("useAbbreviation") and unit.get("abbreviation")
    name = (many and unit.get("pluralAbbreviation") or short) if short else (many and unit.get("pluralName") or unit.get("name"))
    if other:
        name = f"{name} ({other})"
    return ingredient_line({**line, "display": "", "unit": {**unit, "name": name}}, fractions=True)


def _with_comma(line: dict) -> dict:
    """For the note under the recipe: "butter, room temperature". Mealie sets the two apart on screen, plain text
    can't. No comma before a bracket or where the words carry on ("lemon curd or store-bought")."""
    food, words = (line.get("food") or {}).get("name"), (line.get("note") or "").split()
    if not (food and line.get("unit") and line.get("quantity") and words and words[0][0].isalnum()) or words[0].lower() in ("or", "and", "and/or"):
        return line
    return {**line, "food": {**line["food"], "name": f"{food},"}}


def _bare(line: dict, ours: bool) -> dict:
    """The line without what this put behind it before."""
    if not ours:
        return line
    return {**line, "note": _OURS.sub("", line.get("note") or ""), "display": _OURS.sub("", line.get("display") or "")}


def _there_already(line: dict) -> bool:
    """The recipe has it already, in the note or (after an import) in the food's name: "2 pounds (900g) ground beef"."""
    return says_other(line.get("quantity"), line.get("unit"), (line.get("food") or {}).get("name") or "", line.get("note") or "")


def _line(line: dict, settings: MeasureSettings, ours: bool) -> dict:
    if not line.get("quantity"):
        return line
    bare = _bare(line, ours)
    old = bare.get("note") or ""
    if _there_already(bare):
        return line
    other = other_amount(line["quantity"], line.get("unit"), settings.add)
    if not other:
        note = add_other(old, settings.add)  # 1 can, "14 oz": the size of the can stays the same with other servings
    else:
        text = other if settings.lines == "amount" else rule_for(line.get("unit"), settings.add)
        note = f"{old} ({text})".strip()
    return line if note == (line.get("note") or "") else {**copy.deepcopy(line), "note": note, "display": ""}


def _notes(recipe: dict, lines: list[dict], notes: list[dict], add: str, ours: bool) -> list[dict]:
    rows = []
    for line in (_bare(x, ours) for x in lines):
        if _there_already(line):
            continue
        other = other_amount(line.get("quantity"), line.get("unit"), add)
        line = _with_comma(line)
        text = as_read(line)
        new = as_read(line, other) if other else add_other(text, add)  # no other: only text, or a unit such as a can
        if new != text:
            rows.append(new)
    others = [n for n in notes if not ours or not (n.get("title") or "").startswith(tuple(TITLES.values()))]
    if not rows:
        return others
    servings = recipe.get("recipeServings")
    about = f" (for {servings:g} serving{'' if servings == 1 else 's'})" if isinstance(servings, (int, float)) and servings > 0 else ""
    # An empty line between them: Mealie shows notes as Markdown, where a single new line is only a space.
    return copy.deepcopy(others) + [{"title": TITLES[add] + about, "text": "\n\n".join(rows)}]


def steps_wait(suggestions: SuggestionStore, recipe_id: str, settings: MeasureSettings) -> bool:
    """Someone still has to decide about new steps, which were made for the steps as they are now."""
    return settings.steps and suggestions.get(recipe_id) is not None


def write(client: MealieClient, store: SnapshotStore, suggestions: SuggestionStore, recipe: dict, settings: MeasureSettings, *,
          dry_run: bool = False, now: Callable[[], datetime] = utc_now) -> tuple[MeasurePlan, WriteResult | None]:
    """Do it for one recipe: (what it is, the write or None if there was nothing to add)."""
    todo = plan(recipe, settings)
    if todo.empty:
        return todo, None
    changes = {**todo.changes, "extras": with_marker(recipe.get("extras"), FEATURE, marker_value(f"{len(todo.said)} added", now()))}
    result = apply_change(client, store, recipe, changes, feature=FEATURE, dry_run=dry_run, now=now)
    if not dry_run:
        # What waits for this recipe still fits: its tags did not change, and neither did what the steps say.
        from .tagging import TagSuggestionStore  # it imports the clean-up too
        suggestions.moved(recipe["id"], recipe["updatedAt"], result.recipe["updatedAt"])
        TagSuggestionStore(suggestions.root.parent).moved(recipe, result.recipe)
        log.info("Added the other measurements to %r (%d texts; undo with: undo %s)", recipe.get("name"), len(todo.said), recipe["slug"])
    return todo, result
