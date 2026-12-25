"""AI tags settings: ``<data>/tags.yml``.

The word list and the options for AI tags and categories live in one file, not in Docker
settings. ``settings.yml`` keeps only ``AI_TAGS`` (on/off) and ``TAG_CLEANUP`` (the
clean-up mode). The file is written with the defaults on first use; the
owner edits it in any text editor, and later the Companion web page edits the same file.

``OPTIONS`` describes every simple option (type, default, choices, help text). It is the one
source for the defaults, the checks here, and the form on the web page later.

Which existing tags are junk is never guessed per recipe: the AI sorts the tags already in
Mealie once into keep / merge / remove and writes that here as a proposal
(``sorting: proposed``). Tag clean-up acts only after the owner has looked at it and set
``sorting: reviewed``.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

from .options import quoted as _quote
from .plain_words import shown as named
from .store import file_lock, whole, write_text

TAGS_FILE = "tags.yml"

NEW_NAME_MODES = ("approve", "auto", "never")
WRITE_MODES = ("direct", "suggest", "follow-cleanup")
EXISTING_MODES = ("command", "auto", "never")
SORTING_STATES = ("not-sorted", "proposed", "reviewed")


@dataclass(frozen=True)
class Option:
    key: str
    kind: str  # "int", "bool" or "choice"
    default: Any
    label: str
    help: str
    choices: tuple[str, ...] = ()
    minimum: int | None = None
    maximum: int | None = None


OPTIONS: tuple[Option, ...] = (
    Option("max_categories", "int", 2, "Categories per recipe",
           "The most categories the AI gives one recipe.", minimum=1, maximum=5),
    Option("holidays_as_categories", "bool", False, "Holidays as categories",
           "Also use the holiday tags (Christmas, Easter ...) as categories."),
    Option("cuisine_as_categories", "bool", False, "Cuisine as categories",
           "Also use the cuisine tags (Italian, Mexican ...) as categories."),
    Option("max_tags", "int", 6, "Tags per recipe",
           "The most tags the AI adds to one recipe. Tags already on it don't count.",
           minimum=1, maximum=20),
    Option("quick_minutes", "int", 30, "Quick",
           "The tag Quick: ready to eat within this many minutes, waiting included.", minimum=5, maximum=240),
    Option("quick_prep_minutes", "int", 15, "Quick Prep",
           "The tag Quick Prep: at most this many minutes of work, then it cooks, chills or rises by "
           "itself (overnight oats, slow cooker, no-knead bread).", minimum=1, maximum=120),
    Option("easy_minutes", "int", 30, "Easy: minutes of work",
           "The tag Easy is not given when a recipe needs more minutes of work than this.", minimum=5, maximum=240),
    Option("easy_ingredients", "int", 10, "Easy: ingredients",
           "The tag Easy is not given when a recipe has more ingredients than this.", minimum=1, maximum=50),
    Option("weeknight_minutes", "int", 45, "Weeknight",
           "The tag Weeknight is not given when a recipe needs more minutes than this on the evening itself. "
           "An overnight marinade or slow-cooker hours before that don't count.", minimum=5, maximum=240),
    Option("new_names", "choice", "approve", "New tag names",
           "When nothing on the list fits: approve = suggest it and wait for your OK; "
           "auto = create it (up to new_names_per_day); never = only use the list.",
           choices=NEW_NAME_MODES),
    Option("new_names_per_day", "int", 3, "New names per day (auto)",
           "With new_names: auto, the most new tags or categories created in one day.",
           minimum=1, maximum=50),
    Option("write", "choice", "direct", "How tags are written",
           "direct = added to the recipe at once (undo works); suggest = wait for apply; "
           "follow-cleanup = direct when CLEANUP is on, suggest when it is off.",
           choices=WRITE_MODES),
    Option("existing_recipes", "choice", "command", "Tidy the recipes you already have",
           "New recipes are tidied by themselves (see TAG_CLEANUP). Older ones: command = only when "
           "you run: tags tidy (shows everything first); auto = the service does them, a few per "
           "check; never = they stay as they are.",
           choices=EXISTING_MODES),
    Option("sorting", "choice", "not-sorted", "Existing tags sorted",
           "not-sorted = the AI has not sorted the tags already in Mealie; proposed = it has, "
           "check keep / merge / remove below; reviewed = you checked it, clean-up may act.",
           choices=SORTING_STATES),
)
_OPTION = {o.key: o for o in OPTIONS}
_LIST_KEYS = ("categories", "keep", "remove", "never", "category_remove", "ask_first", "by_hand")
_GROUP_KEYS = ("separate", "one_of")
_MAP_KEYS = ("merge", "category_merge", "category_to_tag", "meanings")
_KNOWN_KEYS = set(_OPTION) | set(_LIST_KEYS) | set(_GROUP_KEYS) | set(_MAP_KEYS) | {"tags", "version"}

# The file's layout version. A file without one (made before drinks were added) gets the
# default groups that came later, once, when it is read; the owner's own changes stay.
VERSION = 3
ADDED_IN: dict[int, dict[str, tuple[str, ...]]] = {
    2: {"drink": ("Alcoholic", "Alcohol Optional", "Cocktail", "Mocktail", "Craft Soda")},
    3: {"effort": ("Quick Prep", "Overnight")},
}
# Meanings and 'separate' groups that came later, added the same way.
MEANINGS_IN: dict[int, dict[str, str]] = {
    3: {
        "Easy": "a few simple steps that need no skill or close timing",
        "Quick": "ready to eat soon after you start (see quick_minutes)",
        "Quick Prep": "little work, then it cooks, chills or rises by itself (see quick_prep_minutes)",
        "Overnight": "has to sit overnight, or 6 hours or more, before it is ready",
        "Make Ahead": "made the day before or earlier, then served as it is or only reheated or baked",
        "Weeknight": "a dinner that is fast on the evening itself, even if something was prepared the day "
                     "before or it was in the slow cooker all day",
        "Brunch": "a late-morning meal, such as an egg dish, waffles or a breakfast casserole",
    },
}
SEPARATE_IN: dict[int, tuple[tuple[str, ...], ...]] = {
    3: (("Quick", "Quick Prep"), ("Make Ahead", "Overnight")),
}

DEFAULT_CATEGORIES = ("Breakfast", "Main", "Side", "Soup", "Salad", "Dessert", "Snack", "Drink",
                      "Sauce", "Bread")
DEFAULT_TAGS: dict[str, tuple[str, ...]] = {
    "holiday": ("Christmas", "Easter", "Thanksgiving", "Halloween", "Valentine's Day", "New Year",
                "Birthday", "Canada Day", "Fourth of July", "St. Patrick's Day", "Cinco de Mayo",
                "Mardi Gras", "Mother's Day", "Father's Day", "Game Day", "Hanukkah", "Passover",
                "Lunar New Year", "Diwali", "Eid"),
    "season": ("Spring", "Summer", "Fall", "Winter"),
    "cuisine": ("American", "Canadian", "Southern", "Cajun", "Tex-Mex", "Mexican",
                "Italian", "French", "Greek", "Spanish", "Portuguese", "German", "Polish",
                "Ukrainian", "Hungarian", "Czech", "British", "Irish", "Scandinavian", "Dutch",
                "Mennonite", "Middle Eastern", "Indian", "Chinese", "Japanese", "Korean", "Thai",
                "Vietnamese"),
    "diet": ("Vegetarian", "Vegan", "Gluten Free", "Dairy Free", "Alcohol Free"),
    "drink": ADDED_IN[2]["drink"],
    "effort": ("Easy", "Quick", "Make Ahead", "Slow Cooker", "One Pot", "Freezer Friendly",
               *ADDED_IN[3]["effort"]),
    "main ingredient": ("Chicken", "Beef", "Pork", "Fish", "Seafood", "Pasta", "Rice", "Potato",
                        "Chocolate", "Fruit", "Vegetables"),
    "occasion": ("Weeknight", "Party", "Kid Friendly", "Brunch", "BBQ"),
}
# Names that look alike but must never be merged into each other (one group per line).
DEFAULT_SEPARATE: tuple[tuple[str, ...], ...] = (
    ("Drink", "Cocktail", "Mocktail", "Craft Soda"),
    ("Alcoholic", "Alcohol Free", "Alcohol Optional"),
    *SEPARATE_IN[3],
)
# The AI gives a recipe at most one name from each group.
DEFAULT_ONE_OF: tuple[tuple[str, ...], ...] = (
    ("Alcoholic", "Alcohol Free", "Alcohol Optional"),
)
# Short meanings the AI reads, for names it could get wrong.
DEFAULT_MEANINGS: dict[str, str] = {
    "Drink": "anything you drink, with or without alcohol",
    "Alcoholic": "a drink that contains alcohol",
    "Alcohol Free": "contains no alcohol",
    "Alcohol Optional": "can be made with or without alcohol",
    "Cocktail": "a crafted mixed drink with alcohol",
    "Mocktail": "a crafted mixed drink without alcohol",
    "Craft Soda": "a homemade soda, or a syrup to make one",
    **MEANINGS_IN[3],
}
OWN_GROUP = "own"  # the owner's own tags (the page "Custom tags")
HOLIDAY_GROUP = "holiday"
CUISINE_GROUP = "cuisine"


def _flow(names, indent: int = 4, width: int = 96) -> str:
    """A YAML list in [brackets], wrapped onto more lines when long."""
    items = [_quote(n) for n in names]
    if not items:
        return "[]"
    lines, line = [], "["
    for i, item in enumerate(items):
        piece = item + (", " if i < len(items) - 1 else "]")
        if len(line) + len(piece) > width and line.strip("["):
            lines.append(line.rstrip())
            line = " " * indent
        line += piece
    lines.append(line)
    return "\n".join(lines)


def _groups(key: str, groups) -> list[str]:
    if not groups:
        return [f"{key}: []"]
    return [f"{key}:"] + [f"  - {_flow(g, indent=6)}" for g in groups]


def _pairs(key: str, pairs: dict) -> list[str]:
    if not pairs:
        return [f"{key}: {{}}"]
    return [f"{key}:"] + [f"  {_quote(k)}: {_quote(v)}" for k, v in pairs.items()]


# A group name that YAML reads as the same word without quotes ("yes" would come back as True).
_PLAIN_GROUP = re.compile(r"(?!(?:y|n|yes|no|on|off|true|false|null)$)[a-z]+(?: [a-z]+)*", re.IGNORECASE)


def _value(o: Option, value: Any) -> str:
    return str(value).lower() if o.kind == "bool" else str(value)


def render(settings: "TagSettings") -> str:
    """``tags.yml`` text for these settings, with comments for someone editing it by hand."""
    lines = [
        "# Mealie Companion: AI tags and categories.",
        "# Edit with any text editor; changes are read at the next check.",
        "# AI_TAGS (on/off) and TAG_CLEANUP are in settings.yml. Everything else is here.",
        "",
        "# Categories = what kind of dish (the course).",
        f"categories: {_flow(settings.categories)}",
    ]
    for o in OPTIONS:
        if o.key == "sorting":
            continue
        lines += ["", f"# {o.label}: {o.help}", f"{o.key}: {_value(o, getattr(settings, o.key))}"]
    lines += ["", "# The tags the AI may use, in groups (group names are only for you).",
              "# Add your own: put a name in any group, or start a new group (a new line, two spaces,",
              "# the group name, a colon, then the names in [brackets]).",
              "# Tags already in Mealie are added to 'keep' after the AI sorts them.", "tags:"]
    if not settings.tags:
        lines[-1] += " {}"
    lines += [f"  {group if _PLAIN_GROUP.fullmatch(group) else _quote(group)}: {_flow(names, indent=4)}"
              for group, names in settings.tags.items()]
    lines += ["", "# Short meanings the AI reads, for names it could get wrong. Add your own.",
              *_pairs("meanings", settings.meanings),
              "", "# Names that look alike but are different: never merged into each other.",
              "# One group per line; add a line to keep more names apart.",
              *_groups("separate", settings.separate),
              "", "# A recipe gets at most one name from each group.",
              *_groups("one_of", settings.one_of)]
    sorting = _OPTION["sorting"]
    lines += [
        "",
        "# The tags already in Mealie, sorted by the AI once (a proposal until you review it).",
        f"# {sorting.help}",
        f"sorting: {settings.sorting}",
        "# keep: existing tags the AI may use",
        f"keep: {_flow(settings.keep)}",
        "# merge: \"Drinks\": \"Drink\" = swap Drinks for Drink on every recipe",
    ]
    if settings.merge:
        lines.append("merge:")
        lines += [f"  {_quote(k)}: {_quote(v)}" for k, v in settings.merge.items()]
    else:
        lines.append("merge: {}")
    lines += [
        "# remove: junk tags taken off recipes (see TAG_CLEANUP)",
        f"remove: {_flow(settings.remove)}",
        "",
        "# The categories already in Mealie, sorted at the same time (same review).",
        "# category_merge: \"Beverages\": \"Drink\" = the same course, another name",
        *_pairs("category_merge", settings.category_merge),
        "# category_to_tag: \"Cocktail\": \"Drink\" = not a course: becomes the tag Cocktail, and its",
        "# recipes get the course Drink (\"\" = no course)",
        *_pairs("category_to_tag", settings.category_to_tag),
        "# category_remove: junk categories taken off recipes",
        f"category_remove: {_flow(settings.category_remove)}",
        "",
        "# Names the AI must never use or suggest. A new name you reject is added here.",
        f"never: {_flow(settings.never)}",
        "",
        "# The AI may suggest these, but you OK each one. Names about diets or allergies that Companion",
        "# can't check (Nut Free, Keto) always work like this, also when they are not listed here.",
        f"ask_first: {_flow(settings.ask_first)}",
        "# Only you use these: Companion never adds, merges or removes them.",
        f"by_hand: {_flow(settings.by_hand)}",
        "",
        "# File layout version (leave as it is).",
        f"version: {settings.version}",
        "",
    ]
    return "\n".join(lines)


def default_text() -> str:
    """The first ``tags.yml``."""
    return render(TagSettings())


def name_key(name: str) -> str:
    """Compare tag names loosely: case, spaces, dashes, apostrophes and a plural s ignored.

    "Desserts", "dessert" and " DESSERT " are the same; so are "Gluten-Free" and "gluten free".
    """
    s = re.sub(r"[-_/]+", " ", name.casefold())
    s = re.sub(r"['’]", "", s)
    s = re.sub(r"\s+", " ", s).strip()
    if re.search(r"(ch|sh|x|ss|z)es$", s):
        s = s[:-2]  # peaches -> peach
    elif s.endswith("s") and not s.endswith("ss") and len(s) > 3:
        s = s[:-1]
    if s.endswith("ie") and len(s) > 3:
        s = s[:-2] + "y"  # cookie(s) and berry/berries end up alike
    return s


# The diet tags diets.py checks against the ingredients.
CHECKED_DIETS = DEFAULT_TAGS["diet"]
_AVOIDED = (r"(?:gluten|wheat|dairy|milk|lactose|egg|nut|peanut|soy|fish|shellfish|seafood|sesame|mustard|meat|pork|"
            r"sugar|salt|sodium|carb|alcohol)s?")
_CLAIMS = (r"\b(?:vegan|vegetarian|pescatarian|plant[- ]based|keto\w*|paleo|whole ?30|\w*fodmap|allerg\w*|c(?:o)?eliac|"
           r"\w*intoleran\w*|diabet\w*|halal|kosher|safe|pregnan\w*|low(?:er)?[- ](?:carb|sodium|salt|sugar|fat|calorie)s?|"
           rf"(?:no|without)(?: added| any)? {_AVOIDED}|(?:gluten|dairy|egg|nut|meat|sugar|salt)less)\b")
_CLAIM_NAME = re.compile(rf"free\b|{_CLAIMS}")
_CLAIM_TEXT = re.compile(rf"\b(?:{_AVOIDED}[- ]?|\w+-)free\b|{_CLAIMS}")


def claims_diet(name: str, meaning: str = "") -> bool:
    """True if the name, or what its owner wrote about it, says something about a diet or an
    allergy that Companion cannot check ("Nut Free", "Keto")."""
    if name_key(name) in {name_key(d) for d in CHECKED_DIETS}:
        return False
    return bool(_CLAIM_NAME.search(name_key(name)) or _CLAIM_TEXT.search(meaning.casefold()))


def near_duplicate(a: str, b: str) -> bool:
    return name_key(a) == name_key(b)


class TagSettingsError(Exception):
    """tags.yml cannot be read or has mistakes; every problem is listed."""

    def __init__(self, path: Path, problems: list[str]):
        self.path = path
        self.problems = problems
        super().__init__(f"{path} has problems:\n" + "\n".join(f"  - {p}" for p in problems))


@dataclass(frozen=True)
class TagSettings:
    categories: tuple[str, ...] = DEFAULT_CATEGORIES
    tags: dict = field(default_factory=lambda: {g: tuple(n) for g, n in DEFAULT_TAGS.items()})
    keep: tuple[str, ...] = ()
    merge: dict = field(default_factory=dict)  # variant -> clean name
    remove: tuple[str, ...] = ()
    never: tuple[str, ...] = ()  # names the AI must never use or suggest (rejected names go here)
    separate: tuple[tuple[str, ...], ...] = DEFAULT_SEPARATE
    one_of: tuple[tuple[str, ...], ...] = DEFAULT_ONE_OF
    meanings: dict = field(default_factory=lambda: dict(DEFAULT_MEANINGS))
    category_merge: dict = field(default_factory=dict)  # old category -> course with the same meaning
    category_to_tag: dict = field(default_factory=dict)  # old category -> its course ("" = none); becomes a tag
    category_remove: tuple[str, ...] = ()
    ask_first: tuple[str, ...] = ()  # the AI may suggest these; the owner OKs each one
    by_hand: tuple[str, ...] = ()  # Companion never adds, merges or removes these
    version: int = VERSION
    max_categories: int = 2
    holidays_as_categories: bool = False
    cuisine_as_categories: bool = False
    max_tags: int = 6
    quick_minutes: int = 30
    quick_prep_minutes: int = 15
    easy_minutes: int = 30
    easy_ingredients: int = 10
    weeknight_minutes: int = 45
    new_names: str = "approve"
    new_names_per_day: int = 3
    write: str = "direct"
    existing_recipes: str = "command"
    sorting: str = "not-sorted"

    def vocabulary(self) -> list[str]:
        """Every tag name the AI may use, without near-duplicates, list order kept."""
        out: list[str] = []
        seen: set[str] = set()
        for name in [n for names in self.tags.values() for n in names] + list(self.keep):
            if name_key(name) not in seen and not self.is_blocked(name) and not self.is_by_hand(name):
                seen.add(name_key(name))
                out.append(name)
        return out

    def category_choices(self) -> list[str]:
        out = list(self.categories)
        if self.holidays_as_categories:
            out += self.tags.get(HOLIDAY_GROUP, ())
        if self.cuisine_as_categories:
            out += self.tags.get(CUISINE_GROUP, ())
        return out

    def canonical(self, name: str) -> str | None:
        """The clean name for ``name``: a merge target, or the list entry it nearly matches.
        None when it is not on the list (a new name) or marked for removal."""
        key = name_key(name)
        if self.is_blocked(name) or self.is_by_hand(name):
            return None
        for variant, target in self.merge.items():
            if name_key(variant) == key:
                return target
        if any(name_key(r) == key for r in self.remove):
            return None
        for known in self.vocabulary():
            if name_key(known) == key:
                return known
        return None

    def canonical_category(self, name: str) -> str | None:
        """The category on the list that ``name`` nearly matches (or is merged into), or None
        (a new name, or an old category that becomes a tag or is removed)."""
        key = name_key(name)
        for old, course in self.category_merge.items():
            if name_key(old) == key:
                name, key = course, name_key(course)
                break
        for known in self.category_choices():
            if name_key(known) == key and not self.is_blocked(known):
                return known
        return None

    def kept_apart(self, a: str, b: str) -> bool:
        """True if ``a`` and ``b`` are in one 'separate' group: never merge one into the other."""
        ka, kb = name_key(a), name_key(b)
        return ka != kb and any({ka, kb} <= {name_key(n) for n in group} for group in self.separate)

    def tag_for_category(self, name: str) -> str:
        """The tag an old category becomes (category_to_tag): the list's spelling if it is on it."""
        return self.canonical(name) or name

    def is_blocked(self, name: str) -> bool:
        """On the 'never' list: not used, not suggested, even if a recipe already has it."""
        return any(name_key(n) == name_key(name) for n in self.never)

    def is_by_hand(self, name: str) -> bool:
        """Only people put this tag on a recipe or take it off."""
        return any(name_key(n) == name_key(name) for n in self.by_hand)

    def asks_first(self, name: str) -> bool:
        """The AI may suggest this tag, but a person OKs it for each recipe: the owner said so, or
        it claims something about a diet or an allergy that Companion can't check."""
        if any(name_key(n) == name_key(name) for n in self.ask_first):
            return True
        if any(name_key(self.canonical(d) or d) == name_key(name) for d in CHECKED_DIETS):
            return False
        return claims_diet(name, self.own_meaning(name))

    def own(self) -> tuple[str, ...]:
        return tuple(self.tags.get(OWN_GROUP, ()))

    def own_meaning(self, name: str) -> str:
        """What the owner wrote about one of their own tags, else ""."""
        if not any(name_key(n) == name_key(name) for n in self.own()):
            return ""
        return next((m for n, m in self.meanings.items() if name_key(n) == name_key(name)), "")

    def is_junk(self, name: str) -> bool:
        return any(name_key(r) == name_key(name) for r in self.remove)

    @property
    def cleanup_allowed(self) -> bool:
        """Clean-up acts only on a sorting the owner has reviewed."""
        return self.sorting == "reviewed"

    def to_data(self) -> dict:
        """Plain data for saving (and for the web page)."""
        data: dict[str, Any] = {"categories": list(self.categories)}
        for o in OPTIONS:
            data[o.key] = getattr(self, o.key)
        data["tags"] = {g: list(n) for g, n in self.tags.items()}
        data["keep"] = list(self.keep)
        data["merge"] = dict(self.merge)
        data["remove"] = list(self.remove)
        data["never"] = list(self.never)
        data["separate"] = [list(g) for g in self.separate]
        data["one_of"] = [list(g) for g in self.one_of]
        data["meanings"] = dict(self.meanings)
        data["category_merge"] = dict(self.category_merge)
        data["category_to_tag"] = dict(self.category_to_tag)
        data["category_remove"] = list(self.category_remove)
        data["ask_first"] = list(self.ask_first)
        data["by_hand"] = list(self.by_hand)
        data["version"] = self.version
        return data


def parse(data: Any, path: Path = Path(TAGS_FILE)) -> TagSettings:
    """Check plain data (from the file or the web page) and build the settings."""
    problems: list[str] = []
    if data is None:
        data = {}
    if not isinstance(data, dict):
        raise TagSettingsError(path, ["the file must be a list of settings (key: value)"])
    if not whole(data):
        raise TagSettingsError(path, ["there is text in it that can't be read, or lists in lists in lists"])
    for key in data:
        if key not in _KNOWN_KEYS:
            problems.append(f"unknown setting {key!r}")

    def names(key: str, value: Any) -> tuple[str, ...]:
        if value is None:
            return ()
        if not isinstance(value, list) or not all(isinstance(v, str) and v.strip() for v in value):
            problems.append(f"{key} must be a list of names, like [\"Easy\", \"Quick\"]")
            return ()
        return tuple(v.strip() for v in value)

    values: dict[str, Any] = {}
    for o in OPTIONS:
        if o.key not in data:
            continue
        v = data[o.key]
        if o.kind == "bool":
            if not isinstance(v, bool):
                problems.append(f"{o.key} must be true or false, got {v!r}")
                continue
        elif o.kind == "int":
            if isinstance(v, bool) or not isinstance(v, int):
                problems.append(f"{o.key} must be a whole number, got {v!r}")
                continue
            if (o.minimum is not None and v < o.minimum) or (o.maximum is not None and v > o.maximum):
                problems.append(f"{o.key} must be from {o.minimum} to {o.maximum}, got {v}")
                continue
        elif o.kind == "choice":
            v = str(v).strip().lower()
            if v not in o.choices:
                problems.append(f"{o.key} must be one of {', '.join(o.choices)}, got {data[o.key]!r}")
                continue
        values[o.key] = v

    if "categories" in data:
        values["categories"] = names("categories", data["categories"])
        if not values["categories"]:
            problems.append("categories must list at least one category")
    for key in ("keep", "remove", "never", "category_remove", "ask_first", "by_hand"):
        if key in data:
            values[key] = names(key, data[key])

    for key in _GROUP_KEYS:
        if key not in data:
            continue
        groups = data[key] or []
        if not isinstance(groups, list) or not all(isinstance(g, list) for g in groups):
            problems.append(f"{key} must be groups of names, one per line, like  - [\"Drink\", \"Cocktail\"]")
            continue
        values[key] = tuple(t for t in (names(key, g) for g in groups) if t)
        if any(len(g) < 2 for g in values[key]):
            problems.append(f"each {key} group needs at least two names")

    for key in ("category_merge", "category_to_tag", "meanings"):
        if key not in data:
            continue
        pairs = data[key] or {}
        empty_ok = key == "category_to_tag"
        if not isinstance(pairs, dict) or not all(
                isinstance(k, str) and k.strip() and isinstance(v, str) and (empty_ok or v.strip())
                for k, v in pairs.items()):
            problems.append(f"{key} must pair names, like  \"Beverages\": \"Drink\"")
            continue
        values[key] = {k.strip(): v.strip() for k, v in pairs.items()}

    if "version" in data:
        if isinstance(data["version"], bool) or not isinstance(data["version"], int):
            problems.append(f"version must be a whole number, got {data['version']!r}")
        else:
            values["version"] = data["version"]
    elif "tags" in data:
        values["version"] = 1  # made before the version key: add what came later (below)

    if "tags" in data:
        groups = {} if data["tags"] is None else data["tags"]
        if not isinstance(groups, dict):
            problems.append("tags must be groups of names, like  effort: [\"Easy\", \"Quick\"]")
        else:
            values["tags"] = {str(g): names(f"tags: {g}", n) for g, n in groups.items()}

    if "merge" in data:
        merge = data["merge"] or {}
        if not isinstance(merge, dict) or not all(isinstance(k, str) and isinstance(v, str) and v.strip()
                                                 for k, v in merge.items()):
            problems.append("merge must pair names, like  \"Drinks\": \"Drink\"")
        else:
            values["merge"] = {k.strip(): v.strip() for k, v in merge.items()}
            for k, v in values["merge"].items():
                if k == v:
                    problems.append(f"merge {k!r} into itself")

    if problems:
        raise TagSettingsError(path, problems)
    settings = _upgrade(TagSettings(**values))
    courses = {name_key(c) for c in settings.category_choices()}
    for key in ("category_merge", "category_to_tag"):
        wrong = [v for v in getattr(settings, key).values() if v and name_key(v) not in courses]
        if wrong:
            problems.append(f"{key}: {', '.join(wrong)} is not in categories")
    if problems:
        raise TagSettingsError(path, problems)
    clash = [r for r in settings.remove if any(near_duplicate(r, k) for k in settings.vocabulary())]
    if clash:
        raise TagSettingsError(path, [f"{', '.join(clash)} is both on the list and in remove"])
    return settings


def describe_changes(old: TagSettings, new: TagSettings) -> list[str]:
    """What differs, in words, for the history."""
    a, b, out = old.to_data(), new.to_data(), []
    labels = {"categories": "Categories", "tags": "Tags", "keep": "Keep", "merge": "Merge", "remove": "Remove",
              "never": "Never use", "separate": "Keep apart", "one_of": "Only one of", "meanings": "Meanings",
              "category_merge": "Merge categories", "category_to_tag": "Categories that become tags",
              "category_remove": "Remove categories", "ask_first": "Ask first", "by_hand": "Only by hand",
              **{o.key: o.label for o in OPTIONS}}

    def items(value: Any) -> dict[str, Any]:
        """name -> what belongs to it, for a list or a dictionary."""
        if isinstance(value, dict):
            return dict(value)
        return {" / ".join(x) if isinstance(x, (list, tuple)) else str(x): None for x in value}

    def shown(value: Any) -> str:
        return {True: "on", False: "off"}.get(value, str(value)) if isinstance(value, bool) else str(value)

    for key in a:
        if a[key] == b[key] or key == "version":
            continue
        label = labels.get(key, key)
        if not isinstance(a[key], (list, dict)):
            out.append(f"{label}: {named(key, shown(a[key]))} → {named(key, shown(b[key]))}")
            continue
        was, now = ((items([n for names in side[key].values() for n in names]) if key == "tags" else items(side[key]))
                    for side in (a, b))
        parts = [f"+ {n}" + (f" → {v}" if v and key != "meanings" else "") for n, v in now.items() if n not in was]
        parts += [f"− {n}" for n in was if n not in now]
        parts += [f"{n} changed" if key == "meanings" else f"{n} → {v}" for n, v in now.items() if n in was and was[n] != v]
        out.append(f"{label}: {', '.join(parts) or 'other order or groups'}")
    return out


def _upgrade(settings: TagSettings) -> TagSettings:
    """Add the default names, meanings and 'separate' groups that came after the file's version,
    skipping names the owner already has anywhere (on the list, merged, removed, never).
    Nothing is removed."""
    if settings.version >= VERSION:
        return settings
    tags = dict(settings.tags)
    known = {name_key(n) for n in settings.vocabulary()} | {name_key(n) for n in settings.never}
    known |= {name_key(n) for n in (*settings.remove, *settings.merge, *settings.by_hand)}
    for version in sorted(ADDED_IN):
        if version <= settings.version:
            continue
        for group, names_ in ADDED_IN[version].items():
            new = tuple(n for n in names_ if name_key(n) not in known)
            if new:
                tags[group] = tuple(tags.get(group, ())) + new
                known |= {name_key(n) for n in new}
    meanings, separate = dict(settings.meanings), list(settings.separate)
    explained = {name_key(n) for n in meanings}
    for version in (v for v in range(settings.version + 1, VERSION + 1)):
        meanings.update({n: m for n, m in MEANINGS_IN.get(version, {}).items() if name_key(n) not in explained})
        separate += [g for g in SEPARATE_IN.get(version, ()) if g not in separate]
    return replace(settings, tags=tags, meanings=meanings, separate=tuple(separate), version=VERSION)


def _yaml():
    import yaml  # PyYAML; only needed when the file is read or written

    return yaml


def locked(data_dir: Path):
    """Hold this from ``load`` to ``save`` when changing tags.yml, so a change someone else makes
    in between is not lost. Never while waiting for the AI or Mealie."""
    return file_lock(Path(data_dir) / TAGS_FILE)


def load(data_dir: Path, *, create: bool = True) -> TagSettings:
    """Read ``<data>/tags.yml``; write the defaults first when it does not exist yet.

    A broken file is left exactly as it is and reported (TagSettingsError).
    """
    path = Path(data_dir) / TAGS_FILE
    if not path.exists():
        if not create:
            return TagSettings()
        with locked(data_dir):
            if not path.exists():  # else: someone else just made it, read theirs
                write_text(path, default_text())
                return TagSettings()
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise TagSettingsError(path, [f"cannot be read ({type(exc).__name__})"]) from exc
    return _parse_text(text, path)


def _parse_text(text: str, path: Path) -> TagSettings:
    yaml = _yaml()
    try:
        data = yaml.safe_load(text)
    except (yaml.YAMLError, ValueError, LookupError, AttributeError, RecursionError) as exc:  # a date like 2026-13-45 is a ValueError
        mark = getattr(exc, "problem_mark", None)
        where = f" near line {mark.line + 1}" if mark is not None else ""
        raise TagSettingsError(path, [f"is not valid YAML{where} (check quotes, colons and brackets)"]) from exc
    return parse(data, path)


def checked_text(settings: TagSettings, path: Path = Path(TAGS_FILE)) -> str:
    """What goes in the file. Raises TagSettingsError if it would not read back as the same settings: a file that
    can't be read must never replace one that can."""
    want, text = parse(settings.to_data(), path), render(settings)
    try:
        same = _parse_text(text, path) == want
    except TagSettingsError:
        same = False
    if not same:
        raise TagSettingsError(path, ["nothing was saved: there is a name in it that can't be saved the way it is"])
    return text


def save(data_dir: Path, settings: TagSettings) -> Path:
    """Write the settings (used by commands and the web page). The standard comments are
    written again; comments the owner added by hand are not kept."""
    path = Path(data_dir) / TAGS_FILE
    text = checked_text(settings, path)
    with locked(data_dir):
        write_text(path, text)
    return path

