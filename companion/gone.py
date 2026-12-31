"""What waits for a recipe that was deleted in Mealie goes off the Waiting list by itself. So does what an
older version made from nothing but Mealie's "Could not detect instructions" (``drop_stand_ins``).

Only a clear "there is no such recipe" from Mealie counts, and only when it says so twice, some time
apart. No answer, an error or a refused sign-in never counts: then everything stays as it is. The list
of recipes the service reads can't be used for this, because it only has the new ones.

What goes is kept in the log next to the suggestions, as with a rejected one.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from pathlib import Path

from .as_is import AsIsStore
from .cleanup_feature import SuggestionStore, only_stand_in
from .easy import EasyStore
from .httpclient import AUTH, NETWORK, NOT_FOUND, TIMEOUT, HttpError
from .food_words import FoodWords
from .log import get_logger
from .mealie import MealieClient
from .step_names import NameSuggestionStore
from .tagging import TagSuggestionStore
from .titles import TitleStore
from .waiting import TagQueue

log = get_logger("waiting")
ASK_AGAIN = timedelta(hours=1)  # a recipe that is there is not asked for again before this
SURE_AFTER = timedelta(minutes=10)  # between the two times that Mealie says it is gone
PER_CYCLE = 10  # so that a long list does not mean a burst of requests
OUTCOME = "recipe-deleted"
NO_STEPS = "no-steps"


class GoneRecipes:
    """In memory: after a restart it starts counting again."""

    def __init__(self, data_dir: Path):
        self.steps, self.tags, self.queue, self.words = SuggestionStore(data_dir), TagSuggestionStore(data_dir), TagQueue(data_dir), FoodWords(data_dir)
        self.names, self.titles = NameSuggestionStore(data_dir), TitleStore(data_dir)
        self.easy, self.as_is = EasyStore(data_dir), AsIsStore(data_dir)
        self._next: dict[str, datetime] = {}  # id -> when to ask Mealie (again)
        self._missing: dict[str, datetime] = {}  # id -> when Mealie first said it is gone
        self.versions: dict[str, str] = {}  # id -> updatedAt of those the last check read

    def reset(self) -> None:
        """Another Mealie or another user: what the old one said does not count."""
        self._next.clear()
        self._missing.clear()

    def _names(self) -> dict[str, str]:
        """id -> name of every recipe that something waits for, or that is left as it is."""
        names = {rid: x["name"] for rid, x in self.as_is.all().items()}
        names |= {rid: name for n in self.queue.new_names().values() for rid, name in (n.get("wantedBy") or {}).items()}
        waiting = (self.steps.waiting() + self.names.waiting() + self.titles.waiting() + self.tags.waiting()
                   + self.easy.waiting())
        names |= {rid: r["name"] for w in self.words.all().values() for rid, r in w["recipes"].items()}
        names.update({s["recipeId"]: s.get("name") or "" for s in waiting})
        return names

    def check(self, client: MealieClient, now: datetime) -> list[str]:
        """Ask Mealie about some of them; returns the names of the deleted ones that went off the list.
        Raises HttpError when Mealie does not answer or refuses the sign-in."""
        names = self._names()
        self._next = {rid: at for rid, at in self._next.items() if rid in names}
        self._missing = {rid: at for rid, at in self._missing.items() if rid in names}
        due = sorted((rid for rid in names if self._next.get(rid, now) <= now), key=lambda rid: self._next.get(rid, now))
        dropped, self.versions = [], {}
        for rid in due[:PER_CYCLE]:
            try:
                recipe = client.get_recipe(rid)
                self.as_is.holds(recipe)  # one that was changed since is not left as it is any more
                self.versions[rid] = recipe["updatedAt"]
            except HttpError as exc:
                if exc.kind in (NETWORK, TIMEOUT, AUTH):
                    raise
                if exc.kind != NOT_FOUND:  # something is wrong with this one: it says nothing about being deleted
                    self._missing.pop(rid, None)
                    self._next[rid] = now + ASK_AGAIN
                    continue
                first = self._missing.setdefault(rid, now)
                if now - first < SURE_AFTER:
                    self._next[rid] = first + SURE_AFTER
                    continue
                self._drop(rid, now)
                dropped.append(names[rid] or rid)
                self._missing.pop(rid)
                self._next.pop(rid, None)
            else:
                self._missing.pop(rid, None)
                self._next[rid] = now + ASK_AGAIN
        return dropped

    def drop_stand_ins(self, now: datetime) -> list[str]:
        """Clearer steps, step names and easy versions that were made only from what Mealie writes when a page has no steps.
        No new ones are made, so once after a start is enough. Not counted as a No: with real steps the AI looks again.
        Returns the names of the recipes."""
        dropped = []
        for store in (self.steps, self.names, self.easy):
            for saved in store.waiting():
                try:
                    if not only_stand_in(saved.get("oldSteps")):
                        continue
                except (AttributeError, TypeError):  # damaged: it says nothing
                    continue
                store.log(saved, NO_STEPS, now)
                store.remove(saved["recipeId"])
                dropped.append(saved.get("name") or saved["recipeId"])
                log.info("What waited for %r was made only from Mealie's note that it found no steps: it is off the list", dropped[-1])
        return dropped

    def _drop(self, recipe_id: str, now: datetime) -> None:
        for store in (self.steps, self.names, self.titles, self.easy, self.tags):
            saved = store.get(recipe_id)
            if saved:
                store.log(saved, OUTCOME, now)
                store.remove(recipe_id)
        self.queue.forget_recipe(recipe_id)
        self.words.drop(recipe_id)
        self.as_is.forget(recipe_id)
        log.info("Recipe %s is not in Mealie any more: what waited for it is off the list", recipe_id)
