"""The page of one recipe, opened with a button in Mealie (a recipe action of the type Link): ask the AI about it.

What the AI suggests waits on the Waiting page like every other suggestion. Nothing here changes Mealie, and opening the
page starts nothing: another web site can open a link too.
"""

from __future__ import annotations

import re
from typing import Any

from .. import easy, server
from ..ai import AiClient
from ..as_is import AsIsStore, content
from ..cleanup_feature import CleanupRefused, NoChange, SuggestionRejected
from ..config import Config
from ..httpclient import NOT_FOUND, HttpError
from ..mealie import MealieClient
from ..tagging import NothingToAdd
from ..waiting import EASY, NAMES, NEW_TAG, STEPS, TAGS, TagQueue
from ..writer import is_left_alone
from . import easy_page, waiting_page
from .jobs import Job

JOB = "recipe"
GONE = "This recipe is not in Mealie. Was it deleted, or is it from another Mealie?"
# kind: (its name, what it does)
KINDS = {STEPS: ("Clearer steps", "The same steps, easier to read."),
         NAMES: ("Step names", "A short name above each step."),
         EASY: ("Easy to follow copy", "A second copy with one thing to do in every step."),
         TAGS: ("Tags", "Tags and categories that fit.")}
_ID = re.compile(r"[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}")


def recipe_id(text: str) -> str:
    """The id if it looks like one of Mealie's, else ""."""
    text = text.lower()
    return text if _ID.fullmatch(text) else ""


def kinds(config: Config) -> list[str]:
    return [k for k in KINDS if k != EASY or config.easy]


def read(client: MealieClient, rid: str) -> dict | None:
    """The recipe, or None if this Mealie does not have it."""
    try:
        recipe = client.get_recipe(rid)
    except HttpError as exc:
        if exc.kind == NOT_FOUND:
            return None
        raise
    return recipe if recipe["id"] == rid else None


def why_not(config: Config, recipe: dict, as_is: bool) -> str:
    """Why the AI is not asked about this recipe, or ""."""
    if is_left_alone(recipe, config.leave_alone_tag):
        return f"This recipe has the tag “{config.leave_alone_tag}”, so Companion leaves it alone. Take the tag off in Mealie first."
    if easy.EasyStore(config.data_dir).is_copy(recipe):
        return ("This is an Easy to follow copy, and Companion leaves those alone: no clearer steps, step names, tags or another copy. "
                "Open the original recipe instead.")
    if as_is:
        return "This recipe is left as it is. To change that, press Ask again at the bottom of the Waiting page first."
    return ""


def left_as_is(config: Config, recipe: dict) -> bool:
    """As ``AsIsStore.holds``, but only looks: that one takes a recipe that was changed off its list."""
    entry = AsIsStore(config.data_dir).all().get(recipe["id"])
    return bool(entry) and entry["content"] == content(recipe)


def waits(config: Config, rid: str, kind: str) -> bool:
    return waiting_page.saved_item(config.data_dir, f"{kind}:{rid}") is not None


def _new_names(config: Config, rid: str) -> bool:
    return any(rid in (n.get("wantedBy") or {}) for n in TagQueue(config.data_dir).new_names().values())


def rows(config: Config, rid: str) -> list[dict[str, Any]]:
    """What can be asked, and what waits already."""
    has_copy = rid in easy.EasyStore(config.data_dir).pairs()
    return [{"kind": k, "name": KINDS[k][0], "about": "There is a copy. A new version can replace its steps." if k == EASY and has_copy else KINDS[k][1],
             "waits": k if waits(config, rid, k) else NEW_TAG if k == TAGS and _new_names(config, rid) else ""} for k in kinds(config)]


def outcome(config: Config, job: Job | None) -> dict | None:
    """What the last job has to say now: a suggestion that was approved or rejected since does not wait any more."""
    result = job.result if job and not job.running else None
    if not result:
        return None
    rid, kind = job.about["id"], result["waits"]
    if kind and not (_new_names(config, rid) if kind == NEW_TAG else waits(config, rid, kind)):
        return None
    return result


def _said(text: str, *, waits: str = "", bad: bool = False) -> dict:
    return {"text": text, "lines": [], "waits": waits, "bad": bad}


def ask(config: Config, ai: AiClient, client: MealieClient, kind: str, rid: str) -> dict:
    """The job: ask the AI for one kind of suggestion. ``waits`` in the answer: the kind to look at on the Waiting page."""
    if why := server.confirm(config.data_dir, client):
        return _said(why, bad=True)
    recipe = read(client, rid)
    if recipe is None:
        return _said(GONE, bad=True)
    as_is = AsIsStore(config.data_dir)
    if why := why_not(config, recipe, as_is.holds(recipe)):
        return _said(f"The AI was not asked. {why}", bad=True)
    said = _ask(config, ai, kind, recipe)
    if rid in as_is.all():  # someone left it as it is while the AI was busy with it
        as_is.put_away(rid)
        return _said("Someone chose “Leave as is” for this recipe in the meantime, so the AI's answer was put away.", bad=True)
    if said["bad"] and waits(config, rid, kind):
        said["lines"].append("The suggestion from before still waits.")
        said["waits"] = kind
    return said


def _ask(config: Config, ai: AiClient, kind: str, recipe: dict) -> dict:
    name, rid = recipe["name"], recipe["id"]
    if kind == EASY:
        done = easy_page.make(config, ai, easy.EasyStore(config.data_dir), recipe)
        return _said(done["text"], waits=EASY if done.get("waits") else "", bad=done["bad"])
    store, had = waiting_page.store_of(config.data_dir, kind), waits(config, rid, kind)
    try:
        waiting_page.ask_ai(config, ai, kind, store, recipe)
    except SuggestionRejected:
        return _said("The AI's suggestion did not pass Companion's checks, so it was thrown away. You can try again.", bad=True)
    except (NoChange, NothingToAdd, CleanupRefused) as exc:
        if kind == TAGS and _new_names(config, rid):
            return _said(f"A new tag name for {name} waits for your OK.", waits=NEW_TAG)
        why = f"The AI has nothing to suggest for {name}" if isinstance(exc, (NoChange, NothingToAdd)) else f"Nothing to do: {exc}"
        return _said(f"{why}.{' The suggestion from before still waits.' if had else ''}", waits=kind if had else "")
    return _said(f"{KINDS[kind][0]} for {name}: a suggestion waits for your OK.", waits=kind)
