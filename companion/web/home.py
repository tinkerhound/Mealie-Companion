"""What Home shows. Reads only files in the data folder, so it works while Mealie is down."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import quote

from .. import ai_pause, background
from ..as_is import AsIsStore
from ..config import Config
from ..health import (ADDRESS, HARD, SOFT, TOKEN, UNREACHABLE, evaluate, parse_time, status_now)
from ..history import ActivityLog, Change, latest_changes, when
from ..log import get_logger
from ..plain_words import shown
from ..state import STATUS_FILE, State
from ..store import WRITTEN, Renames
from ..waiting import list_waiting
from . import preview_page
from .history_page import change_row, event_row, newest_first, undo_ids
from .waiting_page import how_many, not_used

log = get_logger("web")

SHOWN_CHANGES = 5
SHOWN_SKIPPED = 10
PAUSED = "Paused"  # by a program of the owner's own
FAILED = "Can't be started"  # says such a program


def ago(then: datetime | None, now: datetime) -> str:
    if then is None:
        return "never"
    seconds = (now - then).total_seconds()
    if seconds < 60:
        return "just now"
    for size, word in ((86400, "day"), (3600, "hour"), (60, "minute")):
        if seconds >= size:
            n = int(seconds // size)
            return f"{n} {word}{'s' if n != 1 else ''} ago"
    return "just now"


def day_and_time(at: str, now: datetime, tz) -> str:
    """"Today, 14:12", "Yesterday, 18:05" or "3 Dec 2026, 10:15", in the container's time zone."""
    t = when(at)
    if t is None:
        return "Unknown time"
    local, today = t.astimezone(tz), now.astimezone(tz).date()
    day = {today: "Today", today - timedelta(days=1): "Yesterday"}.get(
        local.date(), f"{local.day} {local.strftime('%b %Y')}")
    return f"{day}, {local.strftime('%H:%M')}"


def recipe_link(mealie: str, group: str, slug: str) -> str:
    return f"{mealie}/g/{quote(group, safe='')}/r/{quote(slug, safe='')}" if group and slug else ""


def _safe(what: str, read, fallback):
    """One damaged file must not take the whole page down."""
    try:
        return read()
    except Exception as exc:  # any shape of damage; the log has the details
        log.warning("Home cannot show %s (%s: %s)", what, type(exc).__name__, exc)
        return fallback


def build(data_dir: Path, config: Config, *, now: datetime, tz, today: datetime, mealie: str, group: str,
          kinds: tuple[str, ...], may_undo: bool, progress: background.Progress, sees=None, jobs: int = 0) -> dict:
    """Everything the template needs, as plain text and numbers. ``kinds``: what this person can approve;
    ``sees``: whether they may read an event. ``jobs``: how many of a page or a key wait for the AI."""
    tz = tz or timezone.utc
    status = status_now(Path(data_dir) / STATUS_FILE)
    problems = [p for p in (status or {}).get("problems") or [] if isinstance(p, dict)]
    codes = {p.get("code") for p in problems}
    waiting = _safe("the waiting list", lambda: [i for i in list_waiting(data_dir) if i.kind in kinds], None)
    skipped, ai_failed = _safe("the skipped recipes", lambda: _left_over(State.load(data_dir)), ([], []))
    as_is = _safe("the recipes left as they are", lambda: AsIsStore(Path(data_dir)).all(), {})
    changes = _safe("the history", lambda: latest_changes(data_dir, SHOWN_CHANGES, since=today), [])
    events = _safe("the activity log", lambda: ActivityLog(data_dir).recent(
        limit=SHOWN_CHANGES, want=sees), [])
    paused = ai_pause.current(data_dir, now)
    failed = ai_pause.failed(data_dir)
    ai_card = _ai_card(status, config, paused, failed, now, tz)
    silent = ai_pause.silent(data_dir, now) if ai_card["on"] else None
    renamed = Renames(data_dir).all()
    doing = live(data_dir, progress, now)
    return {
        "live": doing,
        "head": _stopped_head(doing["stopped"], now, tz, _head(status, problems, _done_today(changes, today), now, len(waiting or ()), len(skipped),
                      ai_down=ai_card["tone"] == "bad", paused=paused if ai_card["word"] == PAUSED else None, jobs=jobs,
                      failed=failed if ai_card["word"] == FAILED else None,
                      silent=day_and_time(background.iso(silent), now, tz) if silent else "")),
        "skipped": [{"name": s["name"], "reason": s["reason"], "at": day_and_time(s["at"], now, tz)}
                    for s in skipped[:SHOWN_SKIPPED]],
        "ai_failed": [{"name": s["name"], "said": said, "reason": s["reason"], "again": f"{s['again'].removesuffix(s['slug'])}{Renames.now_at(renamed, s['id'], s['slug'])}",
                       "at": day_and_time(s["at"], now, tz)}
                      for s in ai_failed if ((said := not_used(s, (i.id for i in waiting or ()), kinds) if s["id"] not in as_is else "") if s.get("said") else
                                             f"steps:{s['id']}" not in {i.id for i in waiting or ()} and not (said := ""))
                      ][:SHOWN_SKIPPED] if config.ai_on else [],
        "skipped_more": max(len(skipped) - SHOWN_SKIPPED, 0),
        "problems": [{"text": p.get("message") or p.get("code") or "?", "bad": p.get("level") in (HARD, SOFT)}
                     for p in problems if p.get("code") != TOKEN],  # that one has its own card
        "connect": TOKEN in codes,
        "dry_run": config.dry_run,
        "dry_parts": "" if config.dry_run or not config.dry_run_parts else shown("DRY_RUN_PARTS", config.dry_run_parts),
        "only_tag": config.only_tag,
        "only_people": bool(config.only_users),
        "preview": preview_page.safe_summary(config) if "ingredients" in config.dry_parts else None,
        "cards": [_mealie_card(status, codes), ai_card,
                  {"title": "Notifications", "slug": "notifications", "word": "On" if config.notify_url else "Off",
                   "tone": "ok" if config.notify_url else "", "note": ""}],
        "waiting": None if waiting is None else {
            "text": needs_ok(len(waiting)), "count": len(waiting), "kinds": [how_many(k, n) for k in kinds if (n := sum(i.kind == k for i in waiting))]},
        "changes": _rows(changes[:SHOWN_CHANGES], events, _safe("the Undo buttons", lambda: undo_ids(
            data_dir, changes[:SHOWN_CHANGES]), set()) if may_undo else set(), now, tz, mealie, group),
    }


def live(data_dir: Path, progress: background.Progress, now: datetime) -> dict:
    """What Companion does by itself now, and what waits for that. From memory and two small files: it is asked often."""
    working, stopped, paused = progress.now(), background.stopped(data_dir), ai_pause.current(data_dir, now)
    ai = f"The AI is paused{f': {paused.why}' if paused.why else ''}. These wait until it is back." if paused else \
        f"The AI can't be started{f': {failed.why}' if failed.why else ''}. These wait until it is back." if (failed := ai_pause.failed(data_dir)) else \
        "The AI is not answering. These wait until it is back." if progress.ai_down else ""
    waits = [{"text": background.WORDS[w["step"]][1], "count": w["count"], "names": w["names"], "more": w["count"] - len(w["names"]),
              "note": ai if w["step"] in background.NEED_AI else ""} for w in progress.waits]
    return {"working": working, "stopped": stopped, "stopping": bool(working and stopped), "waits": waits,
            "recipes": progress.recipes,
            "state": " ".join(word for word, on in (("working", working), ("stopped", stopped), ("waits", waits)) if on)}


def _stopped_head(stopped: background.Stopped | None, now: datetime, tz, head: dict) -> dict:
    """Someone pressed Stop. Not a problem, so no color of its own; a real problem keeps its title and color."""
    if stopped is None:
        return head
    title = f"Stopped by {stopped.by}" if stopped.by else "Stopped"
    since = day_and_time(background.iso(stopped.since), now, tz) if stopped.since else ""
    said = (f"Since {since[0].lower()}{since[1:]}. " if since else
            f"The file that says who stopped it ({background.FILE}) can't be read, so Companion stays stopped to be safe. ")
    said += "Companion starts no recipe by itself until someone presses Continue. What you do yourself still works. "
    if head["tone"] == "bad":
        return {**head, "text": f"{head['text']} {title}. {said}".strip()}
    return {**head, "title": title, "text": said + head["text"], "tone": "start"}


ASK_AGAIN = {"step names": "names suggest", "tags": "tags suggest", "the easy version": "easy suggest"}  # the start of the reason -> the command


def _left_over(state: State) -> tuple[list[dict], list[dict]]:
    """Recipes that were skipped, and those the AI gave no usable answer for; newest first."""
    failed = [{**x, "again": f"{next((c for what, c in ASK_AGAIN.items() if x['reason'].startswith(what)), 'suggest')} {x['slug']}"}
              for x in state.ai_failed_list]
    return tuple(sorted(x, key=lambda s: s["at"], reverse=True) for x in (state.skip_list.values(), failed))


def _done_today(changes: list[Change], today: datetime) -> int:
    return len({c.recipe_id for c in changes if c.status == WRITTEN and c.feature != "undo"
                and (when(c.at) or today - timedelta(days=1)) >= today})


def needs_ok(n: int) -> str:
    return f"{n} thing{' needs' if n == 1 else 's need'} your OK"


def _head(status: dict | None, problems: list[dict], done: int, now: datetime, waiting: int,
          skipped: int = 0, ai_down: bool = False, paused: ai_pause.Pause | None = None,
          failed: ai_pause.Pause | None = None, silent: str = "", jobs: int = 0) -> dict:
    """The top box. Green: all good. Orange: something for you to look at. Red: something does not work."""
    if status is None:
        return {"title": "Starting", "text": "The first check is not finished yet. Reload this page in a minute.",
                "more": [], "tone": "start"}
    healthy, reasons = evaluate(status, now)
    last = parse_time((status.get("lastCycle") or {}).get("at")) or parse_time(status.get("updatedAt"))
    if status.get("lastCycle"):
        text = f"Last check {ago(last, now)}."
    else:
        text = "The first check is running."
    if not status.get("dryRun"):
        text += f" {done} recipe{'s' if done != 1 else ''} changed today."
    if waiting:
        text += f" {needs_ok(waiting)}."
    if skipped:
        text += f" {skipped} recipe{'s were' if skipped != 1 else ' was'} skipped."
    if paused:  # nothing is wrong, so no color of its own
        text += f" The AI is paused{f': {paused.why}' if paused.why else ''}. Companion goes on by itself after that."
        recipes = background.for_the_ai((status.get("background") or {}).get("waits") or [])
        waits = [f"{n} {word}{'s' if n != 1 else ''}" for n, word in ((recipes, "recipe"), (jobs, "started job")) if n]
        text += f" Until then {' and '.join(waits)} wait{'s' if recipes + jobs == 1 else ''}." if waits else " Nothing waits for it now."
    if failed:
        text += f" A program says that the AI can't be started{f': {failed.why}' if failed.why else ''}."
    if silent:
        text += f" The program that looks after the AI has not been heard from. The last time was: {silent}."
    said = {p.get("message") for p in problems}
    more = [r for r in reasons if r not in said]  # for example: no check for an hour
    if not healthy or any(p.get("level") in (HARD, SOFT) for p in problems):
        away = healthy and all(p.get("code") == UNREACHABLE for p in problems if p.get("level") in (HARD, SOFT))
        title, tone = "Mealie is not answering" if away else "Something is wrong", "bad"
    elif ai_down:
        title, tone = "The AI can't be started" if failed else "The AI is not answering", "bad"
        text += " Recipes that need the AI wait until it is back."
    elif problems or skipped:
        title, tone = "Needs a look", "look"
    elif waiting:
        title, tone = "Needs your OK", "look"
    else:
        title, tone = "All good", "ok"
    return {"title": title, "text": text, "more": more, "tone": tone}


def _mealie_card(status: dict | None, codes: set) -> dict:
    version = (status or {}).get("mealieVersion") or ""
    if TOKEN in codes:
        word, tone = "Sign-in refused", "bad"
    elif codes & {UNREACHABLE, ADDRESS}:
        word, tone = "Not reachable", "bad"
    elif not (status or {}).get("lastGoodCycle"):
        word, tone = "Not checked yet", ""
    else:
        word, tone = "Connected", "ok"
    return {"title": "Mealie", "slug": "mealie", "word": word, "tone": tone, "note": version}


def _ai_card(status: dict | None, config: Config, paused: ai_pause.Pause | None, failed: ai_pause.Pause | None, now: datetime, tz) -> dict:
    ai = (status or {}).get("ai") or {}
    stage = str(ai.get("stage") or "off")
    seen = when(ai.get("lastSeen"))
    note = f"Last seen: {day_and_time(ai['lastSeen'], now, tz)}" if seen else ""
    if not config.ai_on:
        word, tone = "Off", ""
    elif paused:  # also when Companion asks nothing by itself: what someone starts waits too
        word, tone, note = PAUSED, "", ""
    elif stage == "on" and failed:
        word, tone = FAILED, "bad"
    elif stage == "on":
        if not ai.get("answering"):
            word, tone = "Not answering", "bad"
        elif not (status or {}).get("lastCycle"):  # just started: nobody asked it anything yet
            word, tone = "Not checked yet", ""
        else:
            word, tone, note = "Ready", "ok", "" if ai.get("light") is not False else "Only known when a recipe needs it"
    elif stage.startswith("paused"):
        word, tone = "Paused in dry run", ""
    else:
        word, tone = "Set up, not used", ""
    return {"title": "AI", "slug": "ai", "word": word, "tone": tone, "note": note if stage == "on" and config.ai_on else "", "on": stage == "on" and config.ai_on}


def _rows(changes: list[Change], events: list[dict], undo: set[str], now: datetime, tz, mealie: str,
          group: str) -> list[dict]:
    rows = newest_first([(c.at, change_row(c, lambda slug: recipe_link(mealie, group, slug), undo)) for c in changes]
                        + [(e.get("at", ""), event_row(e)) for e in events])
    return [{**row, "at": day_and_time(at, now, tz)} for at, row in rows[:SHOWN_CHANGES]]
