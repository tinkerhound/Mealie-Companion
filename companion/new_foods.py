"""The foods Companion made in Mealie: which, when and for which recipe. Mealie itself does not say who made a food.

``<data>/new-foods.json``: {"made": [{"id", "name", "at", "recipeId", "recipe", "slug"}], "fine": [ids]}

"fine" are the foods and units that a person does not want to see on the page New foods any more. Nothing of that is in Mealie.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from pathlib import Path
from typing import Callable

from .history import when
from .log import get_logger
from .state import iso
from .store import Busy, file_lock, read_checked, write_json

log = get_logger("foods")
FILE = "new-foods.json"
MOST = 5000  # the newest are kept
DAY = timedelta(days=1)


def _check(data: dict) -> None:
    if not all(isinstance(x, str) for x in data["fine"]) or not all(isinstance(x[k], str) for x in data["made"] for k in ("id", "name", "at", "recipeId", "recipe", "slug")):
        raise ValueError("new foods")


class NewFoods:
    def __init__(self, data_dir: Path):
        self.path = Path(data_dir) / FILE

    def load(self) -> dict:
        return read_checked(self.path, _check) or {"made": [], "fine": []}

    def _change(self, change: Callable[[dict], None]) -> None:
        with file_lock(self.path):
            data = read_checked(self.path, _check, strict=True) or {"made": [], "fine": []}
            change(data)
            write_json(self.path, data)

    def add(self, food: dict, recipe: dict, now: datetime) -> None:
        """The food is in Mealie already, so that this can't be written down is only logged."""
        entry = {"id": food["id"], "name": food["name"], "at": iso(now), "recipeId": recipe["id"],
                 "recipe": recipe.get("name") or recipe["slug"], "slug": recipe["slug"]}
        try:
            self._change(lambda data: data.update(made=[*data["made"], entry][-MOST:]))
        except (OSError, Busy) as exc:
            log.warning("Could not write down that Companion made the food %r (%s)", food["name"], exc)

    def made_in_a_day(self, now: datetime) -> int:
        """How many in the last 24 hours. Also those from "later": the clock was turned back."""
        times = (when(x["at"]) for x in self.load()["made"] if x["recipeId"])  # not what a person put there from the food list
        return sum(t is not None and abs(now - t) < DAY for t in times)

    def set_fine(self, item_id: str, fine: bool) -> None:
        self._change(lambda data: data.update(fine=[x for x in data["fine"] if x != item_id] + [item_id] * fine))
