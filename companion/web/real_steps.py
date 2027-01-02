""""Do this one for real" on the Waiting page: new steps for one recipe while the dry run stays on.

The question (``question``) works out what approving would write, with the changes that are switched on, and what comes after it. The Yes
(``approve``) works it out again, and writes only when it is still exactly that. Only for steps: the other kinds stay as they are in a dry run.
"""

from __future__ import annotations

import re
from typing import Any

from .. import measure_feature, server
from ..as_is import AsIsStore
from ..cleanup_feature import SuggestionStore, apply_suggestion as apply_steps, ingredient_line
from ..config import Config
from ..easy import EasyStore
from ..history import when
from ..httpclient import HttpError
from ..mealie import MealieClient
from ..measure_feature import MeasureSettings
from ..state import State
from ..step_names import NameSuggestionStore
from ..step_times import words as time_words
from ..store import PENDING, SnapshotStore, read_json
from ..waiting import STEPS
from ..writer import EditedMeanwhile, find_or_create_tag, refuse_left_alone
from .author_page import _refuse_locked
from .preview_page import DIFFERENT, STILL_ON, may_ask, writing
from .waiting_page import CantDo, _changing, _look_up, mark


def _steps(recipe: dict, before: dict) -> list[dict[str, Any]]:
    """For the page: every step of ``recipe``. A link that ``before`` did not have is named, the others are counted."""
    lines = {i.get("referenceId"): i for i in recipe.get("recipeIngredient") or []}
    refs = lambda s: [r.get("referenceId") for r in s.get("ingredientReferences") or []]  # noqa: E731
    had = {ref for s in before.get("recipeInstructions") or [] for ref in refs(s)}
    return [{"title": s.get("title") or "", "summary": s.get("summary") or "", "text": s.get("text") or "",
             "time": time_words(s["durationSeconds"]) if s.get("durationSeconds") else "", "links": sum(ref in had for ref in refs(s)),
             "linked": " · ".join(ingredient_line({**lines[ref], "title": ""}, fractions=True) for ref in refs(s) if ref not in had)}
            for s in recipe.get("recipeInstructions") or []]


def _by_the_service(config: Config, recipe: dict) -> bool:
    """Is it one of the recipes that the service does by itself once the dry run is off?"""
    state = State.load(config.data_dir)
    if config.backfill or state.usable and (recipe["id"] in state.to_measure or state.has_cutoff and state.cutoff is None):
        return True
    made, cutoff = when(recipe["createdAt"]), when(state.cutoff) if state.usable else None
    return bool(made and cutoff) and made > cutoff


def _has(store: SnapshotStore, recipe: dict) -> str:
    """What Companion added to it. From before that was noted: any of these."""
    return next((s["measured"] for _, s in reversed(store.history(recipe["id"])) if s.get("feature") == measure_feature.FEATURE and s.get("measured")),
                "other measurements, step times or ingredient links")


def _measures(config: Config, client: MealieClient, recipe: dict, after: dict) -> str:
    """What comes later because these steps are settled: the measurements and times that waited for them. Nothing in a dry run."""
    measure, store = MeasureSettings.of(config), SnapshotStore(config.data_dir)
    if not measure.in_steps or AsIsStore(config.data_dir).holds(recipe):
        return ""
    if there := measure_feature.marker(recipe):
        return "" if "undone" in there else (f"This recipe has {_has(store, recipe)} from Companion. Once the dry run is off, Companion may correct those "
                                             "by itself so that they fit the new steps.")
    said = measure_feature.write(client, store, SuggestionStore(config.data_dir), after, measure, dry_run=True)[0].said
    if not said:
        return ""
    return f"Not yet: the {measure_feature.name_of(said)}. " + ("They waited for your OK on these steps. Companion adds them by itself once the dry run is off."
                                              if _by_the_service(config, recipe) else "They come when you do the older recipes again.")


def _plan(config: Config, client: MealieClient, saved: dict, chosen: list[str] | None) -> tuple[dict, dict[str, Any]]:
    """(the recipe as it is now, the card about it). ``card["card"]`` stands for all of it. Inside ``_changing``."""
    recipe = client.get_recipe(saved["recipeId"])
    refuse_left_alone(client, recipe)
    _refuse_locked(client, recipe)
    data = config.data_dir
    would = apply_steps(client, SnapshotStore(data), SuggestionStore(data), recipe, dry_run=True, ai_tag=config.ai_tag, only=chosen)
    has = {t.get("id") for t in recipe.get("tags") or []}
    tag = next((t for t in would.body.get("tags") or [] if t.get("id") not in has), None)
    pair = EasyStore(data).pair(recipe["id"])
    old, new = ([s.get("text") or "" for s in r.get("recipeInstructions") or []] for r in (recipe, would.recipe))
    bare = lambda texts: [re.sub(r"\s*\([^()]*\)", "", t).strip() for t in texts]  # noqa: E731  (as step_names.follow_own_write: then the names still fit)
    card = {"id": f"{STEPS}:{recipe['id']}", "name": recipe.get("name") or recipe["slug"], "on": chosen,
            "left_out": len(saved["changes"]) - len(set(chosen)) if chosen is not None else 0,
            "old": _steps(recipe, recipe), "new": _steps(would.recipe, recipe),
            "text_only": bool(saved.get("textOnly")), "tag": tag["name"] if tag else "", "new_tag": bool(tag) and not tag.get("id"),
            "has_copy": bool(pair) and not pair.get("unfinished") and not pair.get("gone"), "later": _measures(config, client, recipe, would.recipe),
            "again": [what for what, store, other in (("step names", NameSuggestionStore(data), bare(old) != bare(new)),
                                                      ("Easy to follow version", EasyStore(data), old != new)) if other and store.get(recipe["id"])]}
    sent = {k: v for k, v in would.body.items() if k != "extras"}  # there: the time of the note about it
    return recipe, {**card, "card": mark({"card": card, "sent": sent, "of": mark(saved), "version": recipe["updatedAt"]})}


def question(config: Config, client: MealieClient, item_id: str, seen: str, chosen: list[str] | None) -> dict[str, Any]:
    """The card for "Do this one for real?" in a dry run. Raises CantDo or HttpError."""
    if item_id.partition(":")[0] != STEPS:
        raise CantDo("Nothing was changed: in a dry run only clearer steps can be done for real here.")
    config = config.part("steps")
    may_ask(config, client)
    with _changing(writing(config, True)):
        saved = _look_up(config.data_dir, item_id, seen)
        return {**_plan(config, client, saved, chosen)[1], "seen": seen}


def approve(config: Config, client: MealieClient, item_id: str, seen: str, chosen: list[str] | None, card: str, left: list[str]) -> dict[str, Any]:
    """Someone said yes to ``question``: write exactly that, or nothing. ``card``: what the question stood for. ``left`` gets a line when it goes
    wrong after a new tag was made. Raises CantDo or HttpError."""
    if item_id.partition(":")[0] != STEPS:
        raise CantDo(DIFFERENT)
    real, data = writing(config.part("steps"), True), config.data_dir
    if why := server.confirm(data, client):
        raise CantDo(why)
    with _changing(real):
        recipe, now = _plan(config, client, _look_up(data, item_id, seen), chosen)
        if now["card"] != card:
            raise CantDo(DIFFERENT)
        store = SnapshotStore(data)
        saves = lambda: set(store.root.glob(f"{recipe['id']}/*.json"))  # noqa: E731
        had = saves()
        try:
            apply_steps(client, store, SuggestionStore(data), recipe, ai_tag=config.ai_tag, only=chosen)
        except Exception as exc:
            if now["new_tag"]:
                left += _tag_left(client, now["tag"])
            if _sent(exc) and any(read_json(p)["status"] == PENDING for p in saves() - had):
                raise CantDo(f"Mealie did not say whether it saved the new steps, so {now['name']} may have been changed. Look at the recipe in Mealie, "
                             "and at History here.", outdated=isinstance(exc, EditedMeanwhile)) from exc
            raise
    return {"text": f"{now['name']} has the {'changes you left on. The rest of its steps stays as it was' if now['left_out'] else 'new steps'}.", "bad": False,
            "lines": [*([now["later"]] if now["later"] else []), f"Look at it in Mealie. If it isn't right: History, Undo. {STILL_ON}"]}


def _sent(exc: BaseException | None) -> bool:
    """False: it went wrong while reading the recipe, before the save. (Reading it again after a save without an answer has that save behind it.)"""
    methods = []
    while exc:
        methods.append(getattr(exc, "method", ""))
        exc = exc.__context__
    return methods[0] != "GET" or "PATCH" in methods


def _tag_left(client: MealieClient, name: str) -> list[str]:
    try:
        return [f"The new tag “{name}” is in Mealie now."] if find_or_create_tag(client, name, create=False) else []
    except HttpError:
        return [f"The new tag “{name}” may be in Mealie now."]
