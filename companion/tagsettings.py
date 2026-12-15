"""AI tags settings: ``<data>/tags.yml``.

The word list and the options for AI tags and categories live in one file, not in Docker
settings, so the Docker template stays short. Docker keeps only ``AI_TAGS`` (on/off) and
``TAG_CLEANUP`` (the clean-up mode). The file is written with the defaults on first use; the
owner edits it in any text editor, and later the Companion web page edits the same file.

``OPTIONS`` describes every simple option (type, default, choices, help text). It is the one
source for the defaults, the checks here, and the form on the web page later.

Which existing tags are junk is never guessed per recipe: the AI sorts the tags already in
Mealie once into keep / merge / remove and writes that here as a proposal
(``sorting: proposed``). Tag clean-up acts only after the owner has looked at it and set
``sorting: reviewed``.
"""

from __future__ import annotations

import os
import re
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

TAGS_FILE = "tags.yml"

NEW_NAME_MODES = ("approve", "auto", "never")
WRITE_MODES = ("direct", "suggest", "follow-cleanup")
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
    Option("sorting", "choice", "not-sorted", "Existing tags sorted",
           "not-sorted = the AI has not sorted the tags already in Mealie; proposed = it has, "
           "check keep / merge / remove below; reviewed = you checked it, clean-up may act.",
           choices=SORTING_STATES),
)
_OPTION = {o.key: o for o in OPTIONS}
_LIST_KEYS = ("categories", "keep", "remove", "never")
_KNOWN_KEYS = set(_OPTION) | set(_LIST_KEYS) | {"tags", "merge"}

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
    "effort": ("Easy", "Quick", "Make Ahead", "Slow Cooker", "One Pot", "Freezer Friendly"),
    "main ingredient": ("Chicken", "Beef", "Pork", "Fish", "Seafood", "Pasta", "Rice", "Potato",
                        "Chocolate", "Fruit", "Vegetables"),
    "occasion": ("Weeknight", "Party", "Kid Friendly", "Brunch", "BBQ"),
}
HOLIDAY_GROUP = "holiday"
CUISINE_GROUP = "cuisine"


def _quote(name: str) -> str:
    return '"' + name.replace("\\", "\\\\").replace('"', '\\"') + '"'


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


def _value(o: Option, value: Any) -> str:
    return str(value).lower() if o.kind == "bool" else str(value)


def render(settings: "TagSettings") -> str:
    """``tags.yml`` text for these settings, with comments for someone editing it by hand."""
    lines = [
        "# Mealie Companion: AI tags and categories.",
        "# Edit with any text editor; changes are read at the next check.",
        "# Docker settings: AI_TAGS (on/off) and TAG_CLEANUP. Everything else is here.",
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
    lines += [f"  {_quote(group) if ':' in group else group}: {_flow(names, indent=4)}"
              for group, names in settings.tags.items()]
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
        "# Names the AI must never use or suggest. A new name you reject is added here.",
        f"never: {_flow(settings.never)}",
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
    max_categories: int = 2
    holidays_as_categories: bool = False
    cuisine_as_categories: bool = False
    max_tags: int = 6
    new_names: str = "approve"
    new_names_per_day: int = 3
    write: str = "direct"
    sorting: str = "not-sorted"

    def vocabulary(self) -> list[str]:
        """Every tag name the AI may use, without near-duplicates, list order kept."""
        out: list[str] = []
        seen: set[str] = set()
        for name in [n for names in self.tags.values() for n in names] + list(self.keep):
            if name_key(name) not in seen and not self.is_blocked(name):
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
        if self.is_blocked(name):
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
        """The category on the list that ``name`` nearly matches, or None (a new name)."""
        for known in self.category_choices():
            if name_key(known) == name_key(name) and not self.is_blocked(known):
                return known
        return None

    def is_blocked(self, name: str) -> bool:
        """On the 'never' list: not used, not suggested, even if a recipe already has it."""
        return any(name_key(n) == name_key(name) for n in self.never)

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
        return data


def parse(data: Any, path: Path = Path(TAGS_FILE)) -> TagSettings:
    """Check plain data (from the file or the web page) and build the settings."""
    problems: list[str] = []
    if data is None:
        data = {}
    if not isinstance(data, dict):
        raise TagSettingsError(path, ["the file must be a list of settings (key: value)"])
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
    for key in ("keep", "remove", "never"):
        if key in data:
            values[key] = names(key, data[key])

    if "tags" in data:
        groups = data["tags"]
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
    settings = TagSettings(**values)
    clash = [r for r in settings.remove if any(near_duplicate(r, k) for k in settings.vocabulary())]
    if clash:
        raise TagSettingsError(path, [f"{', '.join(clash)} is both on the list and in remove"])
    return settings


def _yaml():
    import yaml  # PyYAML; only needed when the file is read or written

    return yaml


def load(data_dir: Path, *, create: bool = True) -> TagSettings:
    """Read ``<data>/tags.yml``; write the defaults first when it does not exist yet.

    A broken file is left exactly as it is and reported (TagSettingsError).
    """
    path = Path(data_dir) / TAGS_FILE
    if not path.exists():
        if create:
            _write_text(path, default_text())
        return TagSettings()
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise TagSettingsError(path, [f"cannot be read ({type(exc).__name__})"]) from exc
    yaml = _yaml()
    try:
        data = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        mark = getattr(exc, "problem_mark", None)
        where = f" near line {mark.line + 1}" if mark is not None else ""
        raise TagSettingsError(path, [f"is not valid YAML{where} (check quotes, colons and brackets)"]) from exc
    return parse(data, path)


def save(data_dir: Path, settings: TagSettings) -> Path:
    """Write the settings (used by commands and the web page). The standard comments are
    written again; comments the owner added by hand are not kept."""
    path = Path(data_dir) / TAGS_FILE
    _write_text(path, render(settings))
    return path


def _write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o750)
    fd, tmp = tempfile.mkstemp(prefix=".tmp-", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        os.chmod(tmp, 0o640)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except FileNotFoundError:
            pass
        raise
