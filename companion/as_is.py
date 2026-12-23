"""Recipes that someone left as they are ("Leave as is" on the Waiting page): Companion asks nothing more about them.

    leave      ->  what waits for the recipe is put away as rejected, and no stage of the service or batch looks at it
    ask again  ->  taken back by a person; the service looks at the recipe at its next check
    changed    ->  a person changed the recipe in Mealie: it counts as any other again, by itself

Nothing is written to Mealie. New ingredients are still read, Undo works, and so does everything a person asks for
one recipe. "Changed" goes by the content (``content``), not by ``updatedAt``: that also moves when someone
rates or cooks the recipe. After Companion's own writes the content is noted again (``follow_own_write``).

    <data>/left-as-is.json   {"recipes": {id: {"name", "slug", "at", "updatedAt", "content", "put"}}, "again": {id: name}}

``put``: the rejections made by leaving it. They go with it, so that the AI may be asked again after that.
"""

from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime
from pathlib import Path
from typing import Callable

from . import easy, easy_sync, step_names, titles
from .cleanup_feature import CleanupRefused, SuggestionStore, reject_suggestion as reject_steps
from .log import get_logger
from .state import iso
from .store import Busy, file_lock, read_checked, utc_now, write_json
from .tagging import TagsRefused, TagSuggestionStore, reject_suggestion as reject_tags
from .waiting import TagQueue

log = get_logger("waiting")
FILE = "left-as-is.json"
_PUT = re.compile(r"^[a-z-]+/log/[A-Za-z0-9.-]+-rejected\.json$")


def content(recipe: dict) -> str:
    """Stands for what a person reads in the recipe: name, description, times, servings, ingredients, steps, notes.

    Not in it: rating, last made, picture, comments, nutrition, tools, settings, and tags and categories (sorting
    recipes is not changing one, and Mealie renames and merges those itself). A food that is merged into another one
    in Mealie does count as a change."""
    def of(item: dict | None) -> str:
        return (item or {}).get("id") or (item or {}).get("name") or ""

    seen = [
        [recipe.get(k) or "" for k in ("name", "description", "totalTime", "prepTime", "performTime", "recipeYield")],
        [float(recipe.get(k) or 0) for k in ("recipeServings", "recipeYieldQuantity")],
        [[round(float(i.get("quantity") or 0), 3), of(i.get("unit")), of(i.get("food")), i.get("note") or "", i.get("title") or ""]
         for i in recipe.get("recipeIngredient") or []],
        [[s.get("title") or "", s.get("summary") or "", s.get("text") or ""] for s in recipe.get("recipeInstructions") or []],
        [[(n or {}).get("title") or "", (n or {}).get("text") or ""] for n in recipe.get("notes") or []]]
    return hashlib.sha256(json.dumps(seen).encode()).hexdigest()[:24]


def _fits(data: dict) -> None:
    for entry in data["recipes"].values():
        if not all(isinstance(entry[k], str) for k in ("name", "slug", "at", "updatedAt", "content")):
            raise ValueError("a recipe is damaged")
        if not all(isinstance(p, str) for p in entry["put"]):
            raise ValueError("a list of rejections is damaged")
    if not all(isinstance(name, str) for name in data["again"].values()):
        raise ValueError("the list to ask again is damaged")


class AsIsStore:
    def __init__(self, data_dir: Path):
        self.data_dir = Path(data_dir)
        self.path = self.data_dir / FILE

    def _load(self, strict: bool = False) -> dict:
        # Damaged: put aside, and the list starts empty. Then those recipes may be asked about again.
        return read_checked(self.path, _fits, strict=strict) or {"recipes": {}, "again": {}}

    def _change(self, change: Callable[[dict], object]) -> None:
        with file_lock(self.path):
            data = self._load(strict=True)
            change(data)
            write_json(self.path, data)

    def all(self) -> dict[str, dict]:
        return self._load()["recipes"]

    def leave(self, recipe: dict, now: datetime) -> None:
        def add(data: dict) -> None:
            before = data["recipes"].get(recipe["id"]) or {}
            data["again"].pop(recipe["id"], None)
            data["recipes"][recipe["id"]] = {"name": recipe.get("name") or "", "slug": recipe["slug"], "at": iso(now),
                                             "updatedAt": recipe["updatedAt"], "content": content(recipe),
                                             "put": before.get("put") or []}
        self._change(add)

    def put_away(self, recipe_id: str) -> None:
        """Everything that waits for this recipe, by the same functions as Reject."""
        put, d, who = [], self.data_dir, {"id": recipe_id, "name": self.all().get(recipe_id, {}).get("name")}
        for store, reject in ((SuggestionStore(d), reject_steps), (step_names.NameSuggestionStore(d), step_names.reject),
                              (titles.TitleStore(d), titles.reject), (easy.EasyStore(d), easy.reject),
                              (TagSuggestionStore(d), reject_tags)):
            if store.get(recipe_id) is None:
                continue
            logs, pattern = store.root / "log", f"*-{recipe_id}-rejected.json"
            before = set(logs.glob(pattern))
            try:
                reject(store, who)
            except (CleanupRefused, TagsRefused):  # someone else was first
                continue
            put += [f"{store.root.name}/log/{p.name}" for p in set(logs.glob(pattern)) - before]
        queue = easy_sync.SyncStore(d)
        for item in queue.of(recipe_id):
            try:
                easy_sync.leave(easy.EasyStore(d), queue, item["key"])
            except CleanupRefused:  # it can't be told apart from the others: off the list, compared again later
                queue.change(item["key"], drop=True)
        TagQueue(d).forget_recipe(recipe_id)  # approving a new tag name would put it on this recipe

        def note(data: dict) -> None:
            if recipe_id in data["recipes"]:
                data["recipes"][recipe_id]["put"] += sorted(put)
        self._change(note)

    def holds(self, recipe: dict) -> bool:
        """Is this recipe left as it is? One that a person changed since comes off the list."""
        entry = self.all().get(recipe["id"])
        if not entry:
            return False
        if entry["content"] == content(recipe):
            return True
        now, then = easy._stamp(recipe["updatedAt"]), easy._stamp(entry["updatedAt"])
        if now and then and now <= then:
            return True  # read before it was left (or before Companion's own write)
        try:
            self._end(recipe["id"], again=False)
            log.info("%r was changed in Mealie, so it is not left as it is any more", recipe.get("name"))
        except (Busy, OSError) as exc:
            log.warning("Could not take %r off the list of recipes left as they are (%s)", recipe.get("name"), exc)
        return False

    def ask_again(self, recipe_id: str) -> str | None:
        """Taken back by a person. Its name, or None if it was not left (any more)."""
        entry = self.all().get(recipe_id)
        if entry:
            self._end(recipe_id, again=True)
        return entry["name"] if entry else None

    def _end(self, recipe_id: str, *, again: bool) -> None:
        gone: dict = {}

        def drop(data: dict) -> None:
            gone.update(data["recipes"].pop(recipe_id, {}))
            if gone and again:
                data["again"][recipe_id] = gone["name"]
        self._change(drop)
        for name in gone.get("put") or []:
            if _PUT.match(name) and (self.data_dir / name).exists():
                path = self.data_dir / name
                path.rename(path.with_name(path.name.replace("-rejected.json", "-left-as-is.json")))
        pairs = easy.EasyStore(self.data_dir)
        if pairs.pairs_file.exists():
            with easy_sync._lock(self.data_dir):
                easy_sync._look_again(pairs, recipe_id)  # an edit of the copy was not looked at in the meantime

    def take_again(self) -> dict[str, str]:
        """For the service: the recipes to look at again, once."""
        found: dict[str, str] = {}
        if self._load()["again"]:
            self._change(lambda data: (found.update(data["again"]), data["again"].clear()))
        return found

    def forget(self, recipe_id: str) -> None:
        """The recipe was deleted in Mealie."""
        if recipe_id in self.all():
            self._change(lambda data: data["recipes"].pop(recipe_id, None))


def follow_own_write(data_dir: Path, before: dict, after: dict) -> None:
    """Companion itself changed the recipe: it stays left as it is. Never a reason for the write to fail."""
    try:
        store, rid = AsIsStore(data_dir), before["id"]
        entry = store.all().get(rid)
        if entry and entry["content"] == content(before):
            store._change(lambda data: rid in data["recipes"] and data["recipes"][rid].update(
                content=content(after), updatedAt=after["updatedAt"], name=after.get("name") or "", slug=after["slug"]))
    except Exception:
        log.exception("Could not note Companion's own change for a recipe left as it is")
