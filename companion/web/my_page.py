"""The page "My notifications": everyone's own messages. Reached from the menu under the name.

Turns what ``my_notify.py`` keeps into form fields, and a sent form into a change. Who may hear what, and
which addresses are allowed, is decided there.
"""

from __future__ import annotations

from typing import Any, Callable, Mapping

from ..my_notify import (ALL_RECIPES, DAILY, EACH, EVENTS, MY_RECIPES, NEWS, NO_SUMMARY, TIMES, TOGETHER, MySettings,
                         allowed_names, clock_time, may_hear, service_name, topic_of, wants)

# What the page says for each choice.
WORDS = {"recipes": {ALL_RECIPES: "All recipes", MY_RECIPES: "Only mine"},
         "grouping": {TOGETHER: "Together", EACH: "One each"},
         "summary": {NO_SUMMARY: "Off", NEWS: "When there is news", DAILY: "Every day"}}
_EVENT = "event-"


def view(mine: Mapping[str, Any], state: Mapping[str, Any], *, can: frozenset[str], admin: bool, servers: str,
         at: Callable[[str], str], typed: Mapping[str, Any] | None = None,
         errors: Mapping[str, str] | None = None) -> dict[str, Any]:
    """Everything the template needs. Never the address itself."""
    shown, errors = {**mine, **(typed or {})}, errors or {}
    chosen = {**mine, "events": {**mine["events"], **shown["events"]}}

    def field(key: str, label: str, help: str, kind: str) -> dict[str, Any]:
        value = shown[key]
        return {"key": key, "label": label, "help": help, "kind": kind, "error": errors.get(key, ""), "mode": "text",
                "value": ("true" if value else "false") if kind == "bool" else value,
                "words": WORDS.get(key), "choices": tuple(WORDS.get(key, ()))}

    return {
        "service": service_name(mine["url"]), "on": mine["on"], "seen": MySettings.mark(mine),
        "has_topic": bool(topic_of(mine["url"])), "names": allowed_names(servers), "any": admin,
        "waiting": state["waiting"], "last": at(state["lastOk"]) if state["lastOk"] else "", "trouble": state["lastError"],
        "switch": field("on", "Messages on", "Off = a break. Everything here is kept.", "bool"),
        "events": [{"key": _EVENT + k, "label": e.name, "help": e.about, "kind": "bool", "error": "", "mode": "text",
                    "value": "true" if wants(chosen, k) else "false"} for k, e in EVENTS.items() if may_hear(k, can, admin)],
        "more": [
            field("recipes", "Which recipes", "Only mine = the ones you added to Mealie yourself.", "choice"),
            field("grouping", "Messages about recipes", "Together = one message per check. One each = one per recipe.", "choice"),
            field("summary", "Daily summary", "One message a day: what was done, and what waits for you.", "choice"),
            field("summaryTime", "Time of the summary", "For example 08:00.", "text"),
            field("quiet", "Quiet hours", "Messages wait, and come together in one message afterwards.", "bool"),
            field("quietFrom", "Quiet from", "For example 22:00.", "text"),
            field("quietTo", "Quiet until", "For example 07:00.", "text")],
    }


def read_form(form: Mapping[str, str], can: frozenset[str], admin: bool) -> tuple[dict[str, Any], dict[str, str]]:
    """(the changes, message per field that is wrong). Events this person may not hear are left as they are."""
    out: dict[str, Any] = {"on": form.get("on") == "true", "quiet": form.get("quiet") == "true",
                           "events": {k: form.get(_EVENT + k) == "true" for k in EVENTS if may_hear(k, can, admin)}}
    errors = {}
    for key, words in WORDS.items():
        if form.get(key) in words:
            out[key] = form[key]
    for key in TIMES:
        if key in form:
            out[key] = clock_time(form[key]) or form[key].strip()[:20]
            if not clock_time(form[key]):
                errors[key] = "Fill in a time like 08:00 (24-hour)."
    if not errors and out["quiet"] and out.get("quietFrom") == out.get("quietTo"):
        errors["quietTo"] = "Choose another time than “Quiet from”."
    return out, errors


def for_admin(mine: Mapping[str, Any] | None, state: Mapping[str, Any], at: Callable[[str], str]) -> dict[str, Any] | None:
    """For the page of one person: that they get messages and where, without the address."""
    if not mine or not mine["url"]:
        return None
    return {"service": service_name(mine["url"]), "on": mine["on"], "last": at(state["lastOk"]) if state["lastOk"] else "",
            "trouble": state["lastError"]}
