"""Feature 1: parse one recipe's ingredients and save the result.

Ties together line selection and rules (``lines``), food creation, the review tag, the
marker and the shared write path (``writer``).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Callable

from .catalog import Catalog
from .httpclient import HttpError
from .lines import (ACCEPTED, REJECTED, UNCHANGED, Decision, Rules, build_ingredients, decide_lines,
                    needs_review, select_lines)
from .log import get_logger
from .mealie import MealieClient
from .store import SnapshotStore, utc_now
from .writer import MARKERS, WriteResult, apply_change, find_or_create_tag, marker_value, with_marker, with_tag, refuse_left_alone

log = get_logger("parse")
FEATURE = "parse"

# outcomes
NOTHING_TO_DO = "nothing to do"
ALREADY_DONE = "already processed"
DONE = "done"


@dataclass
class ParseSettings:
    parser: str = "nlp"
    rules: Rules = field(default_factory=Rules)
    review_tag: str = "Needs review"
    dry_run: bool = False


@dataclass
class ParseOutcome:
    recipe_name: str
    outcome: str
    decisions: list[Decision] = field(default_factory=list)
    skipped: list[Decision] = field(default_factory=list)
    created_foods: list[str] = field(default_factory=list)
    review: bool = False
    write: WriteResult | None = None

    def counts(self) -> dict[str, int]:
        out = {ACCEPTED: 0, REJECTED: 0, UNCHANGED: 0}
        for d in self.decisions:
            out[d.status] = out.get(d.status, 0) + 1
        return out


def is_marked(recipe: dict) -> bool:
    return MARKERS[FEATURE] in (recipe.get("extras") or {})


def process_recipe(client: MealieClient, store: SnapshotStore, recipe: dict, catalog: Catalog,
                   settings: ParseSettings, *, force: bool = False,
                   now: Callable[[], datetime] = utc_now) -> ParseOutcome:
    """Parse and save one recipe (as read by ``client.get_recipe``)."""
    name = recipe.get("name") or recipe["slug"]
    if is_marked(recipe) and not force:
        return ParseOutcome(name, ALREADY_DONE)
    refuse_left_alone(client, recipe)  # before anything is made in Mealie, such as a new food

    old_lines = recipe["recipeIngredient"]
    picks, skipped = select_lines(old_lines)
    if not picks:
        return ParseOutcome(name, NOTHING_TO_DO, skipped=skipped)

    parsed = client.parse_ingredients([p.text for p in picks], settings.parser)
    decisions = decide_lines(picks, parsed, old_lines, catalog, settings.rules)

    created: dict[str, dict | None] = {}
    made: list[str] = []  # foods this call actually created in Mealie
    for d in decisions:
        if d.status != ACCEPTED or not d.create_food or d.create_food in created:
            continue
        existing = catalog.find_food_by_name(d.create_food)  # made earlier this cycle?
        if existing:
            created[d.create_food] = existing
        elif settings.dry_run:
            created[d.create_food] = None
        else:
            try:
                food = client.create_food(d.create_food)
            except HttpError as exc:
                log.warning("Could not create food %r (%s); keeping its name in the note", d.create_food, exc)
                created[d.create_food] = None
            else:
                log.info("Created food %r", food["name"])
                catalog.add_food(food)
                created[d.create_food] = food
                made.append(food["name"])

    new_lines = build_ingredients(old_lines, decisions, catalog, created)
    counts = {s: sum(1 for d in decisions if d.status == s) for s in (ACCEPTED, REJECTED, UNCHANGED)}
    summary = f"{counts[ACCEPTED]}/{len(decisions)}"

    changes: dict = {"extras": with_marker(recipe.get("extras"), FEATURE, marker_value(summary, now()))}
    if new_lines != old_lines:
        changes["recipeIngredient"] = new_lines
    review = needs_review(decisions)
    if review and settings.review_tag:
        tag = find_or_create_tag(client, settings.review_tag, create=not settings.dry_run)
        if tag is None:  # dry run, tag does not exist yet
            tag = {"id": None, "name": settings.review_tag, "slug": None}
        changes["tags"] = with_tag(recipe.get("tags") or [], tag)

    write = apply_change(client, store, recipe, changes, feature=FEATURE, dry_run=settings.dry_run,
                         note={"createdFoods": sorted(made)}, now=now)
    outcome = ParseOutcome(name, DONE, decisions, skipped, sorted(made), review, write)
    log.info("%s %r: %d accepted, %d left as text for review, %d unchanged%s",
             "Would update" if settings.dry_run else "Updated", name, counts[ACCEPTED], counts[REJECTED],
             counts[UNCHANGED], " (review tag added)" if review and settings.review_tag else "")
    return outcome

