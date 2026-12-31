"""AI_FOODS: the AI picks a food that is already in Mealie for a line whose food Companion does not find by its own rules.

Companion makes the short list (``food_fit``), the AI only answers with a number, and the same rules check that again when the line is
written. The asking happens before the write lock is taken, and apart from ``process_recipe``: that one only uses what was chosen here, so
that "Do this one for real" writes what the page showed. No answer, for whatever reason: the lines get what they get without the AI.
"""

from __future__ import annotations

import time
from datetime import datetime
from pathlib import Path

from . import ai, ai_pause
from .catalog import Catalog
from .config import Config
from .food_fit import foods_for, says_same
from .httpclient import HttpError
from .lines import decide_lines, select_lines
from .log import get_logger
from .mealie import MealieClient
from .parse_feature import is_marked, rules_of
from .preview import PreviewStore
from .writer import MARKERS, EditedMeanwhile, LeftAlone, left_alone_by, refuse_left_alone

log = get_logger("ai")
REST = 300  # seconds without a question after the AI did not answer: parsing does not wait for it
_silent: dict[tuple[str, str], float] = {}  # (address, model) -> until when

# "is" comes first: a small model that has to say what it is before it says yes makes far fewer mistakes, and the words can be checked.
TASK = """You match ingredient lines of a recipe with foods that a recipe app already has.
For each line you get the whole line, the name of the food in it, and a numbered list of foods.
First write in "is" what the ingredient in the line really is, in at most eight words: which plant, animal or product. Names mislead: Chinese parsley
is cilantro, a tree tomato is a tamarillo, vegan beef is a meat substitute, candied ginger is a sweet.
Then "same": true only if it is just a variety, brand, quality, part or place of origin of a food in the list, so that a cook who buys that food buys
the right thing. False if it is another plant, a substitute, or a product made from it.
Then "food": the number of that food, or 0 when "same" is false. Set "sure" to true only if there is no doubt. Answer once for every line."""
SCHEMA = {
    "type": "object", "additionalProperties": False, "required": ["lines"],
    "properties": {"lines": {"type": "array", "items": {
        "type": "object", "additionalProperties": False, "required": ["line", "is", "same", "food", "sure"],
        "properties": {"line": {"type": "integer"}, "is": {"type": "string"}, "same": {"type": "boolean"}, "food": {"type": "integer"},
                       "sure": {"type": "boolean"}}}}}}


def choose(config: Config, client: MealieClient, recipe: dict, catalog: Catalog, now: datetime, *, force: bool = False) -> list[dict]:
    """The foods that the AI chose for this recipe, for ``process_recipe``. Never raises for the AI or for Mealie: then there are none.
    May take as long as one answer of the AI, so not while the write lock is held. ``force``: also when its ingredients were done before."""
    if not config.ai_foods or not config.ai_on:
        return []
    if is_marked(recipe) and not force or MARKERS["easy"] in (recipe.get("extras") or {}) or left_alone_by(recipe, config.leave_alone_tags):
        return []
    try:
        refuse_left_alone(client, recipe)
        if before := _shown(config.data_dir, recipe):
            return before
        picks, _ = select_lines(recipe["recipeIngredient"])
        if not picks or "ingredients" in config.dry_parts and not config.ai_during_dry_run or not _may_ask(config, now):
            return []
        parsed = client.parse_ingredients([p.sent for p in picks], config.parser)
        decisions = decide_lines(picks, parsed, recipe["recipeIngredient"], catalog, rules_of(config))
    except (LeftAlone, EditedMeanwhile, HttpError, ValueError):  # process_recipe says what is wrong
        return []
    lines = [(d, found) for d, p in zip(decisions, picks) if d.unknown_food and (found := foods_for(d.unknown_food, p.sent, catalog))]
    return _ask(config, recipe, lines, catalog) if lines else []


def _shown(data_dir: Path, recipe: dict) -> list[dict]:
    """What was chosen for the Dry run list, for this same version of the recipe: not asked again."""
    try:
        entry = PreviewStore(data_dir).get(recipe["id"]) or {}
    except (OSError, ValueError):
        return []
    return entry.get("aiFoods") or [] if entry.get("updatedAt") == recipe["updatedAt"] else []


def _may_ask(config: Config, now: datetime) -> bool:
    """Not while it is paused, was silent a moment ago, or is busy with another question (an easy copy can take minutes)."""
    return not (ai_pause.current(config.data_dir, now) or ai._ONE_AT_A_TIME.locked()
                or time.monotonic() < _silent.get((config.ai_base_url, config.ai_model), 0))


def rest(config: Config, exc: ai.AiError) -> None:
    if isinstance(exc, (ai.AiUnavailable, ai.AiCutOff)) and not isinstance(exc, ai.AiPaused):
        _silent[config.ai_base_url, config.ai_model] = time.monotonic() + REST


def _ask(config: Config, recipe: dict, lines: list, catalog: Catalog) -> list[dict]:
    data = {"lines": [{"line": n, "text": d.text, "food": d.unknown_food, "foods": [{"number": k, "name": food["name"]} for k, (food, _) in enumerate(found, 1)]}
                      for n, (d, found) in enumerate(lines, 1)]}
    try:
        reply = ai.AiClient.from_config(config).ask(TASK, data, SCHEMA, schema_name="known_foods", max_tokens=1024 + 80 * len(lines))
    except ai.AiPaused:
        log.info("The AI did not choose foods for %r: it is paused. Its lines are done without it", recipe.get("name"))
        return []
    except ai.AiError as exc:
        rest(config, exc)
        log.warning("The AI did not choose foods for %r (%s); its lines are done without it", recipe.get("name"), exc)
        return []
    answers: dict[int, list[dict]] = {}
    for x in reply.data["lines"]:
        answers.setdefault(x["line"], []).append(x)
    out = []
    for n, (d, found) in enumerate(lines, 1):
        said = answers.get(n, [])
        if len(said) != 1 or not (said[0]["sure"] and said[0]["same"]) or not 1 <= said[0]["food"] <= len(found):  # two answers: neither counts
            continue
        food = found[said[0]["food"] - 1][0]
        if says_same(said[0]["is"], food, catalog):
            out.append({"line": d.index, "text": d.text, "name": d.unknown_food, "id": food["id"], "food": food["name"]})
    log.info("The AI was asked about the food in %d line(s) of %r and chose %d", len(lines), recipe.get("name"), len(out))
    return out
