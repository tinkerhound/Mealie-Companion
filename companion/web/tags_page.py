"""The Tags pages: options, the tag list, the owner's custom tags, and the check of the AI's sorting.

Everything here is about ``tags.yml`` and works on ``TagSettings``: what the forms show, and a sent
form turned into new settings. Reading, checking and saving the file is ``Site.tags`` / ``save_tags``.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import replace
from typing import Any, Iterable, Mapping

from ..tagsettings import (DEFAULT_CATEGORIES, OPTIONS, OWN_GROUP, TagSettings, claims_diet, name_key, parse)
from ..plain_words import HELP, plain
from .settings_page import in_words as settings_in_words

MENU = [
    {"slug": "options", "page": "tags_options", "name": "Options", "about": "What the AI may do with tags and categories."},
    {"slug": "list", "page": "tags_list", "name": "Tag list", "about": "The tags the AI may choose from."},
    {"slug": "custom", "page": "tags_own", "name": "Your own tags", "about": "Make up a tag, and tell the AI when it fits."},
    {"slug": "existing", "page": "tags_existing", "name": "Tidy old tags",
     "about": "Keep, merge or remove the tags that were already in Mealie."},
]
ABOUT = {m["page"]: m["about"] for m in MENU}

# --- options --------------------------------------------------------------------------------------

SHOWN = [o for o in OPTIONS if o.key != "sorting"]  # that one is the button on "Tidy old tags"
MORE = {"holidays_as_categories", "cuisine_as_categories", "quick_minutes", "quick_prep_minutes", "easy_minutes",
        "easy_ingredients", "weeknight_minutes", "new_names_per_day"}
ORDER = ("write", "new_names", "max_tags", "max_categories", "existing_recipes")
TIDYING = ("TAG_CLEANUP", "TIDY_WITHOUT_AI_TAGS", "existing_recipes")  # the second part of the page; the rest is about new recipes
_BY_KEY = {o.key: o for o in OPTIONS}
_KEYS = re.compile(r"\b(" + "|".join(sorted((k for k in _BY_KEY if "_" in k), key=len, reverse=True)) + r")\b")


def in_words(text: str) -> str:
    return settings_in_words(_KEYS.sub(lambda m: f"\u201c{_BY_KEY[m.group(1)].label}\u201d", text))


def option_fields(settings: TagSettings, *, typed: Mapping[str, Any] | None = None,
                  errors: Mapping[str, str] | None = None) -> list[dict[str, Any]]:
    """The options of tags.yml, in the same shape as ``settings_page.fields``."""
    out = []
    for o in sorted(SHOWN, key=lambda o: ORDER.index(o.key) if o.key in ORDER else len(ORDER)):
        value = (typed or {}).get(o.key, getattr(settings, o.key))
        out.append({"key": o.key, "label": o.label, "help": in_words(HELP.get(o.key, o.help)), "choices": o.choices, **plain(o.key, o.choices),
                    "value": str(value).lower() if o.kind == "bool" else str(value),
                    "kind": o.kind if o.kind in ("bool", "choice") else "text", "mode": "numeric", "saved": False,
                    "more": o.key in MORE, "error": (errors or {}).get(o.key, "")})
    return out


def read_options(form: Mapping[str, str]) -> dict[str, Any]:
    """What was typed, as ``tagsettings.parse`` wants it. A number with a mistake stays text."""
    out: dict[str, Any] = {}
    for o in SHOWN:
        if o.kind == "bool":
            out[o.key] = form.get(o.key) == "true"
        elif o.key in form:
            text = form[o.key].strip()
            out[o.key] = int(text) if o.kind == "int" and re.fullmatch(r"[0-9]{1,6}", text) else text
    return out


def with_options(settings: TagSettings, typed: Mapping[str, Any]) -> TagSettings:
    """Raises TagSettingsError with every mistake."""
    return parse({**settings.to_data(), **typed})


def by_option(problems: Iterable[str]) -> tuple[dict[str, str], list[str]]:
    """(message per option, the others)."""
    errors, other = {}, []
    for problem in problems:
        key = problem.split(" ", 1)[0]
        if key in _BY_KEY and key not in errors:
            errors[key] = f"\u201c{_BY_KEY[key].label}\u201d{in_words(problem[len(key):])}"
        else:
            other.append(in_words(problem))
    return errors, other


# --- the tag list ------------------------------------------------------------------------------------

GROUP_NAMES = {"approved": "New names you approved"}
KEPT = "Already in Mealie"


def tag_groups(settings: TagSettings) -> list[dict[str, Any]]:
    """Every tag that can be switched on or off; the owner's own ones have their own page."""
    seen = {name_key(n) for n in (*settings.own(), *settings.by_hand)}
    out = []
    groups = [(GROUP_NAMES.get(g, g[:1].upper() + g[1:]), names) for g, names in settings.tags.items() if g != OWN_GROUP]
    for title, names in [*groups, (KEPT, settings.keep)]:
        tags = []
        for n in names:
            if name_key(n) not in seen:
                seen.add(name_key(n))
                meaning = next((m for k, m in settings.meanings.items() if name_key(k) == name_key(n)), "")
                tags.append({"name": n, "on": not settings.is_blocked(n), "meaning": in_words(meaning)})
        if tags:
            out.append({"title": title, "tags": tags, "on": sum(t["on"] for t in tags)})
    return out


def with_switched(settings: TagSettings, on: Iterable[str]) -> TagSettings:
    """``on``: the tags left on. The others on the page go on the never list: the AI does not use
    or suggest them, and recipes that have them keep them."""
    wanted = {name_key(n) for n in on}
    shown = [t["name"] for g in tag_groups(settings) for t in g["tags"]]
    turned_on = {name_key(n) for n in shown if name_key(n) in wanted and settings.is_blocked(n)}
    off = tuple(n for n in shown if name_key(n) not in wanted and not settings.is_blocked(n))
    return replace(settings, never=tuple(n for n in settings.never if name_key(n) not in turned_on) + off,
                   remove=tuple(n for n in settings.remove if name_key(n) not in turned_on))


# --- custom tags (the group "own" in tags.yml) --------------------------------------------------------------------------------------------

AUTO, ASK, HAND = "auto", "ask", "hand"
MODES = {AUTO: "The AI adds it", ASK: "The AI asks first", HAND: "Only by hand"}
MAX_NAME, MAX_MEANING = 30, 200


class TagProblem(Exception):
    """Something for the person to read about what they typed."""


def own_tags(settings: TagSettings) -> list[dict[str, Any]]:
    out = []
    for n in settings.own():
        mode = HAND if settings.is_by_hand(n) else ASK if settings.asks_first(n) else AUTO
        out.append({"name": n, "mode": mode, "word": MODES[mode], "off": settings.is_blocked(n),
                    "meaning": settings.own_meaning(n), "diet": claims_diet(n, settings.own_meaning(n))})
    return out


def _without(names: Iterable[str], key: str) -> tuple[str, ...]:
    return tuple(n for n in names if name_key(n) != key)


def _line(text: str) -> str:
    return " ".join("".join(ch if ch.isprintable() else " " for ch in text).split())


def read_own(form: Mapping[str, str]) -> dict[str, str]:
    mode = form.get("mode", AUTO)
    return {"name": _line(form.get("name", "")), "meaning": _line(form.get("meaning", "")),
            "mode": mode if mode in MODES else ASK}


def with_own(settings: TagSettings, tag: Mapping[str, str], *, new: bool, reserved: Iterable[str] = ()) -> TagSettings:
    """The settings with this own tag added (``new``) or changed. ``reserved``: Companion's own tags."""
    name, meaning, mode = tag["name"], tag["meaning"], tag["mode"]
    key = name_key(name)
    old = next((n for n in settings.own() if name_key(n) == key), None)
    if not name or not any(ch.isalpha() for ch in name) or len(key) < 2:
        raise TagProblem("Give the tag a name.")
    if len(name) > MAX_NAME:
        raise TagProblem(f"That name is too long: at most {MAX_NAME} characters.")
    if len(meaning) > MAX_MEANING:
        raise TagProblem(f"Keep \u201cWhen does it fit?\u201d under {MAX_MEANING} characters.")
    if new and old:
        raise TagProblem(f"You already have the tag {old}.")
    if not new and not old:
        raise TagProblem(f"The tag {name} is not on your list any more.")
    if key in {name_key(n) for n in reserved if n}:
        raise TagProblem(f"Companion uses the tag {name} itself.")
    if any(name_key(c) == key for c in settings.category_choices()):
        raise TagProblem(f"{name} is already a category.")
    if any(name_key(n) == key for g, names in settings.tags.items() if g != OWN_GROUP for n in names):
        raise TagProblem(f"{name} is already on the tag list" + (", but switched off." if settings.is_blocked(name) else "."))
    if mode != HAND and not meaning:
        raise TagProblem("Tell the AI when the tag fits, or choose \u201cOnly by hand\u201d.")
    name = old or name
    tags = dict(settings.tags)
    tags[OWN_GROUP] = settings.own() if old else settings.own() + (name,)
    meanings = {k: v for k, v in settings.meanings.items() if name_key(k) != key}
    if meaning:
        meanings[name] = meaning
    if mode == AUTO and claims_diet(name, meaning):
        mode = ASK
    return replace(
        settings, tags=tags, meanings=meanings,
        keep=_without(settings.keep, key), remove=_without(settings.remove, key), never=_without(settings.never, key),
        merge={k: v for k, v in settings.merge.items()
               if name_key(k) != key and (mode != HAND or name_key(v) != key)},
        ask_first=_without(settings.ask_first, key) + ((name,) if mode == ASK else ()),
        by_hand=_without(settings.by_hand, key) + ((name,) if mode == HAND else ()))


def without_own(settings: TagSettings, name: str) -> TagSettings:
    """Off the list. Recipes keep the tag, and the AI no longer knows it."""
    key = name_key(name)
    own = _without(settings.own(), key)
    if own == settings.own():
        raise TagProblem(f"The tag {name} is not on your list any more.")
    tags = {g: n for g, n in settings.tags.items() if g != OWN_GROUP}
    if own:
        tags[OWN_GROUP] = own
    return replace(settings, tags=tags, meanings={k: v for k, v in settings.meanings.items() if name_key(k) != key},
                   ask_first=_without(settings.ask_first, key), by_hand=_without(settings.by_hand, key),
                   merge={k: v for k, v in settings.merge.items() if name_key(v) != key})


# --- existing tags (the AI's sorting) -----------------------------------------------------------------

TAG, CATEGORY = "tag", "category"
KEEP, MERGE, REMOVE, TO_TAG = "keep", "merge", "remove", "tag"
LEAVE = "leave"  # not sorted, because there was no AI: in no list of tags.yml, so nothing happens to it
CHOICES = {TAG: ((KEEP, "Keep"), (MERGE, "Merge into"), (REMOVE, "Remove")),
           CATEGORY: ((KEEP, "Keep"), (MERGE, "Merge into"), (TO_TAG, "Make it a tag"), (REMOVE, "Remove"))}
# In the order to look at them: what changes recipes first.
SECTIONS = ((MERGE, "Merge into another name"), (TO_TAG, "Categories that become a tag"),
            (REMOVE, "Take off recipes"), (LEAVE, "Not sorted: these stay, unless you choose something"), (KEEP, "Keep as they are"))


def rows(settings: TagSettings, notes: Mapping[str, Any]) -> list[dict[str, Any]]:
    """One row for each sorted tag and category: what happens to it, into what, and why."""
    default = {name_key(c) for c in DEFAULT_CATEGORIES}
    found = [(TAG, n, MERGE, into) for n, into in settings.merge.items()]
    found += [(TAG, n, REMOVE, "") for n in settings.remove] + [(TAG, n, KEEP, "") for n in settings.keep]
    found += [(CATEGORY, n, MERGE, into) for n, into in settings.category_merge.items()]
    found += [(CATEGORY, n, TO_TAG, into) for n, into in settings.category_to_tag.items()]
    found += [(CATEGORY, n, REMOVE, "") for n in settings.category_remove]
    found += [(CATEGORY, n, KEEP, "") for n in settings.categories if name_key(n) not in default]
    out = []
    for i, (kind, name, do, into) in enumerate(found):
        about = notes.get("tags" if kind == TAG else "categories")
        note = about.get(name) if isinstance(about, dict) else None
        note = note if isinstance(note, dict) else {}
        out.append({"id": f"r{i}", "kind": kind, "name": name, "do": do, "into": into, "why": str(note.get("why") or ""),
                    "recipes": note.get("recipes"), "choices": CHOICES[kind], "error": ""})
    return out + _unsorted(settings, notes)


def _unsorted(settings: TagSettings, notes: Mapping[str, Any]) -> list[dict[str, Any]]:
    """What was not sorted without an AI and is in no list yet. The id is made of the name: this list can change while tags.yml does not."""
    names = notes.get("unsorted")
    names = names if isinstance(names, dict) else {}
    listed = {name_key(n) for n in (*settings.categories, *settings.category_merge, *settings.category_to_tag, *settings.category_remove)}
    out = []
    for kind, key in ((TAG, "tags"), (CATEGORY, "categories")):
        for name, count in names[key].items() if isinstance(names.get(key), dict) else ():
            if settings.is_blocked(name) or (name_key(name) in listed if kind == CATEGORY else
                                             settings.canonical(name) or settings.is_junk(name) or settings.is_by_hand(name)):
                continue
            out.append({"id": "n" + hashlib.sha256(f"{kind}/{name}".encode()).hexdigest()[:12], "kind": kind, "name": name, "do": LEAVE, "into": "", "why": "",
                        "recipes": count, "choices": ((LEAVE, "Keep"), *CHOICES[kind][1:]), "error": ""})
    return out


def read_rows(shown: list[dict[str, Any]], form: Mapping[str, str]) -> list[dict[str, Any]]:
    """The rows as they were sent. The names come from the settings, never from the form."""
    out = []
    for r in shown:
        do = form.get(f"{r['id']}.do", r["do"])
        out.append({**r, "do": do if do in dict(r["choices"]) else r["do"],
                    "into": _line(form.get(f"{r['id']}.into", r["into"]))})
    return out


def with_rows(settings: TagSettings, sent: list[dict[str, Any]], *, reviewed: bool) -> TagSettings:
    """The settings with these choices; ``reviewed``: they are right, clean-up may use them. A mistake is noted in its row (``error``) and raises TagProblem."""
    def names(kind: str, do: str, before: Iterable[str]) -> tuple[str, ...]:
        now = [r["name"] for r in sent if r["kind"] == kind and r["do"] == do]
        return tuple([n for n in before if n in now] + [n for n in now if n not in before])

    changed = {r["name"] for r in sent if r["kind"] == CATEGORY}
    courses = tuple(c for c in settings.categories if c not in changed)
    kept = [c for c in names(CATEGORY, KEEP, settings.categories)]
    new = replace(
        settings, keep=names(TAG, KEEP, settings.keep), remove=names(TAG, REMOVE, settings.remove),
        merge={r["name"]: r["into"] for r in sent if r["kind"] == TAG and r["do"] == MERGE},
        categories=courses + tuple(kept), category_remove=names(CATEGORY, REMOVE, settings.category_remove),
        category_merge={}, category_to_tag={})
    # One that stays can be merged into: then it goes on the list.
    staying = {kind: {name_key(r["name"]): r["name"] for r in sent if r["kind"] == kind and r["do"] == LEAVE} for kind in (TAG, CATEGORY)}
    bad = False
    merge, category_merge, to_tag, keep, more = {}, {}, {}, list(new.keep), []
    for r in sent:
        name, into, r["error"] = r["name"], r["into"], ""
        if r["do"] not in (MERGE, TO_TAG):
            continue
        if r["kind"] == TAG:
            # A category is fine too: then recipes get the category in place of the tag.
            target = new.canonical(into) or new.canonical_category(into) or staying[TAG].get(name_key(into)) if into else None
            if target is None or target == name:
                r["error"] = ("Fill in the name to merge it into." if not into else "That is the same tag."
                              if target == name else f"{into} is not on the tag list, or it goes away too.")
            else:
                merge[name] = target
                if new.canonical(target) is None and target not in keep:
                    keep.append(target)
        else:
            course = new.canonical_category(into) or staying[CATEGORY].get(name_key(into)) if into else ""
            if course is None or (r["do"] == MERGE and not course):
                r["error"] = f"{into} is not one of your categories." if into else "Fill in the category."
            elif r["do"] == MERGE:
                category_merge[name] = course
                if course == staying[CATEGORY].get(name_key(course)) and course not in more:
                    more.append(course)
            else:
                to_tag[name] = course
                if new.canonical(name) is None and not new.is_blocked(name) and not new.is_junk(name):
                    keep.append(name)
        bad = bad or bool(r["error"])
    if bad:
        raise TagProblem("Not saved yet: see the red lines below.")
    return replace(new, categories=new.categories + tuple(more), merge=merge, category_merge=category_merge, category_to_tag=to_tag, keep=tuple(keep),
                   sorting="reviewed" if reviewed else settings.sorting)


def sections(shown: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The rows by what happens. With mistakes: those rows first."""
    out = []
    for do, title in SECTIONS:
        here = [r for r in shown if r["do"] == do and not (do == TO_TAG and r["kind"] == TAG)]
        if here:
            out.append({"do": do, "title": title, "rows": here, "closed": do == KEEP and not any(r["error"] for r in here)})
    return out
