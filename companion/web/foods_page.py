"""The New foods page: the foods and units that came into Mealie since a day, so that junk is seen early.

It only shows them. Mealie's list says when each one was made, but not by whom or for which recipe. Companion knows that of the foods it
made itself: from ``new_foods.py``, and for older ones by their name in the backups of the recipes it changed (``createdFoods``).
"Fine, don't show again" is kept in Companion only.
"""

from __future__ import annotations

from datetime import date, datetime, time, timedelta, tzinfo
from pathlib import Path
from typing import Any, Callable

from .. import server
from ..catalog import normalize
from ..config import Config
from ..history import when
from ..log import get_logger
from ..mealie import MealieClient
from ..new_foods import NewFoods
from ..store import Renames, read_json
from .waiting_page import CantDo

log = get_logger("web")
DAYS = 30  # shown when no day was chosen
OURS, OTHERS, UNITS, FINE = "companion", "others", "units", "fine"
KINDS = {OURS: "Made by Companion", OTHERS: "Other foods", UNITS: "Units", FINE: "Put away"}
NEAR = timedelta(hours=1)  # a food was made just before its recipe was saved; more for a failed try and clocks that differ


def since_day(text: str, today: date) -> date:
    """What the form says, or the usual number of days ago."""
    try:
        day = date.fromisoformat(text)
        return min(max(day, date(2000, 1, 1)), today)
    except ValueError:
        return today - timedelta(days=DAYS)


def _from_backups(data_dir: Path, start: datetime) -> dict[str, list[dict]]:
    """name -> the recipes Companion made such a food for, from before it wrote that down itself."""
    out: dict[str, list[dict]] = {}
    first = (start - NEAR).strftime("%Y%m%dT%H%M%S")
    for path in (Path(data_dir) / "snapshots").glob("*/*-parse.json"):
        if path.name < first:
            continue
        try:
            snap = read_json(path)
            for name in snap.get("createdFoods") or []:
                out.setdefault(normalize(name), []).append({"at": snap["takenAt"], "recipeId": snap["recipeId"], "recipe": snap["name"] or snap["slug"], "slug": snap["slug"]})
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            log.warning("The backup %s can't be read, so its new foods are not shown as made by Companion", path.name)
    return out


def _maker(item: dict, made: dict[str, dict], before: dict[str, list[dict]]) -> dict | None:
    if item["id"] in made:
        return made[item["id"]]
    came = when(item.get("createdAt"))
    for x in before.get(normalize(item["name"]), []):
        saved = when(x["at"])
        if came and saved and abs(saved - came) <= NEAR:
            return x
    return None


def put_away(config: Config, client: MealieClient, item_id: str, fine: bool) -> dict:
    """"Fine, don't show again", or show it again. Mealie is only read."""
    if why := server.confirm(config.data_dir, client):
        raise CantDo(why)
    item = next((x for x in [*client.list_foods(), *client.list_units()] if x["id"] == item_id), None)
    if item is None:
        raise CantDo("That one is not in Mealie any more.")
    try:
        NewFoods(config.data_dir).set_fine(item_id, fine)
    except OSError as exc:
        log.warning("Could not save what is put away (%s)", exc)
        raise CantDo("Companion could not save this in its data folder. Nothing was changed.") from None
    return {"text": f"“{item['name']}” is {'put away. Nothing was changed in Mealie' if fine else 'on the list again'}.", "lines": [], "bad": False}


def build(config: Config, client: MealieClient, *, kind: str, since: date, shown: int, tz: tzinfo, at: Callable[[str], str], link: Callable[[str], str]) -> dict[str, Any]:
    """Raises HttpError."""
    start = datetime.combine(since, time(), tz)
    kept = NewFoods(config.data_dir).load()
    made, fine, before = {x["id"]: x for x in kept["made"]}, set(kept["fine"]), _from_backups(config.data_dir, start)
    renamed, undated = Renames(config.data_dir).all(), 0
    rows: dict[str, list[dict]] = {k: [] for k in ("", *KINDS)}
    for unit, item in [*((False, f) for f in client.list_foods()), *((True, u) for u in client.list_units())]:
        by = None if unit else _maker(item, made, before)
        came = when(item.get("createdAt")) or (when(by["at"]) if by else None)
        try:
            came = came and came.astimezone(tz)
        except OverflowError:  # the year 1 or 9999
            came = None
        if came is None:
            undated += 1
            continue
        if came < start:
            continue
        row = {"id": item["id"], "name": item["name"], "came": came, "at": at(came.isoformat()), "unit": unit, "ours": bool(by), "fine": item["id"] in fine,
               "recipe": by["recipe"] if by else "", "link": link(Renames.now_at(renamed, by["recipeId"], by["slug"])) if by else ""}
        for k in ((FINE,) if row["fine"] else ("", UNITS if unit else OURS if by else OTHERS)):
            rows[k].append(row)
    wanted = sorted(rows[kind], key=lambda x: (-x["came"].timestamp(), x["name"].casefold()))
    return {"filters": [{"kind": k, "word": word, "count": len(rows[k])} for k, word in {"": "All", **KINDS}.items()],
            "undated": undated, "rows": wanted[:shown], "left": max(0, len(wanted) - shown)}
