"""The Settings pages: one group of options at a time, all made from ``options.OPTIONS``.

Only turns options into form fields and a sent form into changes. Checking and saving is
``config.save_changes``, the same as for the file and the commands.
"""

from __future__ import annotations

import re
from typing import Any, Mapping

from ..config import Config
from ..measure_feature import MeasureSettings
from ..options import (ADMIN_GROUPS, ADMIN_KEYS, ADVANCED, AI, BY_KEY, CLEANUP, DRY_PARTS, EASY, GROUPS, MEALIE, MEASURES, NOTIFICATIONS, NOTIFY_EVENTS, OPTIONS, PARSING,
                       TAGS, WEB, Option, as_text, check)
from ..plain_words import CHOICES, HELP, plain, shown

ABOUT = {
    MEALIE: "The connection to Mealie, and where links to recipes go.",
    PARSING: "How Companion turns ingredient lines into amounts, units and foods.",
    CLEANUP: "Steps that are easier to follow (from the AI), and tidy recipe names.",
    EASY: "A second copy of a recipe with one thing to do in every step. Experimental.",
    MEASURES: "Show each measurement in other units too, in brackets. Choose where, and what to add. For new recipes; "
              "finished ones stay as they are. The original stays in front.",
    AI: "The AI that suggests tags and clearer steps. Ingredients work without it.",
    NOTIFICATIONS: "Messages to your phone or another service.",
    WEB: "Wrong passwords, and opening Companion through your own web address.",
    ADVANCED: "The dry run, undo and other basics.",
}
SLUGS = {g.lower().replace(" ", "-"): g for g in GROUPS if g != TAGS}  # those are on the Tags pages
# What the pages call a group, where that is plainer than its name in the files. The addresses stay the same.
NAMES = {ADVANCED: "General", PARSING: "Ingredients", CLEANUP: "Steps and titles", WEB: "Sign-in"}
# The menu, in parts: what happens to recipes, what Companion talks to, who gets in.
RECIPES, CONNECTIONS, ACCESS = "Recipes", "Connections", "Access and safety"
ORDER = {ADVANCED: RECIPES, PARSING: RECIPES, CLEANUP: RECIPES, EASY: RECIPES, MEASURES: RECIPES, MEALIE: CONNECTIONS, AI: CONNECTIONS,
         NOTIFICATIONS: CONNECTIONS, WEB: ACCESS}
_SLUG_OF = {g: slug for slug, g in SLUGS.items()}
MENU = [{"slug": _SLUG_OF[g], "group": g, "part": part, "name": NAMES.get(g, g), "about": ABOUT[g]} for g, part in ORDER.items()]

# Set by connecting (the Connect page), never typed into a settings form.
CONNECTION = ("MEALIE_URL", "MEALIE_TOKEN")
# What most people never touch: in the closed "Advanced options" box. Everything else is always in view.
MANY = ("users", "parts")  # kinds with a tick box for each choice
MORE = {"DRY_RUN_PARTS", "ARCHIVE_TAG", "ONLY_TAG", "ONLY_USERS", "FOOD_NAMES", "MY_FOOD_NAMES", "RENAME_FOODS", "NEW_FOODS_PER_RECIPE", "NEW_FOODS_PER_DAY", "SPLIT_TWO_FOODS", "MEALIE_LINK_HOME", "MEALIE_BACKUP_CHECK", "PARSER", "CLEANUP_LINKS", "CLEANUP_KEEP_CLEAR", "TITLE_APPLY", "EASY_SYNC", "EASY_SYNC_WHERE", "MEASURE_LINES_ALWAYS", "MEASURE_WEIGHTS", "MEASURE_VOLUMES", "MEASURE_TEMPERATURES", "MEASURE_LENGTHS", "POLL_SECONDS", "SETTLE_SECONDS", "NOTIFY_SERVERS", "MIN_CONFIDENCE", "AI_TIMEOUT_SECONDS", "AI_MAX_TOKENS", "AI_CONTEXT", "AI_EXTRA", "AI_UNAVAILABLE", "AI_WAIT_HOURS",
        "AI_CATCH_UP", "AI_ALERT_MINUTES", "AI_DURING_DRY_RUN", "AI_HELPER_URL", "AI_HELPER_KEY", "AI_HELPER_DONE_MINUTES", "STALE_SECONDS", "LOG_LEVEL",
        "RECIPES_PER_CHECK", "ATTEMPTS_PER_RECIPE", "SELF_TEST_MINUTES",
        *(f"NOTIFY_{e.upper()}" for e in NOTIFY_EVENTS)}

# Headings between the fields of a page.
PARTS = {**dict.fromkeys(("MEASURE_STEPS", "MEASURE_LINES", "MEASURE_NOTE"), "Where to show it"),
         **dict.fromkeys(("MEASURE_OTHER", "MEASURE_ADD", "MEASURE_SMALLER", "MEASURE_BIGGER", "MEASURE_GRAMS"), "What to add (any mix, all in one bracket)"),
         "BAKERS_PERCENT": "For bread"}

MANY_DAYS = 180  # UNDO_DAYS above this gets a warning

_KEYS = re.compile(r"\b(" + "|".join(sorted(BY_KEY, key=len, reverse=True)) + r")\b")


def in_words(text: str) -> str:
    """Setting names as the page shows them: AI_WAIT_HOURS becomes "Wait for the AI"."""
    return _KEYS.sub(lambda m: f"“{BY_KEY[m.group(1)].label}”", text)


def menu_for(admin: bool) -> list[dict[str, str]]:
    """The groups this person may open."""
    return [m for m in MENU if admin or m["group"] not in ADMIN_GROUPS]


def options_of(group: str, admin: bool = True) -> list[Option]:
    return [o for o in OPTIONS if o.group == group and o.key not in CONNECTION and (admin or o.key not in ADMIN_KEYS)]


def needs_no_ai(group: str) -> bool:
    """A group where no setting uses an AI says so once, not on each line."""
    labels = {o.ai for o in options_of(group)}
    return "none" in labels and not labels & {"only", "better"}


def fields(group: str, config: Config, *, typed: Mapping[str, str] | None = None,
           errors: Mapping[str, str] | None = None, admin: bool = True,
           notes: Mapping[str, tuple[str, bool]] | None = None, people: list[dict[str, str]] | None = None) -> list[dict[str, Any]]:
    """What the form shows: the saved values, or after a mistake what was typed. Never a secret.
    ``people``: who can be ticked; None = Mealie did not say, and then the choice can only stay as it is."""
    out, quiet = [], needs_no_ai(group)
    for o in options_of(group, admin):
        saved = config.value(o.key)
        value = "" if o.secret else (typed or {}).get(o.key, as_text(saved))
        out.append({
            "key": o.key, "label": o.label, "help": in_words(HELP.get(o.key, o.help)), "value": value, "choices": o.choices,
            **plain(o.key, o.choices, o.unit if o.kind == "int" else ""),
            "kind": "secret" if o.secret else "many" if o.kind in MANY else o.kind if o.kind in ("bool", "choice") else "text",
            "boxes": _boxes(value, people) if o.kind == "users" else _boxes(value, [{"id": c, "name": n, "why": w} for c, (n, w) in CHOICES[o.key].items()]) if o.kind == "parts" else None, "saved_as": shown(o.key, as_text(saved)) if o.kind in MANY else "",
            "mode": {"int": "numeric", "float": "decimal", "url": "url"}.get(o.kind, "text"),
            "saved": bool(saved) if o.secret else False, "ai": "" if quiet else o.ai, "adds": o.adds, "more": o.key in MORE, "part": PARTS.get(o.key, ""),
            "error": (errors or {}).get(o.key, ""), "note": (notes or {}).get(o.key)})
    return out


def _boxes(value: str, people: list[dict[str, str]] | None) -> list[dict[str, Any]] | None:
    """A tick box for each person or part."""
    return None if people is None else [{**p, "on": p["id"] in value.split(", ")} for p in people]


def dry_run_ends(config: Config, changes: Mapping[str, str]) -> str:
    """The parts, in words, that these changes take out of the dry run while it is off for the rest, or ""."""
    if "DRY_RUN_PARTS" not in changes or changes.get("DRY_RUN", as_text(config.dry_run)) != "false":
        return ""
    kept = changes["DRY_RUN_PARTS"].split(", ")
    ends = [p for p in config.dry_parts if p not in kept]
    return shown("DRY_RUN_PARTS", ", ".join(ends)) if ends else ""


def dry_run_off(config: Config, changes: Mapping[str, str]) -> dict[str, Any]:
    """For the question when the dry run goes off: which parts really end and which stay in one, as they are in the same save."""
    kept = changes.get("DRY_RUN_PARTS", config.dry_run_parts).split(", ")
    ends = [p for p in DRY_PARTS if p not in kept]
    return {"kept": shown("DRY_RUN_PARTS", ", ".join(p for p in DRY_PARTS if p in kept)) if len(ends) < len(DRY_PARTS) else "", "ends": shown("DRY_RUN_PARTS", ", ".join(ends)) if ends else "",
            "ingredients": "ingredients" in ends, "measurements": "measurements" in ends}


def nothing_added(config: Config) -> str:
    """Why the measurements do nothing with the saved settings, or ""."""
    measure = MeasureSettings.of(config)
    if measure.brackets or measure.bakers:
        return ""
    if not measure.somewhere:
        return "Nothing is added now: everything under “Where to show it” is off."
    if not (measure.other or measure.smaller or measure.bigger):
        return "Nothing is added now: “The other system”, “Smaller units” and “Bigger units” are all off."
    return "Nothing is added now: the kinds of measurement this is for are off (Advanced options)."


def about_undo(days: int, size: int) -> tuple[str, bool]:
    """(how much room the undo data takes, whether to warn), for UNDO_DAYS."""
    room = f"{size / 1e9:.1f} GB" if size >= 1e9 else f"{size / 1e6:.1f} MB"
    text = f"It takes {room} now."
    if not days or days > MANY_DAYS:
        return (f"{text} With {'no limit' if not days else 'more than half a year'} it keeps growing: count on 25 to 75 MB "
                "for every 1000 recipes, and again each time they change."), True
    return text, size >= 1e9


def read_form(group: str, form: Mapping[str, str], config: Config, admin: bool = True) -> tuple[dict[str, str], dict[str, str]]:
    """(everything typed, only what differs from the saved settings). A secret is left out of the first.
    What only an admin may change is not looked at for anyone else: their form does not have it."""
    typed, changes = {}, {}
    for o in options_of(group, admin):
        if o.secret:
            new = form.get(o.key, "").strip()
            if new:
                changes[o.key] = new
            elif form.get(f"remove_{o.key}") == "on" and config.value(o.key):
                changes[o.key] = ""
            continue
        if o.kind == "bool":  # a switch that is off sends nothing
            value = "true" if form.get(o.key) == "true" else "false"
        elif o.key in form:
            value = form[o.key].strip()
            if o.kind in MANY:
                try:
                    value = as_text(check(o, value))  # in the order it is saved in
                except ValueError:
                    pass  # saving says what is wrong
        else:
            continue
        typed[o.key] = value
        if value != as_text(config.value(o.key)):
            changes[o.key] = value
    return typed, changes


def by_field(group: str, problems: list[str]) -> tuple[dict[str, str], list[str]]:
    """(message per field, messages that belong to no field on this page)."""
    here, errors, other = {o.key for o in options_of(group)}, {}, []
    for problem in problems:
        key = next((m.group(1) for m in _KEYS.finditer(problem) if m.group(1) in here), None)
        if key and key not in errors:
            errors[key] = in_words(problem)
        else:
            other.append(in_words(problem))
    return errors, other
