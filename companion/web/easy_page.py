"""The Easy to follow page: find a recipe and ask for an easy version, or go through older recipes in batches.

The versions then wait on the Waiting page like every other suggestion. Nothing here changes Mealie.
"""

from __future__ import annotations

from typing import Any

from .. import easy, easy_sync, server
from ..ai import AiBadReply, AiClient
from ..as_is import AsIsStore
from ..cleanup_feature import CleanupRefused, SuggestionRejected
from ..config import Config
from ..httpclient import AUTH, NETWORK, NOT_FOUND, TIMEOUT, HttpError
from ..mealie import MealieClient
from ..tagsettings import name_key
from ..writer import left_alone_by, not_chosen
from .jobs import Job

JOB = "easy"  # one recipe, or one batch of older ones
BATCH = 10
FIND_MAX = 100
FOUND = 20  # how many search results are shown


def _result(text: str, lines: list[str] | None = None, bad: bool = False) -> dict:
    return {"text": text, "lines": lines or [], "bad": bad}


def _count(n: int) -> str:
    return f"{n} {'version waits' if n == 1 else 'versions wait'} for your OK."


def outcome(job: Job | None, store: easy.EasyStore) -> dict | None:
    """What the last job has to say now: a version that was approved or refused since does not wait any more."""
    result = job.result if job and not job.running else None
    if not result or not result.get("waits"):
        return result
    waiting = {s["recipeId"] for s in store.waiting()}
    left = [rid for rid in result["waits"] if rid in waiting]
    if len(left) == len(result["waits"]):
        return result
    if left:
        return {**result, "waits": left, "text": _count(len(left))}
    return {**result, "waits": [], "text": "These recipes got no easy version."} if result["lines"] else None


def found(config: Config, client: MealieClient, store: easy.EasyStore, text: str) -> list[dict]:
    """Recipes whose name matches, each with what there is already."""
    waiting = {s["recipeId"] for s in store.waiting()}
    pairs, copies = store.pairs(), store.copy_ids()
    out = []
    for r in client.search_recipes(text, FOUND):
        note = ("This is an easy copy." if r["id"] in copies else
                "A version waits for your OK." if r["id"] in waiting else
                "Has a copy. A new version can replace its steps." if r["id"] in pairs else "")
        out.append({"id": r["id"], "name": r.get("name") or r["slug"], "note": note,
                    "may": r["id"] not in copies and r["id"] not in waiting})
    return out


def older(config: Config, client: MealieClient, store: easy.EasyStore) -> list[dict]:
    """Recipes without an easy version that were not turned down or left as they are, oldest first (summaries)."""
    done = ({s["recipeId"] for s in store.waiting()} | set(store.pairs()) | store.copy_ids() | store.turned_down()
            | set(AsIsStore(config.data_dir).all()))
    tag = name_key(config.easy_tag)  # a copy made by hand from a copy has the tag too
    return [r for r in client.iter_recipes()
            if r["id"] not in done and not left_alone_by(r, config.leave_alone_tags)
            and not not_chosen(r, config)
            and not any(name_key(t.get("name") or "") == tag for t in r.get("tags") or [])]


def one(config: Config, ai: AiClient, client: MealieClient, recipe_id: str) -> dict:
    """The job for one recipe."""
    if why := server.confirm(config.data_dir, client):
        return _result(why, bad=True)
    store = easy.EasyStore(config.data_dir)
    try:
        recipe = client.get_recipe(recipe_id)
    except HttpError as exc:
        if exc.kind == NOT_FOUND:
            return _result("The recipe is not in Mealie any more.", bad=True)
        raise
    if left_alone_by(recipe, config.leave_alone_tags):
        return _result(f"The AI was not asked: {recipe['name']} has the tag that says to leave it alone.", bad=True)
    return make(config, ai, store, recipe)


def make(config: Config, ai: AiClient, store: easy.EasyStore, recipe: dict) -> dict:
    """Ask for an easy version of this recipe, and say what came of it."""
    try:
        easy.suggest(ai, store, recipe, style=config.easy_style, notes=config.easy_notes)
    except SuggestionRejected:
        return _result(f"The AI's version of {recipe['name']} did not pass Companion's checks, so it was thrown away. "
                       "You can try again.", bad=True)
    except easy.NotEnglish:
        return _result(f"{recipe['name']} is not in English. {easy.ONLY_ENGLISH}.", bad=True)
    except CleanupRefused as exc:
        return _result(f"Nothing to do: {exc}.", bad=True)
    return {**_result(f"A version of {recipe['name']} waits for your OK."), "waits": [recipe["id"]]}


def batch(config: Config, ai: AiClient, client: MealieClient, job: Job) -> dict:
    """The job for the next older recipes. Stops between two recipes when ``job.about["stop"]`` is set.
    After a pause of the AI it is called again, and goes on with the recipes it did not do yet."""
    if why := server.confirm(config.data_dir, client):
        return _result(why, bad=True)
    store = easy.EasyStore(config.data_dir)
    tried, good, lines = (job.kept.setdefault(k, new) for k, new in (("tried", set()), ("good", []), ("lines", [])))
    wanted = [r for r in older(config, client, store) if r["id"] not in tried]
    job.total = min(BATCH, job.done + len(wanted))
    for summary in wanted:
        if job.done >= job.total or job.about.get("stop"):
            break
        try:
            recipe = client.get_recipe(summary["id"])
        except HttpError as exc:
            if exc.kind == NOT_FOUND:
                continue
            if exc.kind in (NETWORK, TIMEOUT, AUTH):
                raise
            lines.append(f"{summary.get('name') or summary['slug']}: Mealie could not give this recipe.")
            job.done += 1
            tried.add(summary["id"])
            continue
        if store.is_copy(recipe) or not any((s.get("text") or "").strip() for s in recipe["recipeInstructions"]):
            continue
        try:
            easy.suggest(ai, store, recipe, style=config.easy_style, notes=config.easy_notes)
            good.append(recipe["id"])
        except easy.NotEnglish:  # not one of the ten, and not asked about again
            continue
        except (SuggestionRejected, AiBadReply):
            lines.append(f"{recipe['name']}: the AI's version did not pass the checks.")
        except CleanupRefused as exc:
            lines.append(f"{exc}.")
        tried.add(recipe["id"])
        job.done += 1
    stopped = " Stopped, as you asked." if job.about.get("stop") else ""
    return {**_result(f"{_count(len(good))}{stopped}", lines), "waits": good}


def copies(store: easy.EasyStore, data_dir) -> list[dict]:
    """Every recipe with an easy copy, and whether the two say the same. Mealie is not asked."""
    waiting = {s["recipeId"] for s in easy_sync.SyncStore(data_dir).waiting()}
    out = []
    for rid, pair in store.pairs().items():
        state = ("original gone" if pair.get("gone") else "waiting" if rid in waiting else
                 "differs" if pair.get("differs") else "same")
        out.append({"name": (pair.get("names") or ["?"])[0], "state": state})
    return sorted(out, key=lambda c: (c["state"] == "same", c["name"].casefold()))


def counted(config: Config, client: MealieClient, store: easy.EasyStore) -> dict[str, Any]:
    n = len(older(config, client, store))
    return {"count": n, "next": min(n, BATCH)}
