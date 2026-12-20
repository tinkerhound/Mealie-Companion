"""The Settings pages: one group of options at a time, all made from ``options.OPTIONS``.

Only turns options into form fields and a sent form into changes. Checking and saving is
``config.save_changes``, the same as for the file and the commands.
"""

from __future__ import annotations

import re
from typing import Any, Mapping

from ..config import Config
from ..options import (ADMIN_GROUPS, ADMIN_KEYS, ADVANCED, AI, BY_KEY, CLEANUP, GROUPS, MEALIE, NOTIFICATIONS, NOTIFY_EVENTS, OPTIONS, PARSING,
                       TAGS, WEB, Option, as_text)

ABOUT = {
    MEALIE: "Where your recipes live, and where links to them go.",
    PARSING: "How ingredient lines are read.",
    CLEANUP: "Clearer steps for your recipes.",
    AI: "The AI server Companion asks. Without one, everything else keeps working.",
    NOTIFICATIONS: "Messages to your phone or another service.",
    WEB: "Opening this page, and signing in to it.",
    ADVANCED: "Whether Companion changes anything, and how often it looks.",
}
SLUGS = {g.lower().replace(" ", "-"): g for g in GROUPS if g != TAGS}  # those are on the Tags pages
MENU = [{"slug": slug, "name": g, "about": ABOUT[g]} for slug, g in SLUGS.items()]

# Set by connecting (the Connect page), never typed into a settings form.
CONNECTION = ("MEALIE_URL", "MEALIE_TOKEN")
# What most people never touch: in the closed "Advanced options" box. Everything else is always in view.
MORE = {"MEALIE_LINK_HOME", "MIN_CONFIDENCE", "AI_TIMEOUT_SECONDS", "AI_UNAVAILABLE", "AI_WAIT_HOURS", "AI_CATCH_UP",
        "AI_DURING_DRY_RUN", "SIGNIN_TRIES", "SIGNIN_WAIT_MINUTES", "STALE_SECONDS", "LOG_LEVEL",
        *(f"NOTIFY_{e.upper()}" for e in NOTIFY_EVENTS)}

MANY_DAYS = 180  # UNDO_DAYS above this gets a warning

_KEYS = re.compile(r"\b(" + "|".join(sorted(BY_KEY, key=len, reverse=True)) + r")\b")


def in_words(text: str) -> str:
    """Setting names as the page shows them: AI_WAIT_HOURS becomes "Wait for the AI"."""
    return _KEYS.sub(lambda m: f"“{BY_KEY[m.group(1)].label}”", text)


def menu_for(admin: bool) -> list[dict[str, str]]:
    """The groups this person may open."""
    return [m for m in MENU if admin or m["name"] not in ADMIN_GROUPS]


def options_of(group: str, admin: bool = True) -> list[Option]:
    return [o for o in OPTIONS if o.group == group and o.key not in CONNECTION and (admin or o.key not in ADMIN_KEYS)]


def fields(group: str, config: Config, *, typed: Mapping[str, str] | None = None,
           errors: Mapping[str, str] | None = None, admin: bool = True,
           notes: Mapping[str, tuple[str, bool]] | None = None) -> list[dict[str, Any]]:
    """What the form shows: the saved values, or after a mistake what was typed. Never a secret."""
    out = []
    for o in options_of(group, admin):
        saved = config.value(o.key)
        value = "" if o.secret else (typed or {}).get(o.key, as_text(saved))
        out.append({
            "key": o.key, "label": o.label, "help": in_words(o.help), "value": value, "choices": o.choices,
            "kind": "secret" if o.secret else o.kind if o.kind in ("bool", "choice") else "text",
            "mode": {"int": "numeric", "float": "decimal", "url": "url"}.get(o.kind, "text"),
            "saved": bool(saved) if o.secret else False, "more": o.key in MORE,
            "error": (errors or {}).get(o.key, ""), "note": (notes or {}).get(o.key)})
    return out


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
