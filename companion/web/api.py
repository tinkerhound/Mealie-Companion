"""``/api/v1/``: what an access key can open. For home dashboards, Home Assistant and scripts.

Looking is for every key. Starting something needs the switch for it on that key (``access_keys.TASKS``). There
is no address here to approve, reject, undo, restore or change a setting, so no key can do that. A key can say that
the AI is paused, can't be started or is back (``ai_pause.py``): fixed words, and a note that is only shown. A sign-in on the
web page does not count here, and a key counts nowhere else: ``app.look_at_the_request`` sends every request to one
of the two checks, never to both.

Everything is JSON. An error is ``{"error": "a_code", "message": "words for a person"}``.
"""

from __future__ import annotations

import contextvars
import dataclasses
import io
import re
import secrets
import threading
from collections import OrderedDict
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlsplit

from flask import Flask, Response, g, jsonify, request

from .. import __version__, actor, ai as asking, ai_pause, background, commands, server
from ..access_keys import ASK_PER_DAY, CHECK, PAUSE, PREFIX, SUGGEST, TASKS, TEST, AccessKey, KeyProblem, KeysDamaged
from ..config import Config
from ..health import ADDRESS, HARD, TOKEN, UNREACHABLE, evaluate, read_status, status_now
from ..history import ACCESS_KEYS, ADMIN, ActivityLog, describe_event, latest_changes, note_change, when
from ..log import get_logger
from ..mealie import MealieClient
from ..options import CLEANUP_LEVELS, OPTIONS, PARSERS, as_text
from ..state import STATUS_FILE
from ..store import Busy, whole
from ..waiting import DELETE_TAG, EASY, EASY_SYNC, FOOD_WORD, NAMES, NEW_TAG, STEPS, TAGS, TITLES, list_waiting
from . import home, waiting_page
from .history_page import what
from .jobs import JobFailed
from .site import Site

log = get_logger("api")

KEY_TRIES, KEY_WAIT = 10, 15 * 60  # wrong keys per visitor; apart from the sign-in limit
CHECK_EVERY = 30  # seconds between two checks that keys ask for
MAX_RECIPES = 10  # in one test
MAX_ITEMS = 100  # in one answer
KEEP_JOBS = 20
MAX_WAITING = 5  # jobs that wait for the AI at the same time, all keys together
KINDS = (STEPS, NAMES, EASY, EASY_SYNC, TITLES, TAGS, NEW_TAG, DELETE_TAG, FOOD_WORD)  # of what waits
MAX_TEXT = 250  # Home Assistant refuses a state of more than 255 characters
DESCRIPTION = Path(__file__).with_name("openapi.json")  # OpenAPI; a test keeps it in step with the addresses here
_SLUG = re.compile(r"\w[\w-]{0,199}")  # no dots or slashes: it becomes part of an address in Mealie
_USER = re.compile(r"(://)[^/@\s]*@")

RUNNING, DONE, FAILED, STOPPED = "running", "done", "failed", "stopped"


class ApiError(Exception):
    def __init__(self, status: int, code: str, text: str, *, wait: float = 0):
        super().__init__(text)
        self.status, self.code, self.wait = status, code, wait


def error(status: int, code: str, text: str, *, wait: float = 0):
    answer = jsonify(error=code, message=text)
    answer.status_code = status
    if status == 401:
        answer.headers["WWW-Authenticate"] = "Bearer"
    if wait:
        answer.headers["Retry-After"] = str(max(1, int(-(-wait // 1))))
    return answer


# --- work that takes minutes ------------------------------------------------------------------------


class Stopped(Exception):
    """Someone stopped this job, or its key is gone."""


@dataclass
class KeyJob:
    id: str
    key_id: str
    kind: str
    about: dict[str, Any]
    started: datetime
    total: int
    state: str = RUNNING
    results: list[dict[str, Any]] = field(default_factory=list)
    error: str = ""
    finished: datetime | None = None
    waits: str = ""  # for the AI, while a program has paused it: why, in words. ``state`` stays "running", as programs know it
    stop: threading.Event = field(default_factory=threading.Event, repr=False)

    def to_data(self, results: bool = True) -> dict[str, Any]:
        return {"id": self.id, "kind": self.kind, **self.about, "state": self.state, "done": len(self.results), "total": self.total,
                "started": _time(self.started), "finished": _time(self.finished), "problem": self.error,
                "waiting_for_ai": bool(self.waits),
                **({"results": list(self.results)} if results else {})}


class KeyJobs:
    """One at a time for all keys together, so the AI gets one question at a time from here; those that wait for the AI
    (``Site.through_pauses``) don't count. The last ones are kept in memory, so a script can come back for the outcome. A restart forgets them."""

    def __init__(self, now: Callable[[], datetime]):
        self.now = now
        self._lock = threading.Lock()
        self._jobs: OrderedDict[str, KeyJob] = OrderedDict()

    def busy(self) -> bool:
        with self._lock:
            return self._busy()

    def _busy(self) -> bool:
        return any(j.state == RUNNING and not j.waits for j in self._jobs.values())

    def waiting(self) -> int:
        """How many wait for the AI."""
        with self._lock:
            return sum(j.state == RUNNING and bool(j.waits) for j in self._jobs.values())

    def go_on(self, job: KeyJob) -> bool:
        """It waited long enough. False while another one runs."""
        with self._lock:
            if self._busy():
                return False
            job.waits = ""
            return True

    def of(self, key_id: str) -> list[KeyJob]:
        """The jobs of this key, the newest first."""
        with self._lock:
            return [j for j in reversed(self._jobs.values()) if j.key_id == key_id]

    def get(self, key_id: str, job_id: str) -> KeyJob | None:
        """Only for the key that started it."""
        return next((j for j in self.of(key_id) if j.id == job_id), None)

    def start(self, key_id: str, kind: str, about: dict[str, Any], total: int, count: Callable[[], None],
              work: Callable[[KeyJob], None], waits: str = "") -> KeyJob | None:
        """None if another one is still running, or too many wait. ``waits``: it starts with waiting for the AI. ``count`` runs when it is sure that this one starts; what it
        raises means it does not."""
        with self._lock:
            if sum(j.state == RUNNING and bool(j.waits) for j in self._jobs.values()) >= MAX_WAITING if waits else self._busy():
                return None
            count()
            job = KeyJob(secrets.token_hex(8), key_id, kind, about, self.now(), total, waits=waits)
            self._jobs[job.id] = job
            for old in [j.id for j in self._jobs.values() if j.state != RUNNING][:max(len(self._jobs) - KEEP_JOBS, 0)]:
                del self._jobs[old]

        def run() -> None:
            state = FAILED
            try:
                work(job)
                state = DONE
            except Stopped:
                state, job.error = STOPPED, "Stopped before it was finished."
            except JobFailed as exc:
                job.error = str(exc)
            except Exception as exc:
                log.error("The job %r of an access key failed", kind, exc_info=exc)
                job.error = "Something went wrong. The log of the container says more."
            finally:
                job.waits, job.finished, job.state = "", self.now(), state  # the state last: then everything else is there

        try:  # with the context of this request, so the history knows which key it was
            threading.Thread(target=contextvars.copy_context().run, args=(run,), name=f"key-{kind}", daemon=True).start()
        except RuntimeError:  # no more threads: never leave a job that looks as if it runs
            job.finished, job.state, job.error = self.now(), FAILED, "The server is too busy."
        return job


class LookingClient(MealieClient):
    """Mealie for the work of a key. Whatever goes wrong above it, it can't change anything there."""

    def __init__(self, *args: Any, **kwargs: Any):
        super().__init__(*args, **kwargs)
        ask = self.http.request

        def only_looking(method: str, path: str, **more: Any) -> Any:
            if method != "GET" and (method, path) != ("POST", "/api/parser/ingredients"):  # that one only answers
                raise RuntimeError(f"an access key tried to change Mealie ({method})")
            return ask(method, path, **more)

        self.http.request = only_looking  # type: ignore[method-assign]


# --- what can be looked at ------------------------------------------------------------------------------


def _time(t: datetime | None) -> str | None:
    return t.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ") if t else None


def _short(text: str) -> str:
    return text if len(text) <= MAX_TEXT else text[:MAX_TEXT - 1] + "…"


def status(site: Site, config: Config, busy: bool) -> dict[str, Any]:
    """Flat, and always with the same names, so a dashboard can count on them. ``None``: not known."""
    data = status_now(site.data_dir / STATUS_FILE)
    s = data or {}
    problems = [p for p in s.get("problems") or [] if isinstance(p, dict)]
    codes = {p.get("code") for p in problems}
    healthy, reasons = evaluate(data, site.now()) if data else (None, [])
    texts = [str(p.get("message") or p.get("code") or "?") for p in sorted(problems, key=lambda p: p.get("level") != HARD)]
    waits = home._safe("the waiting list", lambda: [i.kind for i in list_waiting(site.data_dir)], None)
    today = site.today_start()
    changed = home._safe("the history", lambda: home._done_today(latest_changes(site.data_dir, 1, since=today), today), None)
    ai, paused, failed = s.get("ai") or {}, None, None
    working, stopped = site.progress.now() or {}, background.stopped(site.data_dir)
    if not config.ai_on:
        ai_word = "off"
    elif ai.get("stage") == "on":
        paused = ai_pause.current(site.data_dir, site.now())
        failed = None if paused else ai_pause.failed(site.data_dir)
        ai_word = "paused" if paused else "failed" if failed else "ready" if ai.get("answering") else "not_answering"
    else:  # it asks nothing by itself; a job with a key still can
        paused = ai_pause.current(site.data_dir, site.now())
        ai_word = "paused" if paused or str(ai.get("stage")).startswith("paused") else "not_used"
    return {
        "state": "starting" if data is None else "problem" if not healthy else "look" if problems else "ok",
        "healthy": healthy,
        "problem": _short((texts or reasons or [""])[0]),
        "problems": len(problems),
        "waiting": None if waits is None else len(waits),
        "waiting_steps": None if waits is None else waits.count(STEPS),
        "waiting_names": None if waits is None else waits.count(NAMES),
        "waiting_easy": None if waits is None else waits.count(EASY),
        "waiting_easy_sync": None if waits is None else waits.count(EASY_SYNC),
        "waiting_titles": None if waits is None else waits.count(TITLES),
        "waiting_tags": None if waits is None else waits.count(TAGS),
        "waiting_new_names": None if waits is None else waits.count(NEW_TAG),
        "waiting_deletes": None if waits is None else waits.count(DELETE_TAG),
        "changed_today": changed,
        "last_check": (s.get("lastCycle") or {}).get("at"),
        "last_good_check": s.get("lastGoodCycle"),
        "mealie": "refused" if TOKEN in codes else "not_reachable" if codes & {UNREACHABLE, ADDRESS} else
                  "connected" if s.get("lastGoodCycle") else "unknown",
        "mealie_version": s.get("mealieVersion"),
        "ai": ai_word,
        "ai_paused_reason": paused.reason or None if paused else None,  # these three only when a program said so
        "ai_paused_text": paused.why or None if paused else None,
        "ai_paused_until": _time(paused.until) if paused else None,
        "ai_failed_reason": failed.reason or None if failed else None,  # these two only when a program said that it can't be started
        "ai_failed_text": failed.why or None if failed else None,
        "ai_busy": asking.busy(),
        "ai_can": list(ai_pause.CAN),
        "ai_last_seen": ai.get("lastSeen") if config.ai_on else None,
        "ai_waiting": None if data is None else _for_the_ai(s) if config.ai_on else 0,
        "dry_run": config.dry_run,
        "writing_stopped": bool(s.get("writesStopped")),
        "background_stopped": stopped is not None,  # by the Stop button on Home: not a problem
        "background_stopped_since": _time(stopped.since) if stopped else None,
        "working_on": working.get("text"),  # these four only while a recipe is in hand
        "working_recipe": working.get("recipe") or None,
        "working_done": working.get("done") if working.get("total") else None,
        "working_total": working.get("total") or None,
        "job_running": busy,
        "version": site.updates.build.version,
        "build": site.updates.build.short or None,  # None: an image without a note about its build
        "build_date": _time(site.updates.build.date),
        "update_available": site.update_found(config).newer,
    }


def _for_the_ai(s: dict[str, Any]) -> int:
    """Recipes that Companion will ask the AI about by itself, as on Home."""
    return background.for_the_ai((s.get("background") or {}).get("waits") or [])


def settings(config: Config) -> dict[str, Any]:
    """Every setting as text, as in settings.yml. Of a secret only whether there is one."""
    return {"settings": {o.key: _USER.sub(r"\1***@", as_text(config.value(o.key))) for o in OPTIONS if not o.secret},
            "secrets_set": [o.key for o in OPTIONS if o.secret and config.value(o.key)]}


def waiting(site: Site, limit: int, kind: str = "") -> dict[str, Any]:
    """What waits for an OK, the oldest first, with the whole suggestion. ``kind``: only these; ``total`` then counts only these too."""
    items = [i for i in list_waiting(site.data_dir) if not kind or i.kind == kind]
    out = []
    for item in items[:limit]:
        saved = waiting_page.saved_item(site.data_dir, item.id)
        if saved is None:  # just handled
            continue
        card = waiting_page._card(item, saved, lambda slug: "")
        out.append({"id": item.id, "kind": item.kind, "title": item.title, "detail": item.detail, "since": item.since,
                    "recipe": item.target if item.kind in (STEPS, NAMES, TITLES, EASY, EASY_SYNC, TAGS) else None, "recipes": list(item.recipes),
                    "suggestion": {k: v for k, v in card.items() if k not in ("id", "kind", "link")}})
    return {"total": len(items), "items": out}


def history(site: Site, limit: int, since: datetime | None = None) -> dict[str, Any]:
    """Changes to recipes and tags, the newest first. Never who did it, and nothing that is only for admins or
    that needs a permission to read."""
    rows: list[tuple[str, dict[str, Any]]] = [(c.at, {
        "type": "recipe", "name": c.name or c.slug, "recipe": c.slug, "what": what(c), "state": c.status,
        "added": list(c.added), "removed": list(c.removed), "by": c.by or None})
        for c in latest_changes(site.data_dir, limit)]
    rows += [(str(e.get("at") or ""), {
        "type": "tag", "name": str(e.get("name") or ""), "recipe": None, "what": describe_event(e), "state": None,
        "added": [], "removed": [], "by": e.get("by")})
        for e in ActivityLog(site.data_dir).recent(limit=limit, want=lambda e: not e.get("need"))]
    return {"items": [{"at": at, **row} for at, row in home.newest_first(rows)[:limit] if since is None or (when(at) or since) > since]}


# --- the addresses ------------------------------------------------------------------------------------------


def is_api(path: str, endpoint: str | None) -> bool:
    return path == "/api" or path.startswith("/api/") or (endpoint or "").startswith("api_")


def add_to(app: Flask, site: Site) -> Callable[[], Any]:
    """Puts the addresses in the app. Returns the check for each request to them."""
    jobs = site.key_jobs = KeyJobs(site.now)
    last_check = [float("-inf")]
    last_back = [float("-inf")]
    check_lock = threading.Lock()

    def check_key():
        """None = go on, with ``g.key``; anything else is the answer."""
        try:
            _check_key()
        except ApiError as exc:
            return error(exc.status, exc.code, str(exc), wait=exc.wait)
        return None

    def _check_key() -> None:
        if PREFIX in request.path or any(PREFIX in part for pair in request.args.items(multi=True) for part in pair):
            raise ApiError(400, "key_in_address", "Never put a key in the address: addresses end up in logs. Send it in the "
                           "header Authorization: Bearer <key>. Remove this key on the page Access keys and make a new one.")
        if g.config is None:
            raise ApiError(503, "not_set_up", "Companion is not set up yet.")
        scheme, _, text = request.headers.get("Authorization", "").strip().partition(" ")
        text = text.strip()
        if scheme.lower() != "bearer" or not text:
            raise ApiError(401, "no_key", "Send an access key in the header Authorization: Bearer <key>.")
        try:
            key = site.keys.find(text) if text.startswith(PREFIX) and len(text) < 200 else None
        except KeysDamaged as exc:
            if not site.key_told.start("", "damaged file", 1, 3600):
                log.error("%s. No access key works until the file is repaired or removed", exc)
            raise ApiError(503, "keys_damaged", "The list of keys can't be read. The log of the container says more.") from None
        address = g.visitor.address
        if key is None:
            # A key can't be guessed (256 random bits). So this limit is only for wrong ones: in Docker, many
            # visitors can share one address, and one bad script must not stop the dashboard beside it.
            left = site.key_limit.start("", address, KEY_TRIES, KEY_WAIT)
            if not site.key_told.start("", address, 1, 3600):
                log.warning("Refused a wrong access key from %s (said once an hour)", address)
            if left:
                raise ApiError(429, "too_many_wrong_keys", "Too many wrong keys. Wait before you try again.", wait=left)
            raise ApiError(401, "wrong_key", "This key does not work. It may have been removed.")
        if not g.at_home:
            if not key.outside:
                raise ApiError(403, "only_at_home", "This key only works from your home network.")
            if not g.https:
                raise ApiError(403, "needs_https", "From outside your home a key only works with https.")
        wait = site.key_pace.wait(key.id)
        if wait:
            raise ApiError(429, "too_many_requests", "Too many requests in a minute with this key.", wait=wait)
        g.key = key
        actor.act_as(actor.Actor(actor.KEY, key.name))
        try:
            if site.keys.used(key):
                note_change(site.data_dir, ACCESS_KEYS, [f"First use of the key {key.name}"], need=ADMIN)
        except (Busy, OSError, KeysDamaged) as exc:  # looking goes on without it
            log.debug("The last use of a key was not saved: %s", type(exc).__name__)

    # --- helpers for the addresses ---

    def allowed(task: str) -> AccessKey:
        if task not in g.key.can:
            raise ApiError(403, "switched_off", f"“{TASKS[task][0]}” is off for this key. An admin can switch it on in "
                           "Companion under Settings, Access keys.")
        return g.key

    def limit(default: int) -> int:
        text = request.args.get("limit", str(default))
        if not (text.isascii() and text.isdecimal() and len(text) < 6 and int(text) > 0):
            raise ApiError(400, "bad_request", f"limit must be a number from 1 to {MAX_ITEMS}.")
        return min(int(text), MAX_ITEMS)

    def body(**known: bool) -> dict[str, Any]:
        """The JSON that was sent, with only these names in it (True: must be there)."""
        try:
            data = request.get_json(force=True, silent=True)
        except RecursionError:
            raise ApiError(400, "bad_request", "That JSON has too many lists in lists.") from None
        if not whole(data):
            raise ApiError(400, "bad_request", "That JSON has too many lists in lists, or text that can't be read.")
        if not isinstance(data, dict):
            raise ApiError(400, "bad_request", f"Send a JSON object with: {', '.join(known)}.")
        if set(data) - set(known):
            raise ApiError(400, "bad_request", f"Not known: {', '.join(sorted(map(str, set(data) - set(known))))[:100]}. "
                                               f"These are: {', '.join(known)}.")
        for name, must in known.items():
            if must and not data.get(name):
                raise ApiError(400, "bad_request", f"{name} is missing.")
        return data

    def one_of(data: dict[str, Any], name: str, choices: tuple[str, ...], fallback: str = "") -> str:
        value = data.get(name, fallback)
        if value not in choices:
            raise ApiError(400, "bad_request", f"{name} must be one of: {', '.join(choices)}.")
        return value

    def slug(value: Any) -> str:
        text = value.strip() if isinstance(value, str) else ""
        if "://" in text:  # the address of the recipe in Mealie works too
            try:
                text = urlsplit(text).path.rstrip("/").rpartition("/")[2]
            except ValueError:
                text = ""
        if not _SLUG.fullmatch(text):
            raise ApiError(400, "bad_request", "A recipe is the last part of its address in Mealie, for example tomato-soup.")
        return text

    def need_ai(data: dict[str, Any]) -> str:
        """Why a job starts with waiting; "" when it can ask at once. ``wait``: the sender is fine with a job that waits for the end of a pause."""
        wait = data.get("wait", False)
        if type(wait) is not bool:
            raise ApiError(400, "bad_request", "wait must be true or false.")
        if not g.config.ai_on:
            raise ApiError(409, "ai_off", "This needs the AI, and that is off in Companion.")
        if paused := site.ai_pause_words():
            if wait:
                return paused
            raise ApiError(409, "ai_paused", "This needs the AI, and a program said that it is paused. Try again later, or send \"wait\": true.", wait=60)
        site.ai_helper.want()
        ai = (status_now(site.data_dir / STATUS_FILE) or {}).get("ai") or {}
        if ai.get("stage") == "on" and ai.get("away"):  # nobody there at the last look: don't let a job wait for its time limit
            raise ApiError(409, "ai_away", "This needs the AI, and nobody is there. " + ("Your AI helper is told. Try again in a minute."
                           if g.config.ai_helper_url else "Companion looks again within 5 minutes."), wait=60)
        return ""

    def start(task: str, kind: str, about: dict[str, Any], recipes: int, note: str, work: Callable[[KeyJob, Config], None],
              waits: str = "", chosen: Callable[[Config], Config] = lambda config: config):
        """``work`` starts again after a pause of the AI, with the settings of then; ``chosen`` puts back what the sender chose."""
        key = allowed(task)

        def count() -> None:
            if site.keys.ask(key.id, recipes) < 0:
                now = site.now().astimezone(timezone.utc)
                raise ApiError(429, "enough_for_today", f"This key may have at most {ASK_PER_DAY} recipes looked at in a day "
                                                        "(UTC).", wait=86400 - (now.hour * 3600 + now.minute * 60 + now.second))

        def run(job: KeyJob) -> None:
            def wanted(_now: Config) -> bool:
                go_on(job, task)
                return False

            site.through_pauses(job, config, lambda now: work(job, chosen(now)), wanted, lambda: not site.jobs.busy() and jobs.go_on(job))

        config = g.config
        if site.jobs.busy() and not waits:  # people go first
            raise ApiError(409, "busy", "Companion is busy with something that was started on its pages. Try again later.", wait=60)
        try:
            job = jobs.start(key.id, kind, about, recipes, count, run, waits)
        except KeyProblem as exc:  # the key was removed a moment ago
            raise ApiError(401, "wrong_key", str(exc)) from None
        except (Busy, OSError, KeysDamaged) as exc:
            log.error("A job of an access key was not started: %s", type(exc).__name__)
            raise ApiError(503, "not_now", "Companion can't write to its data folder right now. Nothing was started.", wait=60) from None
        if job is None:
            raise ApiError(409, "busy", f"{MAX_WAITING} jobs wait for the AI already." if waits else
                           "Another job of an access key is still running. One at a time.", wait=60)
        log.info("The access key %s started: %s", key.name, note)
        note_change(site.data_dir, ACCESS_KEYS, [note], need=ADMIN)
        return jsonify(job.to_data()), 202

    def go_on(job: KeyJob, task: str) -> None:
        """Before each recipe: is it still wanted, and is the key still allowed to?"""
        if job.stop.is_set() or not site.keys.may(job.key_id, task):
            raise Stopped

    def mealie(config: Config) -> LookingClient:
        return LookingClient(config.mealie_url, config.token, leave_alone=config.leave_alone_tags)

    @app.errorhandler(ApiError)
    def api_error(exc: ApiError):
        return error(exc.status, exc.code, str(exc), wait=exc.wait)

    # --- looking ---

    @app.get("/api/v1/", strict_slashes=False)
    def api_about():
        key = g.key
        asked = key.asked if key.day == site.now().date().isoformat() else 0
        return jsonify(name=key.name, version=__version__, may_start=list(key.can), recipes_left_today=max(0, ASK_PER_DAY - asked),
                       look=["/api/v1/status", "/api/v1/settings", "/api/v1/waiting", "/api/v1/history", "/api/v1/jobs", "/api/v1/openapi.json"],
                       ai_pause_reasons=ai_pause.REASONS, ai_failed_reasons=ai_pause.FAILED_REASONS,
                       start={"/api/v1/check": CHECK in key.can, "/api/v1/suggest": SUGGEST in key.can,
                              "/api/v1/tests": TEST in key.can, "/api/v1/ai": PAUSE in key.can})

    @app.get("/api/v1/openapi.json")
    def api_openapi():
        return Response(DESCRIPTION.read_bytes(), content_type="application/json")

    @app.get("/api/v1/status")
    def api_status():
        return jsonify(status(site, g.config, jobs.busy()))

    @app.get("/api/v1/settings")
    def api_settings():
        return jsonify(settings(g.config))

    @app.get("/api/v1/waiting")
    def api_waiting():
        kind = request.args.get("kind", "")
        if kind and kind not in KINDS:
            raise ApiError(400, "bad_request", f"kind must be one of: {', '.join(KINDS)}.")
        return jsonify(waiting(site, limit(20), kind))

    @app.get("/api/v1/history")
    def api_history():
        text = request.args.get("since", "")
        since = when(text.replace(" ", "+"))  # a + in an address arrives as a space
        if text and since is None:
            raise ApiError(400, "bad_request", "since must be a time such as 2026-01-31T18:00:00Z.")
        return jsonify(history(site, limit(20), since))

    @app.get("/api/v1/jobs")
    def api_jobs():
        return jsonify(items=[j.to_data(results=False) for j in jobs.of(g.key.id)])

    @app.get("/api/v1/jobs/<job_id>")
    def api_job(job_id: str):
        return jsonify(my_job(job_id).to_data())

    def my_job(job_id: str) -> KeyJob:
        job = jobs.get(g.key.id, job_id)
        if job is None:
            raise ApiError(404, "not_found", "This key has no such job. A restart of Companion forgets them.")
        return job

    # --- starting: each needs its own switch ---

    @app.post("/api/v1/jobs/<job_id>/stop")
    def api_stop(job_id: str):
        """Stops after the recipe it is busy with. A key may always stop its own job."""
        job = my_job(job_id)
        job.stop.set()
        return jsonify(job.to_data(results=False)), 202

    @app.post("/api/v1/check")
    def api_check():
        allowed(CHECK)
        with check_lock:
            left = last_check[0] + CHECK_EVERY - site.clock()
            if left > 0:
                raise ApiError(429, "just_checked", f"A check was asked for less than {CHECK_EVERY} seconds ago.", wait=left)
            last_check[0] = site.clock()
        before = (read_status(site.data_dir / STATUS_FILE) or {}).get("lastCycle") or {}
        site.check_now.set()
        log.info("The access key %s asked for a check now", g.key.name)
        return jsonify(asked=True, last_check=before.get("at"),
                       message="The check starts in a moment. It is done when last_check in /api/v1/status changes."), 202

    @app.post("/api/v1/ai")
    def api_ai():
        """A program of the owner's own says that the AI is paused, can't be started, or is back."""
        allowed(PAUSE)
        data = body(state=True, reason=False, note=False, minutes=False, again_within=False)
        state = one_of(data, "state", (ai_pause.PAUSED, ai_pause.FAILED, ai_pause.BACK, ai_pause.ALIVE))
        reasons = {ai_pause.PAUSED: ai_pause.REASONS, ai_pause.FAILED: ai_pause.FAILED_REASONS}.get(state, {**ai_pause.REASONS, **ai_pause.FAILED_REASONS})
        reason = one_of(data, "reason", tuple(reasons)) if data.get("reason") else ""
        note, minutes = data.get("note") or "", data.get("minutes", ai_pause.MINUTES)
        if not isinstance(note, str) or PREFIX in note:
            raise ApiError(400, "bad_request", "note must be a few words, never a key.")
        if type(minutes) is not int or not 1 <= minutes <= ai_pause.MAX_MINUTES:  # True is not a number here
            raise ApiError(400, "bad_request", f"minutes must be a whole number from 1 to {ai_pause.MAX_MINUTES}.")
        again = data.get("again_within")
        if again is not None and (type(again) is not int or not 1 <= again <= ai_pause.MAX_MINUTES):
            raise ApiError(400, "bad_request", f"again_within must be a whole number of minutes from 1 to {ai_pause.MAX_MINUTES}.")
        now, data = site.now(), status_now(site.data_dir / STATUS_FILE)
        can = {"can": list(ai_pause.CAN)}
        work = {"ai_waiting": None if data is None else _for_the_ai(data) if g.config.ai_on else 0}  # enough to decide whether to start the AI
        try:
            expected = _time(ai_pause.expect(site.data_dir, g.key.id, again, now))
            if state == ai_pause.ALIVE:
                return jsonify(state=state, reason=None, text=None, until=None, expected=expected, **work, **can, busy=asking.busy(),
                               message="Noted. This changes nothing about the AI.")
            if state == ai_pause.FAILED:
                said, new = ai_pause.fail(site.data_dir, reason, note, now)
                if new:
                    log.info("The access key %s said that the AI can't be started", g.key.name)
                return jsonify(state=state, reason=said.reason or None, text=said.why or None, until=None, expected=expected, **work, **can, busy=asking.busy(),
                               message="This ends when a program says back, or when Companion sees the AI answer.")
            if state == ai_pause.PAUSED:
                pause, new = ai_pause.start(site.data_dir, reason, note, minutes, now)
                if new:
                    log.info("The access key %s said that the AI is paused", g.key.name)
                return jsonify(state=state, reason=pause.reason or None, text=pause.why or None, until=_time(pause.until), expected=expected, **work, **can,
                               busy=asking.busy(),  # after the pause was noted: from False on, no question comes any more
                               message="The pause ends by itself at that time. Say paused again before then to go on.")
            if ai_pause.end(site.data_dir, now):
                log.info("The access key %s said that the AI is back", g.key.name)
        except (Busy, OSError) as exc:
            log.error("What a program said about the AI was not saved: %s", type(exc).__name__)
            raise ApiError(503, "not_now", "Companion can't write to its data folder right now. Nothing was changed.", wait=60) from None
        with check_lock:  # a program that keeps saying it must not keep the service busy
            soon = site.clock() - last_back[0] >= CHECK_EVERY
            if soon:
                last_back[0] = site.clock()
        if soon:
            site.check_now.set()
        return jsonify(state=state, reason=None, text=None, until=None, expected=expected, **work, **can, busy=asking.busy(), message="Companion tries the AI at its next check"
                                                                   f"{', which starts in a moment' if soon else ''}.")

    @app.post("/api/v1/suggest")
    def api_suggest():
        allowed(SUGGEST)
        data = body(recipe=True, what=True, wait=False)
        kind, recipe = one_of(data, "what", (STEPS, NAMES, EASY, TAGS)), slug(data["recipe"])
        waits = need_ai(data)

        def work(job: KeyJob, config: Config) -> None:
            go_on(job, SUGGEST)
            client = mealie(config)
            found = client.get_recipe(recipe)
            said = waiting_page.suggest_again(config, site.make_ai(config), client, f"{kind}:{found['id']}")
            job.results.append({"recipe": found["slug"], "name": found["name"], "result": said["text"], "report": ""})

        return start(SUGGEST, "suggest", {"what": kind, "recipe": recipe}, 1, f"Asked the AI for new {kind} for {recipe}", work, waits)

    @app.post("/api/v1/tests")
    def api_tests():
        allowed(TEST)
        data = body(kind=True, recipes=True, level=False, parser=False, wait=False)
        kind = one_of(data, "kind", ("cleanup", "tags", "parse"))
        if not isinstance(data["recipes"], list) or len(data["recipes"]) > MAX_RECIPES:
            raise ApiError(400, "bad_request", f"recipes must be a list of at most {MAX_RECIPES} recipes.")
        recipes = list(dict.fromkeys(slug(r) for r in data["recipes"]))
        about: dict[str, Any] = {"test": kind}
        config, waits = g.config, ""
        if "level" in data:
            if kind != "cleanup":
                raise ApiError(400, "bad_request", "level is only for the test cleanup.")
            config = dataclasses.replace(config, cleanup_level=one_of(data, "level", CLEANUP_LEVELS))
        if "parser" in data:
            if kind != "parse":
                raise ApiError(400, "bad_request", "parser is only for the test parse.")
            config = dataclasses.replace(config, parser=one_of(data, "parser", PARSERS))
        about |= {"level": config.cleanup_level} if kind == "cleanup" else {"parser": config.parser} if kind == "parse" else {}
        if kind != "parse":
            waits = need_ai(data)

        def chosen(now: Config) -> Config:
            return dataclasses.replace(now, cleanup_level=config.cleanup_level, parser=config.parser)

        def work(job: KeyJob, config: Config) -> None:
            left = [r for r in recipes if r not in {x["recipe"] for x in job.results}]  # after a pause: what is done stays
            said = io.StringIO()

            def each(asked: str, name: str, result: str, report: str) -> None:
                job.results.append({"recipe": asked, "name": name, "result": result, "report": report})
                if len(job.results) < job.total:
                    go_on(job, TEST)

            go_on(job, TEST)
            client = mealie(config)
            if why := server.confirm(site.data_dir, client):
                raise JobFailed(why)
            if kind == "parse":
                commands.eval_parse(config, None, said, client=client, slugs=left, each=each)
            else:
                run = commands.eval_cleanup if kind == "cleanup" else commands.eval_tags
                run(config, None, said, client=client, ai=site.make_ai(config), slugs=left, each=each)
            if not job.results:  # refused before the first one, for example a mistake in tags.yml
                raise JobFailed(_short(said.getvalue().strip()) or "Nothing was tested.")

        words = {"cleanup": f"clean-up ({config.cleanup_level})", "tags": "tags", "parse": f"parser ({config.parser})"}[kind]
        return start(TEST, "test", about, len(recipes),
                     f"Started a test: {words}, {len(recipes)} recipe{'s' if len(recipes) != 1 else ''}", work, waits, chosen)

    return check_key
