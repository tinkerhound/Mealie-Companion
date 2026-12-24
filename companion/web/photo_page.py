"""The page Missing photo: for a recipe without a photo, the one that its own web page publishes (see ``photo.py``).

Like Author and source: looking it up changes nothing, so it also works in a dry run. The page only links to the picture on the other
site. When a person says so, Mealie fetches it, and then Mealie's own copy is shown. In a dry run that takes "Do this one for real", with
a question first (``question``).
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Callable

from .. import photo, server
from ..config import Config
from ..httpclient import AUTH, FORBIDDEN, NOT_FOUND, HttpError
from ..mealie import MealieClient
from ..store import PENDING, SnapshotStore
from ..writer import EditedMeanwhile, LeftAlone, PhotoUnclear, has_photo
from . import missing_page
from .author_page import _read, why_not
from .preview_page import DIFFERENT, OFF_NOW, STILL_ON, writing
from .pictures import EMPTY, Pictures
from .waiting_page import CantDo, _changing

JOB = "photo"


def _pending(config: Config, recipe_id: str) -> bool:
    """Mealie was asked for a photo and never said how that went."""
    try:
        return any(snap.get("feature") == photo.FEATURE and snap.get("status") == PENDING for _, snap in SnapshotStore(config.data_dir).history(recipe_id))
    except (OSError, ValueError, AttributeError):  # a damaged file
        return False


def build(config: Config, client: MealieClient, recipe_id: str, *, link: Callable[[str], str]) -> dict[str, Any]:
    """Reads this one recipe. Raises CantDo or HttpError."""
    recipe = _read(client, recipe_id)
    source, entry, there = photo.source_of(recipe), photo.PhotoStore(config.data_dir).get(recipe["id"]), has_photo(recipe)
    if entry and entry["source"] != source:  # about another page
        entry = None
    url = entry["url"] if entry and entry["result"] == photo.FOUND else ""
    return {"id": recipe["id"], "name": recipe["name"] or recipe["slug"], "link": link(recipe["slug"]), "source": source, "image": str(recipe["image"]) if there else "",
            "why": "" if there else why_not(config, recipe), "asked": entry, "url": url, "site": photo.site(url), "pending": not there and _pending(config, recipe["id"]),
            "seen": photo.mark(recipe, url) if url else ""}


def look(config: Config, client: MealieClient, recipe_id: str, now: Callable[[], datetime]) -> None:
    """The job. What came of it is in ``PhotoStore``."""
    if why := server.confirm(config.data_dir, client):
        raise CantDo(why)
    recipe = _read(client, recipe_id)
    if why := "This recipe has a photo by now." if has_photo(recipe) else why_not(config, recipe):
        raise CantDo(why)
    photo.ask(client, photo.PhotoStore(config.data_dir), recipe, now)


def question(config: Config, client: MealieClient, recipe_id: str, seen: str, *, link: Callable[[str], str]) -> dict[str, Any]:
    """The card for "Do this one for real?" in a dry run. Raises CantDo or HttpError."""
    if not config.dry_run:
        raise CantDo(OFF_NOW)
    if why := server.confirm(config.data_dir, client):
        raise CantDo(why)
    view = build(config, client, recipe_id, link=link)
    if view["image"]:
        raise CantDo("Nothing was changed: this recipe has a photo by now.")
    if view["why"]:
        raise CantDo(f"Nothing was changed. {view['why']}")
    if not view["url"] or view["seen"] != seen:
        raise CantDo(DIFFERENT)
    return view


def add(config: Config, client: MealieClient, pictures: Pictures, recipe_id: str, seen: str, *, real: bool = False) -> dict[str, Any]:
    """Add the photo that the page showed: {"text", "lines", "bad"}. ``real``: someone said yes to ``question``. Raises CantDo or HttpError."""
    dry, config = config.dry_run, writing(config, real)
    if why := server.confirm(config.data_dir, client):
        raise CantDo(why)
    with _changing(config):
        recipe = _read(client, recipe_id)
        if has_photo(recipe):
            missing_page.filled(config, recipe["id"], "photo")
            raise CantDo("Nothing was changed: this recipe has a photo by now.")
        entry = photo.PhotoStore(config.data_dir).get(recipe["id"])
        if not entry or entry["result"] != photo.FOUND or entry["source"] != photo.source_of(recipe) or photo.mark(recipe, entry["url"]) != seen:
            raise CantDo(DIFFERENT)
        if why := why_not(config, recipe):
            raise CantDo(f"Nothing was changed. {why}")
        try:
            result = photo.apply(client, SnapshotStore(config.data_dir), recipe, entry["url"])
        except LeftAlone:
            raise CantDo("Nothing was changed: this recipe has the tag that tells Companion to leave it alone.") from None
        except EditedMeanwhile:
            raise CantDo("Someone edited the recipe in Mealie at the same moment, so nothing was changed. Please look again.") from None
        except PhotoUnclear:
            raise CantDo("Mealie did not say whether it worked, and Companion does not try again by itself. The photo may still come: look at the recipe in a "
                         "minute. Undo is not offered for it, because Companion can't be sure whose photo it is.") from None
        except HttpError as exc:
            if exc.method == "POST" and exc.kind not in (AUTH, FORBIDDEN):
                raise CantDo("Nothing was changed: Mealie could not use that picture.") from None
            if exc.kind == NOT_FOUND:
                raise CantDo("That recipe is not in Mealie any more.") from None
            raise
        missing_page.filled(config, recipe["id"], "photo")
    shown = pictures.recipe(config.mealie_url, recipe["id"], str(result.recipe["image"])) != EMPTY
    return {"text": f"{recipe['name']} has a photo now, from {photo.site(entry['url'])}. Undo is on the History page.", "bad": False,
            "lines": ([STILL_ON] if dry else []) + ([] if shown else ["Companion could not get the picture back from Mealie to show it here. Look at the recipe in Mealie: if it shows no photo, press Undo."])}
