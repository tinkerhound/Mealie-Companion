"""Tag clean-up: junk tags come off recipes, duplicates become the clean name.

Acts only on what the owner reviewed in tags.yml (``sorting: reviewed``), and only when the
Docker setting ``TAG_CLEANUP`` is not ``off``. No AI is asked here.

On a recipe (one write, snapshot first, ``undo`` works):
* a tag on ``remove`` comes off; a tag in ``merge`` (or another spelling of a list name)
  becomes the clean name;
* a tag with the name of a course becomes that category ("Drink"), unless the owner put it
  in a ``tags`` group;
* a category in ``category_merge`` (or another spelling of a course) becomes the course; one
  in ``category_to_tag`` becomes a tag and the recipe gets its course; one in
  ``category_remove`` comes off.
Everything else stays. Companion's own tags are never touched. ``max_categories`` limits what
the AI adds, not this: a swap never loses what a recipe already said.

In Mealie itself, a tag or category that the rules above take off recipes, and that is on no
recipe any more, can be deleted: ``approve`` lists it for the owner, ``auto`` deletes it. Each
delete is logged, so ``undo`` can bring the tag back for a recipe that had it.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Callable, Iterable

from .cleanup_feature import SuggestionStore
from .history import DELETE_REJECTED, TAG_DELETED, ActivityLog
from .httpclient import NOT_FOUND, HttpError
from .log import get_logger
from .mealie import MealieClient
from .store import SnapshotStore, utc_now
from .tagsettings import TagSettings, name_key
from .waiting import TagQueue
from .writer import MARKERS, WriteResult, apply_change, marker_value, with_marker

log = get_logger("tagcleanup")

FEATURE = "tidy"
TAG, CATEGORY = "tag", "category"


# --- the rules --------------------------------------------------------------------------------


def same_name(a: str, b: str) -> bool:
    """True if Mealie cannot hold both names (it compares their web-address form)."""
    def slug(s: str) -> str:
        plain = unicodedata.normalize("NFKD", s).encode("ascii", "ignore").decode().lower()
        return re.sub(r"[^a-z0-9]+", "-", plain).strip("-") or s.strip().casefold()
    return slug(a) == slug(b)


@dataclass(frozen=True)
class Swap:
    """What an old tag or category turns into. Both empty: it just comes off."""

    tag: str = ""
    category: str = ""
    why: str = ""


def _has_key(names: Iterable[str], name: str) -> bool:
    key = name_key(name)
    return any(name_key(n) == key for n in names)


def _course(settings: TagSettings, name: str) -> str:
    """The course a tag repeats, or "". A name the owner put in a ``tags`` group stays a tag."""
    if any(_has_key(names, name) for names in settings.tags.values()):
        return ""
    return next((c for c in settings.categories if name_key(c) == name_key(name)), "")


def tag_swap(name: str, settings: TagSettings, *, own_tags: Iterable[str] = ()) -> Swap | None:
    """What clean-up does with a tag; None = it stays."""
    if not name or _has_key([t for t in own_tags if t], name) or settings.is_blocked(name) or settings.is_by_hand(name):
        return None
    if settings.is_junk(name):
        return Swap(why="on your remove list")
    target = settings.canonical(name) or name
    if settings.is_blocked(target) or settings.is_junk(target):
        return None  # the lists contradict each other: leave it for the owner
    course = _course(settings, target)
    if course:
        return Swap(category=course, why=f"is the category {course}")
    if same_name(target, name):
        return None
    return Swap(tag=target, why=f"another name for {target}")


def category_swap(name: str, settings: TagSettings) -> Swap | None:
    """What clean-up does with a category; None = it stays."""
    if not name or settings.is_blocked(name):
        return None
    if _has_key(settings.category_remove, name):
        return Swap(why="on your category_remove list")
    for old, course in settings.category_to_tag.items():
        if name_key(old) == name_key(name):
            tag = settings.tag_for_category(name)
            return Swap(tag="" if settings.is_junk(tag) or settings.is_blocked(tag) else tag, category=course,
                        why="a tag, not a course")
    course = settings.canonical_category(name)
    if course is None or same_name(course, name):
        return None
    return Swap(category=course, why=f"another name for {course}")


# --- one recipe ---------------------------------------------------------------------------------


@dataclass
class Plan:
    keep_tags: list[dict] = field(default_factory=list)
    add_tags: list[str] = field(default_factory=list)
    drop_tags: list[str] = field(default_factory=list)
    keep_categories: list[dict] = field(default_factory=list)
    add_categories: list[str] = field(default_factory=list)
    drop_categories: list[str] = field(default_factory=list)
    lines: list[str] = field(default_factory=list)  # for people: "tag Drinks -> tag Drink"

    @property
    def empty(self) -> bool:
        return not (self.drop_tags or self.drop_categories)


def plan_recipe(recipe: dict, settings: TagSettings, *, own_tags: Iterable[str] = ()) -> Plan:
    """What clean-up would change on a recipe. Works on a list summary too (it has both fields)."""
    plan = Plan()
    own = tuple(own_tags)
    swaps: list[Swap] = []
    for kind, items, keep, drop in ((TAG, recipe.get("tags"), plan.keep_tags, plan.drop_tags),
                                    (CATEGORY, recipe.get("recipeCategory"), plan.keep_categories,
                                     plan.drop_categories)):
        for item in items or []:
            name = item.get("name") or ""
            swap = tag_swap(name, settings, own_tags=own) if kind == TAG else category_swap(name, settings)
            if swap is None:
                keep.append(item)
                continue
            drop.append(name)
            swaps.append(swap)
            into = [f"{k} {n}" for k, n in ((TAG, swap.tag), (CATEGORY, swap.category)) if n]
            plan.lines.append(f"{kind} {name} -> " + (" + ".join(into) or "off") + f" ({swap.why})")
    for swap in swaps:
        if swap.tag and not _has_key([t.get("name") or "" for t in plan.keep_tags] + plan.add_tags, swap.tag):
            plan.add_tags.append(swap.tag)
        if swap.category and not _has_key([c.get("name") or "" for c in plan.keep_categories] + plan.add_categories,
                                          swap.category):
            plan.add_categories.append(swap.category)
    return plan


def tidied_copy(recipe: dict, plan: Plan) -> dict:
    """The recipe as it would be after ``plan``, for trying things out. Writes nothing; names
    that are added have no id."""
    def added(names: list[str]) -> list[dict]:
        return [{"id": None, "name": n, "slug": None} for n in names]
    return {**recipe, "tags": plan.keep_tags + added(plan.add_tags),
            "recipeCategory": plan.keep_categories + added(plan.add_categories)}


def marker(recipe: dict) -> str:
    return str((recipe.get("extras") or {}).get(MARKERS[FEATURE]) or "")


def was_undone(recipe: dict) -> bool:
    """The owner undid a clean-up of this recipe: it is not tidied again unless asked for by name."""
    return marker(recipe).endswith(" undone")


def find_item(items: list[dict], name: str, *, avoid: Callable[[str], bool] = lambda n: False) -> dict | None:
    """Mealie's tag (or category) for a clean name: the same name first, then another spelling,
    but never one that clean-up would take off again (``avoid``)."""
    exact = next((x for x in items if x["name"].strip().casefold() == name.strip().casefold()), None)
    if exact is not None:
        return exact
    twin = next((x for x in items if same_name(x["name"], name)), None)
    if twin is not None:
        return twin
    return next((x for x in items if name_key(x["name"]) == name_key(name) and not avoid(x["name"])), None)


def avoid_old(kind: str, settings: TagSettings | None) -> Callable[[str], bool]:
    """For ``find_item``: True for names the reviewed lists replace."""
    if settings is None or not settings.cleanup_allowed:
        return lambda n: False
    if kind == TAG:
        return lambda n: tag_swap(n, settings) is not None
    return lambda n: category_swap(n, settings) is not None


def write_plan(client: MealieClient, data_dir: Path, recipe: dict, plan: Plan, settings: TagSettings, *,
               now: Callable[[], datetime] = utc_now) -> WriteResult:
    """Write a plan made from this same ``recipe`` (the full recipe, not a summary). A clean name
    Mealie does not have yet is created first. Suggestions waiting for the recipe stay valid."""
    if plan.empty:
        raise ValueError("nothing to tidy")
    changes: dict = {}
    created: list[str] = []
    for kind, key, keep, add, drop in (
            (TAG, "tags", plan.keep_tags, plan.add_tags, plan.drop_tags),
            (CATEGORY, "recipeCategory", plan.keep_categories, plan.add_categories, plan.drop_categories)):
        if not add and not drop:
            continue
        new = [dict(x) for x in keep]
        if add:
            items = client.list_tags() if kind == TAG else client.list_categories()
            for name in add:
                found = find_item(items, name, avoid=avoid_old(kind, settings))
                if found is None:
                    log.info("Creating %s %r", kind, name)
                    found = client.create_tag(name) if kind == TAG else client.create_category(name)
                    created.append(name)
                if found["id"] not in {x.get("id") for x in new}:
                    new.append({k: found.get(k) for k in ("id", "name", "slug")})
        changes[key] = new
    summary = f"-{len(plan.drop_tags)} tags -{len(plan.drop_categories)} categories"
    changes["extras"] = with_marker(recipe.get("extras"), FEATURE, marker_value(summary, now()))
    result = apply_change(client, SnapshotStore(data_dir), recipe, changes, feature=FEATURE,
                          note={"tidied": plan.lines, "createdNames": created}, now=now)
    _keep_suggestions(data_dir, recipe, result.recipe)
    log.info("Tidied %r: %s (undo with: undo %s)", recipe.get("name"), "; ".join(plan.lines), recipe["slug"])
    return result


def _keep_suggestions(data_dir: Path, before: dict, after: dict) -> None:
    """Only tags and categories changed, so suggestions made for the recipe still fit it."""
    from .tagging import TagSuggestionStore  # here: tagging imports this module
    SuggestionStore(data_dir).moved(before["id"], before["updatedAt"], after["updatedAt"])
    TagSuggestionStore(data_dir).moved(before, after)


# --- deleting from Mealie -----------------------------------------------------------------------


@dataclass(frozen=True)
class Unused:
    """A tag or category the reviewed lists replace, on no recipe."""

    id: str
    name: str
    slug: str
    kind: str
    reason: str


def find_unused(tags: list[dict], categories: list[dict], recipes: list[dict], settings: TagSettings, *,
                own_tags: Iterable[str] = ()) -> list[Unused]:
    """``recipes``: every recipe Companion can see (summaries will do). Mealie's own
    ``recipeCount``, when it gives one, must agree that nothing uses the tag."""
    if not settings.cleanup_allowed:
        return []
    own = tuple(own_tags)
    out = []
    for kind, items, key in ((TAG, tags, "tags"), (CATEGORY, categories, "recipeCategory")):
        used = {x.get("id") for r in recipes for x in r.get(key) or []}
        for item in items:
            swap = tag_swap(item["name"], settings, own_tags=own) if kind == TAG else category_swap(item["name"], settings)
            if swap is None or item["id"] in used or item.get("recipeCount"):
                continue
            out.append(Unused(item["id"], item["name"], item.get("slug") or "", kind, swap.why))
    return sorted(out, key=lambda u: (u.name.casefold(), u.kind))


def look_for_unused(client: MealieClient, settings: TagSettings, recipes: list[dict] | None = None, *,
                    own_tags: Iterable[str] = ()) -> list[Unused]:
    """Ask Mealie now. The recipe list is read after the tag lists, so a tag put on a recipe in
    between counts as used."""
    tags, categories = client.list_tags(), client.list_categories()
    if recipes is None:
        recipes = list(client.iter_recipes())
    return find_unused(tags, categories, recipes, settings, own_tags=own_tags)


def delete_unused(client: MealieClient, data_dir: Path, item: Unused, *, by: str,
                  now: Callable[[], datetime] = utc_now) -> None:
    """Delete one from Mealie and log it. Already gone counts as done."""
    try:
        if item.kind == TAG:
            client.delete_tag(item.id)
        else:
            client.delete_category(item.id)
    except HttpError as exc:
        if exc.kind != NOT_FOUND:
            raise
    ActivityLog(data_dir).add(TAG_DELETED, by=by, now=now(), tagId=item.id, name=item.name, nameKind=item.kind,
                              reason=item.reason)
    TagQueue(data_dir).drop_delete(item.id)
    log.info("Deleted the unused %s %r from Mealie (%s)", item.kind, item.name, item.reason)


def deleted_names(data_dir: Path) -> dict[str, str]:
    """Id -> name of every tag and category Companion deleted, for ``undo``."""
    return {e["tagId"]: e["name"] for e in ActivityLog(data_dir).recent(limit=100_000, kind=TAG_DELETED)
            if e.get("tagId") and e.get("name")}


@dataclass
class DeleteResult:
    deleted: list[str] = field(default_factory=list)  # "tag Coal"
    skipped: list[str] = field(default_factory=list)  # "tag Coal: why"
    failed: list[str] = field(default_factory=list)


def find_deletes(data_dir: Path, name: str) -> list[dict]:
    """Waiting deletes with this name (a tag and a category can share one)."""
    return [{"id": i, **d} for i, d in TagQueue(data_dir).deletes().items()
            if d["name"].strip().casefold() == name.strip().casefold()]


def approve_deletes(client: MealieClient, data_dir: Path, settings: TagSettings, ids: Iterable[str], *,
                    own_tags: Iterable[str] = (), dry_run: bool = False, by: str = "command",
                    now: Callable[[], datetime] = utc_now) -> DeleteResult:
    """Delete waiting tags the owner approved, each checked again first."""
    queue = TagQueue(data_dir)
    waiting = queue.deletes()
    unused = {u.id: u for u in look_for_unused(client, settings, own_tags=own_tags)}
    result = DeleteResult()
    for tag_id in ids:
        saved = waiting.get(tag_id)
        if saved is None:
            continue
        label = f"{saved.get('kind', TAG)} {saved['name']}"
        item = unused.get(tag_id)
        if item is None:
            result.skipped.append(f"{label}: used again, already gone, or no longer on your lists")
            if not dry_run:
                queue.drop_delete(tag_id)
            continue
        if name_key(item.name) != name_key(saved["name"]):  # nobody said yes to deleting this one
            result.skipped.append(f"{label}: it is called “{item.name}” in Mealie now. If that is one to delete too, the next tidy asks about it")
            if not dry_run:
                queue.drop_delete(tag_id)
            continue
        if not dry_run:
            try:
                delete_unused(client, data_dir, item, by=by, now=now)
            except HttpError as exc:
                result.failed.append(f"{label}: {exc}")
                continue
        result.deleted.append(label)
    return result


def reject_deletes(data_dir: Path, items: list[dict], *, by: str = "command", now: Callable[[], datetime] = utc_now) -> None:
    """Keep these in Mealie: they are not offered for deletion again."""
    queue = TagQueue(data_dir)
    for item in items:
        queue.keep_tag(item["id"], item["name"])
        ActivityLog(data_dir).add(DELETE_REJECTED, by=by, now=now(), tagId=item["id"], name=item["name"],
                                  nameKind=item.get("kind", TAG))


def describe_deletes(deletes: dict) -> list[str]:
    if not deletes:
        return []
    out = ["On no recipe any more, waiting for your OK to delete from Mealie:"]
    for d in sorted(deletes.values(), key=lambda x: (x.get("kind", TAG), x["name"].casefold())):
        out.append(f"  {d['name']} ({d.get('kind', TAG)}): {d.get('reason', '')}")
    out.append("Delete all with: tags approve --deletes   one: tags approve <name>   keep one: tags reject <name>")
    return out
