"""New tag and category names the AI asked for: the owner approves or rejects each one.

    approve  ->  name added to tags.yml (a tag in the 'approved' group, or a category)
             ->  added to every recipe that wanted it (one write each, undo works), or to the
                 recipe's waiting tag suggestion (write: suggest, or one is already waiting)
    reject   ->  name added to 'never' in tags.yml: the AI is never asked about it again

A recipe that was deleted, already has the name, or already has ``max_categories`` courses is
skipped and listed. A recipe whose write fails stays on the waiting item, so approving again
retries only those.
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from datetime import datetime
from pathlib import Path
from typing import Callable, Collection

from .diets import diet_problem
from .history import NAME_APPROVED, NAME_REJECTED, ActivityLog
from .httpclient import AUTH, NETWORK, NOT_FOUND, TIMEOUT, HttpError
from .log import get_logger
from .mealie import MealieClient
from .store import SnapshotStore, utc_now
from .tagging import Picks, TagSuggestionStore, suggestion_data, write_picks
from .tagsettings import TagSettings, load, locked, name_key, save
from .waiting import TagQueue
from .writer import EditedMeanwhile

log = get_logger("tagnames")
APPROVED_GROUP = "approved"


class NameRefused(Exception):
    """Not waiting, or not allowed. Nothing changed."""


@dataclass
class ApproveResult:
    name: str
    kind: str
    written: list[str] = field(default_factory=list)  # recipe names
    suggested: list[str] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)  # "Recipe: why"
    failed: list[str] = field(default_factory=list)  # "Recipe: error"
    added_to_list: bool = False


def waiting_names(data_dir: Path) -> list[dict]:
    return list(TagQueue(data_dir).new_names().values())


def _find(queue: TagQueue, name: str) -> dict:
    item = queue.new_names().get(name_key(name))
    if item is None:
        names = [n["name"] for n in queue.new_names().values()]
        raise NameRefused(f"{name!r} is not waiting for approval. Waiting: " + (", ".join(names) or "nothing"))
    return item


def _with_name(settings: TagSettings, name: str, kind: str) -> tuple[TagSettings, str, bool]:
    """The settings with ``name`` on the list, the list's spelling, and whether it was added."""
    if settings.is_blocked(name):
        raise NameRefused(f"{name!r} is on your never list in tags.yml; take it off there first")
    if kind != "category" and settings.is_by_hand(name):
        raise NameRefused(f"{name!r} is one of your custom tags, and only used by hand")
    if kind == "category":
        known = settings.canonical_category(name)
        if known:
            return settings, known, False
        return replace(settings, categories=settings.categories + (name,)), name, True
    known = settings.canonical(name)
    if known:
        return settings, known, False
    if settings.canonical_category(name):
        raise NameRefused(f"{name!r} is a category on your list; it is not added as a tag")
    tags = dict(settings.tags)
    tags[APPROVED_GROUP] = tuple(tags.get(APPROVED_GROUP, ())) + (name,)
    return replace(settings, tags=tags), name, True


def _has(recipe: dict, name: str, kind: str) -> bool:
    items = recipe.get("recipeCategory" if kind == "category" else "tags") or []
    return any(name_key(x.get("name") or "") == name_key(name) for x in items)


def approve_name(client: MealieClient, data_dir: Path, name: str, *, write_mode: str, ai_tag: str = "",
                 dry_run: bool = False, only: Collection[str] | None = None, by: str = "command",
                 now: Callable[[], datetime] = utc_now) -> ApproveResult:
    """Approve a waiting new name. ``write_mode``: 'direct' or 'suggest' (already resolved
    from tags.yml and CLEANUP). ``only``: the ids of the recipes that get it (None: every recipe
    that wanted it). In a dry run nothing at all changes (file, list or Mealie).
    Raises NameRefused, TagSettingsError, VerifyError (the caller stops writing)."""
    queue = TagQueue(data_dir)
    item = _find(queue, name)
    kind = item.get("kind", "tag")
    with locked(data_dir):
        new_settings, spelled, added = _with_name(load(data_dir), item["name"], kind)
        if added and not dry_run:
            save(data_dir, new_settings)
    result = ApproveResult(spelled, kind, added_to_list=added)
    store = SnapshotStore(data_dir)
    suggestions = TagSuggestionStore(data_dir)
    still_waiting: dict[str, str] = {}
    for rid, rname in (item.get("wantedBy") or {}).items():
        if only is not None and rid not in only:
            result.skipped.append(f"{rname}: you left it out")
            continue
        try:
            recipe = client.get_recipe(rid)
        except HttpError as exc:
            if exc.kind == NOT_FOUND:
                result.skipped.append(f"{rname}: deleted")
                continue
            raise
        rname = recipe.get("name") or rname
        if _has(recipe, spelled, kind):
            result.skipped.append(f"{rname}: already has it")
            continue
        if kind == "category":
            courses = {name_key(c) for c in (new_settings.canonical_category(x.get("name") or "")
                                             for x in recipe.get("recipeCategory") or []) if c}
            if len(courses) >= new_settings.max_categories:
                result.skipped.append(f"{rname}: already has {len(courses)} categories (max_categories)")
                continue
        if problem := diet_problem(spelled, recipe, new_settings):  # its ingredients can have changed since the AI asked
            result.skipped.append(f"{rname}: {problem}")
            continue
        picks = Picks(categories=[spelled]) if kind == "category" else Picks(tags=[spelled])
        saved = suggestions.get(rid)
        if saved is not None or write_mode == "suggest":
            if not dry_run:
                if saved is None:
                    saved = suggestion_data(recipe, picks, "approved by you", now())
                else:
                    key = "categories" if kind == "category" else "tags"
                    saved[key] = list(saved.get(key) or []) + [spelled]
                suggestions.save(saved)
            result.suggested.append(rname)
            continue
        try:
            write_picks(client, store, recipe, picks, dry_run=dry_run, ai_tag=ai_tag, model="approved by you",
                        settings=new_settings, now=now)
        except EditedMeanwhile as exc:
            result.failed.append(f"{rname}: {exc}")
            still_waiting[rid] = rname
            continue
        except HttpError as exc:
            if exc.kind in (NETWORK, TIMEOUT, AUTH):
                raise
            result.failed.append(f"{rname}: {exc}")
            still_waiting[rid] = rname
            continue
        result.written.append(rname)
    if dry_run:
        return result
    if still_waiting:
        queue.keep_only(item["name"], still_waiting)
    else:
        queue.drop_name(item["name"])
    ActivityLog(data_dir).add(NAME_APPROVED, by=by, now=now(), name=spelled, nameKind=kind,
                              addedToList=added, written=result.written, suggested=result.suggested,
                              skipped=result.skipped, failed=result.failed)
    log.info("Approved the new %s %r", kind, spelled)
    return result


def reject_name(data_dir: Path, name: str, *, by: str = "command", now: Callable[[], datetime] = utc_now) -> dict:
    """Reject a waiting new name: it goes on the never list and off the waiting list.
    Changes nothing in Mealie. Raises NameRefused, TagSettingsError."""
    queue = TagQueue(data_dir)
    item = _find(queue, name)
    with locked(data_dir):
        settings = load(data_dir)
        if not settings.is_blocked(item["name"]):
            save(data_dir, replace(settings, never=settings.never + (item["name"],)))
    queue.drop_name(item["name"])
    ActivityLog(data_dir).add(NAME_REJECTED, by=by, now=now(), name=item["name"], nameKind=item.get("kind"),
                              recipes=list((item.get("wantedBy") or {}).values()))
    return item


def describe_waiting(items: list[dict]) -> list[str]:
    if not items:
        return ["No new names waiting."]
    out = ["New names waiting for your OK:"]
    for n in sorted(items, key=lambda x: x.get("firstAt", "")):
        wanted = list((n.get("wantedBy") or {}).values())
        out.append(f"  {n['name']} ({n.get('kind', 'tag')}), wanted by: {', '.join(wanted)}")
    out.append("Approve with: tags approve <name>   or never use it: tags reject <name>")
    return out
