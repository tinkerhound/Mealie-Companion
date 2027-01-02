"""What a dry run found: for each new recipe, what Companion would write.

The loop saves it in ``dry-run.json`` in the data folder, so the web page can show it before anyone
turns the dry run off. One recipe can also be done for real while the dry run stays on
(``do_for_real``): the parser is asked again, and only if the answer is still the one the person saw
is it written, with the same backup and the same checks as always.
"""

from __future__ import annotations

import hashlib
import json
from datetime import datetime
from pathlib import Path
from typing import Callable, Mapping

from . import measure_feature
from .cleanup_feature import SuggestionStore, suggestions_after_parse
from .catalog import Catalog
from .lines import ACCEPTED, REJECTED
from .log import get_logger
from .mealie import MealieClient
from .measure_feature import MeasureSettings
from .parse_feature import DONE, ParseOutcome, ParseSettings, is_marked, process_recipe
from .report import all_decisions, describe, review_reason
from .state import iso
from .store import Busy, SnapshotStore, file_lock, read_json, utc_now, write_json

log = get_logger("preview")
PREVIEW_FILE = "dry-run.json"
MAX_RECIPES = 500  # a big library with BACKFILL: the newest are kept


class Changed(Exception):
    """It is not what the person saw any more. Nothing was written."""


def measures_of(recipe: dict, outcome: ParseOutcome, settings: MeasureSettings, units: Mapping[str, dict] | None = None) -> list[str]:
    """The other measurements this recipe would get, after its ingredients are read. ``units``: see ``measure_feature.converts``."""
    if not settings.on or measure_feature.marker(recipe):
        return []
    after = outcome.write.recipe if outcome.write else recipe
    todo = measure_feature.plan(after, settings, units=units, lines_then=_with_new_foods(after, outcome) if settings.links and outcome.created_foods else None)
    return todo.said + todo.doubts if todo.said else []  # only doubts: there is nothing to write


def _with_new_foods(after: dict, outcome: ParseOutcome) -> list[dict]:
    """The ingredients as they are once the new foods are made, which a dry run does not do: a line links to a step by its food."""
    new = Catalog([{"id": name, "name": name} for name in outcome.created_foods], [])
    then = {d.line.get("referenceId"): {**d.line, "food": food} for d in outcome.decisions
            if d.status == ACCEPTED and d.create_food and (food := new.find_food_by_name(d.create_food))}
    return [then.get(x.get("referenceId"), x) if not x.get("food") else x for x in after.get("recipeIngredient") or []]


def no_percents_of(recipe: dict, outcome: ParseOutcome, settings: MeasureSettings) -> str:
    """See ``measure_feature.no_percents``. New foods are only made for real, and only then the line is linked."""
    why = measure_feature.no_percents(outcome.write.recipe if outcome.write else recipe, settings)
    return "Baker's percentages: not worked out yet, the new foods have to be in Mealie first." if why and outcome.created_foods else why


def entry_of(recipe: dict, outcome: ParseOutcome, now: datetime, measures: list[str] | None = None, no_percents: str = "") -> dict:
    lines = [{"status": d.status, "text": d.text or "",
              "result": describe(d)}
             for d in all_decisions(outcome)]
    counts = outcome.counts()
    by_ai = [d.ai_food for d in outcome.decisions if d.ai_food]
    return {"recipeId": recipe["id"], "slug": recipe["slug"], "name": outcome.recipe_name,
            "updatedAt": recipe["updatedAt"], "at": iso(now), "lines": lines, "linked": counts[ACCEPTED],
            "asText": counts[REJECTED], "of": len(outcome.decisions), "foods": outcome.created_foods,
            "review": review_reason(outcome) if outcome.review else "", **({"measures": measures} if measures else {}), **({"noPercents": no_percents} if no_percents else {}),
            **({"aiFoods": by_ai} if by_ai else {})}


def mark(entry: dict) -> str:
    """Stands for what would be written, as the person saw it."""
    seen = {k: v for k, v in entry.items() if k not in ("at", "older", "noPercents")}
    return hashlib.sha256(json.dumps(seen, sort_keys=True, default=str).encode()).hexdigest()[:24]


class PreviewStore:
    def __init__(self, data_dir: Path):
        self.path = Path(data_dir) / PREVIEW_FILE

    def all(self) -> list[dict]:
        """Newest first."""
        return sorted(self._read().values(), key=lambda e: e.get("at") or "", reverse=True)

    def get(self, recipe_id: str) -> dict | None:
        return self._read().get(recipe_id)

    def _read(self) -> dict[str, dict]:
        if not self.path.exists():
            return {}
        data = read_json(self.path)
        recipes = data.get("recipes") if isinstance(data, dict) else None
        if not isinstance(recipes, dict):
            raise ValueError(f"{PREVIEW_FILE} has the wrong shape")
        return recipes

    def _change(self, change: Callable[[dict[str, dict]], dict[str, dict]]) -> None:
        with file_lock(self.path):
            try:
                before = self._read()
            except ValueError:  # damaged: the next checks of the dry run fill it again
                before = {}
            after = change(dict(before))
            if after != before or not self.path.exists():
                write_json(self.path, {"recipes": after})

    def save(self, entry: dict) -> None:
        def add(recipes: dict) -> dict:
            recipes[entry["recipeId"]] = entry
            newest = sorted(recipes, key=lambda rid: recipes[rid].get("at") or "", reverse=True)[:MAX_RECIPES]
            return {rid: recipes[rid] for rid in newest}
        self._change(add)

    def remove(self, recipe_id: str) -> None:
        if self.path.exists():
            self._change(lambda recipes: {rid: e for rid, e in recipes.items() if rid != recipe_id})

    def foods_made(self, names: list[str]) -> None:
        """These foods are in Mealie now: they are not new for the other recipes any more."""
        def known(entry: dict) -> dict:
            lines = entry.get("lines") or []
            for name in names:
                lines = [{**x, "result": x["result"].replace(f"{name} (new food)", name)} for x in lines]
            return {**entry, "lines": lines, "foods": [f for f in entry.get("foods") or [] if f not in names]}
        if names and self.path.exists():
            self._change(lambda recipes: {rid: known(e) for rid, e in recipes.items()})

    def keep(self, versions: dict[str, str], *, older: bool = False) -> None:
        """``versions``: id -> updatedAt of the recipes there are now. The others and the edited ones go. ``older``: look only at
        those a person asked for on the Older recipes page; without it they stay, because the service does not list them."""
        if self.path.exists():
            self._change(lambda recipes: {rid: e for rid, e in recipes.items()
                                          if bool(e.get("older")) != older or versions.get(rid) == e.get("updatedAt")})

    def clear(self) -> None:
        self.path.unlink(missing_ok=True)


def do_for_real(client: MealieClient, data_dir: Path, recipe_id: str, seen: str, catalog, settings: ParseSettings,
                *, measure: MeasureSettings = MeasureSettings(), leave: frozenset[int] = frozenset(), now: Callable[[], datetime] = utc_now) -> ParseOutcome:
    """Write one previewed recipe, without the lines in ``leave``. The caller holds the write lock and has checked that writing is not
    stopped. Raises Changed, VerifyError, LeftAlone, EditedMeanwhile or HttpError."""
    previews, store = PreviewStore(data_dir), SnapshotStore(data_dir)
    entry = previews.get(recipe_id)
    if entry is None:
        raise Changed("it is not on this list any more")
    if mark(entry) != seen:
        raise Changed("it is different now from what you saw. Please look at it again")
    recipe = client.get_recipe(recipe_id)
    # (An older one can have its ingredients done already, and only the measurements to do.)
    if recipe["updatedAt"] != entry["updatedAt"] or is_marked(recipe) and not (entry.get("older") and not entry["of"]):
        previews.remove(recipe_id)
        raise Changed("the recipe was edited in Mealie in the meantime. " + (
            "Older recipes, next 10, finds it again" if entry.get("older") else "Companion looks at it again by itself"))
    moment = now()  # one for both rounds: the limit of new foods in 24 hours must have the same room in the second
    now = lambda: moment
    dry = ParseSettings(settings.parser, settings.rules, settings.review_tag, dry_run=True, done_tag=settings.done_tag, ai_tag=settings.ai_tag)
    chosen = entry.get("aiFoods")  # the AI is not asked again: it could say something else
    again = process_recipe(client, store, recipe, catalog, dry, chosen=chosen, now=now)
    measures = measures_of(recipe, again, measure, catalog.units)
    if again.outcome != DONE and not measures:
        previews.remove(recipe_id)
        raise Changed("there is nothing to do for it any more")
    fresh = entry_of(recipe, again, now(), measures, no_percents_of(recipe, again, measure))
    if mark(fresh) != seen:
        previews.save({**fresh, "older": True} if entry.get("older") else fresh)
        raise Changed("the result would be different now. Please look at it again")
    real = ParseSettings(settings.parser, settings.rules, settings.review_tag, dry_run=False, done_tag=settings.done_tag, ai_tag=settings.ai_tag)
    outcome = process_recipe(client, store, recipe, catalog, real, leave=leave, chosen=chosen, now=now)
    after_real(data_dir, recipe, outcome)
    suggestions = SuggestionStore(data_dir)
    # With new steps waiting for an OK it comes after those: the loop does it, as for any other recipe.
    # And with lines left as text it would not be what the page showed.
    if measures and not leave and not measure_feature.steps_wait(suggestions, recipe_id, measure):
        measure_feature.write(client, store, suggestions, outcome.write.recipe if outcome.write else recipe, measure, now=now)
        previews.remove(recipe_id)
    return outcome


def after_real(data_dir: Path, recipe: dict, outcome: ParseOutcome) -> None:
    """The recipe was written outside the loop: what was saved about it before has to fit."""
    if outcome.write and not outcome.write.dry_run:
        suggestions_after_parse(data_dir, recipe, outcome.write.recipe)
        try:
            previews = PreviewStore(data_dir)
            previews.remove(recipe["id"])
            previews.foods_made(outcome.created_foods)
        except (OSError, KeyError, TypeError, ValueError, Busy) as exc:  # never a reason to call the write a failure
            log.warning("Could not bring the dry run list up to date after %r (%s)", outcome.recipe_name, exc)
