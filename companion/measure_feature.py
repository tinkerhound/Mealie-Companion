"""Puts the other measurements in a recipe: in the steps, the ingredient lines and a note.

Each of the three has its own setting, and so has what to add: the other system, a smaller unit, a bigger one. The numbers
come from ``measures.py``. Everything goes in one write, on the usual way (``writer``), so there is one backup and one undo
for it.

The usual order is "2 pounds (905 g) beef", and that is how it is in the steps and the note. An ingredient line can't
have it there: Mealie always shows amount, unit, food and then the line's note, on a row of its own under it. So there
it goes in the note, and the amount, unit and food stay what they are: Mealie needs them when the servings change and
for the shopping list. Mealie does not recalculate a note: that is why there is the choice between the
amount and the rule. A line that is only text (never parsed) gets nothing.

Mealie has its own switch for units, for each browser. It converts the amount and unit of a line whose unit has a standard
value, and leaves the note alone: "480 ml (480 ml)". So such a line gets nothing either, unless MEASURE_LINES_ALWAYS says so.
What is there already stays, and what this put there itself is still made right when the amount changes.

What cups of a known food weigh (``food_weights.py``, MEASURE_GRAMS) goes in the same bracket of a line and of the note: "(480 ml / about 250 g)".
Never in a step. Mealie does not convert to a weight, so a line that it converts itself can have that part alone.

Baker's percentages (``bakers.py``, BAKERS_PERCENT) have a note of their own.

The time a step says (``step_times.py``, STEP_TIMES) goes in the same write: it is about the same steps, at the same moment.
So do the links from the steps to the ingredients (``step_links.own``, LINK_STEPS).
"""

from __future__ import annotations

import copy
import html
import re
from dataclasses import dataclass, field, replace
from datetime import datetime
from typing import Callable, Mapping, Sequence

from . import bakers, food_weights, step_links, step_times
from .cleanup_feature import SuggestionStore, ingredient_line
from .config import Config
from .easy_values import mismatch
from .log import get_logger
from .mealie import MealieClient
from .measures import (BOTH, KINDS, METRIC, US, What, _both, add_other, in_own_bracket, is_amount, measured, other_amount, own_pairs, pairs, put_in, renewed, rule_for,
                       says_other, says_own, unread_doubts, without)
from .mixed_numbers import FRACTION, NUMBER_WORDS, V, joined, unmarked
from .store import PENDING, WRITTEN, SnapshotStore, utc_now
from .writer import MARKERS, WORDS, WriteResult, apply_change, marker_value, with_marker

log = get_logger("measure")
FEATURE = "measure"
TITLES = {METRIC: "Ingredients in metric", US: "Ingredients in US measures", BOTH: "Ingredients in the other measurements"}
NOTE_TITLES = (tuple(TITLES.values()), (bakers.TITLE,))  # each kind of note under the recipe
# What this wrote behind a line before: replaced when it is done again, with another setting or other amounts.
_SIZE = r"(?:about )?[\d./ ]+ (?:g|kg|ml|l|oz|lb|fl oz|cups?|pints?|quarts?|gallons?|dl|tsp|tbsp)"
_OURS = re.compile(rf"\s*\({_SIZE}(?:(?: / {_SIZE})*|(?: = {_SIZE}){{1,2}})\)$")
ONLY_GRAMS = re.compile(rf"\({food_weights.SAYS}\)$")


def _names(brackets: bool, times: bool, links: bool, percents: bool) -> str:
    names = [name for name, on in (("other measurements", brackets), ("step times", times), ("ingredient links", links), (bakers.TITLE.lower(), percents)) if on]
    return " and ".join([", ".join(names[:-1]), names[-1]] if names[1:] else names or ["other measurements"])


def name_of(said: Sequence[str]) -> str:
    """What one recipe really gets, for people. ``said``: that of its ``MeasurePlan``, or as the dry run list keeps it."""
    said = [x for x in said if not x.endswith(DOUBT)]
    times, links, percents = (sum(bool(sign.match(x)) for x in said) for sign in (_ITS_TIME, _ITS_LINKS, _ITS_PERCENTS))
    return _names(len(said) > times + links + percents, bool(times), bool(links), bool(percents))


_ITS_TIME, _ITS_LINKS, _ITS_PERCENTS = re.compile(r"Step \d+, its time: "), re.compile(r"Step \d+, linked to: "), re.compile(f"Note “{bakers.TITLE}”: ")

# Someone has to look at it: which of the two is wrong can't be known.
DOUBT = "the two sizes do not match. Companion leaves them as they are; please correct the wrong one"


@dataclass(frozen=True)
class MeasureSettings:
    steps: bool = False
    lines: str = "off"
    note: bool = False
    add: str = BOTH
    other: bool = True
    smaller: bool = False
    bigger: bool = False
    kinds: tuple[str, ...] = KINDS
    always: bool = False  # also a line that Mealie can convert itself
    times: bool = False  # the time a step says, in Mealie's field for it
    grams: bool = False  # what cups of a known food weigh
    bakers: bool = False  # baker's percentages, in a note of their own
    links: bool = False  # from the steps as they are to the ingredients

    @classmethod
    def of(cls, config: Config) -> "MeasureSettings":
        kinds = zip(KINDS, (config.measure_weights, config.measure_volumes, config.measure_temperatures, config.measure_lengths))
        return cls(config.measure_steps, config.measure_lines, config.measure_note, config.measure_add, config.measure_other,
                   config.measure_smaller, config.measure_bigger, tuple(kind for kind, on in kinds if on), config.measure_lines_always, config.step_times, config.measure_grams, config.bakers_percent, config.link_steps)

    @property
    def what(self) -> What:
        return What(self.add, self.other, self.smaller, self.bigger, self.kinds, self.grams)

    @property
    def somewhere(self) -> bool:
        return self.steps or self.lines != "off" or self.note

    @property
    def brackets(self) -> bool:
        return self.somewhere and not self.what.nothing or self.what.weighs and (self.lines == "amount" or self.note)

    @property
    def on(self) -> bool:
        return self.brackets or self.times or self.bakers or self.links

    @property
    def in_steps(self) -> bool:
        return self.steps or self.times or self.links

    @property
    def that_work(self) -> "MeasureSettings":
        """Without a place for brackets when there is nothing to put in them."""
        return self if self.brackets else replace(self, steps=False, lines="off", note=False)

    @property
    def name(self) -> str:
        """What this can add, for people. For one recipe: ``name_of``."""
        return _names(self.brackets, self.times, self.links, self.bakers)

    @property
    def why_nothing(self) -> str:
        """Which settings are why nothing is added, or ""."""
        if not self.somewhere:
            return "MEASURE_STEPS, MEASURE_LINES and MEASURE_NOTE are all off, and STEP_TIMES, LINK_STEPS and BAKERS_PERCENT too"
        if not (self.other or self.smaller or self.bigger):
            return "MEASURE_OTHER, MEASURE_SMALLER and MEASURE_BIGGER are all off"
        if not self.kinds:
            return "MEASURE_WEIGHTS, MEASURE_VOLUMES, MEASURE_TEMPERATURES and MEASURE_LENGTHS are all off"
        return "MEASURE_SMALLER and MEASURE_BIGGER are only for weights and volumes, and those are off" if self.what.nothing else ""


@dataclass
class MeasurePlan:
    changes: dict = field(default_factory=dict)  # the fields to send, without the marker
    said: list[str] = field(default_factory=list)  # each new text, for people
    doubts: list[str] = field(default_factory=list)  # each amount in two sizes that do not match

    @property
    def empty(self) -> bool:
        return not self.changes


def marker(recipe: dict) -> str:
    """Set when it was done before, or undone: then what is there now is the owner's choice."""
    return str((recipe.get("extras") or {}).get(MARKERS[FEATURE]) or "")


def _done_by_us(recipe: dict) -> bool:
    """What looks like ours is ours. Without this, "(227 g)" or a note is the writer's own, and stays."""
    return bool(marker(recipe)) and "undone" not in marker(recipe)


@dataclass
class Wrote:
    """The brackets this put in the recipe: "(905 g)", "/ 905 g". By the line's id, and by the words of the step, because
    Mealie gives a step a new id on each save."""
    lines: dict[str, set[str]] = field(default_factory=dict)
    steps: dict[str, set[str]] = field(default_factory=dict)
    texts: dict[str, list[str]] = field(default_factory=dict)  # the steps as they were before that, by the same words
    notes: set[tuple[str, str]] = field(default_factory=set)  # the notes under the recipe: title and text


def _words(text: str) -> str:
    """A step without its numbers, "2 and 1/2 pounds" the same as "1 pound"."""
    return " ".join(re.sub(r"s\b", "", re.sub(r"[\d.,/¼-¾⅐-⅞]+", " ", joined(text).lower())).split())


def wrote(store: SnapshotStore, recipe: dict, *, undone: bool = False) -> Wrote:
    """From the undo data. Without it (too old, thrown away) nothing is known to be ours. ``undone``: also when the last
    one was undone."""
    out = Wrote()
    try:
        history = store.history(recipe["id"]) if undone or _done_by_us(recipe) else []
    except (OSError, ValueError) as exc:
        log.warning("Can't see which measurements in %r are from Companion (%s)", recipe.get("name"), exc)
        return out
    for _, snap in history:
        if snap.get("feature") not in (FEATURE, WORDS) or snap.get("status") not in (WRITTEN, PENDING):
            continue
        out.notes |= {(n.get("title"), n.get("text")) for n in (snap.get("sent") or {}).get("notes") or []
                      if (n.get("title") or "").startswith(sum(NOTE_TITLES, ())) and n not in ((snap.get("old") or {}).get("notes") or [])}
        for kind, name, kept, key in (("recipeIngredient", "note", out.lines, lambda x: x.get("referenceId")),
                                      ("recipeInstructions", "text", out.steps, lambda x: _words(x.get("text") or ""))):
            again = (snap.get("renewed") or snap.get("pieces") or {}).get(kind)  # (measure_again.py, food_words.py: they say themselves what is ours)
            if snap["feature"] == WORDS and again is None:
                continue
            for n, (old, new) in enumerate(zip(*((snap.get(side) or {}).get(kind) or [] for side in ("old", "sent")))):
                was, now = old.get(name) or "", new.get(name) or ""
                before = kept.get(key(old), set())
                kept.setdefault(key(new), set()).update(_put_in(was, now, before) if again is None else again[n])
                if kept is out.steps and again is None:
                    out.texts.setdefault(key(new), []).append(without(was, before))
    return out


def _put_in(was: str, now: str, before: set[str]) -> set[str]:
    """What this added to a text. ``before``: what it had added to ``was`` already."""
    was = without(f" {was}", before).removeprefix(" ")  # a piece starts with a space, also when it is all there is in a note
    new = put_in(was, now if was else f" {now}")
    if new is None:  # should not be: then only what is certain
        new = [x for x in re.findall(r"\([^()/]*\)", now) if x not in was]
    return {x for x in new if x not in was}


def _step(text: str, known: Wrote | None, what: What) -> str:
    return _corrected(text, known.steps.get(_words(text), set()), what) if known else text


def _corrected(text: str, ours: set[str], what: What) -> str:
    """A bracket of ours behind an amount that someone changed since, or that was made with other switches."""
    own = {b for rows in own_pairs(text) for _, b in rows} if ours else set()
    again = {x for x in ours if what.same or not what.other or " / " in x.lstrip("/ ") or x.strip("(/ )") in own}
    if again:
        text = renewed(text, again, what, _wrong)
    for pair in reversed(pairs(text)):
        end = pair.at + len(pair.second)
        mine = f"({pair.second})" in ours and text[pair.at - 1:end + 1] == f"({pair.second})" \
            or f"/ {pair.second}" in ours and text[pair.at - 2:pair.at] == "/ "
        if mine and pair.other and _wrong(f"{pair.first} ({pair.second})"):
            text = text[:pair.at] + pair.other + text[end:]
    return text


def _wrong(pair: str) -> bool:
    """"2 pounds (400 g)", and "2 to 3 cups (480 ml)": that is only one end of it."""
    return bool(mismatch("", pair)) or any(p.one_end for p in pairs(pair))


def _doubts(text: str, what: What) -> list[str]:
    wrong = [(p.first, p.second) for p in pairs(text) if _wrong(f"{p.first} ({p.second})")] + unread_doubts(text) + (own_pairs(text)[1] if what.same else [])
    return [f"“{first} ({second})”: {DOUBT}" for first, second in wrong]


def _line_doubts(line: dict, what: What) -> list[str]:
    if _there_already(line) or what.same and _own_already(line):
        return [f"“{as_read(line)}”: {DOUBT}"]
    return _doubts(line.get("note") or "" if line.get("quantity") else as_read(line), what)


def converts(line: dict, units: Mapping[str, dict] | None = None) -> bool:
    """Mealie's own unit switch changes this line. ``units``: Mealie's list by id, for a unit that comes without these fields.
    Not in there either: it can't."""
    unit = line.get("unit") or {}
    if _no_standard_said(unit):
        unit = (units or {}).get(unit.get("id")) or {}
    return bool(is_amount(line.get("quantity")) and unit.get("standardUnit") and unit.get("standardQuantity"))


def _no_standard_said(unit: dict) -> bool:
    return bool(unit) and not {"standardUnit", "standardQuantity"} <= set(unit)


def plan(recipe: dict, settings: MeasureSettings, known: Wrote | None = None, units: Mapping[str, dict] | None = None,
         lines_then: list[dict] | None = None) -> MeasurePlan:
    """``known``: see ``wrote``. Without it, what looks like ours in a line is ours. ``units``: see ``converts``. ``lines_then``: for the links, the
    ingredients with the foods that a dry run does not make."""
    out, what = MeasurePlan(), settings.what
    if not settings.on:
        return out
    settings = settings.that_work
    ours = _done_by_us(recipe)
    old_steps, old_lines, old_notes = (recipe.get(k) or [] for k in ("recipeInstructions", "recipeIngredient", "notes"))
    if settings.lines != "off":
        lines = [_line(x, settings, ours, known, units) for x in old_lines]
        changed_lines = [new for old, new in zip(old_lines, lines) if new != old]
        if changed_lines:
            out.changes["recipeIngredient"] = lines
            out.said += [as_read(x) for x in changed_lines]
    if settings.steps:
        steps = [{**copy.deepcopy(s), "text": add_other(_step(s.get("text") or "", known, what), what)} for s in old_steps]
        changed = [(n, new["text"]) for n, (old, new) in enumerate(zip(old_steps, steps), 1) if new["text"] != (old.get("text") or "")]
        if changed:
            out.changes["recipeInstructions"] = steps
            out.said += [f"Step {n}: {text}" for n, text in changed]
    if settings.times and _in_english(recipe):
        before = out.changes.get("recipeInstructions", old_steps)
        timed = step_times.fill(before)
        if timed != before:
            out.changes["recipeInstructions"] = timed
            out.said += [f"Step {n}, its time: {step_times.words(new['durationSeconds'])}"
                         for n, (old, new) in enumerate(zip(before, timed), 1) if new != old]
    if settings.links and _in_english(recipe):
        found = step_links.own(old_steps, lines_then or old_lines)  # by the words as they were, without our brackets
        by_id = {x.get("referenceId"): x for x in lines_then or old_lines}
        linked = {n: new["ingredientReferences"] for n, (old, new) in enumerate(zip(old_steps, found)) if new is not old}
        if linked:
            out.changes["recipeInstructions"] = [{**copy.deepcopy(s), "ingredientReferences": linked[n]} if n in linked else s
                                                 for n, s in enumerate(out.changes.get("recipeInstructions", old_steps))]
            out.said += [f"Step {n + 1}, linked to: {' · '.join(as_read({**by_id[r['referenceId']], 'title': ''}) for r in refs)}" for n, refs in linked.items()]
    percents, notes = [n for n in old_notes if _our_percents(n, ours, known)], old_notes
    if settings.note:
        notes = _notes(recipe, old_lines, [n for n in old_notes if n not in percents], what, ours, known)
        if [n for n in old_notes if n not in percents] != notes:
            if len(notes) >= len(old_notes) - len(percents):
                out.said.append(f"Note “{notes[-1]['title']}”: " + "; ".join(notes[-1]["text"].split("\n\n")))
    if settings.bakers or percents or settings.note:
        others, new = [n for n in notes if n not in percents], None
        if settings.bakers and not any(bakers.is_title(n.get("title")) for n in others):  # the writer's own is enough
            new = _percents(recipe, [_bare(x, ours, known) for x in old_lines])
            new = next((n for n in percents if new and n["text"] == new["text"]), new)
        notes = others + ([new] if new else [])
        if notes != old_notes:
            out.changes["notes"] = notes
        if new and new not in percents:
            out.said.append(f"Note “{new['title']}”: {new['text']}")
    if settings.lines != "off" or settings.note:
        out.doubts += [said for x in old_lines for said in _line_doubts(_bare(x, ours, known), what)]
    if settings.steps:
        out.doubts += [f"Step {n}: {said}" for n, s in enumerate(steps, 1) for said in _doubts(s["text"], what)]
    return out


def _our_note(note: dict, ours: bool, known: Wrote | None) -> bool:
    """Is this Companion's own list, that a new one replaces? A writer's note can have the same title. When it is not known any more what was
    written, only one with the servings in its title counts."""
    title, start = note.get("title") or "", tuple(TITLES.values())
    if not ours or not title.startswith(start):
        return False
    if known is None or (note.get("title"), note.get("text")) in known.notes:
        return True
    return not any(t.startswith(start) for t, _ in known.notes) and title.startswith(tuple(f"{t} (for " for t in start))


def _our_percents(note: dict, ours: bool, known: Wrote | None) -> bool:
    return ours and note.get("title") == bakers.TITLE and (known is None or (note["title"], note.get("text")) in known.notes)


def _percents(recipe: dict, lines: list[dict]) -> dict | None:
    text = bakers.text(recipe, lines, _unclear)
    return {"title": bakers.TITLE, "text": text} if text else None


def no_percents(recipe: dict, settings: MeasureSettings) -> str:
    """Why a dough gets no baker's percentages, when one line of it is the reason, or "". ``recipe``: with its ingredients read."""
    if not settings.bakers or marker(recipe) or any(bakers.is_title(n.get("title")) for n in recipe.get("notes") or []):
        return ""
    why = bakers.why_not(recipe, recipe.get("recipeIngredient") or [], _unclear)
    return f"No {bakers.TITLE.lower()}: {why}." if why else ""


def _unclear(line: dict) -> bool:
    return _in_two_places(line) or _there_already(line) is not None


def _in_english(recipe: dict) -> bool:
    """The rules for times know only English: "alle 10 Minuten" would look like the time of the step."""
    from .easy import language  # it imports a lot
    return language(recipe) == "en"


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


def _bare(line: dict, ours: bool, known: Wrote | None = None) -> dict:
    """The line without what this put behind it before."""
    if not ours:
        return line
    mine = known.lines.get(line.get("referenceId"), set()) if known else set()

    def bare(text: str) -> str:
        if not known:
            return _OURS.sub("", text)
        last = next((x for x in mine if text.endswith(x)), "")
        return without(text.removesuffix(last).rstrip() if last else text, mine)

    return {**line, "note": bare(line.get("note") or ""), "display": bare(line.get("display") or "")}


def _there_already(line: dict) -> str | None:
    """The recipe has it already, in the note or (after an import) in the food's name: "2 pounds (900g) ground beef".
    See ``says_other``: None = no, text = yes, but it is not the same amount."""
    return says_other(line.get("quantity"), line.get("unit"), (line.get("food") or {}).get("name") or "", line.get("note") or "")


def _own_already(line: dict) -> str | None:
    """The same for another unit of the same system: "32 oz" in the note of 2 pounds."""
    return says_own(line.get("quantity"), line.get("unit"), (line.get("food") or {}).get("name") or "", line.get("note") or "")


def _weight(line: dict, what: What) -> str:
    """"about 250 g" for 2 cups of flour, or "". ``line``: without what this put behind it."""
    return food_weights.about(line) if what.weighs else ""


def _for_line(line: dict, what: What) -> What:
    return what if not what.same or _own_already(line) is None else replace(what, smaller=False, bigger=False)


# 2 without a unit, and the note "and 1/2 cups milk", "to 3 cups milk": the amount is in two places, so no bracket
_GOES_ON = re.compile(rf"\s*(?:(?:and\b|&|\+|plus\b|to\b|or\b|[-–—])\s*(?:\d|{V})|{FRACTION})", re.I)
# The same behind an amount with a unit, 2 pounds and "chopped, plus 4 ounces": ours would stand behind the 4 ounces.
_PART = rf"(?:(?:\d+\s*)?{FRACTION}|(?:(?:an?|one)[\s-]+)?(?:half|third|quarter)\b)"
_MORE = re.compile(rf"(?:(?<!\w)(?P<link>and|plus|minus|less|to|or)\s+|(?P<sign>[&+])\s*|^\s*(?P<dash>[-–—])\s*)"
                   rf"(?:(?:up\s+to|about|another|an?\s+(?:additional|extra|scant))\s+)?(?:(?P<part>{_PART})|(?P<n>\d+(?:[.,]\d+)?|(?:{NUMBER_WORDS}|an?)\b))", re.I)
_RANGE = re.compile(rf"\s*(?:-|–|—|\bto\b|\bor\b)\s*(?:(?:\d+\s*)?{FRACTION}|\d+(?:\.\d+)?)", re.I)
_MEASURE = re.compile(r"[\s-]*(?:an?\s+|of\s+an?\s+)?(fl\.?\s*oz|fluid\s+ounces?|[^\W\d_]+)", re.I)
_NO_MEASURE = re.compile(r"[\s-]*(?:(?i:inch(?:es)?\b|in\.|[cm]m\b|centimet|millimet|[\"”″°º˚x×]|degrees?\b)|[FC]\b)")
_ENDS = re.compile(r"\s*(?:$|[.,;:)(\[\]](?!\d)|(?:more|extra|additional)\b)", re.I)
_A_NUMBER_BEFORE = re.compile(rf"(?:\d|{V}|\b(?:{NUMBER_WORDS}))\s*$", re.I)


def _more_of_it(text: str, food: bool) -> bool:
    """The text goes on with the amount in front of it: "plus 4 ounces", "to 3", "and a half". Not "cut into 1 to 2 inch cubes", "cooled to 70°F",
    "or 2 breasts": that is about something else. ``food``: the text starts with the food, "and 1/2 milk"."""
    text = joined(unmarked(html.unescape(text)))
    for m in _MORE.finditer(text):
        link, part, end = (m["link"] or "").lower(), m["part"], m.end()
        if more := _RANGE.match(text, end):  # "plus 2 to 3 tablespoons"
            end = more.end()
        unit = _MEASURE.match(text, end)
        if (link in ("to", "or") or part) and _A_NUMBER_BEFORE.search(text[max(m.start() - 20, 0):m.start()]):
            continue  # "in 2 to 3 ounce pieces", "from 2 and a half lemons": it goes on with that number
        if _NO_MEASURE.match(text, end) or re.compile(r"\d|[./]\d").match(text, end):
            continue
        if unit and measured(unit[1]):
            return True
        if (m["n"] or part).lower() in ("a", "an", "half", "third", "quarter"):  # "or a leaf", "half and half"
            continue
        if _ENDS.match(text, end) or not text[:m.start()].strip() and (food or part or link == "to" or m["dash"]):
            return True
    return False


# 1 and "1/2 cups milk", "1/2 to 2 cups"
_STARTS_WITH_A_PART = re.compile(rf"\s*{FRACTION}(?:{_RANGE.pattern})?\s*(?:cups?|pounds?|lbs?|ounces?|oz)\b", re.I)


def _in_two_places(line: dict) -> bool:
    food, note = (line.get("food") or {}).get("name") or "", line.get("note") or ""
    return bool(line.get("unit")) and (_more_of_it(food, True) or _more_of_it(note, not food) or any(_STARTS_WITH_A_PART.match(joined(unmarked(x))) for x in (food, note)))


def _line(line: dict, settings: MeasureSettings, ours: bool, known: Wrote | None = None, units: Mapping[str, dict] | None = None) -> dict:
    if not line.get("quantity"):
        return line
    bare = _bare(line, ours, known)
    old = bare.get("note") or ""
    grams = _weight(bare, settings.what) if settings.lines == "amount" else ""
    # Mealie shows the other size itself: then only the weight. (One of ours with that size is there: that stays right.)
    alone = not settings.always and (old == (line.get("note") or "") or ONLY_GRAMS.search(line.get("note") or "")) and converts(line, units)
    if alone and not grams and old == (line.get("note") or ""):
        return line
    if _in_two_places(bare):  # one of ours from before that was known goes
        return line if not known or old == (line.get("note") or "") else {**copy.deepcopy(line), "note": old, "display": ""}
    if _there_already(bare) is not None:
        return line
    what = _for_line(bare, settings.what)
    quantity, unit = line["quantity"], line.get("unit")
    if alone:
        note = f"{old} ({grams})".strip() if grams and in_own_bracket(quantity, unit, old, what) is None else old
        return line if note == (line.get("note") or "") else {**copy.deepcopy(line), "note": note, "display": ""}
    text = rule_for(unit, what, quantity) if settings.lines == "rule" and is_amount(quantity) else _both(other_amount(quantity, unit, what), grams)
    if not text and not unit and _GOES_ON.match(joined(old)):
        return line
    if not text:
        note = add_other(old, what)  # 1 can, "14 oz": the size of the can stays the same with other servings
    elif (own := in_own_bracket(quantity, unit, old or (bare.get("food") or {}).get("name") or "", what)) is not None:
        note = own if old else ""  # never two brackets side by side
    else:
        note = f"{old} ({text})".strip()
    return line if note == (line.get("note") or "") else {**copy.deepcopy(line), "note": note, "display": ""}


def _notes(recipe: dict, lines: list[dict], notes: list[dict], what: What, ours: bool, known: Wrote | None = None) -> list[dict]:
    rows = []
    for line in (_bare(x, ours, known) for x in lines):
        if _there_already(line) is not None or line.get("quantity") and _in_two_places(line):
            continue
        mine = _for_line(line, what)
        other = _both(other_amount(line.get("quantity"), line.get("unit"), mine), _weight(line, what))
        line = _with_comma(line)
        text = as_read(line)
        new = as_read(line, other) if other else add_other(text, mine)  # no other: only text, or a unit such as a can
        if other and re.search(rf"{re.escape(f'({other})')}\s*[(\[]", new):  # "1 cup (240 ml) (8 oz) butter"
            new = add_other(text, mine)
        if new != text:
            rows.append(new)
    others = [n for n in notes if not _our_note(n, ours, known)]
    if not rows:
        return others
    servings = recipe.get("recipeServings")
    about = f" (for {servings:g} serving{'' if servings == 1 else 's'})" if isinstance(servings, (int, float)) and servings > 0 else ""
    # An empty line between them: Mealie shows notes as Markdown, where a single new line is only a space.
    return copy.deepcopy(others) + [{"title": TITLES[BOTH if what.same else what.add] + about, "text": "\n\n".join(rows)}]


def steps_wait(suggestions: SuggestionStore, recipe_id: str, settings: MeasureSettings) -> bool:
    """Someone still has to decide about new steps, which were made for the steps as they are now."""
    return settings.in_steps and suggestions.get(recipe_id) is not None


def write(client: MealieClient, store: SnapshotStore, suggestions: SuggestionStore, recipe: dict, settings: MeasureSettings, *,
          dry_run: bool = False, now: Callable[[], datetime] = utc_now) -> tuple[MeasurePlan, WriteResult | None]:
    """Do it for one recipe: (what it is, the write or None if there was nothing to add)."""
    lacking = settings.lines != "off" and not settings.always and any(_no_standard_said(x.get("unit") or {}) for x in recipe.get("recipeIngredient") or [])
    units = {u["id"]: u for u in client.list_units()} if lacking else None
    todo = plan(recipe, settings, wrote(store, recipe), units)
    if todo.doubts and not dry_run:
        log.info("%r has amounts in two sizes that do not match: %s", recipe.get("name"), "; ".join(todo.doubts))
    if todo.empty:
        return todo, None
    changes = {**todo.changes, "extras": with_marker(recipe.get("extras"), FEATURE, marker_value(f"{len(todo.said)} added", now()))}
    result = apply_change(client, store, recipe, changes, feature=FEATURE, note={"measured": name_of(todo.said)} if todo.said else None, dry_run=dry_run, now=now)
    if not dry_run:
        still_fits(suggestions, recipe, result)
        log.info("Added the %s to %r (%d texts; undo with: undo %s)", name_of(todo.said), recipe.get("name"), len(todo.said), recipe["slug"])
    return todo, result


def still_fits(suggestions: SuggestionStore, recipe: dict, result: WriteResult) -> None:
    """What waits for this recipe: its tags did not change, and neither did what the steps say."""
    from .tagging import TagSuggestionStore  # it imports the clean-up too
    suggestions.moved(recipe["id"], recipe["updatedAt"], result.recipe["updatedAt"])
    TagSuggestionStore(suggestions.root.parent).moved(recipe, result.recipe)
