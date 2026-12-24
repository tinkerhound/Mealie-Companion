"""The page "From the recipe's page": who wrote a recipe, as the author published it on the recipe's own web page (see ``author.py``), and
what else that page says and Mealie does not have yet: nutrition, serving size, cuisine and diet (see ``page_data.py``).

Looking it up has Mealie visit that web page and changes nothing, so it also works in a dry run. When the author's name is missing in
Mealie's answer, Companion visits the page once too (``page_itself.py``). What it finds is shown first; it is
only kept with the recipe when a person says so, exactly as shown: the author with one button, the rest with another. In a dry run
that button is "Do this one for real", with a question first (``question``).
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Callable

from .. import author, page_data, page_itself, server, tagsettings
from ..config import Config
from ..easy import EasyStore
from ..httpclient import NOT_FOUND, HttpError
from ..mealie import MealieClient
from ..parse_feature import is_locked_for
from ..store import SnapshotStore
from ..writer import EditedMeanwhile, LeftAlone, is_left_alone
from .easy_page import FOUND
from .preview_page import DIFFERENT, STILL_ON, may_ask, writing
from .waiting_page import CantDo, _changing

JOB = "author"


def _read(client: MealieClient, recipe_id: str) -> dict:
    try:
        return client.get_recipe(recipe_id)
    except HttpError as exc:
        if exc.kind == NOT_FOUND:
            raise CantDo("That recipe is not in Mealie any more.") from None
        raise


def found(client: MealieClient, text: str) -> list[dict[str, str]]:
    return [{"id": r["id"], "name": r["name"] or r["slug"]} for r in client.search_recipes(text, FOUND)]


def why_not(config: Config, recipe: dict) -> str:
    """Why the author of this recipe can't be looked up here, or ""."""
    if EasyStore(config.data_dir).is_copy(recipe):
        return "This is an Easy to follow copy, which Companion leaves as it is. Look at the original recipe."
    if is_left_alone(recipe, config.leave_alone_tag):
        return "This recipe has the tag that tells Companion to leave it alone."
    return "" if author.source_of(recipe) else "This recipe has no web address as its source in Mealie, so there is no page to look at."


def _refuse_locked(client: MealieClient, recipe: dict) -> None:
    """Mealie would refuse the change, but a new tag would be there by then."""
    if is_locked_for(None, recipe) and is_locked_for(client.current_user(), recipe):
        raise CantDo("Nothing was changed. Its owner locked this recipe in Mealie, so Companion's account can't change it.")


def _shown(data: dict | None, at: Callable[[str], str]) -> dict[str, Any] | None:
    """For the template: every address with the words to show for it."""
    def who(x: dict) -> dict[str, Any]:
        return {**x, "links": [{"href": link, "text": link.partition("://")[2].rstrip("/")} for link in x.get("links") or []]}
    return data and {**data, "at": (when := at(data["at"]))[:1].lower() + when[1:], "authors": [who(a) for a in data["authors"]], "site": who(data["site"]) if data.get("site") else None}


def build(config: Config, client: MealieClient, recipe: str | dict, *, at: Callable[[str], str], link: Callable[[str], str]) -> dict[str, Any]:
    """``recipe``: its id, or what was just read. Raises CantDo or HttpError."""
    recipe = _read(client, recipe) if isinstance(recipe, str) else recipe
    kept, source, entry = author.kept(recipe), author.source_of(recipe), author.AuthorStore(config.data_dir).get(recipe["id"])
    if entry and entry["source"] != source:  # about another page
        entry = None
    new = entry["found"] if entry and entry["result"] == author.FOUND else None
    why, more = why_not(config, recipe), None
    if entry and "more" in entry and not why:
        more = _offers(config, client, recipe, entry)[0]
        more["seen"] = page_data.mark(recipe, more)
        more["nutrition"], more["hidden"] = any(x["kind"] == "nutrition" for x in more["list"]), not (recipe.get("settings") or {}).get("showNutrition")
    return {"id": recipe["id"], "name": recipe["name"] or recipe["slug"], "link": link(recipe["slug"]), "source": source, "why": why, "more": more,
            "kept": _shown(kept, at), "odd": author.raw(recipe) is not None and not kept, "moved": bool(kept) and kept["source"] != source,
            "asked": entry, "earlier": bool(entry) and not author.by_this_build(entry), "same": author.same(new, kept), "new": None if author.same(new, kept) else _shown(new, at), "seen": author.mark(recipe, new) if new else ""}


def _offers(config: Config, client: MealieClient, recipe: dict, entry: dict) -> tuple[dict[str, Any], list[dict], tagsettings.TagSettings]:
    """What else can be added, with the tags and tag settings it was made with."""
    more, tags, settings, trouble = entry["more"], [], tagsettings.TagSettings(), []
    if page_data.wants_tags(more):
        try:
            settings, tags = tagsettings.load(config.data_dir, create=False), client.list_tags()
        except tagsettings.TagSettingsError:
            more, trouble = {**more, "cuisine": [], "diet": []}, ["Cuisine and diet: there is a mistake in tags.yml. Fix it in a text editor first"]
    offered = page_data.offers(recipe, more, tags, settings, (*config.own_tags, config.leave_alone_tag))
    return {**offered, "left": offered["left"] + trouble}, tags, settings


def look(config: Config, client: MealieClient, recipe_id: str, now: Callable[[], datetime]) -> None:
    """The job. What came of it is in ``AuthorStore``."""
    if why := server.confirm(config.data_dir, client):
        raise CantDo(why)
    recipe = _read(client, recipe_id)
    if why := why_not(config, recipe):
        raise CantDo(why)
    author.ask(client, author.AuthorStore(config.data_dir), recipe, now, page_itself.look)


def question(config: Config, client: MealieClient, recipe_id: str, what: str, seen: str, on: list[str], *, at: Callable[[str], str], link: Callable[[str], str]) -> dict[str, Any]:
    """The card for "Do this one for real?" in a dry run. ``what``: "keep" (the author) or "add" (``on``: what was ticked). Its ``seen`` also
    stands for this version of the recipe. Raises CantDo or HttpError."""
    may_ask(config, client)
    if what == "add" and not on:
        raise CantDo("Nothing was changed: nothing was ticked.")
    recipe = _read(client, recipe_id)
    view = build(config, client, recipe, at=at, link=link)
    if view["why"]:
        raise CantDo(f"Nothing was changed. {view['why']}")
    _refuse_locked(client, recipe)
    more = view["more"] or {"list": [], "seen": ""}
    picks = [x for x in more["list"] if x["id"] in on] if what == "add" else []
    if (more if what == "add" else view)["seen"] != seen or not (len(picks) == len(set(on)) if what == "add" else view["new"]):
        raise CantDo(DIFFERENT)
    return {**view, "do": what, "picks": picks, "on": [x["id"] for x in picks], "seen": seen if what == "add" else author.mark(recipe, view["asked"]["found"], version=True)}


def keep(config: Config, client: MealieClient, recipe_id: str, seen: str, *, real: bool = False) -> dict[str, Any]:
    """Write what the page showed: {"text", "lines", "bad"}. ``real``: someone said yes to ``question``. Raises CantDo or HttpError."""
    dry, config = config.dry_run, writing(config, real)
    if why := server.confirm(config.data_dir, client):
        raise CantDo(why)
    with _changing(config):
        recipe = _read(client, recipe_id)
        entry = author.AuthorStore(config.data_dir).get(recipe["id"])
        if not entry or entry["result"] != author.FOUND or entry["source"] != author.source_of(recipe) or author.mark(recipe, entry["found"], version=real) != seen:
            raise CantDo(DIFFERENT)
        if why := why_not(config, recipe):
            raise CantDo(f"Nothing was changed. {why}")
        _refuse_locked(client, recipe)
        try:
            author.apply(client, SnapshotStore(config.data_dir), recipe, entry["found"])
        except LeftAlone:
            raise CantDo("Nothing was changed: this recipe has the tag that tells Companion to leave it alone.") from None
    return {"text": f"Kept with {recipe['name']}: by {author.names(entry['found'])}. Undo is on the History page.", "lines": [STILL_ON] if dry else [], "bad": False}


def add(config: Config, client: MealieClient, recipe_id: str, seen: str, on: list[str], now: Callable[[], datetime], *, real: bool = False, left: list[str] | None = None) -> dict[str, Any]:
    """Write what was ticked of the other things the page showed. As ``keep``. ``left``: see ``page_data.apply``."""
    left = [] if left is None else left
    dry, config = config.dry_run, writing(config, real)
    if not on:
        raise CantDo("Nothing was changed: nothing was ticked.")
    if why := server.confirm(config.data_dir, client):
        raise CantDo(why)
    with _changing(config):
        recipe = _read(client, recipe_id)
        if why := why_not(config, recipe):
            raise CantDo(f"Nothing was changed. {why}")
        _refuse_locked(client, recipe)
        entry, chosen = author.AuthorStore(config.data_dir).get(recipe["id"]), []
        if entry and "more" in entry and entry["source"] == author.source_of(recipe):
            offered, tags, settings = _offers(config, client, recipe, entry)
            if page_data.mark(recipe, offered) == seen:
                chosen = [x for x in offered["list"] if x["id"] in on]
        if not chosen or len(chosen) != len(set(on)):
            raise CantDo(DIFFERENT)
        try:
            page_data.apply(client, SnapshotStore(config.data_dir), recipe, chosen, tags, settings, now=now, left=left)
        except LeftAlone:
            raise CantDo(f"{'The recipe was not' if left else 'Nothing was'} changed: this recipe has the tag that tells Companion to leave it alone.") from None
        except EditedMeanwhile:
            raise CantDo(f"Someone edited the recipe in Mealie at the same moment, so {'the recipe was not' if left else 'nothing was'} changed. Please look again.") from None
    return {"text": f"Added to {recipe['name']}. Undo is on the History page.", "lines": [x["text"] for x in chosen] + ([STILL_ON] if dry else []), "bad": False}
