"""Waiting for the owner: everything that needs an OK, in one list.

For the ``waiting`` command and the web page (one list, Approve / Reject buttons).

Kinds:
* ``steps``       a step clean-up suggestion   (stored by cleanup_feature.SuggestionStore)
* ``names``       suggested step names           (stored by step_names.NameSuggestionStore)
* ``easy``        an Easy to follow version      (stored by easy.EasyStore)
* ``easy-sync``   a recipe or its easy copy was edited (stored by easy_sync.SyncStore)
* ``titles``      a shorter or calmer name       (stored by titles.TitleStore)
* ``tags``        a tag suggestion             (stored by tagging.TagSuggestionStore)
* ``new-tag``     a tag or category name the AI wants that is not on the list
* ``food-word``   a word in an ingredient line that is no food in Mealie (stored by food_words.FoodWords)
* ``delete-tag``  a junk tag or category left on no recipe, to delete from Mealie (TAG_CLEANUP=approve)

The two tag kinds live in ``<data>/waiting/tags.json``:

    {"newNames":  {"<name key>": {"name", "kind": "tag"|"category", "wantedBy": {recipe id: name},
                                   "firstAt", "lastAt"}},
     "deletes":   {"<tag id>":   {"name", "slug", "kind": "tag"|"category", "reason", "at", "told"}},
     "keepTags":  {"<tag id>":   name}}      deletes the owner said no to: never offered again

A new name wanted by several recipes is one item; approving it later adds it to tags.yml
and to every recipe that wanted it.
"""

from __future__ import annotations

import shlex
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Iterable

from .cleanup_feature import SuggestionStore
from .easy import EasyStore
from .easy_sync import SyncStore, changes_text
from .food_words import FoodWords
from .people import APPROVE, DELETE_TAGS
from .step_names import NameSuggestionStore
from .store import damaged_copies, file_lock, read_checked, utc_now, write_json
from .tagsettings import name_key
from .titles import TitleStore

STEPS = "steps"
NAMES = "names"
EASY = "easy"
EASY_SYNC = "easy-sync"
TITLES = "titles"
TAGS = "tags"
NEW_TAG = "new-tag"
DELETE_TAG = "delete-tag"
FOOD_WORD = "food-word"
EVERY = (FOOD_WORD, STEPS, NAMES, TITLES, EASY, EASY_SYNC, TAGS, NEW_TAG, DELETE_TAG)
TAGS_FILE = "tags.json"


@dataclass(frozen=True)
class Item:
    id: str  # "<kind>:<key>", stable, safe in a web address
    kind: str
    title: str
    detail: str
    since: str
    recipes: tuple[str, ...] = ()  # names of the recipes involved
    target: str = ""  # what the commands take: the recipe's slug, or the tag's name
    number: int = 0  # which one of several changes of a recipe (easy copies)

    def to_data(self) -> dict:
        d = dict(self.__dict__)
        d["recipes"] = list(self.recipes)
        return d


def _queue_fits(data: dict) -> None:
    for part in ("newNames", "deletes", "keepTags", "autoAdded"):
        if not isinstance(data.get(part, {}), dict):
            raise ValueError(f"{part} is not an object")
    for item in data.get("newNames", {}).values():
        if not isinstance(item["name"], str) or not isinstance(item.get("wantedBy", {}), dict):
            raise ValueError("a new name is damaged")
    for item in data.get("deletes", {}).values():
        if not isinstance(item["name"], str):
            raise ValueError("a delete is damaged")
    for count in data.get("autoAdded", {}).values():
        int(count)


class TagQueue:
    """New tag names and tag deletes waiting for the owner."""

    def __init__(self, data_dir: Path):
        self.path = Path(data_dir) / "waiting" / TAGS_FILE

    def _load(self) -> dict:
        # Damaged: put aside, never deleted (it has the keep list), and the queue starts empty.
        data = read_checked(self.path, _queue_fits, strict=True) or {}
        data.setdefault("newNames", {})
        data.setdefault("deletes", {})
        data.setdefault("keepTags", {})
        return data

    def put_aside(self) -> list[Path]:
        """Damaged copies nobody has looked at yet: the tags the owner keeps may be only in there."""
        return damaged_copies(self.path)

    def new_names(self) -> dict:
        return self._load()["newNames"]

    def deletes(self) -> dict:
        return self._load()["deletes"]

    def _lock(self):
        """Held from reading to writing, so two writers (service, command, web page) can't lose
        each other's change."""
        return file_lock(self.path)

    def want_name(self, name: str, *, kind: str, recipe_id: str, recipe_name: str,
                  now: datetime | None = None) -> None:
        """Remember that a recipe wants a name that is not on the list (one item per name)."""
        if kind not in ("tag", "category"):
            raise ValueError(f"unknown kind {kind!r}")
        at = (now or utc_now()).isoformat()
        with self._lock():
            data = self._load()
            item = data["newNames"].setdefault(name_key(name), {"name": name.strip(), "kind": kind,
                                                                "wantedBy": {}, "firstAt": at})
            item["wantedBy"][recipe_id] = recipe_name
            item["lastAt"] = at
            write_json(self.path, data)

    def want_delete(self, tag: dict, *, reason: str, kind: str = "tag", now: datetime | None = None) -> None:
        with self._lock():
            data = self._load()
            asked = data["deletes"].get(tag["id"])  # under another name than it has now: that is a new question
            if (asked is None or name_key(asked["name"]) != name_key(tag["name"])) and tag["id"] not in data["keepTags"]:
                data["deletes"][tag["id"]] = {"name": tag["name"], "slug": tag.get("slug"), "kind": kind,
                                              "reason": reason, "at": (now or utc_now()).isoformat()}
                write_json(self.path, data)

    def set_deletes(self, unused, now: datetime | None = None) -> None:
        """Make the delete list match what is unused now (tag_cleanup.Unused): new ones are added,
        ones used again or gone are dropped, ones the owner keeps stay off."""
        ids = {u.id for u in unused}
        with self._lock():
            for tag_id in self.deletes():
                if tag_id not in ids:
                    self.drop_delete(tag_id)
            for u in unused:
                self.want_delete({"id": u.id, "name": u.name, "slug": u.slug}, reason=u.reason, kind=u.kind, now=now)

    def mark_told(self, ids) -> None:
        """The owner got a message about these deletes."""
        with self._lock():
            data = self._load()
            for tag_id in ids:
                if tag_id in data["deletes"]:
                    data["deletes"][tag_id]["told"] = True
            write_json(self.path, data)

    def kept_tags(self) -> dict:
        return self._load()["keepTags"]

    def keep_tag(self, tag_id: str, name: str) -> None:
        """The owner said no to deleting it."""
        with self._lock():
            data = self._load()
            data["deletes"].pop(tag_id, None)
            data["keepTags"][tag_id] = name
            write_json(self.path, data)

    def auto_left(self, per_day: int, now: datetime | None = None) -> int:
        """How many new names new_names: auto may still create today (UTC day)."""
        day = (now or utc_now()).date().isoformat()
        return max(0, per_day - int(self._load().get("autoAdded", {}).get(day, 0)))

    def count_auto(self, n: int, now: datetime | None = None) -> None:
        day = (now or utc_now()).date().isoformat()
        with self._lock():
            data = self._load()
            counts = {d: c for d, c in data.get("autoAdded", {}).items() if d >= day}  # only today is kept
            counts[day] = int(counts.get(day, 0)) + n
            data["autoAdded"] = counts
            write_json(self.path, data)

    def keep_only(self, name: str, wanted_by: dict) -> None:
        """After a partly failed approve: only these recipes still want the name."""
        with self._lock():
            data = self._load()
            item = data["newNames"].get(name_key(name))
            if item is not None:
                item["wantedBy"] = dict(wanted_by)
                write_json(self.path, data)

    def forget_recipe(self, recipe_id: str) -> None:
        """The recipe was deleted in Mealie: it wants no names any more. A name nobody wants goes."""
        with self._lock():
            data = self._load()
            wanting = {k: n for k, n in data["newNames"].items() if recipe_id in (n.get("wantedBy") or {})}
            for key, item in wanting.items():
                del item["wantedBy"][recipe_id]
                if not item["wantedBy"]:
                    del data["newNames"][key]
            if wanting:
                write_json(self.path, data)

    def renamed(self, recipe_id: str, name: str) -> None:
        with self._lock():
            data = self._load()
            wanting = [n["wantedBy"] for n in data["newNames"].values() if recipe_id in (n.get("wantedBy") or {})]
            for wanted_by in wanting:
                wanted_by[recipe_id] = name
            if wanting:
                write_json(self.path, data)

    def drop_name(self, name: str) -> dict | None:
        """Remove a new-name item (after approve or reject); returns it."""
        return self._drop("newNames", name_key(name))

    def drop_delete(self, tag_id: str) -> dict | None:
        return self._drop("deletes", tag_id)

    def _drop(self, kind: str, key: str) -> dict | None:
        with self._lock():
            data = self._load()
            item = data[kind].pop(key, None)
            if item is not None:
                write_json(self.path, data)
            return item


def list_waiting(data_dir: Path) -> list[Item]:
    """Everything waiting for the owner, oldest first."""
    items: list[Item] = []
    for s in SuggestionStore(data_dir).waiting():
        n_old = len(s.get("oldSteps") or [])
        n_new = len(s.get("newSteps") or [])
        counts = f" ({n_old} steps -> {n_new})" if n_old or n_new else ""
        items.append(Item(id=f"{STEPS}:{s['recipeId']}", kind=STEPS,
                          title=f"Clearer steps for {s.get('name') or s.get('slug')}",
                          detail=f"Suggested by {s.get('model', 'the AI')}{counts}",
                          since=s.get("createdAt", ""), recipes=(s.get("name") or "",),
                          target=s.get("slug") or ""))
    for s in NameSuggestionStore(data_dir).waiting():
        n, parts = len(s.get("names") or {}), len(s.get("sections") or {})
        counts = f" ({n} name{'s' if n != 1 else ''}{f', {parts} sections' if parts else ''})"
        items.append(Item(id=f"{NAMES}:{s['recipeId']}", kind=NAMES,
                          title=f"Step names for {s.get('name') or s.get('slug')}",
                          detail=f"Suggested by {s.get('model', 'the AI')}{counts}",
                          since=s.get("createdAt", ""), recipes=(s.get("name") or "",),
                          target=s.get("slug") or ""))
    for s in EasyStore(data_dir).waiting():
        items.append(Item(id=f"{EASY}:{s['recipeId']}", kind=EASY,
                          title=f"Easy to follow version of {s.get('name') or s.get('slug')}",
                          detail=f"Made by {s.get('model', 'the AI')} ({len(s.get('items') or [])} steps)",
                          since=s.get("createdAt", ""), recipes=(s.get("name") or "",),
                          target=s.get("slug") or ""))
    for s in SyncStore(data_dir).waiting():
        items.append(Item(id=f"{EASY_SYNC}:{s['key']}", kind=EASY_SYNC,
                          title=f"A change for {s.get('name')} and its easy copy", detail=changes_text(s),
                          since=s.get("createdAt", ""), recipes=(s.get("name") or "",), target=s.get("slug") or "", number=s["no"]))
    for s in TitleStore(data_dir).waiting():
        items.append(Item(id=f"{TITLES}:{s['recipeId']}", kind=TITLES, title=f"New title for {s.get('name')}",
                          detail=f"{s.get('name')} -> {s.get('newName')}", since=s.get("createdAt", ""),
                          recipes=(s.get("name") or "",), target=s.get("slug") or ""))
    from .tagging import TagSuggestionStore  # here: tagging imports this module
    for s in TagSuggestionStore(data_dir).waiting():
        names = (s.get("categories") or []) + (s.get("tags") or [])
        items.append(Item(id=f"{TAGS}:{s['recipeId']}", kind=TAGS, title=f"Tags for {s.get('name') or s.get('slug')}",
                          detail=", ".join(names), since=s.get("createdAt", ""), recipes=(s.get("name") or "",),
                          target=s.get("slug") or ""))
    queue = TagQueue(data_dir)
    for key, n in queue.new_names().items():
        wanted = list(n.get("wantedBy", {}).values())
        items.append(Item(id=f"{NEW_TAG}:{key}", kind=NEW_TAG,
                          title=f"New {n.get('kind', 'tag')}: {n['name']}",
                          detail=f"Wanted by {len(wanted)} recipe{'s' if len(wanted) != 1 else ''}",
                          since=n.get("firstAt", ""), recipes=tuple(wanted), target=n["name"]))
    for tag_id, d in queue.deletes().items():
        items.append(Item(id=f"{DELETE_TAG}:{tag_id}", kind=DELETE_TAG,
                          title=f"Delete the {d.get('kind', 'tag')} {d['name']} from Mealie",
                          detail=d.get("reason", ""), since=d.get("at", ""), target=d["name"]))
    for key, w in FoodWords(data_dir).all().items():
        names = [r["name"] for r in w["recipes"].values()]
        items.append(Item(id=f"{FOOD_WORD}:{key}", kind=FOOD_WORD, title=f"I can't find “{w['word']}”", detail=f"A food in {len(names)} recipe{'s' if len(names) != 1 else ''}"
                          + (f". Did you mean {' or '.join(w['guesses'])}?" if w["guesses"] else ""), since=w["firstAt"], recipes=tuple(names), target=w["word"]))
    items.sort(key=lambda i: i.since)
    return items


def kinds_for(can: Iterable[str]) -> tuple[str, ...]:
    """The kinds someone with these permissions decides about; the others are not shown to them."""
    return tuple(k for k in EVERY if (DELETE_TAGS if k == DELETE_TAG else APPROVE) in can)


def count_waiting(data_dir: Path, kinds: Iterable[str] = EVERY) -> int:
    """How many things of these kinds wait, for the number in the menu. A damaged file does not count."""
    from .tagging import TagSuggestionStore
    queue = TagQueue(data_dir)._load()
    count = {STEPS: lambda: len(SuggestionStore(data_dir).waiting()),
             NAMES: lambda: len(NameSuggestionStore(data_dir).waiting()),
             TITLES: lambda: len(TitleStore(data_dir).waiting()),
             EASY: lambda: len(EasyStore(data_dir).waiting()),
             EASY_SYNC: lambda: len(SyncStore(data_dir).waiting()),
             TAGS: lambda: len(TagSuggestionStore(data_dir).waiting()),
             FOOD_WORD: lambda: len(FoodWords(data_dir).all()),
             NEW_TAG: lambda: len(queue["newNames"]), DELETE_TAG: lambda: len(queue["deletes"])}
    return sum(count[k]() for k in kinds)


# Per kind: the commands to look at, say yes to and say no to an item ("" = nothing more to see).
COMMANDS = {
    STEPS: ("show", "apply", "reject"),
    NAMES: ("names show", "names apply", "names reject"),
    EASY: ("easy show", "easy apply", "easy reject"),
    EASY_SYNC: ("easy sync", "easy sync apply", "easy sync leave"),
    TITLES: ("titles check", "titles apply", "titles reject"),
    TAGS: ("tags show", "tags apply", "tags reject"),
    NEW_TAG: ("", "tags approve", "tags reject"),
    DELETE_TAG: ("", "tags approve", "tags reject"),
    FOOD_WORD: ("", "", ""),  # answered on the page: it is no yes or no
}


def commands_for(item: Item) -> tuple[str, str, str]:
    """(look, yes, no), ready to type; names are quoted where a shell needs it."""
    look, yes, no = (f"{c} {shlex.quote(item.target)}" if c else "" for c in COMMANDS[item.kind])
    more = f" {item.number}" if item.number else ""  # one of several changes of a recipe
    return look, yes + more, no + more
