"""AI tags: give a recipe categories (the course) and tags from the word list in tags.yml.

    AI picks names  ->  mechanical checks (list only, limits, one_of, never, no duplicates)
                    ->  write directly (snapshot, undo works)  or  save a suggestion

What the checks enforce, whatever the AI says:
* Categories come from the course list (``categories``, spelled as there; merged old names
  follow ``category_merge``). A name the AI gives as a category that is a tag on the list is
  used as a tag. At most ``max_categories`` courses on the recipe, counting the ones it has.
* Tags come from the word list (``tags`` groups + ``keep``), spelled as there; merged names
  follow ``merge``. Names on ``never`` or ``remove`` are never added. A tag spelled like a
  course is not added (the category says it). At most ``max_tags`` added; at most one name
  of each ``one_of`` group on the recipe.
* Names already on the recipe are not added again. Companion's own tags are never picked.
* Tags about time (Quick, Quick Prep, Overnight) are not the AI's pick: it estimates the times
  and timing.py decides, after checking them against the recipe's text. Easy and Weeknight are
  taken back when the times don't fit, Make Ahead when the recipe's text doesn't support it.
* Diet tags (Gluten Free, Vegetarian ...) are taken back when an ingredient or a step doesn't
  fit, or might not (diets.py).
* Weeknight needs a dinner course (Main, Soup or Salad), Brunch a Breakfast or the word brunch, and
  Cocktail / Mocktail / Alcoholic must agree with the ingredients (``_misfit``).
* A tag that asks first (``ask_first``, or a diet or allergy Companion can't check, like Nut Free)
  is never written by itself: it waits as a suggestion (``Picks.ask``). Names on ``by_hand`` are
  never picked.
* A name on neither list is a **new name**: with ``new_names: approve`` it waits for the
  owner (waiting.TagQueue); ``auto`` adds it (at most ``new_names_per_day``); ``never`` drops it.
  A near-duplicate of a known name, junk, or a piece of the recipe's title is dropped.

Nothing here decides *when*: the loop (new recipes) and the ``tags`` commands call it.
Suggestions live in ``<data>/tag-suggestions/<recipe id>.json``; applied and rejected ones
are kept in ``<data>/tag-suggestions/log/``.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field, replace
from datetime import datetime
from pathlib import Path
from typing import Callable, Iterable

from .ai import AiClient
from .cleanup_feature import SuggestionStore, ingredient_line
from .diets import diet_problem
from .history import TAG_CREATED, ActivityLog
from .log import get_logger
from .mealie import MealieClient
from .store import _SAFE_ID, SnapshotStore, check_rows, read_checked, utc_now, write_json
from .tag_cleanup import avoid_old, find_item
from .tagsettings import TagSettings, TagSettingsError, claims_diet, load, locked, name_key, save
from .timing import (TIME_SCHEMA, Times, decided_tags, is_decided_here, make_ahead_problem, read_times,
                     time_problem)
from .waiting import TagQueue
from .writer import MARKERS, WriteResult, apply_change, marker_value, with_marker

log = get_logger("tagging")
FEATURE = "tags"
MAX_REPLY_TOKENS = 600
MAX_STEP_CHARS = 1500  # small local models have a short context: the steps are cut here
MAX_NEW_PER_RECIPE = 2
MAX_NEW_NAME_LEN = 30

TASK = """You label one home recipe for the Mealie app, using the owner's lists.

- "time": first work out how long the recipe takes. Use the times in its steps.
  "handsOnMinutes": minutes someone is busy (cutting, mixing, stirring), not waiting.
  "totalMinutes": from starting to eating, with all baking, simmering, rising and chilling.
  "overnight": true if it has to sit overnight or 6 hours or more (not slow-cooker time).
  "eveningMinutes": minutes on the day it is eaten, after any overnight wait or slow-cooker
  hours. Overnight oats: handsOnMinutes 5, totalMinutes 485, overnight true, eveningMinutes 2.
- "categories": the course of the dish, from "courses" only. Give exactly one, the course it is
  mainly served as. A second one only if the recipe itself says it is also served that way:
  a side dish is not also a Main, a bread is not also a Breakfast. Never more than
  "maxCategories".
- "tags": names from "tagList" that someone would filter this recipe by (holiday, season,
  cuisine, diet, effort, main ingredient, occasion, kind of drink). Only names that clearly
  fit; fewer is better than wrong. Never more than "maxTags". A season, holiday or occasion
  only if the recipe's name, description or steps point to it. Skip a tag that would fit
  almost any recipe. A diet only if every ingredient fits it: wheat flour, bread and pasta are
  not Gluten Free; milk, butter and cheese are not Dairy Free. "Make Ahead" only if the recipe
  says it can be made or stored ahead, or it has to chill for hours.
- "meanings" explains some names: follow it. When a meaning says what a name is not for ("Not
  desserts", "not for drinks"), that always wins: leave the name out for such a recipe, even if
  the rest of the meaning fits. "oneOf": pick at most one name of each group.
- Do not repeat names in "hasCategories" or "hasTags".
- "newNames": only when an important label is missing from both lists, at most 2, each with
  "kind" ("tag" or "category") and a short "why". Never a different spelling of a list
  name, never words from the recipe's title. If "newNamesAllowed" is false, give [].
Spell every name exactly as in the lists."""

PICK_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["time", "categories", "tags", "newNames"],
    "properties": {
        "time": TIME_SCHEMA,
        "categories": {"type": "array", "items": {"type": "string"}},
        "tags": {"type": "array", "items": {"type": "string"}},
        "newNames": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["name", "kind", "why"],
                "properties": {
                    "name": {"type": "string"},
                    "kind": {"type": "string", "enum": ["tag", "category"]},
                    "why": {"type": "string"},
                },
            },
        },
    },
}


class TagsRefused(Exception):
    """Nothing to do, or not allowed right now. Nothing changed."""


class TagsOutdated(TagsRefused):
    """The recipe's tags changed after the suggestion was made."""


class NothingToAdd(TagsRefused):
    """The AI's picks add nothing the recipe does not already have."""


def is_tagged(recipe: dict) -> bool:
    return MARKERS[FEATURE] in (recipe.get("extras") or {})


def _names(items) -> list[str]:
    return [(x or {}).get("name") or "" for x in items or []]


# --- what the AI sees -----------------------------------------------------------------------


def request_data(recipe: dict, settings: TagSettings, *, own_tags=()) -> dict:
    steps, used = [], 0
    for s in recipe.get("recipeInstructions") or []:
        text = (s.get("text") or "").strip()
        if not text or used >= MAX_STEP_CHARS:
            continue
        text = text[:MAX_STEP_CHARS - used]
        used += len(text)
        steps.append(text)
    own = {name_key(n) for n in own_tags if n}
    one_of = [list(g) for g in settings.one_of]
    return {
        "recipe": {
            "name": recipe.get("name") or "",
            "description": (recipe.get("description") or "")[:300],
            "ingredients": [line for line in (ingredient_line(i) for i in recipe.get("recipeIngredient") or [])
                            if line],
            "steps": steps,
            "times": {k: recipe[k] for k in ("prepTime", "performTime", "totalTime") if recipe.get(k)},
        },
        "hasCategories": _names(recipe.get("recipeCategory")),
        "hasTags": [n for n in _names(recipe.get("tags")) if name_key(n) not in own],
        "courses": settings.category_choices(),
        "tagList": [n for n in settings.vocabulary() if not is_decided_here(n, settings)],
        "meanings": {n: m for n, m in settings.meanings.items() if not is_decided_here(n, settings) and not settings.is_by_hand(n)},
        "oneOf": one_of,
        "maxCategories": settings.max_categories,
        "maxTags": settings.max_tags,
        "newNamesAllowed": settings.new_names != "never",
    }


# --- the checks -------------------------------------------------------------------------------


# Saved by earlier versions: "13 ingredients (easy_ingredients: 10)".
_OLD_WORDS = re.compile(r" \((?:easy_minutes|easy_ingredients|weeknight_minutes): (\d+)\)")


@dataclass
class Picks:
    categories: list[str] = field(default_factory=list)  # courses to add, spelled as on the list
    tags: list[str] = field(default_factory=list)  # tags to add, spelled as on the list
    new_names: list[dict] = field(default_factory=list)  # {"name", "kind", "why"} not on the list
    auto: list[dict] = field(default_factory=list)  # new names added now (new_names: auto)
    dropped: list[str] = field(default_factory=list)  # what the checks threw away, and why
    times: Times | None = None  # how long the recipe takes
    ask: list[str] = field(default_factory=list)  # tags that fit, but only with the owner's OK

    @property
    def writes(self) -> bool:
        """There is something to add without asking."""
        return bool(self.categories or self.tags or self.auto)

    @property
    def empty(self) -> bool:
        return not (self.writes or self.ask)

    def all_asked(self) -> "Picks":
        """For a suggestion, where the owner OKs everything at once."""
        return replace(self, tags=self.tags + self.ask, ask=[])

    def only(self, names: Iterable[str]) -> "Picks":
        """What is left when the owner approves just these names."""
        keep = {name_key(n) for n in names}

        def kept(items: list[str]) -> list[str]:
            return [n for n in items if name_key(n) in keep]

        return replace(self, categories=kept(self.categories), tags=kept(self.tags), ask=kept(self.ask),
                       auto=[a for a in self.auto if name_key(a["name"]) in keep])

    def to_data(self) -> dict:
        return {"categories": self.categories, "tags": self.tags, "newNames": self.new_names,
                "auto": self.auto, "dropped": self.dropped,
                "times": self.times.to_data() if self.times else None}

    @classmethod
    def from_data(cls, data: dict) -> "Picks":
        return cls(list(data.get("categories") or []), list(data.get("tags") or []),
                   list(data.get("newNames") or []), list(data.get("auto") or []), [_OLD_WORDS.sub(r", and the limit is \1", d) for d in data.get("dropped") or []],
                   Times.from_data(data.get("times")))


def check_picks(reply: dict, recipe: dict, settings: TagSettings, *, own_tags=(),
                auto_left: int = 0) -> Picks:
    """Turn the AI's answer into what may be added. ``auto_left``: new names that may still be
    created today (new_names: auto)."""
    picks = _check_picks(reply, recipe, settings, own_tags=own_tags, auto_left=auto_left)
    picks.ask = [t for t in picks.tags if settings.asks_first(t)]
    picks.tags = [t for t in picks.tags if t not in picks.ask]
    return picks


def _check_picks(reply: dict, recipe: dict, settings: TagSettings, *, own_tags, auto_left: int) -> Picks:
    picks = Picks()
    own = {name_key(n) for n in own_tags if n}
    has_cats = {name_key(n) for n in _names(recipe.get("recipeCategory"))}
    courses_on = {name_key(c) for c in (settings.canonical_category(n) for n in _names(recipe.get("recipeCategory")))
                  if c}
    has_tags = {name_key(n) for n in _names(recipe.get("tags"))}
    has_tags |= {name_key(c) for c in (settings.canonical(n) for n in _names(recipe.get("tags"))) if c}
    course_keys = {name_key(c) for c in settings.category_choices()}
    title_key = name_key(recipe.get("name") or "")
    room_cats = max(0, settings.max_categories - len(courses_on))
    candidates: list[tuple[str, str, str]] = []  # (name, kind, why) not on the list

    def drop(name: str, why: str) -> None:
        picks.dropped.append(f"{name}: {why}")

    picks.times = read_times(reply.get("time"), recipe)
    ingredients = sum(bool(line) and not line.startswith("[")
                      for line in (ingredient_line(i) for i in recipe.get("recipeIngredient") or []))
    by_time = decided_tags(picks.times, settings)
    tag_names = by_time + list(reply.get("tags") or [])
    for raw in reply.get("categories") or []:
        name = str(raw).strip()
        if not name:
            continue
        course = settings.canonical_category(name)
        if course is None:
            if settings.canonical(name):  # a tag on the list given as a category
                tag_names.append(name)
            elif settings.is_blocked(name):
                drop(name, "on the never list")
            else:
                candidates.append((name, "category", "given as a course"))
            continue
        key = name_key(course)
        if key in has_cats or key in courses_on or course in picks.categories:
            continue
        problem = diet_problem(course, recipe, settings)  # a diet can be a category too
        if problem:
            drop(course, problem)
            continue
        if len(picks.categories) >= room_cats:
            drop(course, f"more than {settings.max_categories} categories")
            continue
        picks.categories.append(course)

    for raw in tag_names:
        name = str(raw).strip()
        if not name or name_key(name) in own:
            continue
        tag = settings.canonical(name)
        if tag is None:
            if settings.is_blocked(name):
                drop(name, "on the never list")
            elif settings.is_junk(name):
                drop(name, "on the remove list")
            elif name_key(name) in course_keys:
                drop(name, "is a category (the course says it)")
            else:
                candidates.append((name, "tag", "given as a tag"))
            continue
        key = name_key(tag)
        if key in has_tags or tag in picks.tags:
            continue
        if key in course_keys:
            drop(tag, "is a category (the course says it)")
            continue
        problem = "" if tag in by_time else (time_problem(tag, picks.times, ingredients, settings)
                                             or make_ahead_problem(tag, picks.times, recipe, settings)
                                             or diet_problem(tag, recipe, settings)
                                             or _misfit(tag, courses_on | {name_key(c) for c in picks.categories},
                                                        recipe, settings))
        if problem:
            drop(tag, problem)
            continue
        group = next((g for g in settings.one_of if key in {name_key(n) for n in g}), None)
        if group is not None:
            taken = {name_key(n) for n in group} & (has_tags | {name_key(t) for t in picks.tags})
            if taken:
                drop(tag, f"only one of {', '.join(group)}")
                continue
        if len(picks.tags) >= settings.max_tags:
            drop(tag, f"more than {settings.max_tags} tags")
            continue
        picks.tags.append(tag)

    if settings.new_names == "never":
        for name, _, _ in candidates:
            drop(name, "not on your list, and new names are switched off")
        return picks
    for item in reply.get("newNames") or []:
        candidates.append((str(item.get("name", "")).strip(), item.get("kind", "tag"), str(item.get("why", "")).strip()))
    seen: set[str] = set()
    for name, kind, why in candidates:
        key = name_key(name)
        if not name or key in seen:
            continue
        seen.add(key)
        if settings.canonical(name) in picks.tags or settings.canonical_category(name) in picks.categories:
            continue  # asked for as new, but it was picked from the list too
        problem = (_new_name_problem(name, kind, settings, title_key, has_tags | has_cats | own)
                   or diet_problem(name, recipe, settings))
        if problem:
            drop(name, problem)
            continue
        if len(picks.new_names) + len(picks.auto) >= MAX_NEW_PER_RECIPE:
            drop(name, f"more than {MAX_NEW_PER_RECIPE} new names")
            continue
        entry = {"name": name, "kind": kind if kind in ("tag", "category") else "tag", "why": why}
        if settings.new_names == "auto" and auto_left > 0 and not claims_diet(name):
            if entry["kind"] == "category" and len(picks.categories) >= room_cats:
                drop(name, f"more than {settings.max_categories} categories")
                continue
            if entry["kind"] == "tag" and len(picks.tags) + sum(a["kind"] == "tag" for a in picks.auto) >= settings.max_tags:
                drop(name, f"more than {settings.max_tags} tags")
                continue
            picks.auto.append(entry)
            auto_left -= 1
        else:
            picks.new_names.append(entry)
    return picks


# "Not desserts", "not for soups or drinks". Only whole lists up to the end of that part of the
# sentence, so "not too heavy main dishes" and "not only desserts" say nothing here.
_NOT = re.compile(r"\bnot\s+(?:for\s+)?(?:an?\s+|any\s+)?(\w+(?:\s*(?:,\s*(?:or|and|nor)?|\bor\b|\band\b|\bnor\b)\s*\w+)*)"
                  r"\s*(?=$|[.,;:!?()])", re.IGNORECASE)


def _not_for(meaning: str) -> list[str]:
    """The words a meaning rules out: "warm food. Not desserts or drinks" gives both."""
    return [w for found in _NOT.findall(meaning) for w in re.split(r"\s*,\s*|\s+", found)
            if w and w.casefold() not in ("or", "and", "nor")]


def _misfit(tag: str, courses: set[str], recipe: dict, settings: TagSettings) -> str:
    """Why a tag contradicts the recipe's course or ingredients, or "". ``courses``: name keys."""
    def is_(*names: str) -> bool:
        return name_key(tag) in {name_key(settings.canonical(n) or n) for n in names}

    def has_course(*names: str) -> bool:
        return bool(courses & {name_key(settings.canonical_category(n) or n) for n in names})

    for word in _not_for(settings.own_meaning(tag)):
        course = settings.canonical_category(word)
        if course and name_key(course) in courses:
            return f"your meaning says: not {word}"
    if is_("Weeknight") and courses and not has_course("Main", "Soup", "Salad"):
        return "not a dinner"
    if is_("Brunch") and not has_course("Breakfast"):
        text = " ".join([recipe.get("name") or "", recipe.get("description") or "",
                         *(s.get("text") or "" for s in recipe.get("recipeInstructions") or [])])
        if "brunch" not in text.casefold():
            return "not a breakfast, and the recipe doesn't mention brunch"
    if is_("Cocktail", "Alcoholic", "Mocktail"):
        alcohol = diet_problem("Alcohol Free", recipe, settings)  # "" = surely none
        if is_("Mocktail"):
            return alcohol if alcohol.startswith(("the ingredients have", "a step names")) else ""
        if not alcohol:
            return "no alcohol in the ingredients"
    return ""


# HTML, Markdown or an address. A single sign is fine: "Under <30 Min", "BBQ [Smoker]".
_CODE = re.compile(r"<[a-z/!?]|\*\*|__|`|\]\s*[\[(:]|^#+\s|://|\bwww\.|\w\.[a-z]{2,}/|\b(javascript|mailto|data):", re.I)


def _new_name_problem(name: str, kind: str, settings: TagSettings, title_key: str, on_recipe: set[str]) -> str:
    key = name_key(name)
    if len(name) > MAX_NEW_NAME_LEN or len(key) < 3 or not any(ch.isalpha() for ch in name) or _CODE.search(name):
        return "not a usable name"
    if settings.is_blocked(name):
        return "on the never list"
    if settings.is_by_hand(name):
        return "only by hand"
    if settings.is_junk(name) or any(name_key(n) == key for n in settings.category_remove):
        return "on the remove list"
    if key in on_recipe:
        return "already on the recipe"
    if settings.canonical(name) or settings.canonical_category(name):
        return "a different spelling of a list name"
    # One word from the title can be a good tag ("Lavender"); the title or a piece of several
    # words is not ("Edible Cookie Dough").
    if key == title_key or (" " in key and f" {key} " in f" {title_key} "):
        return "taken from the recipe's title"
    return ""


# --- asking --------------------------------------------------------------------------------


@dataclass
class Suggestion:
    recipe: dict
    picks: Picks
    model: str = ""
    data: dict = field(default_factory=dict)
    path: Path | None = None


def make_picks(ai: AiClient, recipe: dict, settings: TagSettings, *, own_tags=(), auto_left: int = 0) -> tuple[Picks, str]:
    """Ask the AI and check the answer. Raises AiUnavailable / AiBadReply."""
    reply = ai.ask(TASK, request_data(recipe, settings, own_tags=own_tags), PICK_SCHEMA, schema_name="recipe_tags",
                   max_tokens=MAX_REPLY_TOKENS)
    return check_picks(reply.data, recipe, settings, own_tags=own_tags, auto_left=auto_left), reply.model


def queue_new_names(queue: TagQueue, recipe: dict, picks: Picks, *, now: datetime | None = None) -> None:
    for n in picks.new_names:
        queue.want_name(n["name"], kind=n["kind"], recipe_id=recipe["id"], recipe_name=recipe.get("name") or "",
                        now=now)


# --- suggestions on disk -------------------------------------------------------------------------


class TagSuggestionStore:
    def __init__(self, data_dir: Path):
        self.root = Path(data_dir) / "tag-suggestions"

    def path(self, recipe_id: str) -> Path:
        if not _SAFE_ID.match(recipe_id or ""):
            raise ValueError(f"unexpected recipe id {recipe_id!r}")
        return self.root / f"{recipe_id}.json"

    def get(self, recipe_id: str) -> dict | None:
        return self._read(self.path(recipe_id))

    def _read(self, p: Path) -> dict | None:
        def fits(data: dict) -> None:
            if data["recipeId"] != p.stem:
                raise ValueError("another recipe's id")
            check_rows(data.get("newNames") or [])
            check_rows(data.get("auto") or [])
            picks = Picks.from_data(data)
            ", ".join(picks.categories + picks.tags + [a["name"] for a in picks.auto])  # names are text
            [a["kind"] for a in picks.auto]

        return read_checked(p, fits)

    def save(self, data: dict) -> Path:
        p = self.path(data["recipeId"])
        write_json(p, data)
        return p

    def remove(self, recipe_id: str) -> None:
        self.path(recipe_id).unlink(missing_ok=True)

    def log(self, record: dict, kind: str, now: datetime) -> Path:
        p = self.root / "log" / f"{now.strftime('%Y%m%dT%H%M%S.%fZ')}-{record['recipeId']}-{kind}.json"
        write_json(p, {**record, "outcome": kind})
        return p

    def waiting(self) -> list[dict]:
        if not self.root.is_dir():
            return []
        return [data for p in sorted(self.root.glob("*.json")) if (data := self._read(p))]

    def moved(self, before: dict, after: dict) -> None:
        """Tag clean-up changed the recipe: a suggestion made for its old tags still fits (names
        the recipe has by now are not added twice)."""
        saved = self.get(before["id"])
        if (saved and saved.get("basedOnTags") == _ids(before.get("tags"))
                and saved.get("basedOnCategories") == _ids(before.get("recipeCategory"))):
            self.save({**saved, "basedOnUpdatedAt": after["updatedAt"], "basedOnTags": _ids(after.get("tags")),
                       "basedOnCategories": _ids(after.get("recipeCategory"))})

    def was_rejected(self, recipe_id: str) -> bool:
        """A person rejected tags for this recipe: the loop does not ask again."""
        folder = self.root / "log"
        return folder.is_dir() and any(folder.glob(f"*-{recipe_id}-rejected.json"))


def _ids(items) -> list[str]:
    return sorted(str((x or {}).get("id")) for x in items or [])


def suggestion_data(recipe: dict, picks: Picks, model: str, now: datetime) -> dict:
    return {
        "recipeId": recipe["id"],
        "slug": recipe["slug"],
        "name": recipe.get("name"),
        "basedOnUpdatedAt": recipe["updatedAt"],
        "basedOnTags": _ids(recipe.get("tags")),
        "basedOnCategories": _ids(recipe.get("recipeCategory")),
        "createdAt": now.isoformat(),
        "model": model,
        **picks.to_data(),
    }


def save_suggestion(store: TagSuggestionStore, recipe: dict, picks: Picks, model: str, *,
                    now: Callable[[], datetime] = utc_now) -> dict:
    if picks.empty:
        raise NothingToAdd(f"Nothing to add to {recipe.get('name')!r}")
    data = suggestion_data(recipe, picks.all_asked(), model, now())
    store.save(data)
    return data


# --- writing -----------------------------------------------------------------------------------


def _resolve(client: MealieClient, names: list[str], kind: str, *, create: bool,
             existing: list[dict] | None = None, settings: TagSettings | None = None) -> tuple[list[dict], list[str]]:
    """Mealie's tag (or category) for each name; created when missing (not in a dry run). With
    ``settings``, never an old name that tag clean-up replaces.
    Returns the objects and the names that were (or would be) created."""
    items = existing if existing is not None else (client.list_tags() if kind == "tag" else client.list_categories())
    out, created = [], []
    for name in names:
        found = find_item(items, name, avoid=avoid_old(kind, settings))
        if found is None:
            created.append(name)
            if create:
                log.info("Creating %s %r", kind, name)
                found = client.create_tag(name) if kind == "tag" else client.create_category(name)
                items.append(found)
            else:
                found = {"id": None, "name": name, "slug": None}
        out.append({k: found.get(k) for k in ("id", "name", "slug")})
    return out, created


def write_picks(client: MealieClient, store: SnapshotStore, recipe: dict, picks: Picks, *, dry_run: bool = False,
                ai_tag: str = "", model: str = "", settings: TagSettings | None = None,
                now: Callable[[], datetime] = utc_now) -> WriteResult:
    """Add the picks to the recipe in one write, with the AI tag and the marker; undo works.
    Tags and categories on the list that Mealie does not have yet are created first."""
    if not picks.writes:
        raise NothingToAdd(f"Nothing to add to {recipe.get('name')!r}")
    tag_names = picks.tags + [a["name"] for a in picks.auto if a["kind"] == "tag"]
    cat_names = picks.categories + [a["name"] for a in picks.auto if a["kind"] == "category"]
    if ai_tag:
        tag_names.append(ai_tag)
    changes: dict = {}
    created: list[str] = []
    if tag_names:
        tags, made = _resolve(client, tag_names, "tag", create=not dry_run, settings=settings)
        created += made
        have = {t.get("id") for t in recipe.get("tags") or []}
        have_keys = {name_key(n) for n in _names(recipe.get("tags"))}
        add = [t for t in tags if t["id"] not in have and name_key(t["name"]) not in have_keys]
        if add:
            changes["tags"] = [dict(t) for t in recipe.get("tags") or []] + add
    if cat_names:
        cats, made = _resolve(client, cat_names, "category", create=not dry_run, settings=settings)
        created += made
        have = {c.get("id") for c in recipe.get("recipeCategory") or []}
        have_keys = {name_key(n) for n in _names(recipe.get("recipeCategory"))}
        add = [c for c in cats if c["id"] not in have and name_key(c["name"]) not in have_keys]
        if add:
            changes["recipeCategory"] = [dict(c) for c in recipe.get("recipeCategory") or []] + add
    summary = f"+{len(picks.categories)} categories +{len(picks.tags) + len(picks.auto)} tags"
    changes["extras"] = with_marker(recipe.get("extras"), FEATURE, marker_value(summary, now()))
    result = apply_change(client, store, recipe, changes, feature=FEATURE, dry_run=dry_run,
                          note={"tagsModel": model, "createdNames": created}, now=now)
    if not dry_run:  # only tags changed: what waits for this recipe, made for the version before, still fits
        data_dir = store.root.parent
        SuggestionStore(data_dir).moved(recipe["id"], recipe["updatedAt"], result.recipe["updatedAt"])
        TagSuggestionStore(data_dir).moved(recipe, result.recipe)
    if created and not dry_run:
        log.info("Created in Mealie: %s", ", ".join(created))
    return result


def remember_auto_names(data_dir: Path, settings: TagSettings, picks: Picks, recipe: dict, *,
                        by: str = "service", now: datetime | None = None) -> TagSettings:
    """After a write: new names added with new_names: auto go on the list in tags.yml, are
    counted for today, and logged. tags.yml is read again first: ``settings`` is from before the
    AI was asked, and the owner may have edited the file since."""
    if not picks.auto:
        return settings
    for a in picks.auto:
        ActivityLog(data_dir).add(TAG_CREATED, by=by, now=now, name=a["name"], nameKind=a["kind"],
                                  recipe=recipe.get("name"), why=a.get("why"), mode="auto")
    TagQueue(data_dir).count_auto(len(picks.auto), now=now)
    names = ", ".join(a["name"] for a in picks.auto)
    try:
        with locked(data_dir):
            now_on = load(data_dir)
            keep = [a["name"] for a in picks.auto if a["kind"] != "category" and now_on.canonical(a["name"]) is None
                    and not now_on.is_blocked(a["name"])]
            categories = [a["name"] for a in picks.auto if a["kind"] == "category"
                          and now_on.canonical_category(a["name"]) is None and not now_on.is_blocked(a["name"])]
            new = replace(now_on, keep=now_on.keep + tuple(keep), categories=now_on.categories + tuple(categories))
            if new != now_on:
                save(data_dir, new)
    except TagSettingsError as exc:
        log.warning("New on the recipe but not added to the list: %s. %s", names, exc)
        return settings
    return new


def no_longer_fit(picks: Picks, recipe: dict, courses: set[str], settings: TagSettings) -> list[str]:
    """What the recipe as it is now, or the owner's list, speaks against: bacon came into a "Vegan" recipe while the
    suggestion waited. The same checks as when it was made; only those that can make a tag untrue."""
    out = []
    by_time = decided_tags(picks.times, settings)
    for name in picks.categories + picks.tags + [a["name"] for a in picks.auto]:
        why = ("on the never list" if settings.is_blocked(name) else diet_problem(name, recipe, settings)
               or ("" if name in by_time or name in picks.categories else _misfit(name, courses, recipe, settings)))
        if why:
            out.append(f"{name}: {why}")
    return out


def apply_suggestion(client: MealieClient, store: SnapshotStore, suggestions: TagSuggestionStore, recipe: dict, *,
                     dry_run: bool = False, ai_tag: str = "", settings: TagSettings | None = None,
                     only: Iterable[str] | None = None,
                     now: Callable[[], datetime] = utc_now) -> tuple[WriteResult, Picks]:
    """Write a saved tag suggestion, or just the names in ``only``. Refuses if the recipe's tags or
    categories changed since, or if a name is not true any more."""
    saved = suggestions.get(recipe["id"])
    if not saved:
        raise TagsRefused(f"No tag suggestion waiting for {recipe.get('name')!r}; run tags suggest first")
    if (saved.get("basedOnTags") != _ids(recipe.get("tags"))
            or saved.get("basedOnCategories") != _ids(recipe.get("recipeCategory"))):
        raise TagsOutdated(f"The tags or categories of {recipe.get('name')!r} changed after the suggestion was "
                          "made; run tags suggest again (tags reject removes the old one)")
    picks = Picks.from_data(saved)
    settings = settings or load(store.root.parent)
    courses = {name_key(settings.canonical_category(c) or c) for c in _names(recipe.get("recipeCategory")) + picks.categories}
    if only is not None:
        picks = picks.only(only)
    if wrong := no_longer_fit(picks, recipe, courses, settings):
        raise TagsRefused("; ".join(wrong) + ". The recipe or your tag list changed after the suggestion was made. "
                          "Leave out what is wrong, or let the AI look again")
    result = write_picks(client, store, recipe, picks, dry_run=dry_run, ai_tag=ai_tag, model=saved.get("model", ""),
                         settings=settings, now=now)
    if not dry_run:
        suggestions.log({**saved, "approved": picks.to_data()} if only is not None else saved, "applied", now())
        suggestions.remove(recipe["id"])
    return result, picks


def reject_suggestion(suggestions: TagSuggestionStore, recipe: dict, *, now: Callable[[], datetime] = utc_now) -> dict:
    saved = suggestions.get(recipe["id"])
    if not saved:
        raise TagsRefused(f"No tag suggestion waiting for {recipe.get('name')!r}")
    suggestions.log(saved, "rejected", now())
    suggestions.remove(recipe["id"])
    return saved


# --- printing ----------------------------------------------------------------------------------


def describe(name: str, picks: Picks, *, model: str = "", based_on: str = "") -> list[str]:
    out = [f"{name}" + (f"  (by {model})" if model else "")]
    out.append("  Categories to add: " + (", ".join(picks.categories) or "none"))
    out.append("  Tags to add:       " + (", ".join(picks.tags) or "none"))
    if picks.ask:
        out.append("  Only with your OK: " + ", ".join(picks.ask))
    if picks.times:
        out.append(f"  Time:              {picks.times.words()}")
    if picks.auto:
        out.append("  New names, added now (new_names: auto): "
                   + ", ".join(f"{a['name']} ({a['kind']})" for a in picks.auto))
    if picks.new_names:
        out.append("  New names waiting for your OK: "
                   + "; ".join(f"{n['name']} ({n['kind']}: {n['why'] or 'no reason given'})" for n in picks.new_names))
    if picks.dropped:
        out.append("  Left out by the checks: " + "; ".join(picks.dropped))
    if based_on:
        out.append(f"  Based on the recipe as saved at {based_on}")
    return out
