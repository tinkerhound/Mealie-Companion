"""The Older recipes page: recipes from before Companion's start, 10 at a time, only when a person asks.

What is done to them is what the service does to a new recipe by the present settings: read the ingredients and add the
other measurements, on the same write path. In a dry run nothing is written: they go on the Dry run list, marked as
older, so the service neither throws them away nor counts them as its own. The service itself never touches them.

``<data>/older-recipes.json`` only saves reading the same recipes again (Mealie's list does not say which are done):

    {"work": the settings it was for, "done": {id: updatedAt}, "later": {id: updatedAt}, "left": number}

``later`` did not work the last time: those are tried after all others.
"""

from __future__ import annotations

import hashlib
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Iterator

from .. import ai_foods, easy, measure_feature, server
from ..as_is import AsIsStore
from ..catalog import Catalog
from ..cleanup_feature import SuggestionStore
from ..commands import settings_for
from ..config import Config
from ..history import when
from ..httpclient import AUTH, NETWORK, NOT_FOUND, TIMEOUT, HttpError
from ..lines import select_lines
from ..log import get_logger
from ..mealie import MealieClient
from ..measure_feature import MeasureSettings, name_of, steps_wait
from ..parse_feature import DONE, NOTHING_TO_DO, ParseOutcome, SaveFailed, is_locked_for, is_marked, process_recipe
from ..preview import MAX_RECIPES, PreviewStore, after_real, entry_of, measures_of, no_percents_of
from ..state import State
from ..store import SnapshotStore, read_checked, write_json
from ..writer import EditedMeanwhile, LeftAlone, VerifyError, left_alone_by, not_chosen
from .jobs import Job
from .preview_page import problem_first, recipes as count_of
from .waiting_page import CantDo, _changing

log = get_logger("web")
JOB = "older"
BATCH = 10
SHOWN_LINES = 25
FILE = "older-recipes.json"
ONLY_LATER = "its {} wait until you have said yes or no to its new steps, on the Waiting page"


def work_mark(config: Config) -> str:
    """With other settings a recipe that was fine can have something to do."""
    config = config.part("ingredients")
    return _hash([settings_for(config, dry_run=False), MeasureSettings.of(config), *(["AI_FOODS"] if config.ai_foods and config.ai_on else [])])


def settings_mark(config: Config) -> str:
    """Everything that decides what happens to a recipe here."""
    config = config.part("ingredients")
    return _hash([work_mark(config), config.dry_run, config.backfill, config.mealie_url, config.leave_alone_tags, _only(config)])


def _only(config: Config) -> str:
    return f"{config.only_tag}|{config.only_users}" if config.only_users else config.only_tag


def _hash(what: Any) -> str:
    return hashlib.sha256(repr(what).encode()).hexdigest()[:24]


class Book:
    def __init__(self, config: Config):
        self.path, self.work, self.only = Path(config.data_dir) / FILE, work_mark(config), _only(config)
        data = read_checked(self.path) or {}
        same = data.get("work") == self.work
        self.done, self.later = ({**data[k]} if same and isinstance(data.get(k), dict) else {} for k in ("done", "later"))
        self.left = data.get("left") if same and isinstance(data.get("left"), int) and (data.get("only") or "") == self.only else None

    def save(self) -> None:
        write_json(self.path, {"work": self.work, "done": self.done, "later": self.later, "left": self.left, **({"only": self.only} if self.only else {})})


def _outside(config: Config, recipe: dict) -> str:
    """ONLY_TAG, ONLY_USERS: which older recipes are done is Companion's choice, so only the chosen ones."""
    return not_chosen(recipe, config)


def why_not(config: Config) -> str:
    """"" if there can be older recipes that the service leaves alone."""
    state = State.load(config.data_dir)
    if not state.usable or not state.has_cutoff:
        return "Companion does not know yet which recipes are older. Its first check has to work first; Home says more."
    if config.backfill:
        return "“Include older recipes” is on, so Companion does the older ones by itself, a few at each check."
    if state.cutoff is None:
        return "Companion counts every recipe as new, so it does them all by itself."
    return ""


def _on_list(previews: PreviewStore) -> list[dict]:
    try:
        return previews.all()
    except ValueError:  # damaged: the next one that is saved starts it again
        return []


def wanted(config: Config, client: MealieClient, book: Book) -> list[dict]:
    """Summaries, oldest first. Older = what the service does not get from Mealie when it asks for the new ones."""
    everything = list(client.iter_recipes())
    skip = {r["id"] for r in client.iter_recipes(created_after=State.load(config.data_dir).cutoff)}
    skip |= easy.EasyStore(config.data_dir).copy_ids() | set(AsIsStore(config.data_dir).all())
    listed: dict[str, str] = {}
    if config.dry_run:
        previews = PreviewStore(config.data_dir)
        previews.keep({r["id"]: r["updatedAt"] for r in everything}, older=True)
        # (the others are from when the service still did them: it takes those off itself)
        listed = {e["recipeId"]: e["updatedAt"] for e in _on_list(previews) if e.get("older")}
    left = [r for r in everything if r["id"] not in skip and not left_alone_by(r, config.leave_alone_tags) and not _outside(config, r)
            and r["updatedAt"] not in (book.done.get(r["id"]), listed.get(r["id"]))]
    return sorted(left, key=lambda r: book.later.get(r["id"]) == r["updatedAt"])


def count(config: Config, client: MealieClient) -> int:
    book = Book(config)
    book.left = len(wanted(config, client, book))
    book.save()
    return book.left


def left_before(config: Config) -> int | None:
    """What the last count said; None if nobody counted. Mealie is not asked."""
    return Book(config).left


def _next(config: Config, client: MealieClient, job: Job, book: Book, todo: list[dict], units: dict, now: datetime, lines: list[str]) -> Iterator[dict]:
    """The next recipes that have something to do, as read from Mealie. Writes down the others in ``book``."""
    measure, suggestions, copies = MeasureSettings.of(config), SuggestionStore(config.data_dir), easy.EasyStore(config.data_dir)
    user = client.current_user()
    for summary in todo:
        rid, upd, name = summary["id"], summary["updatedAt"], summary.get("name") or summary["slug"]
        if job.about.get("stop"):
            return
        saved = when(upd)
        if saved and abs((now - saved).total_seconds()) < config.settle_seconds:
            lines.append(f"{name}: someone edited it a moment ago, so not yet.")
            continue
        try:
            recipe = client.get_recipe(rid)
        except HttpError as exc:
            if exc.kind in (NETWORK, TIMEOUT, AUTH):
                raise
            if exc.kind != NOT_FOUND:
                book.later[rid] = upd
                lines.append(f"{name}: Mealie could not give this recipe.")
            continue
        if recipe["updatedAt"] != upd or left_alone_by(recipe, config.leave_alone_tags) or _outside(config, recipe):
            continue
        measures = measures_of(recipe, ParseOutcome(name, NOTHING_TO_DO), measure, units)
        reads = not is_marked(recipe) and bool(select_lines(recipe["recipeIngredient"])[0])
        if copies.is_copy(recipe) or not reads and not measures:
            book.done[rid] = upd
        elif is_locked_for(client_user=user, recipe=recipe):
            book.later[rid] = upd
            lines.append(f"{name}: locked by its owner, so Companion may not edit it.")
        elif not reads and steps_wait(suggestions, rid, measure):
            book.later[rid] = upd
            lines.append(f"{name}: {ONLY_LATER.format(name_of(measures))}.")
        else:
            yield recipe


def _start(config: Config, client: MealieClient) -> None:
    if why := server.confirm(config.data_dir, client) or why_not(config):
        raise CantDo(why)


def _finish(config: Config, client: MealieClient, job: Job, book: Book, text: str, lines: list[str], **more: Any) -> dict:
    book.left = len(wanted(config, client, book))
    if len(lines) > SHOWN_LINES:
        lines = [*lines[:SHOWN_LINES], f"And {len(lines) - SHOWN_LINES} more."]
    if job.about.get("stop"):
        text += " Stopped, as you asked."
    return {"text": text, "lines": lines, "bad": False, "left": book.left, **more}


def look(config: Config, client: MealieClient, job: Job, same: Callable[[], bool], now: Callable[[], datetime]) -> dict:
    """The job for the next 10. In a dry run: put on the Dry run list what would change. Otherwise only find them, for
    the question; ``change`` does them. Nothing here changes Mealie."""
    _start(config, client)
    book, lines, found = Book(config), [], []
    previews, fresh = PreviewStore(config.data_dir), server.fresh_mark(config.data_dir)
    try:
        todo = wanted(config, client, book)
        job.total = min(BATCH, len(todo))
        if config.dry_run and job.total:
            job.total = min(job.total, MAX_RECIPES - len(_on_list(previews)))
            if job.total <= 0:
                raise CantDo(f"The Dry run list is full ({count_of(MAX_RECIPES)}). Do some of them for real first, or turn the dry run off.")
        catalog = Catalog(client.list_foods(), client.list_units())
        for recipe in _next(config, client, job, book, todo, catalog.units, now(), lines):
            if config.dry_run:
                try:
                    chosen = ai_foods.choose(config, client, recipe, catalog, now())
                    outcome = process_recipe(client, SnapshotStore(config.data_dir), recipe, catalog, settings_for(config, dry_run=True), chosen=chosen, now=now)
                except HttpError as exc:
                    if exc.kind in (NETWORK, TIMEOUT, AUTH):
                        raise
                    book.later[recipe["id"]] = recipe["updatedAt"]
                    lines.append(f"{recipe['name']}: Mealie could not read its ingredients.")
                    job.done += 1
                    if job.done >= job.total:
                        break
                    continue
                if not same() or server.fresh_mark(config.data_dir) != fresh:
                    raise CantDo("Stopped: the settings were changed in the meantime. What was found before that is on the Dry run list.")
                previews.save({**entry_of(recipe, outcome, now(), measures_of(recipe, outcome, MeasureSettings.of(config), catalog.units), no_percents_of(recipe, outcome, MeasureSettings.of(config))), "older": True})
            found.append({"id": recipe["id"], "name": recipe["name"], "updatedAt": recipe["updatedAt"]})
            job.done += 1
            if job.done >= job.total:
                break
        if config.dry_run:
            return _finish(config, client, job, book, f"{count_of(len(found))} added to the Dry run list. Nothing is changed in Mealie." if found else
                           "Nothing was added to the Dry run list.", lines, listed=len(found))
        settings = settings_mark(config)
        ask = {"items": found, "settings": settings, "seen": _hash([found, settings])} if found and not job.about.get("stop") else None
        return _finish(config, client, job, book, "" if ask else "Nothing was changed." if found or job.about.get("stop") else "Companion found no older recipe with something to do.",
                       lines, ask=ask)
    finally:
        if server.fresh_mark(config.data_dir) == fresh:
            book.save()


def question(job: Job | None, config: Config) -> dict | None:
    """The question that is open now. With other settings it is not the same one any more."""
    ask = (job.result or {}).get("ask") if job and not job.running else None
    return ask if ask and ask["settings"] == settings_mark(config) else None


def change(config: Config, client: MealieClient, job: Job, items: list[dict], same: Callable[[], bool], trouble: Callable[[HttpError], str],
           now: Callable[[], datetime]) -> dict:
    """The job that really changes the recipes someone said yes to. Stops at the first one that went wrong."""
    _start(config, client)
    book, fresh = Book(config), server.fresh_mark(config.data_dir)
    catalog, user = Catalog(client.list_foods(), client.list_units()), client.current_user()
    changed: dict[str, str] = {}  # id -> name
    look_at, lines, ended, bad = [], [], "", False
    job.total = len(items)
    for item in items:
        if job.about.get("stop"):
            break
        said: list[str] = []
        try:
            if not same():
                raise CantDo("the settings were changed in the meantime", stop=True)
            if why := problem_first(config):
                raise CantDo(why, stop=True)
            chosen = _foods_by_ai(config, client, item, catalog, user, now)  # before the lock: it can take long
            if not same():
                raise CantDo("the settings were changed in the meantime", stop=True)
            with _changing(config):
                if server.question(config.data_dir) or server.fresh_mark(config.data_dir) != fresh:
                    raise CantDo("Companion was connected to another Mealie in the meantime", stop=True)
                _one(config, client, item, catalog, user, book, changed, look_at, said, trouble, now, chosen)
        except CantDo as exc:
            if exc.stop:
                ended, bad = f" It stopped at {item['name']}: {exc}{'' if str(exc).endswith(('.', '?')) else '.'}", True
                if item["id"] in changed:  # one part was done before it went wrong
                    said.append(f"its ingredients are done, but adding the {item.get('adds') or name_of(())} did not work.")
                break
            book.later[item["id"]] = item["updatedAt"]
            said.append(str(exc))
        finally:
            lines += [f"{item['name']}: {text}" for text in said]
        job.done += 1
    if changed:
        lines[:0] = [f"Changed: {', '.join(changed.values())}.", "Look at them in Mealie. If one isn't right: History, Undo.",
                     *([f"With the tag “{config.review_tag}”, to check: {', '.join(look_at)}."] if look_at else [])]
    text = f"{count_of(len(changed))} {'is' if len(changed) == 1 else 'are'} changed in Mealie now.{ended}"
    if server.fresh_mark(config.data_dir) != fresh:
        return {"text": text, "lines": lines, "bad": bad, "left": None}
    try:
        return {**_finish(config, client, job, book, text, lines), "bad": bad}
    except HttpError:  # what was done has to be said all the same
        book.left = None
        return {"text": text, "lines": lines, "bad": bad, "left": None}
    finally:
        book.save()


def _foods_by_ai(config: Config, client: MealieClient, item: dict, catalog: Catalog, user: dict, now: Callable[[], datetime]) -> list[dict]:
    """AI_FOODS, for a recipe that ``_one`` will not refuse. ``_one`` looks at it again and says what is wrong."""
    if not config.ai_foods:
        return []
    try:
        recipe = client.get_recipe(item["id"])
    except HttpError:
        return []
    if recipe["updatedAt"] != item["updatedAt"] or _outside(config, recipe) or AsIsStore(config.data_dir).holds(recipe) or is_locked_for(user, recipe):
        return []
    return ai_foods.choose(config, client, recipe, catalog, now())


def _one(config: Config, client: MealieClient, item: dict, catalog: Catalog, user: dict, book: Book, changed: dict[str, str],
         look_at: list[str], said: list[str], trouble: Callable[[HttpError], str], now: Callable[[], datetime],
         chosen: list[dict] | None = None) -> None:
    """One recipe, as the service does a new one. The caller holds the write lock. What was written goes in ``changed`` at once,
    so that it is said whatever happens after that; ``said``: what to say about this one."""
    rid, measure = item["id"], MeasureSettings.of(config)
    store, suggestions = SnapshotStore(config.data_dir), SuggestionStore(config.data_dir)
    written = None
    try:
        recipe = client.get_recipe(rid)
        if recipe["updatedAt"] != item["updatedAt"]:
            return said.append("not changed, because someone edited it in the meantime.")
        if why := _outside(config, recipe):
            return said.append(f"not changed, because {why}.")
        if AsIsStore(config.data_dir).holds(recipe):
            return said.append("not changed, because someone chose “Leave as is” for it.")
        if is_locked_for(client_user=user, recipe=recipe):
            book.later[rid] = recipe["updatedAt"]
            return said.append("not changed, because its owner locked it.")
        outcome = process_recipe(client, store, recipe, catalog, settings_for(config, dry_run=False), chosen=chosen, now=now)
        if outcome.outcome == DONE:
            written = outcome.write.recipe
            changed[rid] = item["name"]
        after_real(config.data_dir, recipe, outcome)
        if outcome.review and config.review_tag:
            look_at.append(item["name"])
        if outcome.created_foods:
            said.append(f"new foods in Mealie: {', '.join(outcome.created_foods)}.")
        if outcome.failed_foods:
            said.append(f"Mealie did not take these new foods, so they stay in the note: {', '.join(outcome.failed_foods)}.")
        if measures := measures_of(recipe, outcome, measure, catalog.units):
            item["adds"] = name_of(measures)
            if steps_wait(suggestions, rid, measure):
                book.later[rid] = (written or recipe)["updatedAt"]
                return said.append(f"{ONLY_LATER.format(item['adds'])}. After that, do the older recipes again.")
            _, result = measure_feature.write(client, store, suggestions, written or recipe, measure, now=now)
            if result:
                written = result.recipe
                changed[rid] = item["name"]
        book.done[rid] = (written or recipe)["updatedAt"]
        return
    except (EditedMeanwhile, LeftAlone, HttpError) as exc:
        if isinstance(exc, HttpError) and exc.kind in (NETWORK, TIMEOUT, AUTH):
            raise CantDo(trouble(exc), stop=True) from None
        why = ("it has a tag that tells Companion to leave it alone" if isinstance(exc, LeftAlone) else
               "someone edited it at the same moment" if isinstance(exc, EditedMeanwhile) else
               "it is not in Mealie any more" if exc.kind == NOT_FOUND else "Mealie did not take the change")
        if isinstance(exc, SaveFailed):
            why += f". New foods made for it stay in Mealie: {', '.join(exc.foods)}"
    except VerifyError:
        raise
    except Exception:  # a bug or an unexpected recipe: the others still go on, as in the service
        log.exception("Doing the older recipe %r failed", item["name"])
        why = "something went wrong, the log of the container says more"
    book.later[rid] = (written or item)["updatedAt"]
    not_done = f"the {item.get('adds') or name_of(())} were not added" if written else "not changed"
    said.append(f"{not_done}, because {why}.")
