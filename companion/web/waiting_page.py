"""The Waiting page: everything that waits for an OK, in full, and what its buttons do.

The work is done by the same functions as the commands (``apply``, ``tags apply``, ``tags approve``,
``reject`` ...), so both do exactly the same. This module only shows the items, checks that nothing
changed since the page was made, and puts the outcome in words.
"""

from __future__ import annotations

import hashlib
import json
from collections import Counter
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Iterable, Iterator

from .. import easy, easy_notes, easy_sync, food_words, server, step_names, titles
from ..ai import AiClient
from ..as_is import AsIsStore
from ..cleanup_feature import (CleanupRefused, NoChange, Outdated, SuggestionRejected, SuggestionStore,
                               apply_suggestion as apply_steps, change_words, reject_suggestion as reject_steps, suggest)
from ..config import Config
from ..httpclient import NOT_FOUND, HttpError
from ..known_foods import FoodListStore
from ..mealie import MealieClient
from ..state import stop_writes, write_lock, writes_stopped
from ..store import Busy, Renames, SnapshotStore, utc_now
from ..tag_cleanup import approve_deletes, reject_deletes
from ..tag_names import NameRefused, approve_name, reject_name
from ..tagging import (NothingToAdd, Picks, TagsOutdated, TagsRefused, TagSuggestionStore,
                       apply_suggestion as apply_tags, make_picks, queue_new_names, reject_suggestion as reject_tags,
                       remember_auto_names, save_suggestion)
from ..tagsettings import TagSettingsError, load
from ..titles import TitleStore
from ..step_names import NameSuggestionStore
from ..waiting import DELETE_TAG, EASY, EASY_SYNC, FOOD_WORD, NAMES, NEW_TAG, STEPS, TAGS, TITLES, Item, TagQueue, kinds_for, list_waiting
from ..writer import EditedMeanwhile, LeftAlone, VerifyError, has_tag, refuse_left_alone, slugify

ARCHIVED, LEFT_ALONE = "archived", "with your leave alone tag"
ABOUT_ONE = (STEPS, NAMES, TITLES, EASY, EASY_SYNC, TAGS)  # the kinds that are about one recipe
SHOWN = 20  # how many at first, and how many more each time
LOCK_WAIT = 15  # seconds; a page should not hang while Companion writes a recipe
# kind: (the filter, one, several)
KINDS = {FOOD_WORD: ("Foods not found", "food that was not found", "foods that were not found"),
         STEPS: ("Steps", "step suggestion", "step suggestions"),
         NAMES: ("Step names", "set of step names", "sets of step names"),
         TITLES: ("Titles", "new title", "new titles"),
         EASY: ("Easy to follow", "Easy to follow version", "Easy to follow versions"),
         EASY_SYNC: ("Easy copies", "change to hand on", "changes to hand on"), TAGS: ("Tags", "tag suggestion", "tag suggestions"),
         NEW_TAG: ("New names", "new name", "new names"), DELETE_TAG: ("Unused tags", "unused tag", "unused tags")}


PART = {FOOD_WORD: "ingredients", STEPS: "steps", NAMES: "steps", TITLES: "titles", EASY: "easy", EASY_SYNC: "easy", TAGS: "tags", NEW_TAG: "tags", DELETE_TAG: "tags"}  # of DRY_RUN_PARTS


class CantDo(Exception):
    """Something for the person to read; the item still waits."""

    def __init__(self, message: str, *, outdated: bool = False, stop: bool = False):
        super().__init__(message)
        self.outdated = outdated  # the recipe changed since the AI looked
        self.stop = stop  # the next one would go wrong too


def how_many(kind: str, n: int) -> str:
    return f"{n} {KINDS[kind][1 if n == 1 else 2]}"


# --- what the page shows ------------------------------------------------------------------------


def saved_item(data_dir: Path, item_id: str) -> dict | None:
    """What is stored about this item, or None if it does not wait (any more)."""
    kind, _, key = item_id.partition(":")
    try:
        if kind == STEPS:
            return SuggestionStore(data_dir).get(key)
        if kind == NAMES:
            return NameSuggestionStore(data_dir).get(key)
        if kind == EASY:
            return easy.EasyStore(data_dir).get(key)
        if kind == EASY_SYNC:
            return easy_sync.SyncStore(data_dir).get(key)
        if kind == TAGS:
            return TagSuggestionStore(data_dir).get(key)
        if kind == TITLES:
            return TitleStore(data_dir).get(key)
    except ValueError:  # not a recipe id
        return None
    if kind == FOOD_WORD:
        return food_words.FoodWords(data_dir).get(key)
    if kind == NEW_TAG:
        return TagQueue(data_dir).new_names().get(key)
    return TagQueue(data_dir).deletes().get(key) if kind == DELETE_TAG else None


def not_used(entry: dict, waiting: Iterable[str], kinds: tuple[str, ...]) -> str:
    """What came of "Ask again" when it gave no idea (``State.ai_failed``), as far as this person may see it and nothing waits instead."""
    there = set(waiting)
    return " ".join(text for kind, text in entry["said"].items() if kind in kinds and f"{kind}:{entry['id']}" not in there)


def mark(saved: dict) -> str:
    """Stands for what the person saw, to notice that it changed before they clicked."""
    seen = {k: v for k, v in saved.items() if k not in ("lastAt", "told")}
    if "sign" in saved:  # an easy copy's change: another one that is answered makes no difference to it
        seen = {"sign": saved["sign"], "why": saved.get("why"), "doubts": easy_sync.card(saved)["doubts"]}
    return hashlib.sha256(json.dumps(seen, sort_keys=True, default=str).encode()).hexdigest()[:24]


def mark_all(data_dir: Path, items: Iterable[Item]) -> str:
    return mark({i.id: mark(saved_item(data_dir, i.id) or {}) for i in items})


def build(data_dir: Path, config: Config, *, kind: str, shown: int, outdated: set, at: Callable[[str], str],
          link: Callable[[str], str], first: str = "", versions: dict[str, str] | None = None, kinds: tuple[str, ...] = tuple(KINDS),
          no_idea: Iterable[dict] = (), left_alone: Callable[[], dict[str, str]] = dict, foods: Callable[[], list[str]] = list) -> dict[str, Any]:
    """Everything the template needs. ``kind``: "" for all; ``first``: the item to put on top;
    ``kinds``: what this person may see; ``versions``: recipe id -> the newest updatedAt Companion knows;
    ``no_idea``: ``State.ai_failed_list``; ``left_alone``: see the function with that name, only asked for when it matters.
    ``foods``: the names to pick from for a food that was not found, asked for only when there is one."""
    items = [i for i in list_waiting(data_dir) if i.kind in kinds]
    counts = {k: sum(i.kind == k for i in items) for k in kinds}
    many = [k for k in kinds if counts[k] > 1 and k in all_at_once(config) and kind in ("", k)]
    wanted = sorted((i for i in items if not kind or i.kind == kind), key=lambda i: i.id != first)
    cards = []
    for item in wanted[:shown]:
        saved = saved_item(data_dir, item.id)
        if saved is not None:  # else: just handled somewhere else
            cards.append({**_card(item, saved, link), "saved": saved, "at": at(item.since), "seen": mark(saved),
                          "outdated": (item.id, mark(saved)) in outdated or _edited_since(item, saved, versions or {})})
    about, away = [c for c in cards if c["recipe"]], {}
    if any(config.leave_alone_tags) and (about or set(many) & set(ABOUT_ONE)):
        away = left_alone()
        for card in about:
            saved = card["saved"]
            card["kept_by"], card["archived"] = kept_off(data_dir, card["kind"], saved, away)
            if card["kind"] == EASY_SYNC and not card["archived"]:  # only one of the two ways is refused
                card["ways"] = [{**w, "off": bool(away.get(_side(saved, w["way"])))} for w in card["ways"]]
    as_is = AsIsStore(data_dir).all() if STEPS in kinds else {}
    slugs, there = Renames(data_dir).all(), [i.id for i in items]
    unused = [{"name": x["name"], "text": text, "at": at(x["at"]), "link": link(Renames.now_at(slugs, x["id"], x["slug"]))}
              for x in sorted(no_idea, key=lambda x: x["at"], reverse=True)
              if x.get("said") and x["id"] not in as_is and (text := not_used(x, there, tuple(k for k in kinds if kind in ("", k))))]
    ready = {k: can_approve(data_dir, [i for i in items if i.kind == k], outdated, versions or {}, away) for k in many}
    return {"filters": [{"kind": "", "word": "All", "count": len(items)},
                        *({"kind": k, "word": KINDS[k][0], "count": counts[k]} for k in kinds)],
            "as_is": [{"id": rid, "name": x["name"], "link": link(x["slug"]), "at": at(x["at"])}
                      for rid, x in sorted(as_is.items(), key=lambda kv: kv[1]["at"], reverse=True)],
            "foods": foods() if any(c["kind"] == FOOD_WORD for c in cards) else [], "unused": unused, "cards": cards, "left": max(0, len(wanted) - shown), "total": len(items),
            "bulk": [{"kind": k, "text": _all_text(k, len(good)), "left_out": left_out} for k, (good, left_out) in ready.items() if len(good) > 1]}


def _side(saved: dict, way: str) -> str:
    """The id of the recipe that this way of an easy copy's change writes to."""
    return saved["copyId"] if easy_sync.TARGET[way] == "copy" else saved["recipeId"]


def kept_off(data_dir: Path, kind: str, saved: dict, away: dict[str, str]) -> tuple[str, str]:
    """(why Approve would be refused, by the tag of the "recipe" or of its "copy"), or two times "". ``away``: see ``left_alone``."""
    rid = saved.get("recipeId") or ""
    if not away or not rid:
        return "", ""
    if kind == EASY_SYNC:
        sides = {rid: "recipe", saved["copyId"]: "copy"}
        if side := next((x for x in sides if away.get(x) == ARCHIVED), ""):  # one archived, and neither changes
            return ARCHIVED, sides[side]
        to = [_side(saved, way) for way in easy_sync.ready_ways(saved)]
        return (LEFT_ALONE, sides[to[0]]) if to and all(away.get(x) for x in to) else ("", "")
    if away.get(rid):
        return away[rid], "recipe"
    copy_id = (easy.EasyStore(data_dir).pair(rid) or {}).get("copyId") if kind == EASY else ""
    return (away[copy_id], "copy") if away.get(copy_id) else ("", "")


def can_approve(data_dir: Path, items: list[Item], outdated: set, versions: dict[str, str], away: dict[str, str]) -> tuple[list[Item], str]:
    """(those that can be approved, how many are left out and why). Left out: outdated, or one that is left alone (``kept_off``)."""
    good, why = [], Counter()
    for item in items:
        saved = (saved_item(data_dir, item.id) or {}) if item.kind in ABOUT_ONE else {}  # the others are about no recipe
        if reason := saved and (kept_off(data_dir, item.kind, saved, away)[0] or ("outdated" if (item.id, mark(saved)) in outdated or _edited_since(item, saved, versions) else "")):
            why[reason] += 1
        else:
            good.append(item)
    n = sum(why.values())
    return good, f"{n} more {'is' if n == 1 else 'are'} left out and can't be approved now: {', '.join(f'{why[r]} {r}' for r in (ARCHIVED, LEFT_ALONE, 'outdated') if why[r])}." if n else ""


def left_alone(config: Config, client: MealieClient) -> dict[str, str]:
    """Recipe id -> why Companion leaves it alone. Only to say so on the page: when Mealie does not answer, nothing is said. The button itself is refused anyway."""
    try:
        return {r["id"]: ARCHIVED if has_tag(r, config.archive_tag) else LEFT_ALONE for r in client.iter_recipes() if any(has_tag(r, tag) for tag in config.leave_alone_tags)}
    except HttpError:
        return {}


def _edited_since(item: Item, saved: dict, versions: dict[str, str]) -> bool:
    """Steps can only be approved for the version the AI saw. (Both are Mealie's own times.)"""
    seen, based = versions.get(saved.get("recipeId") or ""), saved.get("basedOnUpdatedAt")
    return bool(item.kind == STEPS and seen and based and seen > based)


def all_at_once(config: Config) -> tuple[str, ...]:
    """The kinds with a button for all of them (APPROVE_ALL)."""
    every = tuple(k for k in KINDS if k not in (EASY, EASY_SYNC, FOOD_WORD))  # these are read one by one
    return {"off": (), "unused-tags": (DELETE_TAG,)}.get(config.approve_all, every)


def _all_text(kind: str, n: int) -> str:
    return f"{'Delete' if kind == DELETE_TAG else 'Approve'} all {how_many(kind, n)}"


def _card(item: Item, saved: dict, link: Callable[[str], str]) -> dict[str, Any]:
    card: dict[str, Any] = {"id": item.id, "kind": item.kind, "name": saved.get("name") or saved.get("slug") or "?",
                            "link": link(saved.get("slug") or "") if item.kind in ABOUT_ONE else "",
                            "model": saved.get("model") or "", "recipe": saved.get("recipeId") or "" if item.kind in ABOUT_ONE else ""}
    if item.kind == STEPS:
        froms = [x.get("from") or [] for x in (saved.get("reply") or {}).get("steps") or []]
        new, linked = saved.get("newSteps") or [], saved.get("linked") or []
        card.update(old=saved.get("oldSteps") or [], links=any(linked), kept=saved.get("kept") or [],
                    new=[{**s, "from": ", ".join(map(str, froms[n])) if n < len(froms) else "",
                          "linked": " · ".join(x["text"] for part in linked[n:n + 1] for x in part)} for n, s in enumerate(new)],
                    warnings=saved.get("warnings") or [], additions=saved.get("additions") or [], unsaid=saved.get("unsaid") or [],
                    words=saved.get("newWords") or [])
        changes = [change_words(change) for change in saved.get("changes") or []]
        if len(changes) > 1:  # a single one: Approve or Reject
            card.update(choices=[{"value": str(n), "name": where, "note": what} for n, (where, what) in enumerate(changes)])
    elif item.kind == NAMES:
        card.update(rows=step_names.rows(saved), dropped=saved.get("dropped") or [], sections=bool(saved.get("sections")))
    elif item.kind == EASY:
        card.update(easy.card(saved))
    elif item.kind == EASY_SYNC:
        card.update(easy_sync.card(saved))
    elif item.kind == TITLES:
        card.update(old=saved.get("name") or "", new=saved.get("newName") or "",
                    moves=slugify(saved.get("newName") or "") != saved.get("slug"))
    elif item.kind == TAGS:
        picks = Picks.from_data(saved)
        card.update(choices=[{"value": n, "name": n, "category": True} for n in picks.categories]
                    + [{"value": n, "name": n, "category": False} for n in picks.tags]
                    + [{"value": a["name"], "name": a["name"], "category": a["kind"] == "category", "new": True}
                       for a in picks.auto],
                    time=picks.times.words() if picks.times else "", dropped=picks.dropped)
    elif item.kind == FOOD_WORD:
        card.update(name=saved["word"], guesses=saved["guesses"], by=saved["by"], recipes=[{"name": r["name"], "link": link(r["slug"])} for r in saved["recipes"].values()],
                    lines=list(dict.fromkeys(x["text"] for r in saved["recipes"].values() for x in r["lines"]))[:3])
    elif item.kind == NEW_TAG:
        card.update(what=saved.get("kind", "tag"),
                    choices=[{"value": rid, "name": name or "?"} for rid, name in (saved.get("wantedBy") or {}).items()])
    else:
        card.update(what=saved.get("kind", "tag"), reason=saved.get("reason") or "")
    return card


# --- the buttons ----------------------------------------------------------------------------------


def _look_up(data_dir: Path, item_id: str, seen: str) -> dict:
    saved = saved_item(data_dir, item_id)
    if saved is None:
        raise CantDo("That one is not waiting any more. Someone else, or a command, was first.")
    if mark(saved) != seen:
        raise CantDo("Nothing was changed: this one is different now from what you saw. Please look at it again.")
    return saved


def refuse_stopped(config: Config) -> None:
    stopped = writes_stopped(config.data_dir)
    if stopped and not config.dry_run:
        raise CantDo(f"Companion has stopped changing recipes: {stopped.get('reason')}. Check that recipe in Mealie, then "
                     "run “companion resume” in the container.", stop=True)


@contextmanager
def _changing(config: Config) -> Iterator[None]:
    """Around everything that changes Mealie: one writer at a time, and none while writing is stopped."""
    refuse_stopped(config)
    try:
        with write_lock(config.data_dir, timeout=LOCK_WAIT):
            yield
    except Busy:
        raise CantDo("Companion is busy with another recipe. Try again in a minute.") from None
    except VerifyError as exc:
        stop_writes(config.data_dir, str(exc), utc_now())
        raise CantDo(f"Something went wrong: {exc}. Companion has stopped changing recipes. Check the recipe in Mealie; "
                     "Undo on the History page puts it back.", stop=True) from None
    except LeftAlone as exc:
        raise CantDo(f"Nothing was changed: {exc}. {exc.way_out}, or press Reject.") from None
    except EditedMeanwhile:
        raise CantDo("Someone edited the recipe in Mealie at the same moment, so nothing was changed.",
                     outdated=True) from None
    except (Outdated, TagsOutdated):
        raise CantDo("Nothing was changed: the recipe was edited in Mealie after the AI made this suggestion.",
                     outdated=True) from None
    except (CleanupRefused, TagsRefused, NameRefused) as exc:
        raise CantDo(f"Nothing was changed: {exc}.") from None
    except TagSettingsError as exc:
        raise CantDo("There is a mistake in tags.yml. Fix it in a text editor first: " + "; ".join(exc.problems),
                     stop=True) from None
    except HttpError as exc:
        if exc.kind == NOT_FOUND:
            raise CantDo("The recipe is not in Mealie any more. Press Reject to take this off the list.") from None
        raise


def approve(config: Config, client: MealieClient, item_id: str, seen: str, chosen: list[str] | None = None) -> dict:
    """Do it, and say what happened: {"text", "lines", "bad"}. ``chosen``: the tags to add, the changes of the
    steps or the step names to make, or for a new name the ids of the recipes that get it; None = all. Raises CantDo or HttpError."""
    kind = item_id.partition(":")[0]
    if kind == FOOD_WORD:
        raise CantDo("Choose one of the answers on the card.")
    config = config.part(PART[kind]) if kind in PART else config
    data_dir, dry = config.data_dir, config.dry_run
    if why := server.confirm(data_dir, client):
        raise CantDo(why, stop=True)
    if kind == EASY_SYNC:
        saved = _look_up(data_dir, item_id, seen)
        if not easy_sync.ready_ways(saved):  # changed by hand: nothing to write
            try:
                easy_sync.approve(client, SnapshotStore(data_dir), easy.EasyStore(data_dir),
                                  easy_sync.SyncStore(data_dir), saved["key"])
            except CleanupRefused as exc:
                raise CantDo(f"{exc}.") from None
            except Busy:
                raise CantDo("Companion is busy. Try again in a minute.") from None
            return {"text": f"Done. Companion goes on from how this is in {saved['name']} and its easy copy now.",
                    "lines": [], "bad": False}
    with _changing(config):
        saved = _look_up(data_dir, item_id, seen)
        name = saved.get("name") or saved.get("slug")
        if kind in (STEPS, NAMES, TITLES, EASY, TAGS):
            recipe = client.get_recipe(saved["recipeId"])
            refuse_left_alone(client, recipe)  # first: putting the tag on also looks like "edited since"
        if kind == STEPS:
            result = apply_steps(client, SnapshotStore(data_dir), SuggestionStore(data_dir), recipe, dry_run=dry,
                                 ai_tag=config.ai_tag, only=chosen)
            if chosen is not None and len(set(chosen)) < len(saved["changes"]):
                return _said(dry, f"{name} has the changes you left on. The rest of its steps stays as it was.",
                             f"{name} would get only the changes you left on, and then has {len(result.body['recipeInstructions'])} steps.")
            return _said(dry, f"{name} has the new steps.",
                         f"{name} would get {len(result.body['recipeInstructions'])} new steps.")
        if kind == NAMES:
            step_names.apply(client, SnapshotStore(data_dir), NameSuggestionStore(data_dir), recipe, dry_run=dry,
                             ai_tag=config.ai_tag, only=chosen)
            return _said(dry, f"{name} has the new step names.", f"{name} would get the new step names.")
        if kind == EASY:
            return _approve_easy(config, client, recipe, "replace" in (chosen or []))
        if kind == EASY_SYNC:
            return _approve_sync(config, client, saved, (chosen or [""])[0])
        if kind == TITLES:
            if (recipe.get("name") or "") != saved["name"]:
                raise CantDo("Nothing was changed: the recipe has another name by now.", outdated=True)
            titles.apply(client, SnapshotStore(data_dir), TitleStore(data_dir), recipe, saved, dry_run=dry)
            return _said(dry, f"{name} is now called {saved['newName']}.",
                         f"{name} would be called {saved['newName']}.")
        if kind == TAGS:
            if chosen is not None and not chosen:
                raise CantDo("Nothing was changed: every tag was switched off. Switch on at least one, or press Reject.")
            settings = load(data_dir)
            _, picks = apply_tags(client, SnapshotStore(data_dir), TagSuggestionStore(data_dir), recipe, dry_run=dry,
                                  ai_tag=config.ai_tag, settings=settings, only=chosen)
            if not dry:
                remember_auto_names(data_dir, settings, picks, recipe, by="web")
            names = ", ".join(picks.categories + picks.tags + [a["name"] for a in picks.auto])
            return _said(dry, f"{name} got: {names}.", f"{name} would get: {names}.")
        if kind == NEW_TAG:
            return _approve_name(config, client, saved, chosen)
        return _delete(config, client, [item_id.partition(":")[2]])


def _approve_easy(config: Config, client: MealieClient, recipe: dict, replace: bool) -> dict:
    try:
        done = easy.apply(client, SnapshotStore(config.data_dir), easy.EasyStore(config.data_dir), recipe,
                          dry_run=config.dry_run, replace=replace, suffix=config.easy_name, tag=config.easy_tag,
                          cookbook=config.easy_cookbook, ai_tag=config.ai_tag)
    except easy.CopyUnfinished as exc:
        raise CantDo(str(exc)) from None
    would = (f"The steps of {done.name} would be replaced, with {done.steps} steps." if done.replaced else
             f"A copy called {done.name} would be made, with {done.steps} steps.")
    said = (f"{done.name} has the new steps." if done.replaced else
            f"{done.name} is in Mealie now.") + " The original is unchanged."
    return _said(config.dry_run, said, would, done.notes)


def _approve_sync(config: Config, client: MealieClient, saved: dict, way: str) -> dict:
    try:
        done = easy_sync.approve(client, SnapshotStore(config.data_dir), easy.EasyStore(config.data_dir),
                                 easy_sync.SyncStore(config.data_dir), saved["key"], way=way,
                                 dry_run=config.dry_run)
    except Outdated:
        raise CantDo("Nothing was changed: the recipe or its copy was edited after this suggestion. Companion makes a "
                     "new one at its next check.") from None
    name = done["targetName"]
    return _said(config.dry_run, f"{name} has the change. You can undo that under History.",
                 f"{name} would get the change.")


def _said(dry: bool, done: str, would: str, lines: list[str] | None = None, bad: bool = False) -> dict:
    return {"text": f"Dry run is on, so nothing was changed. {would}" if dry else done, "lines": lines or [], "bad": bad}


def _approve_name(config: Config, client: MealieClient, saved: dict, chosen: list[str] | None) -> dict:
    mode = load(config.data_dir).write
    if mode == "follow-cleanup":
        mode = "direct" if config.cleanup else "suggest"
    r = approve_name(client, config.data_dir, saved["name"], write_mode=mode, ai_tag=config.ai_tag, by="web",
                     dry_run=config.dry_run, only=None if chosen is None else set(chosen))
    lines = [f"{label}: {', '.join(names)}" for label, names in (
        ("Would be put on" if config.dry_run else "Put on", r.written),
        ("Would be added to the tag suggestion of" if config.dry_run else "Added to the tag suggestion of", r.suggested),
        ("Skipped", [s for s in r.skipped if not s.endswith(": you left it out")]),
        ("Did not work, so it still waits for these", r.failed)) if names]
    where = "category list" if r.kind == "category" else "tag list"
    return _said(config.dry_run, f"{r.name} is on your {where} now.", f"{r.name} would go on your {where}.", lines,
                 bool(r.failed))


def _delete(config: Config, client: MealieClient, ids: Iterable[str]) -> dict:
    settings = load(config.data_dir)
    if config.tag_cleanup in ("off", "recipes"):
        raise CantDo("Nothing was deleted: “Tidy tags” is set so that Companion never deletes tags. You can change it "
                     "under Tags, Options.", stop=True)
    if not settings.cleanup_allowed:
        raise CantDo("Nothing was deleted: first check how the AI sorted your tags, under Tags, Tidy old tags.", stop=True)
    r = approve_deletes(client, config.data_dir, settings, ids, own_tags=config.own_tags,
                        dry_run=config.dry_run, by="web")
    names = ", ".join(r.deleted)
    lines = [f"{label}: {'; '.join(found)}" for label, found in (
        ("Not deleted", r.skipped), ("Did not work, still waiting", r.failed)) if found]
    if not names:
        return {"text": "Nothing was deleted.", "lines": lines, "bad": bool(r.failed)}
    return _said(config.dry_run, f"Deleted from Mealie: {names}.", f"These would be deleted: {names}.", lines,
                 bool(r.failed))


# --- a food that was not found ---------------------------------------------------------------------


YES, ADD, OTHER, TEXT = "word-yes:", "word-add", "word-other", "word-text"  # the answers on the card; after YES the number of the guess


def food_choices(config: Config, client: MealieClient) -> list[str]:
    """Names to pick from: Mealie's foods, and the food list. Without Mealie's when it does not answer."""
    try:
        names = [f["name"] for f in client.list_foods()]
    except HttpError:
        names = []
    names += [food.name for _, foods in FoodListStore(config.data_dir).load().lists for food in foods]
    return sorted({n.casefold(): n for n in reversed(names)}.values(), key=str.casefold)


MANY_RECIPES = 5  # an answer for more of them is work with progress


def is_long(config: Config, item_id: str, do: str) -> int:
    """How many recipes this answer writes, when a page would wait too long for it. 0: it is done at once."""
    saved = saved_item(config.data_dir, item_id) or {"recipes": {}}
    many = len(saved["recipes"])
    return many if many > MANY_RECIPES and do != TEXT and not config.part(PART[FOOD_WORD]).dry_run else 0


def _some(names: list[str], most: int = 5) -> str:
    return ", ".join(names[:most]) + (f" and {len(names) - most} more" if len(names) > most else "")


def answer_word(config: Config, client: MealieClient, item_id: str, seen: str, do: str, name: str = "", alias: bool = False,
                step: Callable[[], None] = lambda: None, stopped: Callable[[], str] = str) -> dict:
    """What a person said about a word. ``step`` and ``stopped``: as in ``food_words.answer``. Raises CantDo or HttpError."""
    config = config.part(PART[FOOD_WORD])
    data_dir, dry, key = config.data_dir, config.dry_run, item_id.partition(":")[2]
    if why := server.confirm(data_dir, client):
        raise CantDo(why, stop=True)
    try:
        if do == TEXT:
            with _nobody_writes(data_dir):
                word = _look_up(data_dir, item_id, seen)["word"]
                food_words.keep_text(data_dir, key, word, dry_run=dry, now=utc_now())
            return _said(dry, f"“{word}” stays text. Companion does not ask about it again. You can change that on the page Food list.", f"“{word}” would stay text, and Companion would not ask again.")
        with _changing(config):
            saved = _look_up(data_dir, item_id, seen)
            word = saved["word"]
            if do == ADD:
                name = word
            elif do == OTHER:
                if not (name := " ".join(name.split())):
                    raise CantDo("Nothing was changed: type the proper name first, or pick one from the list.")
            else:
                n = do.removeprefix(YES)
                if not n.isdecimal() or int(n) >= len(saved["guesses"]):
                    raise CantDo("Choose one of the answers on the card.")
                name = saved["guesses"][int(n)]
            done = food_words.answer(config, client, key, saved, name, alias=alias and do == OTHER, step=step, stopped=stopped)
    except food_words.NoAnswer as exc:
        raise CantDo(f"{exc}.") from None
    except Busy:
        raise CantDo("Companion is busy. Try again in a minute.") from None
    same = done.word.casefold() == done.to.casefold()
    lines = [f"Done in: {_some(done.written)}."] if done.written and not dry else []
    if done.changed:
        lines.append(f"Not changed, because someone changed that line in Mealie: {_some(done.changed)}.")
    lines += [f"Still waiting: {x}." for x in done.later] + ([done.alias] if done.alias else [])
    made = f" {done.to} is a new food in Mealie." if done.new else ""
    if done.stopped:
        lines.insert(0, f"{done.stopped} {'The last recipe still waits' if done.left == 1 else f'The other {done.left} recipes still wait'}.")
    if not dry and not done.learned:
        return _said(dry, f"No recipe was changed, so Companion did not learn what “{done.word}” is.{made}", "", lines, True)
    would = (f"{done.to} would be made as a new food in Mealie. " if done.new else "") + f"This line would get the food {done.to} in: {_some(done.written)}."
    return _said(dry, (f"{done.to} is right." if same else f"“{done.word}” is {done.to} from now on.") + made, would, lines, bool(done.later or done.stopped))


@contextmanager
def _nobody_writes(data_dir: Path) -> Iterator[None]:
    """Around a no: an approval that is being written now is finished first, so that "nothing is changed" is true."""
    try:
        with write_lock(data_dir, timeout=LOCK_WAIT):
            yield
    except Busy:
        raise CantDo("Companion is busy with a recipe. Try again in a minute.") from None


def reject(config: Config, item_id: str, seen: str) -> dict:
    """Off the list; changes nothing in Mealie and works while Mealie is down."""
    with _nobody_writes(config.data_dir):
        return _reject(config, item_id, seen)


def _reject(config: Config, item_id: str, seen: str) -> dict:
    kind, _, key = item_id.partition(":")
    if kind == FOOD_WORD:
        raise CantDo("Choose one of the answers on the card.")
    saved, data_dir = _look_up(config.data_dir, item_id, seen), config.data_dir
    name = saved.get("name") or saved.get("slug")
    try:
        if kind == STEPS:
            reject_steps(SuggestionStore(data_dir), {"id": key, "name": name})
            text = f"Rejected. {name} keeps its steps, and the AI is not asked again until the recipe changes."
        elif kind == NAMES:
            step_names.reject(NameSuggestionStore(data_dir), {"id": key, "name": name})
            text = f"Rejected. {name} keeps its step names, and the AI is not asked again until the steps change."
        elif kind == EASY_SYNC:
            text = easy_sync.left_text(easy_sync.leave(easy.EasyStore(data_dir), easy_sync.SyncStore(data_dir), key))
        elif kind == EASY:
            store = easy.EasyStore(data_dir)
            easy.reject(store, {"id": key, "name": name})
            began = store.making().get(key)
            text = (f"Rejected. No copy of {name} is made." if not began else
                    f"Rejected. An earlier try to make the copy did not finish: if Mealie has a recipe called "
                    f"{began['name']}, delete it there.")
        elif kind == TITLES:
            titles.reject(TitleStore(data_dir), {"id": key, "name": name})
            text = f"Rejected. {name} keeps its name, and Companion does not ask again until the name changes."
        elif kind == TAGS:
            reject_tags(TagSuggestionStore(data_dir), {"id": key, "name": name})
            text = f"Rejected. {name} keeps its tags, and the AI is not asked again for this recipe."
        elif kind == NEW_TAG:
            reject_name(data_dir, name, by="web")
            text = f"Rejected. {name} is on your never list in tags.yml, so the AI won't use or ask for it again."
        else:
            reject_deletes(data_dir, [{"id": key, **saved}], by="web")
            text = f"Kept. {name} stays in Mealie, and Companion won't ask to delete it again."
    except (CleanupRefused, TagsRefused, NameRefused) as exc:
        raise CantDo(f"{exc}.") from None
    except TagSettingsError as exc:
        raise CantDo("There is a mistake in tags.yml. Fix it in a text editor first: " + "; ".join(exc.problems)) from None
    except Busy:
        raise CantDo("Companion is busy. Try again in a minute.") from None
    return {"text": text, "lines": [], "bad": False}


def leave_as_is(config: Config, client: MealieClient, item_id: str, seen: str) -> dict:
    """Put away everything that waits for this recipe, and ask nothing more until it changes. Writes nothing to Mealie,
    but asks it how the recipe is now."""
    with _nobody_writes(config.data_dir):
        return _leave_as_is(config, client, item_id, seen)


def _leave_as_is(config: Config, client: MealieClient, item_id: str, seen: str) -> dict:
    if item_id.partition(":")[0] not in ABOUT_ONE:
        raise CantDo("That one is not about one recipe.")
    saved, data_dir = _look_up(config.data_dir, item_id, seen), config.data_dir
    if why := server.confirm(data_dir, client):
        raise CantDo(why, stop=True)
    try:
        recipe = client.get_recipe(saved["recipeId"])
    except HttpError as exc:
        if exc.kind == NOT_FOUND:
            raise CantDo("The recipe is not in Mealie any more. Press Reject to take this off the list.") from None
        raise
    store = AsIsStore(data_dir)
    try:
        store.leave(recipe, utc_now())
        store.put_away(recipe["id"])
    except Busy:
        raise CantDo("Companion is busy. Try again in a minute.") from None
    began = easy.EasyStore(data_dir).making().get(recipe["id"])
    return {"text": f"{recipe['name']} stays as it is. Companion asks nothing more about it until someone changes the "
                    "recipe in Mealie. You find it at the bottom of this page.",
            "lines": [f"An earlier try to make its easy copy did not finish: if Mealie has a recipe called {began['name']}, "
                      "delete it there."] if began else [], "bad": False}


def ask_again(config: Config, recipe_id: str) -> dict:
    """Take "Leave as is" back."""
    try:
        name = AsIsStore(config.data_dir).ask_again(recipe_id)
    except Busy:
        raise CantDo("Companion is busy. Try again in a minute.") from None
    if name is None:
        raise CantDo("That recipe is not left as it is any more.")
    return {"text": f"Companion looks at {name} again at its next check. New ideas for it show up here, and if a new one "
                    "can't be used, this page says why.", "lines": [],
            "bad": False}


def store_of(data_dir: Path, kind: str) -> Any:
    return {STEPS: SuggestionStore, NAMES: NameSuggestionStore, EASY: easy.EasyStore, TAGS: TagSuggestionStore}[kind](data_dir)


def ask_ai(config: Config, ai: AiClient, kind: str, store: Any, recipe: dict) -> None:
    """Ask for one kind of suggestion about this recipe and save it, in place of one that waits. Raises what the four features raise."""
    if kind == STEPS:
        suggest(ai, store, recipe, level=config.cleanup_level, links=config.cleanup_links, keep_clear=config.cleanup_keep_clear)
    elif kind == EASY:
        easy.suggest(ai, store, recipe, style=config.easy_style, notes=config.easy_notes)
    elif kind == NAMES:
        on = config.step_names != "off"
        step_names.suggest(ai, store, recipe, mode=config.step_names if on else "missing",
                           sections=on and config.step_sections)
    else:
        settings, queue = load(config.data_dir), TagQueue(config.data_dir)
        picks, model = make_picks(ai, recipe, settings, own_tags=config.own_tags,
                                  auto_left=queue.auto_left(settings.new_names_per_day))
        easy_notes.remember(config.data_dir, recipe, picks.times)
        queue_new_names(queue, recipe, picks)
        save_suggestion(store, recipe, picks, model)


def suggest_again(config: Config, ai: AiClient, client: MealieClient, item_id: str) -> dict:
    """Ask the AI about the recipe as it is now; a new suggestion replaces the old one. The old one
    stays if that fails (CantDo, and what the AI and Mealie clients raise)."""
    kind, _, key = item_id.partition(":")
    data_dir = config.data_dir
    if kind == EASY_SYNC:
        return _sync_again(config, ai, client, key)
    store = store_of(data_dir, kind)
    if why := server.confirm(data_dir, client):
        raise CantDo(why, stop=True)
    try:
        recipe = client.get_recipe(key)
    except HttpError as exc:
        if exc.kind == NOT_FOUND:
            raise CantDo("The recipe is not in Mealie any more. Press Reject to take this off the list.") from None
        raise
    try:
        refuse_left_alone(client, recipe)
    except LeftAlone as exc:
        raise CantDo(f"The AI was not asked: {exc}. {exc.way_out}, or press Reject.") from None
    try:
        ask_ai(config, ai, kind, store, recipe)
    except SuggestionRejected:
        raise CantDo("The AI's new suggestion failed Companion's checks, so it was thrown away. The old one is still "
                     "here.") from None
    except easy.NotEnglish:
        store.remove(key)
        return {"text": f"{recipe['name']} is not in English, so it is off the list. {easy.ONLY_ENGLISH}.",
                "lines": [], "bad": False}
    except (NoChange, NothingToAdd, CleanupRefused):
        store.remove(key)
        return {"text": f"The AI has nothing to suggest for {recipe['name']} any more, so it is off the list.",
                "lines": [], "bad": False}
    return {"text": f"There is a new suggestion for {recipe['name']}.", "lines": [], "bad": False}


def _sync_again(config: Config, ai: AiClient, client: MealieClient, key: str) -> dict:
    store, queue = easy.EasyStore(config.data_dir), easy_sync.SyncStore(config.data_dir)
    shown, key = key, key.partition(".")[0]
    pair = store.pair(key)
    try:
        recipes = [client.get_recipe(key), client.get_recipe((pair or {}).get("copyId") or key)]
    except HttpError as exc:
        if exc.kind == NOT_FOUND:
            button = "Keep these lines" if (queue.get(shown) or {}).get("keys") == [easy_sync.OWN_LINES] else "Leave them different"
            raise CantDo(f"One of the two is not in Mealie any more. Press “{button}” to take this off the list.") from None
        raise
    name = recipes[0]["name"]
    if pair:
        easy_sync.look(store, queue, *recipes, ai=ai, style=config.easy_style, again=True, tell=False)
    item = queue.get(shown)
    if item:  # the person who pressed it sees it
        queue.change(item["key"], told=item["sign"])
    return {"text": f"There is a new suggestion for {name}." if item else
            f"{name} and its easy copy say the same here now, so this is off the list.", "lines": [], "bad": False}


def _not_done(n: int) -> str:
    return f"Stopped: {'the last one was' if n == 1 else f'the other {n} were'} not done and still wait{'s' if n == 1 else ''}."


def approve_all(config: Config, client: MealieClient, items: list[tuple[str, str]], step: Callable[[], None],
                trouble: Callable[[HttpError], str], stopped: Callable[[], bool] = lambda: False, outdated: set | None = None) -> dict:
    """Approve these (id, mark) one by one; what goes wrong is listed and still waits. ``stopped``: asked before each one.
    ``outdated``: gets those that turn out to be."""
    config = config.part(PART[items[0][0].partition(":")[0]])
    if items[0][0].startswith(DELETE_TAG):  # one look at Mealie for all of them
        with _changing(config):
            for item_id, seen in items:
                _look_up(config.data_dir, item_id, seen)
            left: list[str] = []

            def until_stopped() -> Iterator[str]:
                for n, (item_id, _) in enumerate(items):
                    if stopped():
                        left.append(_not_done(len(items) - n))
                        return
                    yield item_id.partition(":")[2]
                    step()

            said = _delete(config, client, until_stopped())
            return {**said, "lines": left + said["lines"]}
    good, lines, bad = 0, [], False
    for n, (item_id, seen) in enumerate(items):
        if stopped():
            lines.insert(0, _not_done(len(items) - n))
            break
        saved = saved_item(config.data_dir, item_id) or {}
        name = saved.get("name") or saved.get("slug") or "?"
        try:
            r = approve(config, client, item_id, seen)
            good, bad = good + 1, bad or r["bad"]
            lines += [f"{name}: {line}" for line in r["lines"]]
        except CantDo as exc:
            bad = True
            lines.append(f"{name}: {exc}")
            if exc.outdated and outdated is not None:
                outdated.add((item_id, seen))
            if exc.stop:
                break
        except HttpError as exc:
            bad = True
            lines.append(f"{name}: {trouble(exc)}")
            break
        step()
    kind = items[0][0].partition(":")[0]
    return _said(config.dry_run, f"Approved {good} of {how_many(kind, len(items))}.",
                 f"{good} of {how_many(kind, len(items))} would be approved.", lines, bad)
