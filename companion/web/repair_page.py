"""The page Repair an import: which recipes look badly imported (``bad_import.py``), and for one of them what a repair would change.

Looking only reads, in a job, when a person presses the button: every recipe once, and again when it was changed or the food list was.
Nothing is repaired by itself, and there is no "repair all": a person ticks the changes of one recipe, sees the whole recipe as it was and as it
would be, and says yes to that (``companion/repair.py`` writes it).

``<data>/bad-imports.json``: {"rule", "foods": stands for the food list, "at", "count": recipes looked at, "unread": [names],
"read": {id: {"updatedAt", "name", "slug", "content": see ``repair.content``, "kinds": [what looks wrong]}}}

Not looked at: recipes that Companion leaves alone (LEAVE_ALONE_TAG, ARCHIVE_TAG, ONLY_TAG, ONLY_USERS) and Easy to follow copies.
"""

from __future__ import annotations

import hashlib
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

from .. import repair, server
from ..bad_import import BESIDE, DOUBLED, LOST, SPLIT_LINE, SPLIT_STEP, SUBSTITUTE, TITLE, TWICE, look as look_at, only_garnish
from ..config import Config
from ..easy import EasyStore
from ..httpclient import AUTH, NETWORK, NOT_FOUND, TIMEOUT, HttpError
from ..known_foods import FoodListStore, KnownFoods
from ..log import get_logger
from ..mealie import MealieClient
from ..repair import CantRepair, FineStore, line_words
from ..store import Busy, read_checked, write_json
from ..writer import LeftAlone, left_alone_by, not_chosen
from .author_page import _refuse_locked
from .jobs import Job
from .missing_page import GIVE_UP, LONGEST_REST, SHOWN_NAMES
from .preview_page import DIFFERENT
from .recipe_page import GONE, read
from .same_page import NO_FILES, _called, _odd, _Stopped, _texts
from .waiting_page import CantDo, _changing

log = get_logger("web")
JOB = "bad-imports"
FILE = "bad-imports.json"
RULE = 2  # one more when the rules are not the same any more: then every recipe is read again
GARNISH, FINE = "garnish", "fine"
KINDS = {"": "Look wrong", GARNISH: "Only a garnish line", FINE: "Fine as they are"}
WORDS = {LOST: "the title is an ingredient", DOUBLED: "a step has its own text as its name", TWICE: "a step is there twice", SPLIT_STEP: "many things to do in one step",
         SPLIT_LINE: "a few foods in one line", SUBSTITUTE: "a substitute is only text", BESIDE: "something to serve with it is not in the ingredients"}


# --- looking at all recipes -------------------------------------------------------------------------


def _check(data: dict) -> None:
    if data.get("rule") != RULE:  # not used
        return
    if not isinstance(data["foods"], str) or not all(_texts(x, "updatedAt", "name", "slug", "content") and all(isinstance(k, str) for k in x["kinds"]) for x in data["read"].values()):
        raise ValueError("read")
    if "at" in data and (not _texts(data, "at") or not isinstance(data["count"], int) or not all(isinstance(n, str) for n in data["unread"])):
        raise ValueError("at")


def load(data_dir: Path) -> dict:
    """Raises OSError when the file is there and can't be read."""
    data = read_checked(Path(data_dir) / FILE, _check, strict=True) or {}
    return data if data.get("rule") == RULE else {"rule": RULE, "foods": "", "read": {}}


def _stamp(known: KnownFoods) -> str:
    return hashlib.sha256(repr(known).encode()).hexdigest()[:16]


def look(config: Config, client: MealieClient, job: Job, now: Callable[[], datetime]) -> dict:
    """The job. When it does not get to the end, the last result stays, and what was read counts for the next time."""
    try:
        return _look(config, client, job, now)
    except _Stopped:
        return {"text": "Stopped, as you asked. What was read already is kept, so the next look is shorter.", "lines": [], "bad": False}
    except (OSError, Busy) as exc:
        log.error("Bad imports: %s", exc)
        raise CantDo(NO_FILES.format("")) from None


def _look(config: Config, client: MealieClient, job: Job, now: Callable[[], datetime]) -> dict:
    if why := server.confirm(config.data_dir, client):
        raise CantDo(why)
    fresh, easy, known = server.fresh_mark(config.data_dir), EasyStore(config.data_dir), FoodListStore(config.data_dir).load()
    data, unread, in_a_row = load(config.data_dir), [], 0
    read_ = data["read"]

    def same() -> bool:
        return server.fresh_mark(config.data_dir) == fresh and not server.question(config.data_dir)

    try:
        copies, recipes, there = easy.copy_ids(), {}, set()
        for r in client.iter_recipes():
            there.add(r.get("id"))
            if left_alone_by(r, config.leave_alone_tags) or not_chosen(r, config) or r.get("id") in copies:
                continue
            short = {k: r.get(k) for k in ("id", "name", "slug", "updatedAt")}
            if _odd(short):
                unread.append(_called(short))
            else:
                recipes[short["id"]] = short
        if data["foods"] != _stamp(known):
            read_.clear()
            data["foods"] = _stamp(known)
        for rid in read_.keys() - recipes.keys():
            del read_[rid]
        todo = [r for rid, r in recipes.items() if (read_.get(rid) or {}).get("updatedAt") != r["updatedAt"]]
        job.total = len(todo)
        for summary in todo:
            if job.about.get("stop"):
                raise _Stopped
            rid, began = summary["id"], time.monotonic()
            read_.pop(rid, None)
            try:
                recipe = client.get_recipe(rid)
                if _odd({k: recipe.get(k) for k in summary}):
                    raise ValueError("an odd name or address")
                read_[rid] = {"updatedAt": recipe["updatedAt"], "name": recipe["name"] or recipe["slug"], "slug": recipe["slug"], "content": repair.content(recipe),
                              "kinds": [] if easy.is_copy(recipe) else list(dict.fromkeys(c.kind for c in look_at(recipe, known)))}
                in_a_row = 0
            except HttpError as exc:
                if exc.kind == NOT_FOUND:  # deleted since the list was made
                    del recipes[rid]
                else:
                    in_a_row += 1
                    if exc.kind in (NETWORK, TIMEOUT, AUTH) or in_a_row >= GIVE_UP:
                        raise
                    unread.append(summary["name"] or summary["slug"])
            except Exception:  # an unexpected recipe: the others still count
                log.exception("Looking at the recipe %r failed", summary["name"])
                unread.append(summary["name"] or summary["slug"])
            job.done += 1
            time.sleep(min(time.monotonic() - began, LONGEST_REST))  # Mealie has at least half of its time for others
        if not same():
            raise CantDo("Companion was connected to another Mealie in the meantime, so this look does not count.")
        data.update(at=repair.iso(now()), count=len(recipes), unread=unread)
        fine = FineStore(config.data_dir)
        if fine.all().keys() - there:  # deleted in Mealie
            fine.change(lambda all_: [all_.pop(rid) for rid in all_.keys() - there])
        return {"text": ""}
    finally:
        if same():
            write_json(Path(config.data_dir) / FILE, data)


def drop(config: Config, recipe_id: str) -> None:
    """It was archived: off the list, without looking at everything again."""
    data = load(config.data_dir)
    if data["read"].pop(recipe_id, None):
        write_json(Path(config.data_dir) / FILE, data)


def build(config: Config, *, kind: str, shown: int, at: Callable[[str], str]) -> dict[str, Any] | None:
    """The last result for the template; None if nobody looked yet and nothing was put away. Mealie is not asked. Raises CantDo."""
    try:
        data, fine = load(config.data_dir), FineStore(config.data_dir).all()
    except OSError as exc:
        log.error("Bad imports: %s", exc)
        raise CantDo(NO_FILES.format(", so this list can't be shown")) from None

    def settled(rid: str) -> bool:
        """The person said so, or repaired it, and the recipe was not changed since as far as the last look knows."""
        x, seen = fine.get(rid), data["read"].get(rid)
        return x is not None and (seen is None or seen["content"] == x["content"] or seen["updatedAt"] <= x["updatedAt"])

    found = [{"id": rid, "name": x["name"], "what": _in_words(x["kinds"]), "small": only_garnish(x["kinds"])} for rid, x in data["read"].items() if x["kinds"] and not settled(rid)]
    lists = {"": [x for x in found if not x["small"]], GARNISH: [x for x in found if x["small"]]}
    away = lists[FINE] = [{"id": rid, "name": x["name"], "what": "You said that it is fine."}
            for rid, x in fine.items() if settled(rid) and not x["repaired"]]
    if "at" not in data and not away:
        return None
    rows = sorted(lists[kind], key=lambda x: x["name"].casefold())
    when, unread = at(data["at"]) if "at" in data else "", data.get("unread", [])
    return {"at": when[:1].lower() + when[1:], "count": data.get("count", 0), "wrong": len(lists[""]), "rows": rows[:shown], "left": max(0, len(rows) - shown),
            "filters": [{"kind": k, "word": word, "count": len(lists[k])} for k, word in KINDS.items()],
            "unread": len(unread), "unread_names": ", ".join(unread[:SHOWN_NAMES]) + (f" and {len(unread) - SHOWN_NAMES} more" if len(unread) > SHOWN_NAMES else "")}


def _in_words(kinds: list[str]) -> str:
    words = ", ".join(WORDS[k] for k in kinds if k in WORDS)
    return f"{words[:1].upper()}{words[1:]}."


# --- one recipe ---------------------------------------------------------------------------------------


def _recipe(config: Config, client: MealieClient, rid: str) -> dict:
    """The recipe, when Companion may change it. Raises CantDo or HttpError."""
    if why := server.confirm(config.data_dir, client):
        raise CantDo(why)
    recipe = read(client, rid)
    if recipe is None:
        raise CantDo(GONE)
    if why := why_not(config, recipe):
        raise CantDo(why)
    return recipe


def why_not(config: Config, recipe: dict) -> str:
    if tag := left_alone_by(recipe, config.leave_alone_tags):
        return f"Companion leaves this recipe alone: it has the tag “{tag}”. Take the tag off in Mealie first."
    if EasyStore(config.data_dir).is_copy(recipe):
        return "This is an Easy to follow copy, and Companion leaves those alone. Open the original recipe instead."
    if why := not_chosen(recipe, config):
        return f"Companion only works on some recipes now (Settings, General, Advanced options), and this is not one of them: {why}."
    return ""


def _wrong(changes: list) -> bool:
    return bool(changes) and not only_garnish(c.kind for c in changes)


def looks_wrong(config: Config, recipe: dict) -> bool:
    """For the recipe's own page: is there something to repair that nobody put away?"""
    try:
        return not why_not(config, recipe) and not FineStore(config.data_dir).holds(recipe) and _wrong(look_at(recipe, FoodListStore(config.data_dir).load()))
    except OSError:
        return False


def one(config: Config, client: MealieClient, rid: str, asked: dict | None = None) -> dict[str, Any]:
    """The changes of one recipe to choose from. ``asked``: {"keys", "make", "title"} of a form that could not be done. Raises CantDo or HttpError."""
    recipe = _recipe(config, client, rid)
    known = FoodListStore(config.data_dir).load()
    changes = look_at(recipe, known)
    foods, numbers = repair.foods_of(changes, client, config, known), {c.key: n for n, c in enumerate(changes, 1)}
    rows, suggestion, store = [], "", FineStore(config.data_dir)
    fine = store.all().get(rid) if store.holds(recipe) else None
    for c in changes:
        food = foods.get(c.after[0]) if c.kind == SUBSTITUTE else None
        row = {"key": c.key, "n": numbers[c.key], "why": c.why, "old": [c.before] if c.before else [], "new": [x for x in c.after if x], "title": c.kind == TITLE, "make": "", "cant": "",
               "needs": numbers.get(c.needs, 0), "on": c.key in asked["keys"] if asked else True}
        if c.kind == TITLE:
            suggestion = c.after[0] if c.after else ""
            row["text"] = asked["title"] if asked else suggestion
        elif c.kind == LOST:
            row.update(old=[], new=[f"A new ingredient line: {c.after[0]}"])
        elif c.kind == DOUBLED:
            row["new"] = ["The step without this name"]
        elif c.kind == TWICE:
            row["new"] = ["This step is there once"]
        elif c.kind == BESIDE:
            row.update(old=[], new=[f"Below the description: {c.after[0]}"])
        elif food:
            name = (food["food"] or {}).get("name") or food["make"] or c.after[0]
            row.update(new=[f"Substitute: {name}{', ' + c.after[1] if c.after[1] else ''}"], make=food["make"], cant=food["why"],
                       on=c.key in (asked["make"] if food["make"] else asked["keys"]) if asked else bool(food["food"]))
        rows.append(row)
    return {"id": rid, "name": recipe["name"] or recipe["slug"], "slug": recipe["slug"], "rows": rows, "suggestion": suggestion, "fine": bool(fine) and bool(rows), "repaired": bool(fine and fine["repaired"]), "small": only_garnish(c.kind for c in changes),
            "seen": repair.content(recipe)}


def _side(recipe: dict, foods: list[dict]) -> dict[str, Any]:
    return {"name": recipe.get("name") or "", "description": [x for x in (recipe.get("description") or "").splitlines() if x.strip()],
            "lines": [{"title": x.get("title") or "", "text": line_words(x, foods)} for x in recipe.get("recipeIngredient") or []],
            "steps": [{"title": s.get("title") or "", "summary": s.get("summary") or "", "text": s.get("text") or ""} for s in recipe.get("recipeInstructions") or []]}


def question(config: Config, client: MealieClient, rid: str, asked: dict) -> dict[str, Any]:
    """The whole recipe before and after, to say yes to. Raises CantDo, CantRepair or HttpError."""
    recipe = _recipe(config, client, rid)
    _refuse_locked(client, recipe)
    p = repair.plan(config, client, recipe, asked["keys"], asked["make"], asked["title"])
    repair.refuse_taken(client, p)
    foods = list(p.foods.values())
    return {"name": recipe["name"] or recipe["slug"], "old": _side(recipe, foods), "new": _side(p.new, foods), "asked": asked, "make": p.make, "dry": p.dry, "seen": p.seen,
            "has_copy": rid in EasyStore(config.data_dir).pairs(), "renamed": "name" in p.fields}


def write(config: Config, client: MealieClient, rid: str, asked: dict, seen: str, now: Callable[[], datetime]) -> dict:
    """Do what ``question`` showed: {"text", "lines", "bad"}. Raises CantDo or HttpError."""
    with _changing(config):
        recipe = _recipe(config, client, rid)
        if repair.done_before(config, recipe, seen):
            return _done(recipe["name"])
        _refuse_locked(client, recipe)
        try:
            p = repair.plan(config, client, recipe, asked["keys"], asked["make"], asked["title"])
            if p.seen != seen:
                raise CantDo(DIFFERENT)
            result = repair.apply(config, client, p, now=now)
        except CantRepair as exc:
            raise CantDo(str(exc)) from None
        except LeftAlone as exc:
            raise CantDo(f"Nothing was changed: {exc}. {exc.way_out}.") from None
    if p.dry:
        return {"text": f"The dry run is on, so nothing was changed in {recipe['name']}" + (", and no food was made." if p.make else "."), "lines": [], "bad": False}
    return _done(result.recipe["name"])


def _done(name: str) -> dict:
    return {"text": f"{name} is repaired. Undo is on the History page.", "lines": [], "bad": False}


def put_away(config: Config, client: MealieClient, rid: str, fine: bool, seen: str, now: datetime) -> dict:
    """"It is fine as it is", or list it again. Kept in Companion only. Raises CantDo or HttpError."""
    store = FineStore(config.data_dir)
    try:
        if not fine:
            name = (store.all().get(rid) or {}).get("name") or "The recipe"
            store.change(lambda all_: all_.pop(rid, None))
            return {"text": f"{name} is looked at again.", "lines": [], "bad": False}
        recipe = _recipe(config, client, rid)
        if repair.content(recipe) != seen:
            raise CantDo("Nothing was saved: the recipe is different now from what you saw. Please look again.")
        store.add(recipe, now)
    except Busy:
        raise CantDo("Companion was busy, so nothing was saved. Try again in a minute.") from None
    except OSError as exc:
        log.error("Fine as it is: nothing was saved: %s", exc)
        raise CantDo(NO_FILES.format(", so nothing was saved")) from None
    return {"text": f"{recipe['name']} is fine as it is. It is not listed again until its words change.", "lines": [], "bad": False}
