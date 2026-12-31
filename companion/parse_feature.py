"""Feature 1: parse one recipe's ingredients and save the result.

Ties together line selection and rules (``lines``), food creation, the review tag, the
marker and the shared write path (``writer``).
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from datetime import datetime
from typing import Callable

from .catalog import Catalog
from .config import Config
from .food_fit import use
from .httpclient import FORBIDDEN, HttpError
from .food_words import remember
from .known_foods import FoodListStore
from .lines import (ACCEPTED, REJECTED, UNCHANGED, Decision, Rules, build_ingredients, decide_lines, each_half,
                    limit_new_foods, link_second_lines, needs_review, proof_of_halves, second_proof, select_lines, without_bracket)
from .log import get_logger
from .mealie import MealieClient
from .new_foods import NewFoods
from .store import SnapshotStore, utc_now
from .writer import MARKERS, WriteResult, apply_change, find_or_create_tag, marker_value, with_marker, with_tag, refuse_left_alone

log = get_logger("parse")
FEATURE = "parse"

# outcomes
NOTHING_TO_DO = "nothing to do"
ALREADY_DONE = "already processed"
DONE = "done"


def rules_of(config: Config) -> Rules:
    known = FoodListStore(config.data_dir).load()
    return Rules(config.min_confidence, config.makes_foods and not known.broken, config.ranges, config.new_foods_per_recipe, config.new_foods_per_day, config.split_two_foods, config.food_names, config.my_food_names,
                 known, config.create_foods == "list")


@dataclass
class ParseSettings:
    parser: str = "nlp"
    rules: Rules = field(default_factory=Rules)
    review_tag: str = "Needs review"
    dry_run: bool = False
    done_tag: str = field(default="", repr=False)  # not in repr: it does not change what there is to do for a recipe
    ai_foods: bool = field(default=False, repr=False)  # only so that a change of the setting counts; ``ai_foods.choose`` asks
    ai_tag: str = field(default="", repr=False)


@dataclass
class ParseOutcome:
    recipe_name: str
    outcome: str
    decisions: list[Decision] = field(default_factory=list)
    skipped: list[Decision] = field(default_factory=list)
    created_foods: list[str] = field(default_factory=list)  # in a dry run: the ones it would create
    failed_foods: list[str] = field(default_factory=list)  # their names stay in the note
    food_error: HttpError | None = None  # why, for the last of them
    review: bool = False
    write: WriteResult | None = None

    def counts(self) -> dict[str, int]:
        out = {ACCEPTED: 0, REJECTED: 0, UNCHANGED: 0}
        for d in self.decisions:
            out[d.status] = out.get(d.status, 0) + 1
        return out


class SaveFailed(HttpError):
    """The recipe could not be saved, and foods made for it are in Mealie already."""

    def __init__(self, exc: HttpError, foods: list[str]):
        super().__init__(exc.kind, str(exc), status=exc.status, retry_after=exc.retry_after, detail=exc.detail)
        self.foods = foods


def is_marked(recipe: dict) -> bool:
    return MARKERS[FEATURE] in (recipe.get("extras") or {})


def is_locked_for(client_user: dict | None, recipe: dict) -> bool:
    """Only its owner (or an admin) may edit it, and that is not Companion's own user."""
    user = client_user or {}
    locked = bool((recipe.get("settings") or {}).get("locked"))
    return locked and not user.get("admin") and recipe.get("userId") != user.get("id")


def process_recipe(client: MealieClient, store: SnapshotStore, recipe: dict, catalog: Catalog,
                   settings: ParseSettings, *, force: bool = False, leave: frozenset[int] = frozenset(),
                   chosen: list[dict] | None = None, now: Callable[[], datetime] = utc_now) -> ParseOutcome:
    """Parse and save one recipe (as read by ``client.get_recipe``). ``leave``: the lines (from 0) that a person
    wants to keep as text; ``build_ingredients`` makes sure that they stay exactly as they are. ``chosen``: the foods
    from ``ai_foods.choose``; the AI is never asked here."""
    name = recipe.get("name") or recipe["slug"]
    if is_marked(recipe) and not force:
        return ParseOutcome(name, ALREADY_DONE)
    if MARKERS["easy"] in (recipe.get("extras") or {}):
        return ParseOutcome(name, ALREADY_DONE)
    refuse_left_alone(client, recipe)  # before anything is made in Mealie, such as a new food

    old_lines = recipe["recipeIngredient"]
    picks, skipped = select_lines(old_lines)
    if not picks:
        return ParseOutcome(name, NOTHING_TO_DO, skipped=skipped)

    if settings.rules.split_two and _has_copy(store, recipe):
        settings = replace(settings, rules=replace(settings.rules, split_two=False))
    parsed = client.parse_ingredients([p.sent for p in picks], settings.parser)
    foods, began = NewFoods(store.root.parent), now()
    decisions = decide_lines(picks, parsed, old_lines, catalog, settings.rules)
    decisions = _look_again(client, decisions, parsed, old_lines, catalog, settings)
    if chosen:
        decisions = use(chosen, decisions, picks, parsed, old_lines, catalog, settings.rules)
    # Before ``leave``: a line that is left out must not make room for another one than the person saw.
    decisions = limit_new_foods(decisions, catalog, settings.rules, foods.made_in_a_day(began) if settings.rules.foods_per_day else 0)
    decisions = [Decision(d.index, UNCHANGED, "you left it as text", text=d.text) if d.index in leave else d for d in decisions]

    # The review tag first: if Mealie refuses it, no foods have been made for nothing.
    review = needs_review(decisions)
    tag = _review_tag(client, settings) if review else None

    created: dict[str, dict | None] = {}
    failed: list[str] = []
    food_error: HttpError | None = None
    planned = Catalog([], [])
    made: list[str] = []  # foods this call actually created in Mealie
    for d in decisions:
        if d.status != ACCEPTED or not d.create_food or d.create_food in created:
            continue
        existing = catalog.find_food_by_name(d.create_food)  # made earlier this cycle?
        if existing:
            created[d.create_food] = existing
        elif settings.dry_run:
            created[d.create_food] = None
            if not planned.find_food_by_name(d.create_food):  # "shallot" and "shallots" are one food for real too
                planned.add_food({"id": d.create_food, "name": d.create_food})
                made.append(d.create_food)
        else:
            try:
                food = client.create_food(d.create_food)
            except HttpError as exc:
                log.warning("Could not create food %r (%s); keeping its name in the note", d.create_food, exc)
                created[d.create_food] = None
                failed.append(d.create_food)
                food_error = exc
            else:
                log.info("Created food %r", food["name"])
                catalog.add_food(food)
                created[d.create_food] = food
                made.append(food["name"])
                foods.add(food, recipe, now())

    new_lines = build_ingredients(old_lines, decisions, catalog, created)
    counts = {s: sum(1 for d in decisions if d.status == s) for s in (ACCEPTED, REJECTED, UNCHANGED)}
    summary = f"{counts[ACCEPTED]}/{len(decisions)}"

    changes: dict = {"extras": with_marker(recipe.get("extras"), FEATURE, marker_value(summary, now()))}
    if new_lines != old_lines:
        changes["recipeIngredient"] = new_lines
    old_steps = recipe.get("recipeInstructions") or []
    if (new_steps := link_second_lines(old_steps, decisions)) != old_steps:
        changes["recipeInstructions"] = new_steps
    if failed and not review:  # a food name that stayed in the note needs a look too
        review = True
        try:
            tag = _review_tag(client, settings)
        except HttpError as exc:
            log.warning("Could not get the review tag (%s); saving %r without it", exc, name)
    if tag:
        changes["tags"] = with_tag(recipe.get("tags") or [], tag)
    if settings.done_tag:  # only to find recipes by: never a reason not to save one
        try:
            done = _own_tag(client, settings.done_tag, settings)
        except HttpError as exc:
            log.warning("Could not get the tag of DONE_TAG (%s); saving %r without it", exc, name)
        else:
            changes["tags"] = with_tag(changes.get("tags") or recipe.get("tags") or [], done)

    by_ai = [d.ai_food for d in decisions if d.ai_food]
    if by_ai and settings.ai_tag:  # no reason not to save it either
        try:
            ai_tag = _own_tag(client, settings.ai_tag, settings)
        except HttpError as exc:
            log.warning("Could not get the tag of AI_TAG (%s); saving %r without it", exc, name)
        else:
            changes["tags"] = with_tag(changes.get("tags") or recipe.get("tags") or [], ai_tag)

    learned = [d.learned for d in decisions if d.learned and d.status == ACCEPTED and (d.create_food or d.line["food"])]
    try:
        write = apply_change(client, store, recipe, changes, feature=FEATURE, dry_run=settings.dry_run,
                             note={"createdFoods": sorted(made), "needsLook": _needs_look(decisions, failed),
                                   **({"aiFoods": [{"name": c["name"], "food": c["food"]} for c in by_ai]} if by_ai else {}),
                                   **({"learned": learned} if learned else {})}, now=now)
    except HttpError as exc:
        if made:
            raise SaveFailed(exc, sorted(made)) from exc
        raise
    remember(store.root.parent, recipe, decisions, old_lines if settings.dry_run else new_lines, catalog, settings.rules.known, dry_run=settings.dry_run, now=now())
    outcome = ParseOutcome(name, DONE, decisions, skipped, sorted(made), sorted(failed), food_error, review, write)
    log.info("%s %r: %d accepted, %d left as text for review, %d unchanged%s",
             "Would update" if settings.dry_run else "Updated", name, counts[ACCEPTED], counts[REJECTED],
             counts[UNCHANGED], " (review tag added)" if review and settings.review_tag else "")
    return outcome


def _has_copy(store: SnapshotStore, recipe: dict) -> bool:
    """It has an Easy to follow copy, where the line is still one: with two here, a later edit of one of them could not be handed on well."""
    from .easy import EasyStore  # here: it imports the parts that import this module
    try:
        return recipe["id"] in EasyStore(store.root.parent).pairs()
    except (OSError, ValueError):  # not known: the line stays as it is
        return True


def _look_again(client: MealieClient, decisions: list[Decision], parsed: list[dict], old_lines: list[dict], catalog: Catalog,
                settings: ParseSettings) -> list[Decision]:
    """Lines just under MIN_CONFIDENCE get a second proof. Not with the AI as the parser: that would be one more question to it."""
    if settings.parser == "openai":
        return decisions
    rules, asked, out = settings.rules, [], list(decisions)
    for n, (d, r) in enumerate(zip(decisions, parsed)):
        if halves := each_half(d, r, old_lines[d.index], catalog, rules):
            asked.append((n, halves, None))
        elif found := without_bracket(d, r, catalog, rules):
            asked.append((n, [found[0]], found[1]))
    if not asked:
        return out
    again = client.parse_ingredients([p.sent for _, picks, _ in asked for p in picks], settings.parser)
    answers = iter(again)
    for n, picks, words in asked:
        d, got = decisions[n], [next(answers) for _ in picks]
        about = old_lines[d.index], catalog, rules
        out[n] = proof_of_halves(d, parsed[n], picks, got, *about) if words is None else second_proof(d, parsed[n], picks[0], words, got[0], *about)
    return out


def _needs_look(decisions: list[Decision], failed: list[str]) -> list[dict]:
    """Which lines the review tag is about, for the history."""
    out = [{"text": d.text, "reason": d.reason} for d in decisions if d.status == REJECTED]
    out += [{"text": d.text, "reason": "an amount was chosen from a range"} for d in decisions
            if d.status == ACCEPTED and d.review]
    return out + [{"text": name, "reason": "Mealie did not take this new food"} for name in failed]


def _review_tag(client: MealieClient, settings: ParseSettings) -> dict | None:
    return _own_tag(client, settings.review_tag, settings) if settings.review_tag else None


def _own_tag(client: MealieClient, name: str, settings: ParseSettings) -> dict:
    try:
        tag = find_or_create_tag(client, name, create=not settings.dry_run)
    except HttpError as exc:
        if exc.kind == FORBIDDEN:
            raise HttpError(FORBIDDEN, f"Companion's user may not make the tag {name!r}. Make it in Mealie "
                            "yourself, or turn on “User can manage group data” for that user", status=exc.status) from None
        raise
    return tag or {"id": None, "name": name, "slug": None}  # dry run, tag does not exist yet
