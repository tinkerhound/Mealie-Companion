"""The Dry run page: what Companion would write, and "do this one for real"."""

from __future__ import annotations

import dataclasses
from pathlib import Path
from typing import Any, Callable

from .. import server
from ..catalog import Catalog
from ..cleanup_feature import SuggestionStore
from ..commands import settings_for
from ..config import Config
from ..health import HARD, WRITES_STOPPED, read_status
from ..httpclient import NOT_FOUND, HttpError
from ..lines import ACCEPTED
from ..log import get_logger
from ..mealie import MealieClient
from ..measure_feature import MeasureSettings, steps_wait
from ..preview import Changed, PreviewStore, do_for_real, mark
from ..state import STATUS_FILE
from ..store import Renames
from ..writer import LeftAlone
from .waiting_page import CantDo, _changing

log = get_logger("web")
SHOWN_NAMES, SHOWN_FOODS = 5, 30
ONLY_LATER = ("Nothing was changed: only the other measurements are left to do here, and they wait until you have said yes or "
              "no to the new steps for this recipe, on the Waiting page.")


def recipes(n: int) -> str:
    return f"{n} recipe{'' if n == 1 else 's'}"


def _some(names: list[str], limit: int) -> str:
    more = len(names) - limit
    return ", ".join(names[:limit]) + (f" and {more} more" if more > 0 else "")


def summary(data_dir: Path) -> dict[str, Any]:
    """For Home and for the question "Turn the dry run off?": what the service would do by itself, so without the older ones."""
    found = PreviewStore(data_dir).all()
    entries = [e for e in found if not e.get("older")]
    foods = sorted({f for e in entries for f in e.get("foods") or []}, key=str.casefold)
    return {"count": len(entries), "text": recipes(len(entries)), "names": _some([e["name"] for e in entries], SHOWN_NAMES),
            "review": sum(1 for e in entries if e.get("review")), "foods": _some(foods, SHOWN_FOODS), "food_count": len(foods),
            "older": len(found) - len(entries)}


def safe_summary(data_dir: Path) -> dict[str, Any] | None:
    try:
        return summary(data_dir)
    except Exception as exc:  # any shape of damage in the file
        log.warning("The dry run list can't be read (%s)", exc)
        return None


def build(data_dir: Path, *, shown: int, at: Callable[[str], str], link: Callable[[str], str]) -> dict[str, Any]:
    entries = PreviewStore(data_dir).all()
    renamed = Renames(data_dir).all()  # a new title since gives a new address
    return {"rows": [card({**e, "slug": Renames.now_at(renamed, e["recipeId"], e["slug"])}, at, link)
                     for e in entries[:shown]], "total": len(entries), "left": max(0, len(entries) - shown),
            **{k: v for k, v in summary(data_dir).items() if k in ("count", "text", "foods", "review", "older")}}


def card(e: dict, at: Callable[[str], str], link: Callable[[str], str]) -> dict[str, Any]:
    lines = e.get("lines") or []
    return {"id": e["recipeId"], "seen": mark(e), "name": e["name"], "link": link(e["slug"]), "at": at(e["at"]),
            "about": f"Companion understood {e['linked']} of {e['of']} ingredient lines" if e["of"] else
                     "Its ingredients are fine already", "measures": e.get("measures") or [], "older": bool(e.get("older")), "review": e.get("review") or "",
            "foods": ", ".join(e.get("foods") or []),
            "picks": [{"n": n, "text": x["text"], "result": x["result"]} for n, x in enumerate(lines) if x["status"] == ACCEPTED],
            "old": [{"text": x["text"] or "(empty or a title)"} for x in lines],
            "new": [{"text": x["result"] if x["status"] == ACCEPTED else f"Stays as it is: {x['result']}"} for x in lines]}


def find(data_dir: Path, recipe_id: str, seen: str) -> dict:
    """The recipe someone wants to do for real, as they saw it. Raises CantDo."""
    entry = PreviewStore(data_dir).get(recipe_id)
    if entry is None:
        raise CantDo("That one is not on this list any more.")
    if mark(entry) != seen:
        raise CantDo("Nothing was changed: this one is different now from what you saw. Please look at it again.")
    return entry


def measures_wait(config: Config, entry: dict) -> bool:
    """Its other measurements are not written with it: they come after the new steps that wait for an OK."""
    return bool(entry.get("measures")) and steps_wait(SuggestionStore(config.data_dir), entry["recipeId"], MeasureSettings.of(config))


def question(config: Config, recipe_id: str, seen: str, at: Callable[[str], str], link: Callable[[str], str]) -> dict[str, Any]:
    """The card for "Do this one for real?". Raises CantDo."""
    entry = find(config.data_dir, recipe_id, seen)
    later = measures_wait(config, entry)
    if later and not entry["of"]:
        raise CantDo(ONLY_LATER)
    return {**card(entry, at, link), "later": later}


def problem_first(config: Config) -> str:
    """"" or what has to be put right before anything is changed. (Stopped writing is not in here: see ``_changing``.)"""
    for p in (read_status(Path(config.data_dir) / STATUS_FILE) or {}).get("problems") or []:
        if isinstance(p, dict) and p.get("level") == HARD and p.get("code") != WRITES_STOPPED:
            return f"something is wrong first: {p.get('message')}"
    return ""


def _left_as_text(entry: dict, chosen: list[str] | None) -> frozenset[int]:
    """The lines that were switched off. ``chosen``: the ones that are on, None = all."""
    lines = {str(n): n for n, x in enumerate(entry["lines"]) if x["status"] == ACCEPTED}  # it has every line of the recipe
    if chosen is None or not lines:
        return frozenset()
    if not chosen:
        raise CantDo("Nothing was changed: every line was switched off. Switch on at least one, or press Cancel.")
    if not set(chosen) <= set(lines):
        raise CantDo("Nothing was changed: this one is different now from what you saw. Please look at it again.")
    return frozenset(n for key, n in lines.items() if key not in chosen)


def for_real(config: Config, client: MealieClient, recipe_id: str, seen: str, chosen: list[str] | None = None) -> dict[str, Any]:
    """Write this one recipe while the dry run stays on: {"text", "lines", "bad"}. ``chosen``: the lines to do,
    None = all. Raises CantDo or HttpError."""
    if not config.dry_run:
        raise CantDo("The dry run is off now, so Companion does the new recipes by itself.")
    if why := server.confirm(config.data_dir, client):
        raise CantDo(why)
    entry = find(config.data_dir, recipe_id, seen)
    name, measure = entry["name"], MeasureSettings.of(config)
    later = measures_wait(config, entry)
    if later and not entry["of"]:
        raise CantDo(ONLY_LATER)
    if why := problem_first(config):
        raise CantDo(f"Nothing was changed, because {why}")
    leave = _left_as_text(entry, chosen)
    with _changing(dataclasses.replace(config, dry_run=False)):
        try:
            outcome = do_for_real(client, config.data_dir, recipe_id, seen,
                                  Catalog(client.list_foods(), client.list_units()), settings_for(config, dry_run=False),
                                  measure=measure, leave=leave)
        except Changed as exc:
            raise CantDo(f"Nothing was changed: {exc}.") from None
        except LeftAlone as exc:
            raise CantDo(f"Nothing was changed: {exc}.") from None
        except HttpError as exc:
            if exc.kind != NOT_FOUND:
                raise
            PreviewStore(config.data_dir).remove(recipe_id)
            raise CantDo("The recipe is not in Mealie any more.") from None
    lines = []
    if outcome.review and config.review_tag:
        lines.append(f"It got the tag “{config.review_tag}”.")
    if outcome.created_foods:
        lines.append(f"New foods in Mealie: {', '.join(outcome.created_foods)}.")
    if outcome.failed_foods:
        lines.append(f"Mealie did not take these new foods, so they stay in the note: {', '.join(outcome.failed_foods)}.")
    if leave:
        lines.append(f"{len(leave)} line{' stays' if len(leave) == 1 else 's stay'} as text, and Companion does not read "
                     f"{'it' if len(leave) == 1 else 'them'} again by itself.")
    if leave and entry.get("measures"):
        lines.append("The other measurements are not in it yet, because you left something as text. They come "
                     + ("when you do the older recipes again." if entry.get("older") else "once the dry run is off."))
    elif later:
        lines.append("The other measurements are not in it yet: new steps for this recipe wait for your OK first. They come "
                     + ("when you do the older recipes again after that." if entry.get("older") else "after that, once the dry run is off."))
    lines.append("Look at it in Mealie. If it isn't right: History, Undo. The dry run is still on for all other recipes.")
    return {"text": f"{name} is changed in Mealie now.", "lines": lines, "bad": bool(outcome.failed_foods)}
