"""The page of one recipe, opened with a button in Mealie (a recipe action of the type Link): ask the AI about it.

What the AI suggests waits on the Waiting page like every other suggestion. Opening the page starts nothing: another web site can open a
link too. One thing here changes the recipe in Mealie, after a question: ``move`` puts ARCHIVE_TAG on it, or takes it off.
"""

from __future__ import annotations

import hashlib
import json
import re
from typing import Any

from .. import easy, server
from ..ai import AiClient
from ..as_is import AsIsStore, content
from ..cleanup_feature import CleanupRefused, NoChange, SuggestionRejected
from ..config import Config
from ..httpclient import NOT_FOUND, HttpError
from ..mealie import MealieClient
from ..store import SnapshotStore
from ..tagging import NothingToAdd
from ..tagsettings import name_key
from ..waiting import EASY, NAMES, NEW_TAG, STEPS, TAGS, TagQueue
from ..writer import ARCHIVE, UNARCHIVE, EditedMeanwhile, apply_change, find_or_create_tag, has_tag, left_alone_by, with_tag, without_tag
from . import easy_page, waiting_page
from .author_page import _refuse_locked
from .jobs import Job
from .preview_page import DIFFERENT
from .waiting_page import CantDo, _changing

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
    if tag := left_alone_by(recipe, config.leave_alone_tags):
        if tag == config.archive_tag:
            return "This recipe is archived, so Companion leaves it alone. Take it out of the archive first."
        return f"This recipe has the tag “{tag}”, so Companion leaves it alone. Take the tag off in Mealie first."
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


# --- the archive ----------------------------------------------------------------------------------


def archive_card(config: Config, recipe: dict) -> dict[str, Any] | None:
    """For the template; None when there is no ARCHIVE_TAG. ``why``: why there is no button. ``seen``: this version of the recipe."""
    tag = config.archive_tag
    if not tag:
        return None
    inside, why = has_tag(recipe, tag), ""
    if (other := left_alone_by(recipe, config.leave_alone_tags)) and other != tag:
        why = f"This recipe has the tag “{other}”, and that goes first: Companion changes nothing in it, also not the archive tag. Take that tag off in Mealie first."
    elif easy.EasyStore(config.data_dir).is_copy(recipe):
        why = f"This is an Easy to follow copy, and Companion does not change those here. You can put the tag “{tag}” on it, or take it off, in Mealie."
    seen = hashlib.sha256(json.dumps([recipe["id"], recipe["updatedAt"], tag, inside]).encode()).hexdigest()[:16]
    return {"tag": tag, "inside": inside, "why": why, "seen": seen}


def _to_move(config: Config, client: MealieClient, rid: str, inside: bool, seen: str) -> dict:
    """The recipe, when it is still what the page showed. Raises CantDo or HttpError."""
    if why := server.confirm(config.data_dir, client):
        raise CantDo(why)
    recipe = read(client, rid)
    if recipe is None:
        raise CantDo(f"Nothing was changed. {GONE}")
    card = archive_card(config, recipe)
    if card is None or (card["seen"], card["inside"]) != (seen, inside):
        raise CantDo(DIFFERENT)
    if card["why"]:
        raise CantDo(f"Nothing was changed. {card['why']}")
    _refuse_locked(client, recipe)
    return recipe


def move_question(config: Config, client: MealieClient, rid: str, inside: bool, seen: str) -> dict[str, Any]:
    """The card that asks first. ``inside``: it is in the archive now. Raises CantDo or HttpError."""
    if not config.dry_run:
        waiting_page.refuse_stopped(config)
    recipe = _to_move(config, client, rid, inside, seen)
    return {"name": recipe["name"] or recipe["slug"], "tag": config.archive_tag, "inside": inside, "seen": seen}


def move(config: Config, client: MealieClient, rid: str, inside: bool, seen: str) -> dict[str, Any]:
    """Put the recipe in the archive, or take it out when it is ``inside``: {"text", "lines", "bad"}. Raises CantDo or HttpError."""
    tag, dry = config.archive_tag, config.dry_run
    with _changing(config):
        recipe = _to_move(config, client, rid, inside, seen)
        name = recipe["name"] or recipe["slug"]
        if inside:
            tags = without_tag(recipe, tag)
        else:  # one that Mealie has, however it is written there, as has_tag sees it
            there = next((t for t in client.list_tags() if name_key(t["name"]) == name_key(tag)), None) or find_or_create_tag(client, tag, create=not dry)
            tags = with_tag(recipe.get("tags") or [], there or {"id": None, "name": tag, "slug": None})
        try:
            apply_change(client, SnapshotStore(config.data_dir), recipe, {"tags": tags}, feature=UNARCHIVE if inside else ARCHIVE, dry_run=dry)
        except EditedMeanwhile:
            raise CantDo("Someone edited the recipe in Mealie at the same moment, so nothing was changed. Please look again.") from None
    if dry:
        return _said(f"The dry run is on, so nothing was changed. {name} would {'lose' if inside else 'get'} the tag “{tag}”.")
    return _said(f"{name} is {'out of' if inside else 'in'} the archive now. Undo is on the History page.")
