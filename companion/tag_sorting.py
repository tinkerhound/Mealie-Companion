"""Sort the tags already in Mealie once: keep, merge into a clean name, or remove.

    companion tags sort  ->  Mealie tags (+ example recipes)  ->  plain matching first  ->
    AI for the rest (in batches)  ->  mechanical checks  ->  proposal in tags.yml

Nothing in Mealie changes here. The result is written into ``tags.yml`` as a proposal
(``sorting: proposed``); tag clean-up acts only after the owner has read it and set
``sorting: reviewed``.

Rules the checks enforce, whatever the AI says:
* A tag that matches a name on the word list (ignoring case, plural, dashes) is never
  removed: same spelling = nothing to do, other spelling = merge into the list name.
* A merge must point at a name on the word list, a category, or an existing tag that is kept.
* Names in one ``separate`` group are never merged into each other (Cocktail is not Drink):
  such a merge becomes a keep.
* Companion's own tags (the AI tag and the review tag) and names on ``never`` are left alone.
* A tag the AI did not answer for, or answered for in a way that breaks a rule, is left
  alone and reported; it is not guessed.

Without an AI only the plain matching is done. Every other name is ``unsorted``: it is in no list of tags.yml, so nothing
happens to it, and the owner can choose on the page Tidy old tags. What was chosen before stays.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Callable, Iterable

from .ai import AiClient
from .history import TAGS_SORTED, ActivityLog
from .log import get_logger
from .store import read_json, utc_now, write_json
from .tagsettings import TAGS_FILE, TagSettings, load, locked, name_key, parse, save

log = get_logger("tags")

BATCH = 40  # tags per AI request
EXAMPLES = 3  # recipe names sent with each tag
MAX_REPLY_TOKENS = 4096

KEEP, MERGE, REMOVE = "keep", "merge", "remove"

TASK = (
    "You tidy the tags of a home recipe collection in the Mealie app. The data has "
    "'existingTags' (each with how many recipes use it and a few example recipe names), "
    "'wordList' (the clean tag names the owner wants) and 'categories' (course names, used "
    "separately). For EVERY existing tag, answer once with an action:\n"
    "- 'keep': a useful tag someone would filter recipes by (an ingredient, flavour, diet, "
    "occasion, season, style). Keep it even if it is not on the word list.\n"
    "- 'merge': it means the same as a name on the word list, a category, or another existing "
    "tag you keep: a plural, a different spelling, or a SYNONYM (for example 'Beverage' and "
    "'Drink', 'Starter' and 'Appetizer', 'Gluten-less' and 'Gluten Free'). Put that name in "
    "'into', spelled exactly as given. Check every tag for a synonym on the word list or the "
    "categories before you keep it.\n"
    "- 'remove': junk that does not help find recipes: words copied from a website (like "
    "'Recipe'), parts of a recipe title, or words that only make sense inside one recipe's name.\n"
    "Similar is not the same: a narrower kind or a related but different thing is NOT a synonym, "
    "so keep it (for example 'Cocktail' is not 'Drink', 'Cookies' is not 'Dessert'). A kind of "
    "dish (Cookies, Cake, Pie) is a useful tag. Never merge two names that are in the same "
    "'keepApart' group. 'meanings' explains some names.\n"
    "When unsure, choose 'keep'. Give a short reason in 'why'. Use the tag names exactly as given."
)

CATEGORY_TASK = (
    "You tidy the categories of a home recipe collection in the Mealie app. Here a category "
    "means only the COURSE: what kind of dish it is. 'courses' is the owner's list. The data "
    "has 'existingCategories' (each with how many recipes use it and a few example recipe "
    "names). For EVERY existing category, answer once with an action:\n"
    "- 'merge': it means exactly the same as a course: a plural, another spelling or a synonym "
    "(for example 'Beverages' and 'Drink', 'Entree' and 'Main'). Put the course in 'into'.\n"
    "- 'tag': it is not a course but a narrower kind, a style, a cuisine or an occasion (for "
    "example 'Cocktail' is a kind of Drink, 'Cookies' a kind of Dessert, 'Italian' a cuisine). "
    "It becomes a tag with the same name. Put the course its recipes belong to in 'into', or "
    "an empty string if no course fits.\n"
    "- 'keep': it is a real course that is missing from 'courses' (for example 'Appetizer'). "
    "'into' is an empty string.\n"
    "- 'remove': junk that does not help find recipes (website words, parts of a recipe title).\n"
    "Similar is not the same: merge only when the meaning is the same. Never merge two names "
    "that are in the same 'keepApart' group; use 'tag' instead. 'meanings' explains some names. "
    "When unsure, choose 'tag'. Give a short reason in 'why'. Use the names exactly as given."
)
TO_TAG = "tag"


SORT_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["tags"],
    "properties": {
        "tags": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["name", "action", "into", "why"],
                "properties": {
                    "name": {"type": "string"},
                    "action": {"type": "string", "enum": [KEEP, MERGE, REMOVE]},
                    "into": {"type": "string"},
                    "why": {"type": "string"},
                },
            },
        },
    },
}


@dataclass
class Decision:
    name: str
    action: str  # keep, merge, remove, or "" = left alone
    into: str = ""
    why: str = ""
    by: str = "ai"  # "ai" or "match" (plain name matching, no AI)
    recipes: int = 0


@dataclass
class SortResult:
    decisions: list[Decision] = field(default_factory=list)
    left_alone: list[Decision] = field(default_factory=list)  # with the reason in why
    skipped: list[str] = field(default_factory=list)  # Companion's own tags, never-list names
    clean: list[str] = field(default_factory=list)  # already spelled exactly as on the word list
    model: str = ""
    unsorted: list[Decision] = field(default_factory=list)  # without an AI: for the owner to decide
    before: list[str] = field(default_factory=list)  # without an AI: merged or removed by an earlier list, which stays
    without_ai: bool = False

    def of(self, action: str) -> list[Decision]:
        return [d for d in self.decisions if d.action == action]


def _examples(recipes: Iterable[dict], key: str = "tags") -> dict[str, list[str]]:
    """Tag (or category) id -> a few recipe names using it."""
    out: dict[str, list[str]] = {}
    for r in recipes:
        for t in r.get(key) or []:
            names = out.setdefault(t.get("id"), [])
            if len(names) < EXAMPLES:
                names.append(r.get("name") or "")
    return out


def sort_tags(ai: AiClient | None, tags: list[dict], recipes: Iterable[dict], settings: TagSettings, *,
              own_tags: Iterable[str] = ()) -> SortResult:
    """Decide keep / merge / remove for every existing tag. ``ai`` None: only by the rules. Raises AiUnavailable / AiBadReply."""
    result = SortResult(without_ai=ai is None)
    own = {name_key(n) for n in own_tags if n}
    # The word list without earlier sorting results, so sorting again looks at those tags anew.
    # Without the AI nothing would decide about those anew, so they stay.
    vocab = {name_key(n): n for n in (replace(settings, keep=()) if ai else settings).vocabulary()}
    before = set() if ai else {name_key(n) for n in (*settings.merge, *settings.remove)}
    cats = {name_key(n): n for n in settings.category_choices()}
    examples = _examples(recipes)

    for_ai: list[dict] = []
    for tag in sorted(tags, key=lambda t: t["name"].casefold()):
        name = tag["name"]
        key = name_key(name)
        count = int(tag.get("recipeCount") or 0)
        if key in own or settings.is_blocked(name) or settings.is_by_hand(name):
            result.skipped.append(name)
        elif key in before:
            result.before.append(name)
        elif key in vocab:
            if vocab[key] == name:
                result.clean.append(name)
                continue
            result.decisions.append(Decision(name, MERGE, vocab[key], "same name as on the word list",
                                             by="match", recipes=count))
        else:
            for_ai.append({"name": name, "recipes": count, "examples": examples.get(tag.get("id"), [])})

    if ai is None:
        _by_the_rules(result, for_ai, cats, vocab)
        return result
    data_lists = {"wordList": list(vocab.values()), "categories": list(cats.values()),
                  **_hints(settings)}
    replies: dict[str, dict] = {}
    for start in range(0, len(for_ai), BATCH):
        batch = for_ai[start:start + BATCH]
        reply = ai.ask(TASK, {"existingTags": batch, **data_lists}, SORT_SCHEMA, schema_name="tag_sorting",
                       max_tokens=MAX_REPLY_TOKENS)
        result.model = reply.model
        for item in reply.data["tags"]:
            replies.setdefault(name_key(item["name"]), item)  # the first answer for a name counts

    kept = {name_key(t["name"]) for t in for_ai
            if (replies.get(name_key(t["name"])) or {}).get("action") == KEEP}
    targets = {**{name_key(n): n for n in vocab.values()}, **cats}
    targets.update({name_key(t["name"]): t["name"] for t in for_ai if name_key(t["name"]) in kept})
    for t in for_ai:
        name, count = t["name"], t["recipes"]
        item = replies.get(name_key(name))
        if item is None:
            result.left_alone.append(Decision(name, "", why="the AI did not answer for it", recipes=count))
            continue
        action, why = item["action"], item["why"].strip()
        into = item["into"].strip()
        if action == MERGE:
            target = targets.get(name_key(into))
            if not into or target is None:
                result.left_alone.append(Decision(name, "", why=f"the AI wanted to merge it into {into!r}, "
                                                  "which is not on the list or kept", recipes=count))
                continue
            if target == name:  # "merge into itself" = keep; another spelling is a real merge
                action, target = KEEP, ""
            elif settings.kept_apart(name, target):
                action, target, why = KEEP, "", f"kept apart from {target} (separate)"
            result.decisions.append(Decision(name, action, target, why, recipes=count))
        else:
            result.decisions.append(Decision(name, action, "", why, recipes=count))

    _fold_near_duplicates(result, cats)

    # A name something merges into is never removed.
    into = {name_key(d.into) for d in result.decisions if d.action == MERGE}
    for d in result.decisions:
        if d.action == REMOVE and name_key(d.name) in into:
            d.action, d.why = KEEP, "other tags merge into it"
    return result


def _by_the_rules(result: SortResult, others: list[dict], cats: dict[str, str], vocab: dict[str, str]) -> None:
    """The names that are not on the word list, without an AI: one that has several spellings becomes one, the rest is for the owner."""
    listed = {_looser(n): n for n in vocab.values()}
    for t in others:
        into = listed.get(_looser(t["name"])) if name_key(t["name"]) not in cats else None
        result.decisions.append(Decision(t["name"], MERGE if into else KEEP, into or "", "same name as on the word list" if into else "", by="match", recipes=t["recipes"]))
    _fold_near_duplicates(result, cats)
    _fold_near_duplicates(result, {}, _looser, leave=set(cats))
    into = {d.into for d in result.of(MERGE)}
    alone = [d for d in result.of(KEEP) if d.name not in into or name_key(d.name) in cats]
    result.decisions = [d for d in result.decisions if d not in alone]
    for d in result.of(KEEP):
        d.why = "its other spellings merge into it"
    for d in alone:
        if name_key(d.name) in cats:  # tag_cleanup does this with any tag, so it is not "stays as it is"
            result.left_alone.append(Decision(d.name, "", why=f"has the name of the category {cats[name_key(d.name)]}: tidying makes it that category", recipes=d.recipes))
        else:
            result.unsorted.append(Decision(d.name, "", recipes=d.recipes))


def _looser(name: str) -> str:
    """``name_key``, and also the same with or without accents and spaces, with "&" for "and", and "potatoes" for "potato". The owner checks the list."""
    plain = "".join(c for c in unicodedata.normalize("NFKD", name) if not unicodedata.combining(c)).replace("&", " and ")
    return re.sub(r"\s+", "", name_key(re.sub(r"oes$", "o", plain.strip(), flags=re.I)))


def _hints(settings: TagSettings) -> dict:
    return {"keepApart": [list(g) for g in settings.separate], "meanings": dict(settings.meanings)}


def _fold_near_duplicates(result: SortResult, cats: dict[str, str], key_of: Callable[[str], str] = name_key, leave: Iterable[str] = ()) -> None:
    """Kept tags that are the same name ("Drink" / "Drinks", or a category spelled another way)
    become one: the category spelling wins, then the tag on most recipes, then the shorter name."""
    groups: dict[str, list[Decision]] = {}
    for d in result.decisions:
        if d.action == KEEP and name_key(d.name) not in leave:
            groups.setdefault(key_of(d.name), []).append(d)
    for key, group in groups.items():
        category = cats.get(key)
        if category is not None:
            winner_name = category
        else:
            winner_name = sorted(group, key=lambda d: (-d.recipes, len(d.name), d.name))[0].name
        for d in group:
            if d.name != winner_name:
                d.action, d.into, d.by = MERGE, winner_name, "match"
                d.why = f"same name as {winner_name}"
    # No chains: a merge into a name that is now merged itself points at the final name.
    final = {name_key(d.name): d.into for d in result.decisions if d.action == MERGE}
    for d in result.decisions:
        if d.action == MERGE and name_key(d.into) in final and final[name_key(d.into)] != d.into:
            d.into = final[name_key(d.into)]


def apply_to_settings(settings: TagSettings, result: SortResult) -> TagSettings:
    """The settings with this sorting as a proposal. Earlier entries for the same names are
    replaced; entries for other names (for example added by hand) stay."""
    sorted_keys = {name_key(d.name) for d in result.decisions}
    keep = [n for n in settings.keep if name_key(n) not in sorted_keys]
    remove = [n for n in settings.remove if name_key(n) not in sorted_keys]
    merge = {k: v for k, v in settings.merge.items() if name_key(k) not in sorted_keys}
    for d in result.decisions:
        if d.action == KEEP:
            keep.append(d.name)
        elif d.action == REMOVE:
            remove.append(d.name)
        elif d.action == MERGE:
            merge[d.name] = d.into
    # A merge target that is a category (not a tag yet) becomes a tag the AI may use.
    known = {name_key(n) for n in list(settings.vocabulary()) + keep}
    for target in merge.values():
        if name_key(target) not in known:
            keep.append(target)
            known.add(name_key(target))
    return replace(settings, keep=tuple(keep), remove=tuple(remove), merge=merge, sorting="proposed")


def describe(result: SortResult) -> list[str]:
    """Lines for the command's output."""
    lines: list[str] = []

    def section(title: str, items: list[Decision], fmt) -> None:
        if items:
            lines.append(f"{title} ({len(items)}):")
            lines.extend(f"  {fmt(d)}" for d in items)

    uses = lambda d: f"{d.recipes} recipe{'s' if d.recipes != 1 else ''}"  # noqa: E731
    section("Keep", result.of(KEEP), lambda d: f"{d.name}  ({uses(d)})")
    section("Merge", result.of(MERGE), lambda d: f"{d.name} -> {d.into}  ({uses(d)}; {d.why})")
    section("Remove", result.of(REMOVE), lambda d: f"{d.name}  ({uses(d)}; {d.why})")
    section("Left alone", result.left_alone, lambda d: f"{d.name}  ({d.why})")
    section("Not sorted, stays as it is", result.unsorted, lambda d: f"{d.name}  ({uses(d)})")
    if result.before:
        lines.append(f"As on your list from before: {', '.join(result.before)}")
    if result.clean:
        lines.append(f"Already on the word list: {', '.join(result.clean)}")
    if result.skipped:
        lines.append(f"Not sorted (Companion's own, only by hand, or on your never list): {', '.join(result.skipped)}")
    if not (result.decisions or result.left_alone or result.unsorted or result.before):
        lines.append("Nothing to sort: every tag is already a clean name.")
    return lines


# --- categories --------------------------------------------------------------------------

CATEGORY_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["categories"],
    "properties": {
        "categories": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["name", "action", "into", "why"],
                "properties": {
                    "name": {"type": "string"},
                    "action": {"type": "string", "enum": [MERGE, TO_TAG, KEEP, REMOVE]},
                    "into": {"type": "string"},
                    "why": {"type": "string"},
                },
            },
        },
    },
}


def _counts(recipes: list[dict], key: str) -> dict[str, int]:
    out: dict[str, int] = {}
    for r in recipes:
        for item in r.get(key) or []:
            out[item.get("id")] = out.get(item.get("id"), 0) + 1
    return out


def sort_categories(ai: AiClient | None, categories: list[dict], recipes: Iterable[dict],
                    settings: TagSettings) -> SortResult:
    """Decide for every existing category: clean (a course), merge into a course, become a tag
    (``tag``, with the course its recipes get), keep (a new course) or remove.

    Rules the checks enforce: a category spelled like a course is never sent to the AI; a merge
    or a course for a tag must be on the course list; names kept apart are never merged (the
    merge becomes a tag). ``ai`` None: only those spelled like a course. Raises AiUnavailable / AiBadReply.
    """
    recipes = list(recipes)
    result = SortResult(without_ai=ai is None)
    before = set() if ai else {name_key(n) for n in (*settings.category_merge, *settings.category_to_tag, *settings.category_remove)}
    courses = {name_key(n): n for n in settings.category_choices()}
    examples = _examples(recipes, "recipeCategory")
    counts = _counts(recipes, "recipeCategory")
    for_ai: list[dict] = []
    for cat in sorted(categories, key=lambda c: c["name"].casefold()):
        name, key = cat["name"], name_key(cat["name"])
        count = counts.get(cat.get("id"), 0)
        if settings.is_blocked(name):
            result.skipped.append(name)
        elif key in before:
            result.before.append(name)
        elif key in courses:
            if courses[key] == name:
                result.clean.append(name)
            else:
                result.decisions.append(Decision(name, MERGE, courses[key], "same name as a course",
                                                 by="match", recipes=count))
        else:
            for_ai.append({"name": name, "recipes": count, "examples": examples.get(cat.get("id"), [])})

    if ai is None:
        result.unsorted = [Decision(c["name"], "", recipes=c["recipes"]) for c in for_ai]
        return result
    replies: dict[str, dict] = {}
    if for_ai:
        reply = ai.ask(CATEGORY_TASK, {"existingCategories": for_ai, "courses": list(courses.values()),
                                       **_hints(settings)},
                       CATEGORY_SCHEMA, schema_name="category_sorting", max_tokens=MAX_REPLY_TOKENS)
        result.model = reply.model
        for item in reply.data["categories"]:
            replies.setdefault(name_key(item["name"]), item)

    for c in for_ai:
        name, count = c["name"], c["recipes"]
        item = replies.get(name_key(name))
        if item is None:
            result.left_alone.append(Decision(name, "", why="the AI did not answer for it", recipes=count))
            continue
        action, why, into = item["action"], item["why"].strip(), item["into"].strip()
        course = courses.get(name_key(into)) if into else ""
        if action in (MERGE, TO_TAG) and course is None:
            result.left_alone.append(Decision(name, "", why=f"the AI named the course {into!r}, which is not "
                                              "on the course list", recipes=count))
            continue
        if action == MERGE:
            if not course:
                result.left_alone.append(Decision(name, "", why="the AI wanted to merge it but named no course",
                                                  recipes=count))
                continue
            if settings.kept_apart(name, course):
                action, why = TO_TAG, f"kept apart from {course} (separate): becomes a tag"
        elif action in (KEEP, REMOVE):
            course = ""
        result.decisions.append(Decision(name, action, course, why, recipes=count))
    return result


def apply_categories(settings: TagSettings, result: SortResult) -> TagSettings:
    """The settings with this category sorting added (a proposal, like the tag sorting).
    Earlier entries for the same names are replaced; others stay."""
    done = {name_key(d.name) for d in result.decisions}
    merge = {k: v for k, v in settings.category_merge.items() if name_key(k) not in done}
    to_tag = {k: v for k, v in settings.category_to_tag.items() if name_key(k) not in done}
    remove = [n for n in settings.category_remove if name_key(n) not in done]
    categories = list(settings.categories)
    keep = list(settings.keep)
    known = {name_key(n) for n in settings.vocabulary()}
    for d in result.decisions:
        if d.action == MERGE:
            merge[d.name] = d.into
        elif d.action == TO_TAG:
            to_tag[d.name] = d.into
            if name_key(d.name) not in known:  # the new tag is one the AI may use
                keep.append(d.name)
                known.add(name_key(d.name))
        elif d.action == KEEP and name_key(d.name) not in {name_key(c) for c in categories}:
            categories.append(d.name)
        elif d.action == REMOVE:
            remove.append(d.name)
    return replace(settings, categories=tuple(categories), keep=tuple(keep), category_merge=merge,
                   category_to_tag=to_tag, category_remove=tuple(remove), sorting="proposed")


def describe_categories(result: SortResult) -> list[str]:
    lines: list[str] = []
    uses = lambda d: f"{d.recipes} recipe{'s' if d.recipes != 1 else ''}"  # noqa: E731

    def section(title, items, fmt):
        if items:
            lines.append(f"{title} ({len(items)}):")
            lines.extend(f"  {fmt(d)}" for d in items)

    section("Merge into a course", result.of(MERGE), lambda d: f"{d.name} -> {d.into}  ({uses(d)}; {d.why})")
    section("Becomes a tag", result.of(TO_TAG),
            lambda d: f"{d.name}  (recipes get the course {d.into or 'none'}; {uses(d)}; {d.why})")
    section("Keep as a new course", result.of(KEEP), lambda d: f"{d.name}  ({uses(d)}; {d.why})")
    section("Remove", result.of(REMOVE), lambda d: f"{d.name}  ({uses(d)}; {d.why})")
    section("Left alone", result.left_alone, lambda d: f"{d.name}  ({d.why})")
    section("Not sorted, stays as it is", result.unsorted, lambda d: f"{d.name}  ({uses(d)})")
    if result.before:
        lines.append(f"As on your list from before: {', '.join(result.before)}")
    if result.clean:
        lines.append(f"Already courses: {', '.join(result.clean)}")
    if result.skipped:
        lines.append(f"Not sorted (on your never list): {', '.join(result.skipped)}")
    if not (result.decisions or result.left_alone or result.clean or result.unsorted or result.before):
        lines.append("No categories in Mealie yet.")
    return lines


# --- saving ------------------------------------------------------------------------------------

NOTES_FILE = "tag-sorting.json"  # why the AI sorted each name as it did, for the review on the web page


class AlreadyReviewed(Exception):
    """The owner marked the sorting as reviewed while the AI was working."""


def save_proposal(data_dir: Path, before: TagSettings, cat_result: SortResult, result: SortResult, *, by: str) -> bool:
    """Write both results into tags.yml as a proposal. ``before``: the settings the AI was asked
    with. False if there is nothing to write. Raises AlreadyReviewed, TagSettingsError."""
    if not any(r.decisions or r.unsorted for r in (result, cat_result)):
        return False
    with locked(data_dir):
        # Read again: the AI took a while, and the owner may have edited the file since.
        latest = load(data_dir)
        if latest.sorting == "reviewed" and before.sorting != "reviewed":
            raise AlreadyReviewed()
        new = apply_categories(apply_to_settings(latest, result), cat_result)
        parse(new.to_data(), Path(data_dir) / TAGS_FILE)  # the same checks as when the file is read
        save(data_dir, new)
    old = sorting_notes(data_dir) if result.without_ai else {}  # what was sorted before stays, and so does why
    earlier = {kind: old[kind] if isinstance(old.get(kind), dict) else {} for kind in ("tags", "categories")}
    write_json(Path(data_dir) / NOTES_FILE, {
        "at": utc_now().isoformat(), "model": result.model or cat_result.model,
        "tags": earlier["tags"] | {d.name: {"why": d.why, "recipes": d.recipes} for d in result.decisions},
        "categories": earlier["categories"] | {d.name: {"why": d.why, "recipes": d.recipes} for d in cat_result.decisions},
        **({"withoutAi": True, "unsorted": {"tags": {d.name: d.recipes for d in result.unsorted},
                                            "categories": {d.name: d.recipes for d in cat_result.unsorted}}} if result.without_ai else {}),
        "leftAlone": [{"name": d.name, "why": d.why} for d in cat_result.left_alone + result.left_alone]})
    ActivityLog(data_dir).add(TAGS_SORTED, by=by, model=result.model,
                              keep=len(result.of(KEEP)), merge=len(result.of(MERGE)),
                              remove=len(result.of(REMOVE)), leftAlone=len(result.left_alone),
                              categoriesMerge=len(cat_result.of(MERGE)), categoriesToTag=len(cat_result.of(TO_TAG)),
                              categoriesKeep=len(cat_result.of(KEEP)), categoriesRemove=len(cat_result.of(REMOVE)))
    return True


def sorting_notes(data_dir: Path) -> dict:
    """What ``save_proposal`` noted; empty if there is nothing usable."""
    try:
        notes = read_json(Path(data_dir) / NOTES_FILE)
    except (OSError, ValueError):
        return {}
    return notes if isinstance(notes, dict) else {}
