"""Writing the repair of a badly imported recipe (the rules are in ``bad_import.py``), and remembering that one is fine as it is.

``plan`` makes the repaired recipe from what a person chose, and a mark (``seen``) of all of it: the recipe as it was read, the choices, the foods
and the result. ``apply`` makes the plan again from the recipe as it is then, and writes only when the mark is the same. Only a person starts this,
for one recipe at a time: the service never does.

``<data>/fine-as-it-is.json``: {"recipes": {id: {"name", "slug", "at", "updatedAt", "content", "repaired"}}}. It counts as long as the words of the
recipe stay the same (``content``). Companion's own writes keep it (``follow_own_write``), but not one that undoes a repair. ``repaired``: not by
"It is fine as it is", but by a repair: what is left then is what the person did not want. "Run again" offers that once more (``was_repaired``).

The Easy to follow copy of the recipe: ``repair_copy.py``.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Iterable

from .bad_import import SUBSTITUTE, TITLE, Change, look, repaired
from .catalog import Catalog
from .config import Config
from .food_words import NoAnswer, food_for, make_food
from .known_foods import FoodListStore, KnownFoods
from .log import get_logger
from .mealie import MealieClient
from .state import iso
from .store import SnapshotStore, file_lock, read_checked, utc_now, whole, write_json
from .writer import MARKERS, REPAIR, EditedMeanwhile, WriteResult, apply_change, marker_value, name_taken, with_marker

log = get_logger("repair")
FILE = "fine-as-it-is.json"
FIELDS = {"name": "titles", "description": "", "recipeIngredient": "ingredients", "recipeInstructions": "steps"}  # and their part of DRY_RUN_PARTS
LONGEST_TITLE = 200


class CantRepair(ValueError):
    """Why not, for the person. Nothing was changed in the recipe."""


class NothingChosen(CantRepair):
    pass


def was_repaired(recipe: dict) -> bool:
    """A repair of Companion is in it, and was not undone."""
    value = str((recipe.get("extras") or {}).get(MARKERS[REPAIR]) or "")
    return bool(value) and not value.endswith(" undone")


# --- fine as it is ----------------------------------------------------------------------------------


def content(recipe: dict) -> str:
    """Stands for the words that the rules look at."""
    def line(x: dict) -> list:
        return [round(float(x.get("quantity") or 0), 3), *((x.get(k) or {}).get("name") or "" for k in ("unit", "food")), x.get("note") or "", x.get("title") or ""]
    seen = [recipe.get("name") or "", recipe.get("description") or "", [line(x) for x in recipe.get("recipeIngredient") or []],
            [[s.get(k) or "" for k in ("title", "summary", "text")] for s in recipe.get("recipeInstructions") or []]]
    return hashlib.sha256(json.dumps(seen).encode()).hexdigest()[:24]


def _fits(data: dict) -> None:
    for x in data["recipes"].values():
        if not all(isinstance(x[k], str) for k in ("name", "slug", "at", "updatedAt", "content")) or not isinstance(x["repaired"], bool):
            raise ValueError("recipes")


class FineStore:
    def __init__(self, data_dir: Path):
        self.path = Path(data_dir) / FILE

    def all(self) -> dict[str, dict]:
        """Raises OSError when the file is there and can't be read."""
        return (read_checked(self.path, _fits, strict=True) or {"recipes": {}})["recipes"]

    def change(self, change: Callable[[dict], Any]) -> None:
        with file_lock(self.path, timeout=10):
            recipes = self.all()
            change(recipes)
            write_json(self.path, {"recipes": recipes})

    def add(self, recipe: dict, now: datetime, *, by_repair: bool = False) -> None:
        self.change(lambda all_: all_.update({recipe["id"]: {"name": recipe.get("name") or recipe["slug"], "slug": recipe["slug"], "at": iso(now),
                                                             "updatedAt": recipe["updatedAt"], "content": content(recipe), "repaired": by_repair}}))

    def holds(self, recipe: dict) -> bool:
        entry = self.all().get(recipe["id"])
        return bool(entry) and entry["content"] == content(recipe)


def follow_own_write(data_dir: Path, before: dict, after: dict, features: Iterable[str]) -> None:
    """Companion itself changed the recipe, such as by reading its lines: it is still fine. Never a reason for the write to fail."""
    try:
        store = FineStore(data_dir)
        if REPAIR in features or not store.path.exists() or not store.holds(before):
            return
        store.change(lambda all_: before["id"] in all_ and all_[before["id"]].update(content=content(after), updatedAt=after["updatedAt"],
                                                                                    name=after.get("name") or after["slug"], slug=after["slug"]))
    except Exception:
        log.exception("Could not note Companion's own change for a recipe that is fine as it is")


# --- the repair -------------------------------------------------------------------------------------


@dataclass
class Plan:
    recipe: dict
    new: dict
    fields: dict[str, Any]  # what is sent to Mealie
    chosen: list[str]
    make: list[str]  # foods that Mealie does not have, as they will be written
    dry: bool
    seen: str = ""
    foods: dict[str, dict] = field(default_factory=dict)  # the words in the line: the food in Mealie, or one without an id


def foods_of(changes: Iterable[Change], client: MealieClient, config: Config, known: KnownFoods) -> dict[str, dict]:
    """For each substitute: {"food": the one in Mealie, "make": the name to make it with, "why": why it can't be made}. Mealie is only read."""
    names = list(dict.fromkeys(c.after[0] for c in changes if c.kind == SUBSTITUTE))
    if not names:
        return {}
    catalog, out = Catalog(client.list_foods(), []), {}
    for name in names:
        try:
            food, make = food_for(name, catalog, known, config)
            out[name] = {"food": food, "make": make, "why": ""}
        except NoAnswer as exc:
            out[name] = {"food": None, "make": "", "why": str(exc).removeprefix("Nothing was changed: ")}
    return out


def line_words(line: dict, foods: Iterable[dict] = ()) -> str:
    """An ingredient line, with its substitutes."""
    names = {f["id"]: f["name"] for f in foods}
    instead = [" ".join(x for x in ((s.get("substituteFood") or {}).get("name") or names.get(s.get("substituteFoodId"), "another food"), s.get("note")) if x)
               for s in line.get("substitutions") or []]
    return (line.get("display") or line.get("note") or "") + (f" [substitute: {'; '.join(instead)}]" if instead else "")


def plan(config: Config, client: MealieClient, recipe: dict, keys: Iterable[str], make: Iterable[str], title: str) -> Plan:
    """``keys``: the chosen changes. ``make``: those of a substitute for which a missing food may be made. ``title``: "" keeps the title.
    Raises CantRepair or HttpError. Nothing is written."""
    known, title, make = FoodListStore(config.data_dir).load(), " ".join(title.split()), set(make)
    chosen = set(keys) | make
    again = was_repaired(recipe)
    changes = {c.key: c for c in look(recipe, known, again=again)}
    if chosen - changes.keys():
        raise CantRepair("Nothing was changed: the recipe is different now from what you saw. Please look again.")
    if title and title != " ".join((recipe.get("name") or "").split()):
        if len(title) > LONGEST_TITLE or not title.isprintable() or not whole(title) or not any(c.isalnum() for c in title):
            raise CantRepair(f"That can't be a title. It needs a letter or a number, and can have {LONGEST_TITLE} characters at most.")
        chosen |= {k for k, c in changes.items() if c.kind == TITLE}
    else:
        chosen -= {k for k, c in changes.items() if c.kind == TITLE}
    ordered = [c for k, c in changes.items() if k in chosen]
    if not ordered:
        raise NothingChosen("Nothing was chosen, so there is nothing to repair.")
    there, foods, new_foods = foods_of(ordered, client, config, known), {}, []
    for c in ordered:
        if c.kind != SUBSTITUTE:
            continue
        x = there[c.after[0]]
        if x["food"]:
            foods[c.after[0]] = x["food"]
        elif x["why"]:
            raise CantRepair(f"Nothing was changed: {x['why']}.")
        elif c.key not in make:
            raise CantRepair(f"Nothing was changed: Mealie does not have the food “{x['make']}” yet, and you did not choose to add it.")
        else:
            foods[c.after[0]] = {"id": f"new: {x['make']}", "name": x["make"]}
            new_foods.append(x["make"])
    try:
        new = repaired(recipe, [c.key for c in ordered], title=title, foods=foods, known=known, again=again)
    except ValueError as exc:
        raise CantRepair(str(exc)) from None
    fields = {k: new[k] for k in FIELDS if new.get(k) != recipe.get(k)}
    if not fields:
        raise NothingChosen("Nothing was chosen that changes the recipe.")
    out = Plan(recipe, new, fields, [c.key for c in ordered], list(dict.fromkeys(new_foods)), config.dry_run or any(FIELDS[k] in config.dry_parts for k in fields), foods=foods)
    result = [new.get("name"), new.get("description"), [[line_words(x, foods.values()), x.get("title")] for x in new.get("recipeIngredient") or []],
              [[s.get(k) or "" for k in ("title", "summary", "text")] + [len(s.get("ingredientReferences") or [])] for s in new.get("recipeInstructions") or []]]
    mark = [recipe["id"], recipe["updatedAt"], content(recipe), out.chosen, sorted(make), title, {k: f["id"] for k, f in foods.items()}, out.dry, result]
    out.seen = hashlib.sha256(json.dumps(mark, sort_keys=True).encode()).hexdigest()[:24]
    return out


def done_before(config: Config, recipe: dict, seen: str) -> bool:
    """This very repair is the last change of the recipe already: a button that was pressed twice."""
    last = next(reversed(SnapshotStore(config.data_dir).history(recipe["id"])), None)
    return bool(seen) and last is not None and last[1].get("seen") == seen and last[1].get("updatedAtAfter") == recipe["updatedAt"]


def refuse_taken(client: MealieClient, p: Any) -> None:
    """``p``: a Plan, or the one of the copy."""
    if "name" in p.fields and name_taken(client, p.recipe, p.new["name"]):
        raise CantRepair("Nothing was changed: another recipe in Mealie has this title already. Choose another one.")


def apply(config: Config, client: MealieClient, p: Plan, *, now: Callable[[], datetime] = utc_now) -> WriteResult:
    """Write a plan that was made just now, under the write lock. In a dry run nothing is written, and no food is made."""
    refuse_taken(client, p)
    store, fields, made, recipe = SnapshotStore(config.data_dir), p.fields, [], p.recipe
    if not p.dry and p.make:
        for name in p.make:
            try:
                made.append(make_food(client, config.data_dir, name, recipe, now()))
            except NoAnswer as exc:
                raise CantRepair(f"{exc}.{_stays(made)}") from None
        real = {f"new: {f}": made[n] for n, f in enumerate(p.make)}
        ids = {old: f["id"] for old, f in real.items()}
        for line in fields["recipeIngredient"]:  # the very lines of the plan, with the id that the food got
            for s in line.get("substitutions") or []:
                s["substituteFoodId"] = ids.get(s.get("substituteFoodId"), s.get("substituteFoodId"))
    n = len(p.chosen)
    extras = with_marker(recipe.get("extras"), REPAIR, marker_value(f"{n} change{'' if n == 1 else 's'}", now()))
    if "recipeIngredient" in fields and not str(extras.get(MARKERS["parse"]) or "").endswith(" undone"):
        extras.pop(MARKERS["parse"], None)  # there are new lines to read. Lines that have their food are left as they are, and who undid the reading keeps that
    try:
        result = apply_change(client, store, recipe, {**fields, "extras": extras}, feature=REPAIR, dry_run=p.dry,
                              note={"seen": p.seen, **({"createdFoods": [f["name"] for f in made]} if made else {})}, now=now)
    except EditedMeanwhile:
        if not made:
            raise
        raise CantRepair(f"Someone edited the recipe in Mealie at the same moment, so it was not changed.{_stays(made)}") from None
    if not p.dry:
        log.info("%r: a bad import was repaired (undo with: undo %s)", result.recipe.get("name"), result.recipe["slug"])
        try:
            FineStore(config.data_dir).add(result.recipe, now(), by_repair=True)
        except OSError as exc:  # then it is on the list until the next look
            log.warning("Could not take a repaired recipe off the list (%s)", exc)
    return result


def _stays(made: list[dict]) -> str:
    return f" The food {' and '.join(f['name'] for f in made)} was added to Mealie before that." if made else ""
