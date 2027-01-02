"""The service: one cycle every ``POLL_SECONDS``.

Before each cycle: if settings.yml or secrets.yml changed, use the new settings; if they are not
valid, keep the old ones and say so (a warning, not a stop).

Each cycle, in order:
1. Check Mealie (``/api/app/about``) and the token (``/api/users/self``).
2. First start only: choose the cutoff (the newest recipe's ``createdAt``, Mealie's own clock).
3. At start and every ``SELF_TEST_MINUTES`` (every cycle while failing): parser self-test on "2 cups flour".
4. List recipes created after the cutoff (all with ``BACKFILL``). Skip those already
   handled at this ``updatedAt`` and those on the skip list.
5. Settle: a recipe is processed only once its ``updatedAt`` has stayed the same for
   ``SETTLE_SECONDS`` by our own clock (so the two clocks never need to agree).
6. Process at most ``RECIPES_PER_CHECK`` recipes, unless a hard problem blocks writing.
7. Send alerts that are due, save ``state.json``, write ``status.json``.

After the parse stage, the AI stage (with ``AI_TAGS=true`` and/or ``CLEANUP=true``): recipes
the parse stage finished wait in ``state.json`` for the AI pass. AI tags first: categories and
tags from tags.yml, written directly (``write: direct``, undo works) or saved as a suggestion
(``write: suggest``, and always in a dry run); new names wait for the owner. Before the AI is
asked, tag clean-up (tag_cleanup.py) takes junk and duplicate tags off the recipe. Then clean-up,
which saves a suggestion for a person to approve (it never changes the recipe by itself). Then step names (``STEP_NAMES``),
also only suggested. They must fit the steps as they end up, so while new steps wait for an OK, or the measure stage
still has to change the steps, the recipe waits in ``state.json`` and goes back to the AI stage after that. When the AI does not answer,
only this stage waits; parsing goes on. ``AI_UNAVAILABLE`` says how long a recipe waits:
``wait-then-continue`` (up to ``AI_WAIT_HOURS``), ``wait`` (until the AI is back) or
``continue`` (not at all). A recipe that stops waiting is kept for ``AI_CATCH_UP`` (if on)
and gets its AI pass once the AI is back. One alert when a recipe has waited
``AI_ALERT_MINUTES``, one when the AI is back. The AI never makes the service unhealthy.
Every ``LOOK_EVERY`` a thread of its own asks the AI server for its list of models, which loads none, to see whether it is there. That changes
what Home and the status say, and makes a check try the AI at once when it is back. It never keeps a recipe from being tried.
A program of the owner's own can say that the AI is paused (ai_pause.py): then it is not asked, and
there are no alerts about it. When the pause is over the AI is tried at once.

Then the measure stage (``MEASURE_STEPS``, ``MEASURE_LINES``, ``MEASURE_NOTE``, ``STEP_TIMES``, ``LINK_STEPS``; no AI): it adds the other system of
measurement, and the time a step says. It comes last, so the AI and the person who checks its steps see the recipe as it was written: a recipe
waits while the AI still has to look at its steps, or while new steps wait for an OK.
Every ``OLDER_EVERY``, older recipes that a person had measured (so not on the list of step 4) are compared by ``updatedAt``:
in an edited one Companion's own brackets are made right again, and nothing else is done to it.

Then title clean-up (``TITLE_REMOVE_WORDS``, ``TITLE_TIDY``; no AI), once the other stages of a recipe are over: listed
words come off the name, and a name in CAPITALS gets normal ones. The new name waits for an OK (``TITLE_APPLY=ask``, and always
in a dry run) or is written (``auto``).

Then the author (``KEEP_AUTHOR``; no AI, not in a dry run): Mealie reads the page of a new recipe once more, one recipe a cycle and
once for each, and who wrote it is kept with the recipe (author.py). Companion never visits the page itself here.

Hourly, the tidy stage (``AI_TAGS=true`` or ``TIDY_WITHOUT_AI_TAGS=true``, a reviewed tags.yml, ``TAG_CLEANUP`` not off, no dry
run): new recipes when AI tags is off (else the AI pass does those), older recipes with ``existing_recipes: auto``, then tags left on no recipe, which wait for
the owner (``approve``) or are deleted (``auto``).

Home shows what it is busy with and what waits (background.py). After Stop there the recipe in hand is finished, and until
someone presses Continue a check only looks: no stage starts a recipe, deletes a tag or asks the AI.
"""

from __future__ import annotations

import dataclasses
import functools
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Callable, Iterable
from urllib.parse import quote

from . import TESTED_MEALIE_VERSIONS, __version__, release
from .catalog import Catalog, normalize
from . import settings as settings_files
from .food_case import AS_WRITTEN
from .config import Config, ConfigError, check_notify_url, describe_changes, load_saved, note_settings_by_hand
from .history import EASY_PAIR, note_change
from .people import APPROVE
from .health import (ADDRESS, BACKUP, BACKUP_RIGHTS, CYCLE_ERROR, DATA, HARD, RIGHTS, SELF_TEST, SERVER, SETTINGS, SOFT, STATE, SYNC_BACKUP,
                     TAG_QUEUE,
                     TOKEN, UNREACHABLE, VERSION,
                     WARNING, WRITES_STOPPED, Alerts, Problem, data_problem, evaluate, problems_to_json, write_status)
from .as_is import AsIsStore
from .gone import SURE_AFTER, GoneRecipes
from .httpclient import AUTH, FORBIDDEN, NETWORK, NOT_FOUND, REDIRECT, TIMEOUT, HttpError
from .ai import AiBadReply, AiClient, AiError, AiPaused, AiUnavailable, way_of
from .ai import busy as ai_busy
from .cleanup_feature import (CleanupRefused, SuggestionRejected, SuggestionStore, apply_suggestion, follow_recipe,
                              is_cleaned, nothing_to_check, suggest, suggestions_after_parse)
from .report import message_reason
from .log import add_secrets, get_logger
from .mealie import MealieClient
from .measure_feature import MeasureSettings
from .my_notify import (AI as AI_EVENT, FOODS, PROCESSED, REVIEW, SKIPPED, SUGGESTION, TAGS as TAGS_WAIT, UNUSED, Courier, first_summary_day, summary_day)
from .notify import notify_policy
from .options import DRY_PARTS
from .preview import PreviewStore, entry_of, measures_of, no_percents_of
from .parse_feature import DONE, ParseSettings, SaveFailed, is_locked_for, is_marked, process_recipe, rules_of
from .state import CUTOFF_REQUEST_FILE, STATUS_FILE, Busy, State, cutoff_time, iso, write_lock
from .store import WRITTEN, SnapshotStore, cant_write, own_trouble, read_json, utc_now
from .writer import EditedMeanwhile, LeftAlone, OnlyTag, VerifyError, WriteResult, has_tag, left_alone_by, name_taken, not_chosen, refuse_left_alone
from . import ai_foods, ai_helper, ai_pause, author, background, easy, easy_notes, easy_sync, food_words, health, mealie_backup, measure_again, measure_feature, server, step_names, tag_cleanup, tagging, titles
from .tagsettings import TagSettingsError, load as load_tag_settings
from .waiting import EASY, NAMES, STEPS, TAGS, TagQueue

log = get_logger("loop")

WRITES = {"cleanup": STEPS, "names": NAMES, "tags": TAGS}  # the feature of a write -> the kind of idea it was
WRITE_LOCK_WAIT = 30  # seconds to wait for a command (process, undo) to finish
SYNC_TOLD = 3  # changes between a recipe and its easy copy told one by one; more at once are one message
SELF_TEST_LINE = "2 cups flour"
FORGET_PER_CYCLE = 200  # old undo data to clear in one cycle
AI_FOODS_SECONDS = 600  # after so long with AI_FOODS, the other new recipes go in the next cycle
AI_PER_CYCLE = 3  # AI replies take seconds to minutes; keep each cycle short
AI_RETRY_EVERY = timedelta(minutes=10)  # while the AI is down, try it again this often
LOOK_EVERY = 5 * 60  # seconds between two looks whether the AI is there: not more often, for a computer that wants to sleep
TIDY_PER_CYCLE = 5  # existing recipes tidied per cycle (existing_recipes: auto)
SETTINGS_QUIET = 2  # seconds a settings file must be unchanged before it is read
NAMES_EVERY = timedelta(minutes=10)  # look this often whether a food in Mealie is written another way
NAMES_BACKUP_AGAIN = timedelta(hours=1)  # after a backup for that failed
OLDER_EVERY = timedelta(minutes=10)  # look this often whether an older recipe with the other measurements was edited
TIDY_EVERY = timedelta(hours=1)  # look for unused tags (and recipes to tidy) this often


def run_self_test(client: MealieClient, parser: str) -> str | None:
    """Parse "2 cups flour" and check the answer. None if it passed, else what was wrong.

    Network, timeout and token errors are raised (they are about Mealie, not the parser).
    """
    try:
        item = client.parse_ingredients([SELF_TEST_LINE], parser)[0]
    except HttpError as exc:
        if exc.kind in (NETWORK, TIMEOUT, AUTH):
            raise
        return f"the parser answered with an error ({exc})"
    ing = item["ingredient"]
    qty = ing.get("quantity")
    if isinstance(qty, bool) or not isinstance(qty, (int, float)) or abs(qty - 2) > 1e-6:
        return f"quantity {qty!r} instead of 2"
    unit = ing.get("unit") if isinstance(ing.get("unit"), dict) else {}
    food = ing.get("food") if isinstance(ing.get("food"), dict) else {}
    if "cup" not in normalize(f"{unit.get('name') or ''} {unit.get('pluralName') or ''}"):
        return f"unit {unit.get('name')!r} instead of cup"
    if "flour" not in normalize(food.get("name") or ""):
        return f"food {food.get('name')!r} instead of flour"
    if unit.get("id") and unit["id"] not in {u["id"] for u in client.list_units()}:
        return "the unit id it gave is not in Mealie's unit list"
    if food.get("id") and food["id"] not in {f["id"] for f in client.list_foods()}:
        return "the food id it gave is not in Mealie's food list"
    return None


def _parse_settings(config: Config) -> ParseSettings:
    return ParseSettings(parser=config.parser,
                         rules=rules_of(config),
                         review_tag=config.review_tag, done_tag=config.done_tag, dry_run="ingredients" in config.dry_parts,
                         ai_foods=config.ai_foods and config.ai_on, ai_tag=config.ai_tag)


def _ai_settings(config: Config) -> tuple:
    return (config.uses_ai, config.ai_base_url, config.ai_model, config.ai_api_key,
            config.ai_timeout_seconds, config.ai_max_tokens, config.ai_context, config.ai_extra)


class _Abort(Exception):
    """Mealie stopped answering, the token was rejected, or the data folder can't be written, in the middle of a cycle."""


class _TryLater(Exception):
    """This recipe's AI pass waits for the next cycle (the recipe was busy or edited)."""


def _step(code: str):
    """For a stage of the check: what Home says while it is busy with a recipe."""
    def wrap(stage):
        @functools.wraps(stage)
        def run(self, *args):
            with self.progress.step(code):
                return stage(self, *args)
        return run
    return wrap


class Companion:
    def __init__(self, config: Config, client: MealieClient, *, notifier=None, now=utc_now,
                 stop: threading.Event | None = None, ai: AiClient | None = None, tz=None,
                 make_client=None, check_now: threading.Event | None = None, backup_run=None,
                 progress: background.Progress | None = None, helper: ai_helper.AiHelper | None = None):
        self.config = config
        self.check_now = check_now or threading.Event()  # set = don't wait for the next check
        self.progress = progress or background.Progress()  # for Home
        self.client = client
        self._make_client = make_client or (lambda c: MealieClient(c.mealie_url, c.token, leave_alone=c.leave_alone_tags))
        self._settings_seen = settings_files.NO_FILES  # so the first cycle reads the files once more
        self.now = now
        self.stop = stop or threading.Event()
        self.data_dir = Path(config.data_dir)
        self.store = SnapshotStore(self.data_dir)
        self._fresh = server.fresh_mark(self.data_dir)
        self.state = State.load(self.data_dir)
        self.alerts = Alerts(notifier, self.state.alerted, log, notify_policy(config))
        self.settings = _parse_settings(config)
        self.measure = MeasureSettings.of(config)
        self.problems: dict[str, Problem] = {}
        self.started_at = now()
        self.last_good: datetime | None = None
        self.last_cycle: dict = {}
        self.self_test: dict = {"ok": None, "at": None, "detail": "not run yet"}
        self._next_self_test: datetime | None = None
        self._next_forget: datetime | None = None
        self._observed: dict[str, tuple[str, datetime]] = {}  # id -> (updatedAt, first seen)
        self._failures: dict[str, tuple[str, int]] = {}  # id -> (updatedAt, attempts)
        self._data_seen = False  # trouble with Companion's own files since the last whole check
        self._outside: set[str] = set()  # ONLY_TAG, ONLY_USERS: the ids of the recipes that are not chosen, as Mealie's list said at this check
        self._inside_copies: set[str] = set()  # and of the easy copies whose original has it
        self._pressed: set[str] = set()  # someone pressed "Ask again" for these: done all the same
        self._later: dict[str, datetime] = {}  # id -> not before: the file for it can't be used, and the AI is not asked for nothing
        self._easy_off = False  # which recipes have an easy copy can't be read now
        self._easy_known: set[str] = set()  # the ids of the copies and their originals when it last could
        self._stop_unsaved = ""  # why writing is stopped, while that can't be kept in the data folder
        self._foods_left: dict[str, set[str]] = {}  # id -> foods made for a recipe that was not saved yet
        self._foods_refused = False
        self._dry_seen: set[tuple[str, str]] = set()  # dry run: reported once, never saved
        self.user: dict | None = None
        self.mealie_version: str | None = None
        self.totals = {"updated": 0, "reviewTagged": 0, "nothingToDo": 0, "skipped": 0, "failed": 0,
                       "suggestions": 0, "stepsApplied": 0, "tagged": 0, "tagSuggestions": 0, "tidied": 0, "tagsDeleted": 0,
                       "measured": 0, "nameSuggestions": 0, "easySuggestions": 0,
                       "titleSuggestions": 0, "titlesApplied": 0}
        self.ai = (ai or AiClient.from_config(config, now)) if config.uses_ai else None
        self.suggestions = SuggestionStore(self.data_dir)
        self.tag_suggestions = tagging.TagSuggestionStore(self.data_dir)
        self.name_suggestions = step_names.NameSuggestionStore(self.data_dir)
        self.easy = easy.EasyStore(self.data_dir)
        self.sync = easy_sync.SyncStore(self.data_dir)
        self._sync_seen: dict[str, tuple[list, datetime]] = {}  # id -> (both updatedAt, first seen)
        self._listed: dict[str, str] = {}  # id -> updatedAt of every recipe (only with BACKFILL)
        self._new: set[str] = set()  # the ids the last look for recipes gave: all others are older
        self._next_older: datetime | None = None  # None: at the next cycle
        self._older: dict[str, tuple[str, datetime, str]] = {}  # id -> (updatedAt, first seen, name) of older ones to look at
        self._sync_missing: dict[str, datetime] = {}  # id -> when Mealie first said it is gone
        self.title_suggestions = titles.TitleStore(self.data_dir)
        self.tag_queue = TagQueue(self.data_dir)
        self.previews = PreviewStore(self.data_dir)
        self.gone = GoneRecipes(self.data_dir)
        self._stand_ins_gone = False  # looked for once after a start
        self.as_is = AsIsStore(self.data_dir)
        self.authors = author.AuthorStore(self.data_dir)
        self._as_is_seen: dict[str, list] = {}  # id -> both updatedAt of a pair that was left as it is
        self._archived_seen: dict[str, list] = {}  # the same, of a pair with an archived recipe
        self._tags_file_problem = ""
        self._next_tidy: datetime | None = None  # None: at the next cycle
        self._next_names: datetime | None = None  # the same, for RENAME_FOODS
        self._names_backup: tuple[datetime, str] | None = None  # the last one made for that: when, and why it failed
        self._names_thread = None
        self._tidy_left_alone: set[tuple[str, str]] = set()  # (id, updatedAt): undone, locked or refused
        self.ai_down_since: datetime | None = None  # in memory: a restart tries the AI at once
        self.ai_last_error = ""
        self._ai_next_try: datetime | None = None
        last = ai_pause.read(self.data_dir)  # one that was over before this start is old news
        self._ai_pause_over = last.over_at if last and not last.active(now()) else None
        self._ai_paused = False
        self.ai_seen: datetime | None = None  # when it last answered anything
        self._ai_light: bool | None = None  # does this server have a light question? None: not known
        self._looked: tuple[datetime, bool, str] | None = None  # the last look, for the next check: (when, there or no light question, why it is away)
        self._look_away = False  # the last look found nobody
        self._only_list = False  # its list works but a question failed: only a real answer proves that it is back
        self._look_now = threading.Event()
        self.helper = helper or ai_helper.AiHelper(now)
        self.tz = tz or container_tz()  # for NOTIFY_SUMMARY_TIME
        self.backups = mealie_backup.Scheduler(self.data_dir, now, self.tz, run=backup_run)
        self._notes: list[tuple[str, str, str]] = []  # (event, recipe name, line), sent after the cycle
        self._slugs: dict[str, str] = {}  # recipe name -> slug, of what _notes is about
        self.people = Courier(self.data_dir, now=self.now, tz=self.tz)  # messages to each person's own address
        self._ai_trouble: Problem | None = None  # for people's own messages: recipes wait for the AI
        self._unused_told: set[str] = set()
        self._ai_known = False  # after a restart: does the AI answer? Not known until it did
        self._was_stopped = background.stopped(self.data_dir) is not None  # by the Stop button on Home
        self._vanished: set[str] = set()  # were on Mealie's list and are not any more: deleted, so they wait for nothing
        self._listed_after: str | None = None  # from when on that list was
        self._unread: dict[str, str] = {}  # id -> name: new recipes whose ingredient lines are still to be read
        self._sync_wait: dict[str, str] = {}  # id -> name: pairs of which one was edited, still to be compared
        self._tidy_wait: dict[str, str] = {}  # id -> name: older recipes whose tags are still to be tidied

        if not self.state.usable:
            self._raise(STATE, HARD, self.state.problem or "state file problem")
        else:
            try:
                self.state.save()  # first start: state.json exists before status.json does
            except OSError as exc:
                self._data_trouble(exc)
        if self.state.writes_stopped:
            self._raise(WRITES_STOPPED, HARD, self._stopped_message(self.state.writes_stopped["reason"]))
        self._show_waits()  # also when Mealie is down at the start

    # --- running ----------------------------------------------------------------------

    def run(self) -> None:
        log.info("Mealie Companion %s started: every %d s, parser %s%s", release.in_short(), self.config.poll_seconds,
                 self.config.parser, ", DRY RUN (nothing is changed)" if self.config.dry_run else f", dry run for {self.config.dry_run_parts}" if self.config.dry_run_parts else "")
        self.write_status()
        threading.Thread(target=self._look_on, name="ai-look", daemon=True).start()
        threading.Thread(target=self._helper_on, name="ai-helper", daemon=True).start()
        while not self.stop.is_set():
            self.check_now.clear()  # before the check: whoever asks during it gets another one
            good = self.last_good
            try:
                self.cycle()
            except Exception as exc:  # whatever it is: the service goes on, and looks again at the next check
                self.last_good = good
                self._check_failed(exc)
            self._wait(self.config.poll_seconds)
        log.info("Stopped")

    def _check_failed(self, exc: Exception) -> None:
        """Something outside the parts that look after themselves."""
        log.error("The check failed unexpectedly", exc_info=exc)
        self.progress.clear()
        self.last_cycle = {"at": iso(self.now()), "good": False, "new": 0, "ready": 0, "processed": 0, "errors": 1}
        self._cycle_trouble(exc)
        try:
            if self.alerts.update(self.problems, self.now(), self.config.stale_seconds, self.last_good):
                self.state.set_alerted(self.alerts.alerted)
        except Exception as again:
            log.error("Could not send the alerts (%s: %s)", type(again).__name__, again)
        self.write_status()

    def _cycle_trouble(self, exc: Exception) -> None:
        if own_trouble(exc):
            self._data_trouble(exc)
        else:
            self._raise(CYCLE_ERROR, SOFT, f"The cycle failed unexpectedly: {type(exc).__name__}: {exc}")

    # --- Companion's own files --------------------------------------------------------------

    def _data_trouble(self, exc: OSError) -> None:
        """HARD when the folder can't be written: nothing is started then. Else a warning about this one file."""
        self._data_seen = True
        if isinstance(exc, easy.PairsUnreadable):
            if not self._data_down:
                self._raise(DATA, WARNING, f"{exc}. Easy to follow waits until it can; the ingredients of new recipes are still read. "
                                           "Let Companion's user read that file, or put back a good copy of it.")
            return
        why = cant_write(self.data_dir)
        if why:
            self._raise(DATA, HARD, data_problem(why))
        elif not self._data_down:
            file = Path(str(exc.filename)) if exc.filename else None
            file = file.parent if file and file.name.startswith(".tmp-") else file
            name = file.relative_to(self.data_dir) if file and file.is_relative_to(self.data_dir) else file
            self._raise(DATA, WARNING, f"Companion can't use {name or 'a file'} in its data folder: {exc.strerror or exc}. What needs it waits, "
                                       "and is tried again by itself.")

    @property
    def _data_down(self) -> bool:
        return DATA in self.problems and self.problems[DATA].level == HARD

    def _own_trouble(self, exc: Exception, rid: str = "") -> bool:
        """True: it was not the recipe, so it keeps its place and all its tries, and the next one can go on. ``rid``: the AI was asked
        for it, so it is not tried again at every check. Ends the check when the whole folder can't be written."""
        if not own_trouble(exc):
            return False
        self._data_trouble(exc)
        if self._data_down:
            raise _Abort() from None
        if rid:
            self._later[rid] = self.now() + AI_RETRY_EVERY
        return True

    def _look_at_only_tag(self, now: datetime) -> None:
        """ONLY_TAG and ONLY_USERS: which recipes the service passes over at this check. They keep their place in every list, so that they
        go on when they get the tag or the setting is empty again."""
        s, outside, inside_copies = self.state, set(), set()
        self.client.dry_features = frozenset(f for part in self.config.dry_parts for f in DRY_PARTS[part])
        self.client.outside = self._is_outside if self.config.only_some else None
        if self.config.only_some:
            recipes = self._call(lambda: list(self.client.iter_recipes()))
            inside = {r["id"] for r in recipes if not not_chosen(r, self.config)}
            try:
                copies = {p["copyId"]: rid for rid, p in self.easy.pairs().items()}
            except OSError:  # (then nothing is done to copies anyway)
                copies = {}
            inside_copies = {copy for copy, rid in copies.items() if rid in inside}
            outside = {r["id"] for r in recipes if (copies.get(r["id"]) or r["id"]) not in inside}
            self._pressed = {rid for rid in self._pressed if s.ai_queued(rid) or any(
                rid in todo for todo in (s.to_name, s.to_ease, s.to_title, s.to_measure, s.to_tidy))}
        self._outside, self._inside_copies = outside, inside_copies
        s.ai_passed_over(self._passed_over, now)

    def _dry(self, part: str) -> bool:
        """DRY_RUN, or only this part of it (DRY_RUN_PARTS)."""
        return part in self.config.dry_parts

    def _passed_over(self, rid: str) -> bool:
        return rid in self._outside and rid not in self._pressed and not self.state.was_asked_again(rid)

    def _is_outside(self, recipe: dict) -> bool:
        """The last look, just before a write: by what the recipe is now."""
        rid = recipe["id"]
        if rid in self._pressed or self.state.was_asked_again(rid) or rid in self._inside_copies:
            return False
        return bool(not_chosen(recipe, self.config)) or self._is_copy(recipe, unsure=True)

    def _put_off(self, rid: str) -> bool:
        if self._passed_over(rid):
            return True
        if self._later.get(rid, self.now()) <= self.now():
            self._later.pop(rid, None)
        return rid in self._later

    def _look_at_easy_lists(self) -> None:
        self._easy_off = False
        try:
            self._easy_known = self.easy.copy_ids() | set(self.easy.pairs())
            self.easy.making()
        except OSError as exc:
            self._easy_off = True
            self._data_trouble(exc)

    def _is_copy(self, recipe: dict, unsure: bool | None = None) -> bool:
        """While the lists can't be read, only the marker in a copy is sure. One without it that may be a copy all the same (it has the name of
        one, or was in the list before) gives ``unsure``, or PairsUnreadable: that one waits. So does an original: a change by Companion
        could not be noted in the list, and would look like an edit by a person. Any other recipe goes on."""
        try:
            return self.easy.is_copy(recipe)
        except easy.PairsUnreadable:
            name = (recipe.get("name") or "").strip().casefold()
            ends = tuple(x.strip().casefold() for x in (self.config.easy_name, Config.easy_name) if x.strip())
            if recipe.get("id") not in self._easy_known and not name.endswith(ends):
                return False
            if unsure is None:
                raise
            return unsure

    def _stop_writes(self, exc: VerifyError) -> None:
        """Also when that can't be kept: then it holds as long as the service runs."""
        self._stop_unsaved = str(exc)
        self._save_stop()
        self._raise(WRITES_STOPPED, HARD, self._stopped_message(str(exc)))

    def _save_stop(self) -> None:
        if self._stop_unsaved:
            try:
                self.state.stop_writes(self._stop_unsaved, self.now())
                self._stop_unsaved = ""
            except OSError as exc:
                self._data_trouble(exc)

    def _wait(self, seconds: float, asked: threading.Event | None = None) -> None:
        """Until the next check, or until someone asks for one now, or to stop."""
        end, asked = time.monotonic() + seconds, asked or self.check_now
        while not asked.is_set():
            left = end - time.monotonic()
            if left <= 0 or self.stop.wait(min(left, 1)):
                return

    def cycle(self) -> dict:
        try:
            with server.cycle_lock(self.data_dir):  # nothing is moved aside while a check runs
                self._finish_fresh_start()
                self._start_again_if_fresh()
                return self._one_cycle()
        except Busy as exc:
            log.info("The check waits: %s", exc)
            return self.last_cycle

    def _finish_fresh_start(self) -> None:
        """A fresh start that was cut off (power, full disk) is finished before anything else."""
        if not server.unfinished(self.data_dir):
            return
        try:
            with server.still(self.data_dir):
                server.finish(self.data_dir, self.now())
        except (Busy, OSError) as exc:
            log.error("The fresh start with another Mealie is not finished yet: %s", exc)

    def _start_again_if_fresh(self) -> None:
        """Someone said it is another Mealie: forget everything in memory about the old one."""
        mark = server.fresh_mark(self.data_dir)
        if mark == self._fresh:
            return
        self._fresh = mark
        self.state = State.load(self.data_dir)
        self.alerts.alerted = dict(self.state.alerted)
        self.gone.reset()
        for memory in (self._observed, self._failures, self._foods_left, self._dry_seen, self._tidy_left_alone,
                       self._unused_told, self._as_is_seen, self._archived_seen, self._new, self._older, self._vanished, self._unread, self._sync_wait, self._tidy_wait):
            memory.clear()
        self._notes.clear()
        self.user = self.mealie_version = self.last_good = None
        self._next_self_test = self._next_tidy = self._next_forget = self._next_older = self._next_names = self._names_backup = None
        self._clear(STATE)
        if not self.state.usable:
            self._raise(STATE, HARD, self.state.problem or "state file problem")
        self._stop_unsaved = ""
        self._later.clear()
        self._clear(WRITES_STOPPED)

    def _known_server(self) -> bool:
        """False while the Mealie that answers may be another one: then nothing is written, and nothing that
        is remembered is touched."""
        if server.check(self.data_dir, self.user or {}, self.now()):
            self._clear(SERVER)
            return True
        self.gone.reset()  # what another Mealie says about a recipe does not count
        self._raise(SERVER, HARD, server.question(self.data_dir) or server.ASKS)
        return False

    def _one_cycle(self) -> dict:
        self._check_settings()
        now = self.now()
        report = {"at": iso(now), "good": False, "new": 0, "ready": 0, "processed": 0, "errors": 0}
        try:
            self._use_look(now)
            report["good"] = self._cycle(now, report)
            self._clear(CYCLE_ERROR)
        except _Abort:
            pass
        except Exception as exc:  # a bug: keep the service alive, report it, retry next cycle
            log.exception("The cycle failed unexpectedly")
            self._cycle_trouble(exc)
        self.progress.clear()
        self._show_waits()
        if report["good"]:
            self.last_good = now
        self.last_cycle = report
        self._send_notes()
        self._maybe_summary(self.now())
        try:
            if self.alerts.update(self.problems, self.now(), self.config.stale_seconds, self.last_good):
                self.state.set_alerted(self.alerts.alerted)
            self.state.save()
        except OSError as exc:
            log.error("Cannot save %s: %s", self.state.path, exc)
            self._data_trouble(exc)
        self._tell_people()
        self.write_status()
        return report

    def _tell_people(self) -> None:
        """Everyone's own messages. The admin's NOTIFY_URL has nothing to do with these."""
        now, problems = self.now(), dict(self.problems)
        if self._ai_trouble:
            problems[AI_EVENT] = self._ai_trouble
        due = {code for code, p in problems.items() if p.alertable(now, self.config.stale_seconds, self.last_good)}
        total = self.state.summary.get("total") or {} if self.state.usable else {}
        self.people.check(self.config, problems, due, set() if self._ai_known else {AI_EVENT}, total)

    # --- settings changed while running ------------------------------------------------

    def _check_settings(self) -> None:
        """Use changed settings from here on. Not valid: keep the old ones, raise a warning."""
        seen = settings_files.version(self.data_dir)  # before reading: a later change is seen next time
        if seen == self._settings_seen:
            return
        if settings_files.age(self.data_dir) < SETTINGS_QUIET:
            # An editor may still be writing. Half a file could look valid, with defaults
            # (DRY_RUN off) for the missing half.
            self.stop.wait(SETTINGS_QUIET)
            if settings_files.version(self.data_dir) != seen:
                return  # still changing: next cycle
        try:
            new = load_saved(self.data_dir)
            url_changed = new.notify_url != self.config.notify_url
            notifier = check_notify_url(new) if url_changed else self.alerts.notifier
        except Busy:
            return  # being saved right now: next cycle
        except ConfigError as exc:
            self._settings_seen = seen
            self._raise(SETTINGS, WARNING, "The changed settings are not used, the old ones stay: "
                                           + "; ".join(exc.problems))
            return
        except Exception as exc:  # a bug: the old settings are still good
            log.exception("Reading the settings failed")
            self._settings_seen = seen
            self._raise(SETTINGS, WARNING, f"The settings could not be read, the old ones stay ({type(exc).__name__})")
            return
        self._settings_seen = seen
        settings_files.tighten(self.data_dir)
        add_secrets(new.secrets() + list(getattr(notifier, "secrets", [])))
        changes = describe_changes(self.config, new)
        if changes:
            log.info("New settings in use: %s", "; ".join(changes))
            note_settings_by_hand(self.config, new)
            self._use(new, notifier)
        self._clear(SETTINGS)

    def _use(self, new: Config, notifier) -> None:
        old, self.config = self.config, new
        get_logger().setLevel(new.log_level)
        self.alerts.notifier, self.alerts.allowed = notifier, notify_policy(new)
        if (old.mealie_url, old.token) != (new.mealie_url, new.token):
            self.client = self._make_client(new)
            self.user = self.mealie_version = None
            self._next_self_test = None
            self.gone.reset()
            self._sync_missing.clear()
        if (old.parser, old.self_test_minutes) != (new.parser, new.self_test_minutes):
            self._next_self_test = None
        parse_settings, measure = _parse_settings(new), MeasureSettings.of(new)
        if (parse_settings, measure) != (self.settings, self.measure):
            self.settings, self.measure = parse_settings, measure
            self._dry_seen.clear()  # after a dry run these recipes are still to do
        if _ai_settings(old) != _ai_settings(new):
            self.ai = AiClient.from_config(new, self.now) if new.uses_ai else None
            self.ai_down_since = self._ai_next_try = None  # try the new one at once
            self.ai_last_error = ""
            self.ai_seen = self._ai_light = self._looked = None
            self._look_away = self._only_list = False
            self._look_now.set()
        self.client.leave_alone = new.leave_alone_tags
        self._next_tidy = self._next_forget = self._next_names = None
        self._tidy_left_alone.clear()
        self._archived_seen.clear()

    def _cycle(self, now: datetime, report: dict) -> bool:
        self._check_mealie()
        if not self._known_server():
            return True
        if not self.state.usable:
            # set-cutoff (another process) may have repaired the file since.
            reloaded = State.load(self.data_dir)
            if not reloaded.usable:
                return True  # Mealie is fine; the hard STATE problem keeps everything else off
            self.state = reloaded
            self._clear(STATE)
        if self._data_down:
            if why := cant_write(self.data_dir):
                self._data_trouble(why)
                raise _Abort()
            self._clear(DATA)
        self._look_at_easy_lists()
        self._check_requests(now)
        self._check_stopped(now)
        if not self.state.has_cutoff:
            self._choose_cutoff(now)
        self._look_at_only_tag(now)
        if self._next_self_test is None or now >= self._next_self_test:
            self._run_self_test(now)

        self._parse_stage(now, report)
        self._ask_about_words(now)
        self._ask_again()
        self._release_names()
        self._release_easy()
        if self._ai_stage_on:
            self._ai_stage(now, report)
        self._remake_easy(now)
        self._measure_stage()
        self._older_stage(now)
        self._title_stage()
        self._author_stage()
        self._sync_stage(now)
        self._tidy_stage(now)
        self._food_names_stage(now)
        self._check_tag_queue()
        self._drop_deleted(now)
        self._forget_undo_data(now)
        self._backup_stage()
        self._later = {rid: at for rid, at in self._later.items() if at > self.now()}
        if not self._data_seen and not self._later:
            self._clear(DATA)
        self._data_seen = False
        return True

    # --- what Home shows, and Stop there ------------------------------------------------

    def _halt(self) -> bool:
        """Start nothing more: the service ends, or someone pressed Stop on Home."""
        if background.stopped(self.data_dir):
            self._was_stopped = True
            return True
        return self.stop.is_set()

    def _check_stopped(self, now: datetime) -> None:
        before, self._was_stopped = self._was_stopped, False
        if self._halt() and self._was_stopped:
            if not before:
                log.info("Stopped on the web page: nothing is started until someone presses Continue there")
        elif before:
            log.info("Going on after the stop on the web page")
            self.state.ai_wait_from(now)  # the time it was stopped is not time the AI was away
            self._next_tidy = None

    def _working(self, rid: str, name: str, done: int = 0, total: int = 0) -> None:
        """Busy with this recipe now, number ``done`` + 1 of what this step does in this check."""
        self.progress.at(name, done, max(total, done + 1) if total else 0)
        self._show_waits(rid)
        try:
            self.write_status()
        except Exception as exc:  # only to look at: never a reason to stop
            log.warning("Could not write the progress (%s: %s)", type(exc).__name__, exc)
        if self._data_down:  # before anything is asked or changed
            raise _Abort()

    def _show_waits(self, busy: str = "") -> None:
        """``busy``: the recipe in hand does not wait for this step any more."""
        try:
            rows = self._what_waits()
        except Exception as exc:  # a damaged file: never a reason to stop
            log.warning("Could not read what waits (%s: %s)", type(exc).__name__, exc)
            return
        if busy:
            rows.get(self.progress.current_step, {}).pop(busy, None)
        self.progress.waits = [{"step": step, "count": len(names), "names": list(names.values())[:background.SHOWN]}
                               for step, names in rows.items() if names]
        self.progress.recipes = len(set().union(*rows.values()))
        self.progress.ai_down = self.ai_down_since is not None

    def _what_waits(self) -> dict[str, dict[str, str]]:
        """step -> {recipe id: name}. Only what Companion will do by itself: not what waits for someone's OK, nor what a dry run leaves."""
        s, c = self.state, self.config
        rows: dict[str, dict[str, str]] = {step: {} for step in background.WORDS}
        if not s.usable:
            return rows
        rows[background.LINES] = dict(self._unread)
        if self._ai_stage_on:
            for rid, entry in {**s.ai_waiting, **s.ai_catch_up}.items():
                step = background.NAMES if rid in s.to_name else background.EASY if rid in s.to_ease else background.AI
                rows[step][rid] = entry.get("name") or rid
        if c.easy and not (c.dry_run and not c.ai_during_dry_run):
            rows[background.EASY].update({x["recipeId"]: x.get("name") or "?" for x in self.easy.waiting()
                                          if x.get("remake") and not self._easy_must_wait(x["recipeId"])})
        if self.measure.on and not self._dry("measurements"):
            rows[background.MEASURES] = {rid: name for rid, name in {**s.to_measure, **{i: x[2] for i, x in self._older.items()}}.items()
                                         if not measure_feature.steps_wait(self.suggestions, rid, self.measure)}
        if c.titles_on:
            rows[background.TITLES] = s.to_title
        if c.keep_author and not self._dry("author"):
            rows[background.AUTHORS] = s.to_author
        rows[background.SYNC], rows[background.TAGS] = dict(self._sync_wait), {**(s.to_tidy if c.tidies_tags and not self._dry("tags") else {}), **self._tidy_wait}
        return {step: {rid: name for rid, name in names.items() if rid not in self._vanished and not self._passed_over(rid)} for step, names in rows.items()}

    def _backup_stage(self) -> None:
        """MEALIE_BACKUP: the work itself runs in its own thread."""
        c = self.config
        rights, failed = self.backups.tick(c.mealie_backup, c.mealie_backup_time, c.mealie_backup_keep, self.client, self.user,
                                           check=c.mealie_backup_check)
        for code, message in ((BACKUP_RIGHTS, rights), (BACKUP, failed)):
            if message:
                self._raise(code, WARNING, message)
            else:
                self._clear(code)

    @_step(background.FOODS)
    def _food_names_stage(self, now: datetime) -> None:
        """RENAME_FOODS: foods in Mealie that are not written as FOOD_NAMES says. One list of all foods, now and then; the page Names of foods does the
        rest and shows what waits."""
        c = self.config
        if (not c.rename_foods or c.food_names == AS_WRITTEN or self._halt() or any(p.level == HARD for p in self.problems.values())
                or self._next_names is not None and now < self._next_names):
            return
        self._next_names = now + NAMES_EVERY
        from .web import food_names_page  # here: the web part imports modules that import this one
        from .web.jobs import Job
        job = Job(food_names_page.JOB, {"auto": True})

        def blocked() -> str:  # asked again before each food: it can take minutes, and someone may switch it off
            if self._halt():
                return "Companion was stopped. It goes on later."
            try:
                new = c if settings_files.version(self.data_dir) == self._settings_seen else load_saved(self.data_dir)
            except (ConfigError, Busy, OSError):
                return "The settings can't be read now."
            if (new.rename_foods, new.food_names, new.my_food_names) != (c.rename_foods, c.food_names, c.my_food_names):
                return "The settings were changed in the meantime."
            if job.total:
                self.progress.at("", job.done, job.total)
                if job.done % 20 == 0:
                    self.write_status()
            return food_names_page.why_not(new)
        try:
            food_names_page.by_itself(c, self.client, job, self.now, blocked, lambda: self._backup_for_names(now))
        except HttpError as exc:
            log.warning("The names of foods wait: Mealie could not be read (%s)", exc)
        except (Busy, OSError, food_names_page.CantDo) as exc:
            log.warning("The names of foods wait: %s", exc)

    def _backup_for_names(self, now: datetime) -> str:
        """Before many foods get another name (when nobody chose to go on without one, on the page Names of foods): "" when Mealie has a backup from the last 24 hours that opens. Else one is made, beside the checks."""
        from .web.food_names_page import MAKING

        def there() -> bool:
            return mealie_backup.opened_backup_there(self.data_dir, self.client, self.now())

        def make() -> None:
            made = mealie_backup.backup_now(self.data_dir, self.client, keep=self.config.mealie_backup_keep, now=self.now, tz=self.tz, label="Before renaming foods", check=True)
            self._names_backup = (self.now(), "" if made.result == mealie_backup.DONE else made.message)
        if there():
            return ""
        if not (self._names_thread is not None and self._names_thread.is_alive() or mealie_backup.running(self.data_dir)):
            if self._names_backup and now < self._names_backup[0] + NAMES_BACKUP_AGAIN:
                return f"{self._names_backup[1] or 'The one that was made can not be used.'} Companion tries again within an hour. You can also make one under Settings, Backup."
            self._names_thread = self.backups.run(make)
            if there():
                return ""
        self._next_names = None  # look at the next check
        return MAKING

    def _drop_deleted(self, now: datetime) -> None:
        """Suggestions for recipes that were deleted in Mealie go off the Waiting list."""
        try:
            if not self._stand_ins_gone:
                self.gone.drop_stand_ins(now)
                self._stand_ins_gone = True
            self.gone.check(self.client, now)
            self._note_versions(self.gone.versions)  # also the older recipes, which the look for new ones leaves out
        except HttpError as exc:
            self._mealie_failed(exc)
            raise _Abort() from None
        except (OSError, ValueError, KeyError, TypeError, Busy) as exc:  # a damaged file: never a reason to stop
            log.warning("Could not look for suggestions of deleted recipes (%s: %s)", type(exc).__name__, exc)

    def _forget_undo_data(self, now: datetime) -> None:
        """UNDO_DAYS: once a day, throw away what is needed to undo older changes. Not while writing is
        stopped: then someone still has to look at what went wrong."""
        if (not self.config.undo_days or WRITES_STOPPED in self.problems
                or (self._next_forget is not None and now < self._next_forget)):
            return
        try:
            old = self.store.older_than(now - timedelta(days=self.config.undo_days), now)
            for path in old[:FORGET_PER_CYCLE]:
                with write_lock(self.data_dir, timeout=WRITE_LOCK_WAIT):
                    self.store.trim(path, now)
        except (Busy, OSError, ValueError) as exc:
            log.info("Old undo data is cleared later: %s", exc)
            self._next_forget = now + timedelta(hours=1)
            return
        if old:
            log.info("Cleared the undo data of %d change(s) older than %d days; they stay in the history",
                     min(len(old), FORGET_PER_CYCLE), self.config.undo_days)
        if len(old) <= FORGET_PER_CYCLE:
            self._next_forget = now + timedelta(days=1)

    @_step(background.LINES)
    def _parse_stage(self, now: datetime, report: dict) -> None:
        if (rules := rules_of(self.config)) != self.settings.rules:  # his own food list was changed, or a word was learned
            self.settings = dataclasses.replace(self.settings, rules=rules)
            self._dry_seen.clear()
        candidates = self._list_candidates()
        report["new"] = len(candidates)
        ready = [s for s in candidates if self._settled(s, now)]
        report["ready"] = len(ready)
        if not ready or self._halt():
            return
        blocking = [p for p in self.problems.values() if p.level == HARD]
        if blocking:
            log.debug("%d recipe(s) waiting; not processing while: %s", len(ready), blocking[0].message)
            return

        catalog = Catalog(self._call(self.client.list_foods), self._call(self.client.list_units))
        began = time.monotonic()
        for done, summary in enumerate(ready[:self.config.recipes_per_check]):
            if self.config.ai_foods and time.monotonic() - began > AI_FOODS_SECONDS:
                log.info("The other new recipes wait for the next cycle: choosing foods with the AI took long")
                break
            if self._halt() or WRITES_STOPPED in self.problems:
                break
            self._working(summary["id"], summary.get("name") or summary["slug"], done, min(len(ready), self.config.recipes_per_check))
            chosen = self._foods_by_ai(summary, catalog)  # first: it can take long, and pages wait for the lock
            if chosen and self._halt():
                break
            try:
                with write_lock(self.data_dir, timeout=WRITE_LOCK_WAIT):
                    self._process_one(summary, catalog, report, chosen)
            except Busy as exc:
                log.info("Waiting for the next cycle: %s", exc)
                break
        if len(ready) > self.config.recipes_per_check:
            log.info("%d more recipe(s) wait for the next cycles", len(ready) - self.config.recipes_per_check)

    # --- the other measurements (no AI) ---------------------------------------------------

    def _queue_for_measures(self, recipe: dict) -> None:
        """New ones; and one that has them and was edited, when a bracket of Companion's own is wrong now."""
        if self.measure.on and (not measure_feature.marker(recipe) or measure_again.plan(
                recipe, self.measure, measure_again.known(self.store, recipe)).changes):
            self.state.measure_later(recipe["id"], recipe.get("name") or recipe["slug"])

    def _measure_now(self, rid: str) -> bool:
        """Not while the AI still has to look at its steps, or new ones wait for an OK."""
        for_ai = self._ai_stage_on and self.config.cleanup and self.measure.in_steps and rid in self.state.ai_waiting
        return not self._passed_over(rid) and not for_ai and not measure_feature.steps_wait(self.suggestions, rid, self.measure)

    @_step(background.MEASURES)
    def _measure_stage(self) -> None:
        if not self.measure.on:
            for rid in self.state.to_measure:
                self.state.measured(rid)
            return
        if self._dry("measurements") or any(p.level == HARD for p in self.problems.values()):
            return
        done, total = 0, min(self.config.recipes_per_check, sum(map(self._measure_now, self.state.to_measure)))
        for rid, name in self.state.to_measure.items():
            if done >= self.config.recipes_per_check or self._halt() or WRITES_STOPPED in self.problems:
                return
            if not self._measure_now(rid):
                continue
            self._working(rid, name, done, total)
            done += 1
            try:
                if self._measure_one(rid, name):
                    self.state.measured(rid)
            except Exception as exc:
                if isinstance(exc, _Abort):
                    raise
                if self._own_trouble(exc):
                    continue
                log.exception("Adding the other measurements to %r failed", name)  # a bug: not again and again
                self.state.measured(rid)

    def _measure_one(self, rid: str, name: str) -> bool:
        """False: it stays in the queue for the next cycle."""
        def work() -> WriteResult | None:
            recipe = self.client.get_recipe(rid)
            if self._leave(recipe) or self._locked_for_us(recipe) or self.as_is.holds(recipe):
                return None
            if measure_feature.marker(recipe):
                return self._renew(recipe, **self._with_copy(rid))
            with write_lock(self.data_dir, timeout=WRITE_LOCK_WAIT):
                _, result = measure_feature.write(self.client, self.store, self.suggestions, recipe, self.measure, now=self.now)
            if result:
                self.totals["measured"] += 1
                self.state.count("measured")
                self._our_own_edit(recipe, result.recipe)
            return result

        return self._try_measures(name, work)[0]

    @_step(background.MEASURES)
    def _older_stage(self, now: datetime) -> None:
        """Older recipes that a person had measured are not on the list of the service. When someone edits an amount there,
        Companion's own bracket behind it is still made right. Nothing else is done to them."""
        if not self.measure.on or self._dry("measurements") or any(p.level == HARD for p in self.problems.values()):
            return
        if self._next_older is None or now >= self._next_older:
            self._next_older = now + OLDER_EVERY
            try:
                self._find_older(now)
            except (OSError, ValueError) as exc:
                log.warning("Could not look for edited older recipes (%s)", type(exc).__name__)
        def due(rid: str, first: datetime) -> bool:
            return not self._passed_over(rid) and (now - first).total_seconds() >= self.config.settle_seconds and not measure_feature.steps_wait(self.suggestions, rid, self.measure)

        read, total = 0, min(self.config.recipes_per_check, sum(due(rid, x[1]) for rid, x in self._older.items()))
        for rid, (upd, first, name) in list(self._older.items()):
            if read >= self.config.recipes_per_check or self._halt() or WRITES_STOPPED in self.problems:
                return
            if not due(rid, first):
                continue
            self._working(rid, name, read, total)
            read += 1
            self._older_one(rid, upd, name, now)

    def _find_older(self, now: datetime) -> None:
        """Which of them were edited since the last look. Mealie is only asked for its list, and only if there are any."""
        ids = self.store.recipes_with(measure_feature.FEATURE) - self._new
        if ids:
            pairs = self.easy.pairs()
            ids -= {p["copyId"] for p in pairs.values()}
            if self.config.easy and self.config.easy_sync != "off":  # ``_sync_stage`` does those
                ids -= {rid for rid, p in pairs.items() if not p.get("unfinished")}
        listed = self._call(lambda: {r["id"]: r for r in self.client.iter_recipes() if r["id"] in ids}) if ids else {}
        self.state.keep_older(listed)
        before, self._older = self._older, {}
        for rid, r in listed.items():
            upd = r["updatedAt"]
            if self.state.older_at(rid) == upd:
                continue
            if self._measured_last(rid) == upd:  # as Companion left it
                self.state.older_looked(rid, upd)
            else:
                self._older[rid] = before[rid] if rid in before and before[rid][0] == upd else (upd, now, r.get("name") or r["slug"])

    def _measured_last(self, rid: str) -> str | None:
        """updatedAt after adding the measurements, if that was the last thing Companion did to it."""
        try:
            last = self.store.history(rid)[-1][1]
        except (OSError, ValueError):  # damaged
            return None
        return last.get("updatedAtAfter") if last.get("feature") == measure_feature.FEATURE and last.get("status") == WRITTEN else None

    def _older_one(self, rid: str, upd: str, name: str, now: datetime) -> None:
        def work() -> WriteResult | None:
            recipe = self.client.get_recipe(rid)
            if recipe["updatedAt"] != upd:  # someone is still at it
                self._older[rid] = (recipe["updatedAt"], now, name)
                return None
            if self._leave(recipe) or self._locked_for_us(recipe) or self.as_is.holds(recipe):
                return None
            return self._renew(recipe, **self._with_copy(rid))

        try:
            done, result = self._try_measures(name, work)
        except _Abort:
            raise
        except Exception as exc:
            if self._own_trouble(exc):
                return
            log.exception("Looking at the measurements in %r failed", name)  # a bug: not again and again
            done, result = True, None
        if done and self._older[rid][0] == upd:
            del self._older[rid]
            self.state.older_looked(rid, result.recipe["updatedAt"] if result else upd)

    def _with_copy(self, rid: str) -> dict:
        """For ``_renew``: some brackets of a recipe came from its easy copy."""
        pair = self.easy.pair(rid) or {}
        if not pair.get("sync"):
            return {}
        try:
            return {"other": self.client.get_recipe(pair["copyId"]), "pair": easy_sync._upgraded(pair["sync"])}
        except HttpError as exc:
            if exc.kind != NOT_FOUND:
                raise
            return {}

    def _renew(self, recipe: dict, **pair) -> WriteResult | None:
        """Companion's own brackets behind an amount that a person changed."""
        with write_lock(self.data_dir, timeout=WRITE_LOCK_WAIT):
            result = measure_again.renew(self.client, self.store, self.suggestions, recipe, self.measure, now=self.now, **pair)
        if result:
            self._our_own_edit(recipe, result.recipe)
        return result

    def _our_own_edit(self, before: dict, after: dict) -> None:
        """Not a reason to look at it again."""
        rid, old, new = before["id"], before["updatedAt"], after["updatedAt"]
        if self.state.seen_at(rid) == old:
            self.state.mark_seen(rid, new)
        if self.state.ai_done_at(rid) == old:
            self.state.ai_finish(rid, new)

    def _follow_answers(self, rid: str, upd: str) -> None:
        """A person said on the page which food a word is, and only that line was changed: no reason to do anything else again."""
        seen, asked = self.state.seen_at(rid), self.state.ai_done_at(rid)
        if not seen or seen == upd and (not asked or asked == upd):
            return
        try:
            if food_words.after_answers(self.store, rid, seen, upd):
                self.state.mark_seen(rid, upd)
            if food_words.after_answers(self.store, rid, asked, upd):
                self.state.ai_finish(rid, upd)
        except (OSError, ValueError, KeyError) as exc:  # damaged undo data: then it is looked at as after any edit
            log.warning("Could not see what changed %s (%s)", rid, type(exc).__name__)

    def _ask_about_words(self, now: datetime) -> None:
        """AI_FOODS: a word that is no food in Mealie and is close to no known name. Once for each word; the answer is only shown."""
        if not self.settings.ai_foods or self._dry("ingredients") and not self.config.ai_during_dry_run:
            return
        for key, word in food_words.to_ask(self.data_dir)[:food_words.AT_ONCE]:
            if self._halt() or self._ai_away(self.now()) or not ai_foods._may_ask(self.config, self.now()):
                return
            try:
                food_words.ask(self.config, key, word)
            except AiError as exc:
                ai_foods.rest(self.config, exc)
                log.info("The AI was not asked about the word %r (%s)", word["word"], exc)
                return
            except (OSError, Busy) as exc:
                log.warning("Could not keep what the AI said about a word (%s)", type(exc).__name__)
                return

    def _follow_said(self, listed: dict[str, str]) -> None:
        """What came of "Ask again" stays on the pages after Companion's own writes, also those of a person's OK on the page and in a command.
        An edit by a person in Mealie breaks the row, and then it goes (``keep_ai_failed``)."""
        for entry in self.state.ai_failed_list:
            rid = entry["id"]
            if not entry.get("said") or listed.get(rid) in (None, entry["updatedAt"]):
                continue
            try:
                history = [snap for _, snap in self.store.history(rid)]
            except (OSError, ValueError):  # damaged
                continue
            for snap in history:
                now = self.state.said_of(rid)
                if now and now != listed[rid] and snap.get("updatedAtBefore") == now and snap.get("updatedAtAfter"):
                    self.state.ai_failed_follow(rid, snap["updatedAtAfter"], WRITES.get(snap.get("feature") or ""))
            if self.state.said_of(rid) == listed[rid] != self.state.ai_done_at(rid):
                self.state.asked_again(rid)  # written beside the service, so the AI looks at it once more: that is told too

    def _try_measures(self, name: str, work: Callable[[], WriteResult | None]) -> tuple[bool, WriteResult | None]:
        """(done with it, what was written). Not done: try again at the next cycle."""
        try:
            return True, work()
        except LeftAlone:
            return True, None
        except (Busy, EditedMeanwhile) as exc:
            log.info("The other measurements for %r wait for the next cycle: %s", name, exc)
            return False, None
        except VerifyError as exc:
            self._stop_writes(exc)
            return True, None
        except HttpError as exc:
            if exc.kind in (NETWORK, TIMEOUT, AUTH):
                self._mealie_failed(exc)
                raise _Abort() from None
            if exc.kind != NOT_FOUND:
                log.warning("The other measurements for %r: Mealie refused the edit (%s)", name, exc)
            return True, None

    # --- title clean-up (no AI) -----------------------------------------------------------

    def _queue_for_titles(self, recipe: dict) -> None:
        # (one that has its new name already is looked at again if a suggestion was left behind)
        if (self.config.titles_on and not self._is_copy(recipe, unsure=True)
                and (not titles.is_cleaned(recipe) or self.title_suggestions.get(recipe["id"]))):
            self.state.title_later(recipe["id"], recipe.get("name") or recipe["slug"])

    def _title_must_wait(self, rid: str) -> bool:
        """The other stages of this recipe come first."""
        if self._passed_over(rid):
            return True
        if self._ai_stage_on and rid in self.state.ai_waiting:
            return True
        stopped = self._dry("measurements") or any(p.level == HARD for p in self.problems.values())
        return (not stopped and self.measure.on and rid in self.state.to_measure
                and not measure_feature.steps_wait(self.suggestions, rid, self.measure))

    @_step(background.TITLES)
    def _title_stage(self) -> None:
        if not self.config.titles_on:
            for rid in self.state.to_title:
                self.state.titled(rid)
            return
        done, total = 0, min(self.config.recipes_per_check, sum(not self._title_must_wait(rid) for rid in self.state.to_title))
        for rid, name in self.state.to_title.items():
            if done >= self.config.recipes_per_check or self._halt():
                return
            if self._title_must_wait(rid):
                continue
            self._working(rid, name, done, total)
            done += 1
            try:
                self._title_one(rid)
            except Exception as exc:
                if isinstance(exc, _Abort):
                    raise
                if self._own_trouble(exc):
                    continue
                log.exception("Looking at the name of %r failed", name)  # a bug: not again and again
            self.state.titled(rid)

    def _title_one(self, rid: str) -> None:
        store = self.title_suggestions
        try:
            recipe = self.client.get_recipe(rid)
            name = recipe.get("name") or ""
            waiting = store.get(rid)
            if titles.is_cleaned(recipe):
                if waiting and waiting.get("newName") == name:
                    titles.finish_lost(self.data_dir, recipe, waiting, self.now())
                return
            if self._leave(recipe) or self._locked_for_us(recipe) or self.as_is.holds(recipe):
                return
            unasked = self.config.title_apply == "auto" and not self._dry("titles")  # a save that failed: again
            if (waiting and waiting.get("name") == name and not unasked) or store.was_rejected(rid, name):
                return
            new = titles.new_title(name, self.config)
            if new == name:
                if waiting:
                    store.remove(rid)
                return
            if name_taken(self.client, recipe, new):
                log.info("No new name for %r: there is already a recipe called %r", name, new)
                return
        except HttpError as exc:
            if exc.kind in (NETWORK, TIMEOUT, AUTH):
                self._mealie_failed(exc)
                raise _Abort() from None
            if exc.kind != NOT_FOUND:
                log.warning("Could not look at the name of %s (%s)", rid, exc)
            return
        saved = titles.suggestion(recipe, new, self.now())
        store.save(saved)
        if self.config.title_apply == "auto" and self._apply_title(recipe, saved):
            return
        self.totals["titleSuggestions"] += 1
        self.state.count("titleSuggestions")
        self._note("suggestion", name, f"New title waiting: {name} -> {new} (see it with: titles check {recipe['slug']})")
        self._tell(SUGGESTION, recipe, f"A new title for {name} waits for your OK.")
        log.info("A new title waits for %r: %r (apply with `titles apply %s`)", name, new, recipe["slug"])

    def _apply_title(self, recipe: dict, saved: dict) -> bool:
        """TITLE_APPLY=auto: write the new name. False if it was not written: it then waits for someone."""
        name, rid = saved["name"], recipe["id"]
        if self._dry("titles") or any(p.level == HARD for p in self.problems.values()):
            return False
        try:
            with write_lock(self.data_dir, timeout=WRITE_LOCK_WAIT):
                result = titles.apply(self.client, self.store, self.title_suggestions, recipe, saved, unasked=True,
                                      now=self.now)
        except (Busy, CleanupRefused, EditedMeanwhile) as exc:
            log.info("The new title for %r waits for your OK: %s", name, exc)
            return False
        except VerifyError as exc:
            self._stop_writes(exc)
            return False
        except HttpError as exc:
            if exc.kind in (NETWORK, TIMEOUT, AUTH):
                self._mealie_failed(exc)
                raise _Abort() from None
            log.warning("New title for %r: Mealie refused the edit (%s)", name, exc)
            return False
        self.totals["titlesApplied"] += 1
        self.state.count("titlesApplied")
        after = result.recipe
        # Our own edit: not a reason to look at it again.
        if self.state.seen_at(rid) == recipe["updatedAt"]:
            self.state.mark_seen(rid, after["updatedAt"])
        if self.state.ai_done_at(rid) == recipe["updatedAt"]:
            self.state.ai_finish(rid, after["updatedAt"])
        self._note("processed", name, f"{name} is now called {after['name']} (undo with: undo {after['slug']})")
        self._tell(PROCESSED, after, f"{name} is now called {after['name']}. You can undo that under History.")
        self._moved(name, recipe["slug"], after["slug"])
        return True

    # --- who wrote it (no AI) -------------------------------------------------------------

    def _queue_for_author(self, recipe: dict) -> None:
        """Only recipes added since Companion started, also with BACKFILL: each one is a visit to a web site."""
        since = self.state.data  # (with set-cutoff a person can also let Companion do older ones)
        first = (_parse_iso(self.state.cutoff) if since.get("cutoffReason") == "first start" else None) or _parse_iso(since.get("cutoffSetAt"))
        made = _parse_iso(recipe["createdAt"])
        if (self.config.keep_author and first and made and made > first and author.source_of(recipe) and author.raw(recipe) is None
                and not self.authors.get(recipe["id"])):
            self.state.author_later(recipe["id"], recipe.get("name") or recipe["slug"])

    @_step(background.AUTHORS)
    def _author_stage(self) -> None:
        if not self.config.keep_author:
            for rid in self.state.to_author:
                self.state.authored(rid)
            return
        if self._dry("author") or self._halt() or any(p.level == HARD for p in self.problems.values()):
            return
        for rid, name in self.state.to_author.items():
            if rid in self.state.to_title or self._title_must_wait(rid) or self._put_off(rid):
                continue
            self._working(rid, name, 0, 1)
            try:
                if self._author_one(rid, name):
                    self.state.authored(rid)
            except Exception as exc:
                if isinstance(exc, _Abort):
                    raise
                if self._own_trouble(exc, rid):
                    return
                log.exception("Looking up the author of %r failed", name)  # a bug: not again and again
                self.state.authored(rid)
            return  # one a cycle

    def _author_one(self, rid: str, name: str) -> bool:
        """False: it stays in the queue. What the page said is remembered, so it is not asked again then."""
        try:
            recipe = self.client.get_recipe(rid)
            if (self._leave(recipe) or self._locked_for_us(recipe) or self.as_is.holds(recipe) or self._is_copy(recipe)
                    or author.raw(recipe) is not None or not author.source_of(recipe) or author.kept_before(self.store, rid)):
                return True
            answer = self.authors.get(rid) or author.ask(self.client, self.authors, recipe, self.now)
            if answer["result"] != author.FOUND or answer["source"] != author.source_of(recipe) or answer.get("why"):  # why: not all of them; a person can decide
                log.info("No author for %r: %s", name, answer.get("why") or "the page does not say who wrote it")
                return True
            with write_lock(self.data_dir, timeout=WRITE_LOCK_WAIT):
                if WRITES_STOPPED in self.problems or self.state.writes_stopped or author.kept_before(self.store, rid):  # while Mealie read the page
                    return False
                result = author.apply(self.client, self.store, recipe, answer["found"], now=self.now)
        except LeftAlone:
            return True
        except (Busy, EditedMeanwhile) as exc:
            log.info("The author of %r waits for the next cycle: %s", name, exc)
            return False
        except VerifyError as exc:
            self._stop_writes(exc)
            return True
        except HttpError as exc:
            if exc.kind in (NETWORK, TIMEOUT, AUTH):
                self._mealie_failed(exc)
                raise _Abort() from None
            if exc.kind != NOT_FOUND:
                log.warning("The author of %r: Mealie refused (%s)", name, exc)
            return True
        self._our_own_edit(recipe, result.recipe)
        log.info("Kept the author of %r (undo with: undo %s)", name, result.recipe["slug"])
        return True

    # --- the AI stage -------------------------------------------------------------------

    def _queue_for_ai(self, rid: str, name: str, updated_at: str) -> None:
        """The parse stage finished this recipe: it waits for the AI pass (CLEANUP only)."""
        if not self._ai_stage_on or self.state.ai_queued(rid) or self.state.ai_done_at(rid) == updated_at:
            return
        self.state.named(rid)  # a full pass comes now, and it looks at the names too
        self.state.eased(rid)
        self.state.ai_wait(rid, name=name, now=self.now())

    @property
    def _ai_stage_on(self) -> bool:
        """Something that asks the AI is on, and not a dry run with AI_DURING_DRY_RUN=false."""
        return self.ai is not None and not (self.config.dry_run and not self.config.ai_during_dry_run)

    @_step(background.AI)
    def _ai_stage(self, now: datetime, report: dict) -> None:
        if self._halt():
            return  # also no waiting time counted, and no look whether the AI is back: that asks it something
        if self._ai_pause_now(now):
            self._ai_while_down(now)
            return
        if self._ai_rests(now):
            self._ai_while_down(now)
            return
        work = [(rid, entry) for rid, entry in (*self.state.ai_waiting.items(), *self.state.ai_catch_up.items()) if not self._put_off(rid)]
        done = 0
        for rid, entry in work:
            if done >= AI_PER_CYCLE or self._halt() or ai_pause.current(self.data_dir, self.now()):
                break
            self._working(rid, entry.get("name") or rid, done, min(len(work), AI_PER_CYCLE))
            try:
                if not self._ai_one(rid, entry, now):
                    break  # the AI is down: the rest wait too
            except Exception as exc:
                if isinstance(exc, _Abort) or not self._own_trouble(exc, rid):
                    raise
            done += 1
        report["ai"] = done
        if self.ai_down_since is not None:
            self._ai_while_down(now)

    def _ai_pause_now(self, now: datetime) -> bool:
        """Did a program say that the AI is paused? When that is over, or it says "back": try the AI at once."""
        last = ai_pause.read(self.data_dir)
        if last and last.active(self.now()):
            if not self._ai_paused:
                log.info("The AI is paused by a program: %s", last.why or "no reason given")
            self._ai_paused = True
            self._ai_trouble, self._ai_known = None, False  # no messages: not in trouble, and not back either
            return True
        self._ai_paused = False
        if last and last.failed:  # goes on being tried as always
            self._ai_pause_over = last.over_at
            return False
        if last and last.over_at != self._ai_pause_over:
            self._ai_pause_over, self._ai_next_try = last.over_at, None
            log.info("The AI is not paused any more: trying it now")
            if self._nothing_for_ai():  # no recipe to ask about
                try:
                    self.ai.check()
                except Exception as exc:
                    self._ai_failed(str(exc) or type(exc).__name__, now, exc)
                else:
                    self._ai_answered(now)
        return False

    def _nothing_for_ai(self) -> bool:
        return all(map(self._passed_over, (*self.state.ai_waiting, *self.state.ai_catch_up)))

    # --- is the AI there? (a look that loads no model) ---

    def _look_on(self) -> None:
        """In a thread of its own, by a clock that never jumps."""
        while not self.stop.is_set():
            self._look_now.clear()
            try:
                self._look()
            except Exception as exc:  # never a reason to stop
                log.warning("Could not look whether the AI is there (%s: %s)", type(exc).__name__, exc)
            self._wait(ai_helper.LOOK_AGAIN if self.helper.starting else LOOK_EVERY, self._look_now)

    def _look(self) -> None:
        """Only notes what it saw: the next check uses it, and comes at once when something changed."""
        client = self.ai
        if not self._ai_stage_on or ai_busy() or background.stopped(self.data_dir) or ai_pause.current(self.data_dir, self.now()):
            return  # someone is talking to it already, or it is to be left alone
        at, there, why = self.now(), False, ""
        try:
            there = client.there()
        except AiUnavailable as exc:
            why = str(exc)
        if client is not self.ai or (why and ai_busy()):  # another AI by now, or it may only be busy: that question will tell
            return
        self._looked = (at, there, why)
        if there:
            self.helper.arrived()
        if bool(why) != self._look_away:
            self.check_now.set()

    def _helper_on(self) -> None:
        """Tells the owner's helper when the AI is needed. A thread of its own: the helper can be slow."""
        while not self.stop.is_set():
            self.helper.wake.clear()
            try:
                if self.helper.tick(self.config, self._helper_facts()):
                    self._look_now.set()  # look often from now on
            except Exception as exc:  # never a reason to stop
                log.warning("Could not look whether the AI helper is needed (%s)", type(exc).__name__)
            self._wait(ai_helper.TICK, self.helper.wake)

    def _helper_facts(self) -> ai_helper.Facts:
        on = self._ai_stage_on
        there = on and self.ai_down_since is None and self.ai_seen is not None
        word = (ai_pause.PAUSED if ai_pause.current(self.data_dir, self.now()) else ai_pause.FAILED if ai_pause.failed(self.data_dir) else
                ai_helper.READY if there else ai_helper.NOT_ANSWERING)
        # After Stop on Home nothing is asked by itself, so nothing waits for the AI either.
        waits = 0 if not on or background.stopped(self.data_dir) else background.for_the_ai(self.progress.waits)
        return ai_helper.Facts(waits, word, first_look=self.ai_down_since is None and self._ai_light is None)

    def _use_look(self, now: datetime) -> None:
        looked, self._looked = self._looked, None
        if looked is None or not self._ai_stage_on or ai_pause.current(self.data_dir, self.now()):  # what the program says comes first
            return
        at, there, why = looked
        if why:
            self._look_away = True
            if self.ai_down_since is None:  # (no time to rest: a recipe may try it at once)
                self.ai_down_since, self.ai_last_error = now, why
                log.info("The AI is not there: %s", why)
            return
        if not there and self._ai_light is not False:
            log.info("The AI server has no list of models to look at: only a question for a recipe tells whether it answers")
        self._ai_light = there
        if there and self.ai_down_since is not None and not self._look_away:
            self._only_list = True
        if there:
            self._ai_is_seen(at)
        if self._look_away:
            self._look_away = False
            if there and self._nothing_for_ai() and not self._only_list:
                self._ai_answered(now)
            else:  # a recipe tells whether it really works: only then "the AI is back" is sent
                log.info("The AI server is there again")
                self.ai_down_since = self._ai_next_try = None

    def _ai_is_seen(self, at: datetime) -> None:
        self.ai_seen = at
        if self._only_list:  # what a program said about not starting still counts
            return
        try:
            over = ai_pause.seen(self.data_dir, at, self.now())
        except (Busy, OSError) as exc:
            log.warning("Could not note that the AI answers (%s)", type(exc).__name__)
            return
        if over:
            self._ai_pause_over = over  # it was just seen: no need to try it

    def _ask_again(self) -> None:
        """Recipes that were left as they are, until someone pressed "Ask again"."""
        for rid, name in self.as_is.take_again().items():
            self._tidy_left_alone.clear()
            self._pressed.add(rid)
            self.state.named(rid)
            self.state.eased(rid)
            if self._ai_stage_on:
                self.state.asked_again(rid)
                self.state.ai_wait(rid, name=name, now=self.now())
            if self.config.titles_on:
                self.state.title_later(rid, name)
            if self.measure.on:
                self.state.measure_later(rid, name)

    def _ai_one(self, rid: str, entry: dict, now: datetime) -> bool:
        """One recipe's AI pass. False if the AI did not answer (the recipe keeps waiting)."""
        before = rid in self.as_is.all()
        answered = self._ai_pass(rid, entry, now)
        if not before and rid in self.as_is.all():  # someone left it as it is while the AI was busy with it
            self.as_is.put_away(rid)
        if not self.state.ai_queued(rid) and rid not in self.state.to_name and rid not in self.state.to_ease:
            self.state.asked_done(rid)
        return answered

    def _ai_pass(self, rid: str, entry: dict, now: datetime) -> bool:
        name = entry.get("name") or rid
        if rid not in self.state.to_name and rid not in self.state.to_ease:  # else it goes on with the pass before
            self.state.ai_worked(rid)  # until this pass says otherwise
        try:
            recipe = self.client.get_recipe(rid)
        except HttpError as exc:
            if exc.kind == NOT_FOUND:
                self.state.named(rid)
                self.state.eased(rid)
                self.state.ai_finish(rid, None)  # deleted meanwhile
                return True
            self._mealie_failed(exc)
            raise _Abort() from None
        if self._leave(recipe) or self.as_is.holds(recipe):
            self.state.named(rid)
            self.state.eased(rid)
            self.state.ai_finish(rid, recipe["updatedAt"])
            return True
        if rid in self.state.to_name:  # it came back only for its step names: nothing else is asked again
            return self._name_steps(recipe, now)
        if self.config.ai_tags:
            try:
                recipe = self._tidy_one(recipe)
                recipe = self._tag_one(recipe, now)
            except _TryLater as exc:
                log.info("AI tags for %r wait for the next cycle: %s", name, exc)
                return True  # stays waiting; the AI did answer
            if recipe is None:
                return False  # the AI is down
        upd = recipe["updatedAt"]
        if rid in self.state.to_name:  # it came back only for its step names
            return self._name_steps(recipe, now)
        if rid in self.state.to_ease:  # it came back only for its Easy to follow version
            return self._make_easy(recipe, now)
        if not self.config.cleanup:
            if self.config.ai_tags:
                self._ai_answered(now)
            return self._name_steps(recipe, now)
        if (is_cleaned(recipe) or follow_recipe(self.suggestions, recipe, now=self.now)
                or self.suggestions.was_rejected(rid, upd)):
            return self._name_steps(recipe, now)
        try:
            made = suggest(self.ai, self.suggestions, recipe, level=self.config.cleanup_level,
                           links=self.config.cleanup_links, keep_clear=self.config.cleanup_keep_clear, now=self.now)
        except AiUnavailable as exc:
            self._ai_failed(str(exc), now, exc)
            return False
        except (CleanupRefused, SuggestionRejected, AiBadReply) as exc:
            # NoChange is a CleanupRefused. Logged by suggest; no retry for this version.
            log.info("AI pass for %r: %s", name, exc)
            self._no_idea(recipe, STEPS, "clearer steps", exc)
        except Exception as exc:  # a bug: never stop the loop for one recipe
            if own_trouble(exc):
                raise
            log.exception("AI pass for %r failed", name)
            self._ai_answered(now)
            self.state.ai_finish(rid, upd)
            return True
        else:
            if self.config.cleanup_auto and nothing_to_check(made.data):
                self._ai_answered(now)
                after = self._apply_steps(recipe)
                if after:
                    return self._name_steps(after, now)
            self.totals["suggestions"] += 1
            self.state.count("suggestions")
            self._note("suggestion", name, f"Clean-up suggestion waiting: {name} (see it with: show {recipe['slug']})")
            self._tell(SUGGESTION, recipe, f"Clearer steps for {name} wait for your OK.")
            log.info("Clean-up suggestion waiting for %r: see it with `show %s`", name, recipe["slug"])
        self._ai_answered(now)
        return self._name_steps(recipe, now)

    # --- step names -------------------------------------------------------------------------

    def _names_must_wait(self, rid: str) -> bool:
        """The steps may still change: new ones wait for an OK, or the other measurements go in first."""
        if self.suggestions.get(rid) is not None:
            return True
        return self.measure.in_steps and not self._dry("measurements") and rid in self.state.to_measure

    def _release_names(self) -> None:
        """Recipes whose steps are settled now go back to the AI stage for their names."""
        if self.config.step_names == "off":
            for rid in self.state.to_name:
                self.state.named(rid)
                self.state.ai_finish(rid, None)  # queued only for the names: the other passes are done
            return
        if not self._ai_stage_on:
            return
        for rid, name in self.state.to_name.items():
            if not self.state.ai_queued(rid) and not self._names_must_wait(rid):
                self.state.ai_wait(rid, name=name, now=self.now())

    def _name_steps(self, recipe: dict, now: datetime) -> bool:
        """The end of a recipe's AI pass: suggest step names (STEP_NAMES). False if the AI did not answer."""
        rid, name, upd = recipe["id"], recipe.get("name") or recipe["slug"], recipe["updatedAt"]
        mode, sections = self.config.step_names, self.config.step_sections
        if (mode == "off" or self.as_is.holds(recipe) or step_names.is_named(recipe) or self.name_suggestions.get(rid)
                or not step_names.something_to_name(recipe, mode, sections)
                or self.name_suggestions.was_rejected(rid, step_names.step_texts(recipe.get("recipeInstructions")))):
            self.state.named(rid)
        elif self._names_must_wait(rid):
            self.state.name_later(rid, name)
        else:
            try:
                step_names.suggest(self.ai, self.name_suggestions, recipe, mode=mode, sections=sections, now=self.now)
            except AiUnavailable as exc:
                self.state.name_later(rid, name)  # only the names are left to do
                self._ai_failed(str(exc), now, exc)
                return False
            except (CleanupRefused, AiBadReply) as exc:
                log.info("Step names for %r: %s", name, exc)
                self._no_idea(recipe, NAMES, "step names", exc)
            except Exception as exc:  # a bug: never stop the loop for one recipe
                if own_trouble(exc):
                    raise
                log.exception("Step names for %r failed", name)
            else:
                self.totals["nameSuggestions"] += 1
                self.state.count("nameSuggestions")
                self._note("suggestion", name, f"Step names waiting: {name} (see them with: names show {recipe['slug']})")
                self._tell(SUGGESTION, recipe, f"Step names for {name} wait for your OK.")
                log.info("Step names waiting for %r: see them with `names show %s`", name, recipe["slug"])
            self._ai_answered(now)
            self.state.named(rid)
        return self._make_easy(recipe, now)

    # --- Easy to follow ---------------------------------------------------------------------

    def _leave(self, recipe: dict, unsure: bool | None = None) -> bool:
        """The owner said so (LEAVE_ALONE_TAG, ARCHIVE_TAG), or it is one of Companion's own Easy to follow copies."""
        return bool(left_alone_by(recipe, self.config.leave_alone_tags)) or self._is_copy(recipe, unsure)

    @property
    def _easy_new(self) -> bool:
        return self.config.easy and self.config.easy_for == "new"

    def _release_easy(self) -> None:
        """Recipes whose steps are settled now go back to the AI stage for their easy version."""
        if not self._easy_new:
            for rid in self.state.to_ease:
                self.state.eased(rid)
            return
        if not self._ai_stage_on:
            return
        for rid, name in self.state.to_ease.items():
            if not self.state.ai_queued(rid) and not self._easy_must_wait(rid):
                self.state.ai_wait(rid, name=name, now=self.now())

    def _easy_must_wait(self, rid: str) -> bool:
        """The easy version is made last: after the clearer steps, the step names and the other measurements."""
        return (self._easy_off or self._names_must_wait(rid)
                or (self.measure.on and not self._dry("measurements") and rid in self.state.to_measure))

    def _easy_ai(self) -> AiClient | None:
        """For Easy to follow with only chosen recipes, the loop has no AI of its own: nothing else asks it."""
        return self.ai or (AiClient.from_config(self.config, self.now) if self.config.easy else None)

    @_step(background.EASY)
    def _remake_easy(self, now: datetime) -> None:
        """Companion changed the steps of a recipe whose easy version waits: it is made again, once per change."""
        if not self.config.easy or (self.config.dry_run and not self.config.ai_during_dry_run):
            return
        def due(saved: dict) -> bool:
            rid = saved.get("recipeId")
            # ONLY_TAG does not stop this one: it only changes Companion's own waiting idea, and a person may have asked for it
            return bool(saved.get("remake")) and self._later.get(rid, self.now()) <= self.now() and not self.state.ai_queued(rid) and not self._easy_must_wait(rid)

        waiting, done = self.easy.waiting(), 0
        total = min(AI_PER_CYCLE, sum(map(due, waiting)))
        for saved in waiting:
            rid = saved.get("recipeId")
            if not due(saved):
                continue
            if (done >= AI_PER_CYCLE or self._halt() or ai_pause.current(self.data_dir, self.now())
                    or self._ai_rests(now)):
                return
            self._working(rid, saved.get("name") or "?", done, total)
            done += 1
            try:
                recipe = self.client.get_recipe(rid)
                if not easy.same_basis(easy.basis(recipe), saved["basis"]):  # a person changed it since: it is outdated, as usual
                    self.easy.save({k: v for k, v in saved.items() if k != "remake"})
                    continue
                easy.suggest(self._easy_ai(), self.easy, recipe, style=saved.get("style") or self.config.easy_style, notes=self.config.easy_notes,
                             now=self.now)
            except HttpError as exc:
                if exc.kind == NOT_FOUND:
                    self.easy.remove(rid)
                    continue
                self._mealie_failed(exc)
                raise _Abort() from None
            except AiUnavailable as exc:
                self._ai_failed(str(exc), now, exc)
                return
            except Exception as exc:  # the AI's version did not pass, or a bug: not again and again
                if self._own_trouble(exc, rid):
                    continue
                log.info("Easy to follow version of %r could not be made again: %s", saved.get("name"), exc)
                self.easy.save({**{k: v for k, v in saved.items() if k != "remake"}, "remakeFailed": True})
            self._ai_answered(now)

    def _make_easy(self, recipe: dict, now: datetime) -> bool:
        """The very end of a recipe's AI pass (EASY_FOR=new). False if the AI did not answer."""
        rid, name, upd = recipe["id"], recipe.get("name") or recipe["slug"], recipe["updatedAt"]
        cutoff = _parse_iso(self.state.cutoff)  # as times: Mealie writes "+00:00" in its list and "Z" in a recipe
        older = cutoff is not None and (_parse_iso(recipe["createdAt"]) or cutoff) <= cutoff
        if self._easy_off and self._easy_new:
            self.state.ease_later(rid, name)
        elif (not self._easy_new or older or self.as_is.holds(recipe) or not recipe.get("recipeInstructions") or self.easy.get(rid)
                or self.easy.pair(rid) or self.easy.was_rejected(rid, easy.basis(recipe)) or self.easy.was_removed(rid)):
            self.state.eased(rid)
        elif self._easy_must_wait(rid):
            self.state.ease_later(rid, name)
        else:
            try:
                easy.suggest(self.ai, self.easy, recipe, style=self.config.easy_style, notes=self.config.easy_notes, now=self.now)
            except AiUnavailable as exc:
                self.state.ease_later(rid, name)
                self._ai_failed(str(exc), now, exc)
                return False
            except (CleanupRefused, SuggestionRejected, AiBadReply) as exc:
                log.info("Easy to follow version of %r: %s", name, exc)
                self._no_idea(recipe, EASY, "the easy version", exc)
            except Exception as exc:  # a bug: never stop the loop for one recipe
                if own_trouble(exc):
                    raise
                log.exception("The easy version of %r failed", name)
            else:
                self.totals["easySuggestions"] += 1
                self.state.count("easySuggestions")
                self._note("suggestion", name,
                           f"Easy to follow version waiting: {name} (see it with: easy show {recipe['slug']})")
                self._tell(SUGGESTION, recipe, f"An Easy to follow version of {name} waits for your OK.")
                log.info("Easy to follow version waiting for %r: see it with `easy show %s`", name, recipe["slug"])
            self._ai_answered(now)
            self.state.eased(rid)
        self.state.ai_finish(rid, upd)
        return True

    # --- Easy to follow: one of the two was edited ------------------------------------------

    @_step(background.SYNC)
    def _sync_stage(self, now: datetime) -> None:
        """EASY_SYNC: pairs whose recipes were saved since the last look. Without pairs Mealie is not asked."""
        c = self.config
        self._sync_wait = {}
        if c.easy and c.easy_sync == "auto" and c.mealie_backup == "off":
            self._raise(SYNC_BACKUP, WARNING, "EASY_SYNC=auto needs Mealie backups: set MEALIE_BACKUP=daily. Until then "
                                              "Companion asks on the Waiting page.")
        else:
            self._clear(SYNC_BACKUP)
        if not c.easy or c.easy_sync == "off" or self._easy_off:
            return
        try:
            pairs = {rid: p for rid, p in self.easy.pairs().items() if not p.get("unfinished")}
        except (OSError, ValueError) as exc:
            log.warning("Could not read which recipes have an easy copy (%s)", type(exc).__name__)
            return
        if not pairs:
            return
        listed = self._listed or self._call(
            lambda: {r["id"]: r["updatedAt"] for r in self.client.iter_recipes()})
        todo = []
        for rid, pair in pairs.items():
            if pair.get("gone"):
                if rid not in listed:
                    continue
                pair = {k: v for k, v in pair.items() if k not in ("gone", "checked")}  # it is there again
                self.easy.set_pair(rid, pair)
            try:
                stamps = [listed.get(rid), listed.get(pair["copyId"])]
                if not self._put_off(rid) and self._sync_due(rid, pair, stamps, now):
                    todo.append((rid, pair, stamps))
                    self._sync_wait[rid] = (pair.get("names") or ["A recipe"])[0]
            except Exception:  # a bug: never stop the loop for one pair
                log.exception("Comparing a recipe and its easy copy failed")
        for done, (rid, pair, stamps) in enumerate(todo):
            if self._halt():
                return
            self._working(rid, self._sync_wait[rid], done, len(todo))
            try:
                self._sync_one(rid, pair, stamps, now)
            except HttpError as exc:
                if exc.kind in (NETWORK, TIMEOUT, AUTH):
                    self._mealie_failed(exc)
                    raise _Abort() from None
                log.warning("Could not compare a recipe and its easy copy: %s", exc)
            except _Abort:
                raise
            except Exception as exc:  # a bug: never stop the loop for one pair
                self._own_trouble(exc, rid)
                log.exception("Comparing a recipe and its easy copy failed")
            if not (self._ai_away(now) and (self.easy.pair(rid) or {}).get("checked") == pair.get("checked")):
                del self._sync_wait[rid]  # (else it needs the AI: looked at again when that is back)

    def _ai_away(self, now: datetime) -> bool:
        return bool(ai_pause.current(self.data_dir, now)) or self._ai_rests(now)

    def _ai_rests(self, now: datetime) -> bool:
        """It did not answer a moment ago. (Longer than possible: the clock was set back. Then it is tried.)"""
        return self.ai_down_since is not None and self._ai_next_try is not None and now < self._ai_next_try <= now + AI_RETRY_EVERY

    def _sync_due(self, rid: str, pair: dict, stamps: list, now: datetime) -> bool:
        """One of the two was saved since the last look, and nobody is still at it."""
        if None in stamps and any(now - self._sync_missing.get(x, now - SURE_AFTER) < SURE_AFTER for x in (rid, pair["copyId"])):
            return False  # not found once: asked again in a while (as in gone.py)
        if None not in stamps:
            if pair.get("checked") == stamps and easy_sync.is_current(pair.get("sync")):
                return False
            if self._as_is_seen.get(rid) == stamps and rid in self.as_is.all():
                return False
            if self._archived_seen.get(rid) == stamps:
                return False
            seen = self._sync_seen.get(rid)
            if seen is None or seen[0] != stamps:  # someone may still be editing
                seen = self._sync_seen[rid] = (stamps, now)
            if (now - seen[1]).total_seconds() < self.config.settle_seconds:
                return False
        return True

    def _sync_one(self, rid: str, pair: dict, stamps: list, now: datetime) -> None:
        ids = (rid, pair["copyId"])
        recipes = []
        for recipe_id in ids:
            try:
                recipes.append(self.client.get_recipe(recipe_id))
                self._sync_missing.pop(recipe_id, None)
            except HttpError as exc:
                if exc.kind != NOT_FOUND:
                    raise
                if now - self._sync_missing.setdefault(recipe_id, now) < SURE_AFTER:
                    return  # one "not found" is not believed
                del self._sync_missing[recipe_id]
                if recipe_id == rid:
                    self._original_gone(rid, pair)
                else:
                    self.easy.set_pair(rid, None)
                    self.sync.remove(rid)
                    log.info("An easy copy was deleted in Mealie: its pair is forgotten")
                return
        if self.as_is.holds(recipes[0]):
            self._as_is_seen[rid] = stamps
            return
        if any(has_tag(r, self.config.archive_tag) for r in recipes):
            self._archived_seen[rid] = stamps
            return
        wait = (self.config.dry_run and not self.config.ai_during_dry_run) or self._ai_away(now)
        recipes = self._renew_both(recipes)
        if recipes is None:
            return
        seen = easy_sync.look(self.easy, self.sync, *recipes, ai=self._easy_ai(), style=self.config.easy_style,
                              wait=wait, now=self.now)
        if seen.trouble:
            self._ai_failed(str(seen.trouble), now, seen.trouble if isinstance(seen.trouble, AiPaused) else None)
        waits = []
        for item in seen:
            if not item["fresh"]:
                continue
            if item["model"] and not seen.trouble:
                self._ai_answered(now)
            there = item
            if self.config.easy_sync == "auto":
                there = self.sync.get(item["key"])  # as it is after the one before it was written
                why = self._sync_by_itself(there, recipes, now) if there else None
                if why is None:
                    continue
                self.sync.change(item["key"], why=why, told=there["sign"])
            waits.append(there)
        self._say_waiting(waits, recipes[0])

    def _renew_both(self, recipes: list[dict]) -> list[dict] | None:
        """The recipe and its easy copy, with Companion's own brackets right again, so that the edit goes over as one change.
        None: not now, look again at the next cycle."""
        original, copied = recipes
        if (not self.measure.on or self._dry("measurements") or any(p.level == HARD for p in self.problems.values())
                or measure_feature.steps_wait(self.suggestions, original["id"], self.measure)):
            return recipes
        for side in ("original", "copy"):
            recipe, other = (original, copied) if side == "original" else (copied, original)
            sync = (self.easy.pair(original["id"]) or {}).get("sync")
            if not sync or left_alone_by(recipe, self.config.leave_alone_tags) or self._locked_for_us(recipe):
                continue
            done, result = self._try_measures(recipe.get("name") or recipe["slug"], lambda: self._renew(
                recipe, other=other, pair=easy_sync._upgraded(sync), side=side))
            if not done or WRITES_STOPPED in self.problems:
                return None
            if result:
                original, copied = (result.recipe, copied) if side == "original" else (original, result.recipe)
        return [original, copied]

    def _say_waiting(self, items: list[dict], recipe: dict) -> None:
        """Each change is told on its own; many at once (someone rewrote a recipe) are one message."""
        if len(items) > SYNC_TOLD:
            [name] = {x["name"] for x in items}
            said = f"{name} or its easy copy has {len(items)} new changes. Each one waits for your OK."
            self._note("suggestion", name, f"{said} See them with: easy sync {items[0]['slug']}")
            self._tell(SUGGESTION, recipe, said)
            return
        for item in items:
            said = f"{easy_sync.told(item)} It waits for your OK."
            self._note("suggestion", item["name"], f"{said} See it with: easy sync {item['slug']}")
            self._tell(SUGGESTION, recipe, said)

    def _sync_by_itself(self, item: dict, recipes: list[dict], now: datetime) -> str | None:
        """EASY_SYNC=auto: write the change. None when that is dealt with, else why someone is asked instead."""
        if len(item["changes"]) > 1:
            return "The same thing was changed in both, so Companion asks which one goes over."
        [way] = item["ways"]  # (its own lines in the copy go to the copy, though the copy was changed)
        if way not in easy_sync.ready_ways(item):
            return ""  # the item says why it is by hand
        if self.config.easy_sync_where not in (way, "both"):
            return f"Companion may not change {easy_sync.WAY_WORDS[way]} by itself (“Where auto may write”), so it asks."
        if item["mixed"]:
            return "Companion changed this recipe too while the edit waited, so it asks."
        if item["ways"][way].get("unsure"):
            return item["ways"][way]["unsure"]
        try:
            for recipe in recipes:
                refuse_left_alone(self.client, recipe)
        except LeftAlone as exc:
            return f"Nothing was changed: {exc}."
        except OnlyTag:  # the tag was taken off during this check
            return "Nothing was changed: the recipe does not have the tag of “Only recipes with this tag” now, so Companion asks."
        if self._dry("easy"):
            return f"Dry run is on: Companion would change {easy_sync.WAY_WORDS[way]} by itself, and writes nothing."
        if WRITES_STOPPED in self.problems or self.state.writes_stopped:
            return "Writing is stopped, so nothing was changed."
        if not mealie_backup.fresh_backup_there(self.data_dir, self.client, now, timedelta(hours=24)):
            return ("Companion has no Mealie backup from the last 24 hours that it made and saw, so it asks instead of "
                    "changing anything by itself." + (" Switch on “Back up Mealie”." if self.config.mealie_backup == "off"
                                                      else ""))
        try:
            with write_lock(self.data_dir, timeout=WRITE_LOCK_WAIT):
                done = easy_sync.approve(self.client, self.store, self.easy, self.sync, item["key"], way=way,
                                         now=self.now)
        except (Busy, easy_sync.Outdated, EditedMeanwhile) as exc:
            if isinstance(exc, LeftAlone):
                return f"Nothing was changed: {exc}."
            log.info("The change is looked at again later: %s", exc)
            if isinstance(exc, easy_sync.Outdated):
                easy_sync.forget_change(self.easy, self.sync, item["key"])
            else:
                easy_sync.try_again(self.easy, self.sync, item["key"])
            return None
        except VerifyError as exc:
            self._stop_writes(exc)
            return "Something went wrong while writing, and Companion has stopped changing recipes."
        except HttpError as exc:
            if exc.kind in (NETWORK, TIMEOUT, AUTH):
                easy_sync.try_again(self.easy, self.sync, item["key"])
                raise
            return "Mealie refused the change."
        name, said = item["name"], easy_sync.changes_text(item)
        what = f"{said}. Companion put this on {done['targetName']}"
        self._note("processed", name, f"{what} (undo with: undo {done['targetSlug']})")
        self._remember(name, done["targetSlug"])
        self.people.note(PROCESSED, f"{what}. You can undo that under History.", recipe=done["targetName"])
        return None

    def _original_gone(self, rid: str, pair: dict) -> None:
        """The copy stays. Said once, and no more comparing."""
        self.easy.set_pair(rid, {**pair, "gone": True})
        self.sync.remove(rid)
        name = (pair.get("names") or ["A recipe"])[0]
        line = f"{name} is not in Mealie any more. Its easy copy stays as it is."
        note_change(self.data_dir, EASY_PAIR, [line], need=APPROVE)
        log.info("%s", line)

    def _apply_steps(self, recipe: dict) -> dict | None:
        """CLEANUP_AUTO: write the suggestion that was just saved, without asking. The recipe after it, or
        None if it was not written: the suggestion then waits for someone, like any other."""
        name = recipe.get("name") or recipe["slug"]
        if self._dry("steps") or WRITES_STOPPED in self.problems or self.as_is.holds(recipe):
            return None
        try:
            with write_lock(self.data_dir, timeout=WRITE_LOCK_WAIT):
                result = apply_suggestion(self.client, self.store, self.suggestions, recipe,
                                          ai_tag=self.config.ai_tag, unasked=True, now=self.now)
        except (Busy, CleanupRefused, EditedMeanwhile) as exc:
            log.info("The new steps for %r wait for your OK: %s", name, exc)
            return None
        except VerifyError as exc:
            self._stop_writes(exc)
            return None
        except HttpError as exc:
            if exc.kind in (NETWORK, TIMEOUT, AUTH):
                self._mealie_failed(exc)
                raise _Abort() from None
            log.warning("New steps for %r: Mealie refused the edit (%s)", name, exc)
            return None
        self.totals["stepsApplied"] += 1
        self.state.count("stepsApplied")
        log.info("Clearer steps put on %r without asking (undo with: undo %s)", name, recipe["slug"])
        self._note("processed", name, f"Clearer steps put on {name} (undo with: undo {recipe['slug']})")
        self._tell(PROCESSED, recipe, f"{name} got clearer steps. You can undo that under History.")
        return result.recipe

    def _tag_settings(self):
        """tags.yml, read for each recipe (edits count at the next check). None if it is broken."""
        try:
            settings = load_tag_settings(self.data_dir)
        except TagSettingsError as exc:
            if str(exc) != self._tags_file_problem:
                log.warning("AI tags paused: %s", exc)
            self._tags_file_problem = str(exc)
            return None
        except ImportError:
            if not self._tags_file_problem:
                log.warning("AI tags paused: PyYAML is missing, tags.yml cannot be read")
            self._tags_file_problem = "PyYAML missing"
            return None
        self._tags_file_problem = ""
        return settings

    # --- tag clean-up (no AI) -----------------------------------------------------------

    @property
    def _own_tags(self) -> tuple[str, str, str]:
        return self.config.own_tags

    def _tidy_settings(self):
        """tags.yml if clean-up may write now, else None."""
        if not self.config.tidies_tags or self._dry("tags") or WRITES_STOPPED in self.problems:
            return None
        settings = self._tag_settings()
        return settings if settings is not None and settings.cleanup_allowed else None

    def _tidy_one(self, recipe: dict) -> dict:
        """Take junk and duplicate tags off one recipe, once. Returns the recipe as it is now.
        Raises _TryLater (busy, edited, writing stopped) or _Abort (Mealie is down)."""
        if tag_cleanup.marker(recipe) or self.as_is.holds(recipe):
            return recipe  # done before, or undone: what is on it now is the owner's choice
        settings = self._tidy_settings()
        if settings is None:
            return recipe
        plan = tag_cleanup.plan_recipe(recipe, settings, own_tags=self._own_tags)
        if plan.empty:
            return recipe
        name = recipe.get("name") or recipe["slug"]
        try:
            with write_lock(self.data_dir, timeout=WRITE_LOCK_WAIT):
                result = tag_cleanup.write_plan(self.client, self.data_dir, recipe, plan, settings, now=self.now)
        except (Busy, EditedMeanwhile) as exc:
            raise _TryLater(str(exc)) from None
        except VerifyError as exc:
            self._stop_writes(exc)
            raise _TryLater("writing stopped") from None
        except HttpError as exc:
            if exc.kind in (NETWORK, TIMEOUT, AUTH):
                self._mealie_failed(exc)
                raise _Abort() from None
            log.warning("Tag clean-up for %r: Mealie refused the edit (%s)", name, exc)
            return recipe
        self.totals["tidied"] += 1
        self.state.count("tidied")
        self._next_tidy = None  # it may have been the last recipe with that tag
        return result.recipe

    @_step(background.TAGS)
    def _tidy_stage(self, now: datetime) -> None:
        """Hourly, and after a recipe was tidied: the recipes the owner already had (with
        existing_recipes: auto), then tags that are on no recipe any more."""
        new = self.state.to_tidy
        if self._next_tidy is not None and now < self._next_tidy and not any(self._can_tidy_now(rid) for rid in new):
            return
        settings = self._tidy_settings()
        if settings is None:
            self._tidy_wait = {}
            if not (self.config.tidies_tags and (self._dry("tags") or WRITES_STOPPED in self.problems)):  # off, or no list that someone checked: not all at once later
                for rid in new:
                    self.state.tidied(rid)
        if settings is None or any(p.level == HARD for p in self.problems.values()):
            return
        recipes = self._call(lambda: list(self.client.iter_recipes()))
        older = settings.existing_recipes == "auto"
        self._tidy_wait = {s["id"]: s.get("name") or s["slug"] for s in recipes if (older or s["id"] in new) and self._to_tidy(s, settings)}
        for rid in set(filter(self._can_tidy_now, new)) - {s["id"] for s in recipes if self._still_new(s)} - set(self._tidy_wait):
            self.state.tidied(rid)  # done, nothing to do, or left alone
        if self._halt():  # only the list; after Continue it starts at once
            self._next_tidy = now + TIDY_EVERY
            return
        if self._tidy_wait and self._tidy_existing(recipes, settings):
            self._next_tidy = None  # more next cycle; look for unused tags once all are done
            return
        self._next_tidy = now + TIDY_EVERY
        if self.config.tag_cleanup in ("approve", "auto"):
            self._unused_tags(settings)
        elif self.tag_queue.deletes():
            self.tag_queue.set_deletes([])  # the mode was changed to: never delete

    def _queue_for_tidying(self, recipe: dict) -> None:
        """A new one, while the AI pass does not tidy it because AI tags is off."""
        if self.config.tidies_tags and not self.config.ai_tags and not tag_cleanup.marker(recipe):
            self.state.tidy_later(recipe["id"], recipe.get("name") or recipe["slug"])

    def _can_tidy_now(self, rid: str) -> bool:
        """Not while the AI still has to look at it for something else."""
        return not self.state.ai_queued(rid) and not self._passed_over(rid)

    def _check_tag_queue(self) -> None:
        aside = self.tag_queue.put_aside()
        if not aside:
            self._clear(TAG_QUEUE)
            return
        self._raise(TAG_QUEUE, WARNING, f"The list of waiting tags was damaged and is put aside as waiting/{aside[-1].name} "
                    "in the data folder. The tags you chose to keep may be only in there, so Companion deletes no tags "
                    "by itself. Keep the ones you want on the Waiting page, then delete or rename that file.")

    def _tidy_existing(self, recipes: list[dict], settings) -> bool:
        """Tidy a few of the recipes in ``_tidy_wait``. True if any was written (or has to wait for the next cycle)."""
        done, todo = 0, [s for s in recipes if s["id"] in self._tidy_wait]
        for i, s in enumerate(todo):
            rid, upd = s["id"], s["updatedAt"]
            if done >= TIDY_PER_CYCLE or self._halt():
                return True
            self._working(rid, s.get("name") or s["slug"], i, i + min(TIDY_PER_CYCLE - done, len(todo) - i))
            self._tidy_wait.pop(rid)
            try:
                before = self.client.get_recipe(rid)
            except HttpError as exc:
                if exc.kind == NOT_FOUND:
                    continue
                self._mealie_failed(exc)
                raise _Abort() from None
            if self._locked_for_us(before) or self._is_copy(before, unsure=True):
                self._tidy_left_alone.add((rid, upd))
                continue
            try:
                after = self._tidy_one(before)
            except _TryLater as exc:
                log.info("Tag clean-up of %r waits: %s", s.get("name"), exc)
                self._tidy_wait[rid] = s.get("name") or s["slug"]
                return True
            except OSError as exc:
                if not self._own_trouble(exc):
                    raise
                continue  # again at the next look
            if after is before:
                self._tidy_left_alone.add((rid, upd))
                continue
            done += 1
            # Our own edit: not a reason to parse it or ask the AI about it again.
            old, new = before["updatedAt"], after["updatedAt"]
            if self.state.seen_at(rid) == old:
                self.state.mark_seen(rid, new)
            if self.state.ai_done_at(rid) == old:
                self.state.ai_finish(rid, new)
        return done > 0

    def _to_tidy(self, s: dict, settings) -> bool:
        return not (self._passed_over(s["id"]) or (s["id"], s["updatedAt"]) in self._tidy_left_alone or self._still_new(s) or self._leave(s, unsure=True)
                    or tag_cleanup.plan_recipe(s, settings, own_tags=self._own_tags).empty)

    def _still_new(self, summary: dict) -> bool:
        """The normal stages have not finished this recipe yet; they tidy it themselves."""
        rid = summary["id"]
        if self.state.ai_queued(rid):
            return True
        new = self.config.backfill or self.state.cutoff is None or summary["createdAt"] > self.state.cutoff
        return new and self.state.seen_at(rid) != summary["updatedAt"]

    def _unused_tags(self, settings) -> None:
        if self._halt():
            self._next_tidy = None
            return
        try:
            with write_lock(self.data_dir, timeout=WRITE_LOCK_WAIT):
                unused = self._call(lambda: tag_cleanup.look_for_unused(self.client, settings, own_tags=self._own_tags))
                self.tag_queue.set_deletes(unused, now=self.now())
                waiting = self.tag_queue.deletes()
                # A damaged queue file may have held tags to keep: ask until someone looked.
                # With ONLY_TAG or ONLY_USERS too: a tag that is on no recipe has nothing to do with the few that they are for.
                if self.config.tag_cleanup == "auto" and not self.config.only_some and not self.tag_queue.put_aside():
                    self._delete_tags([u for u in unused if u.id in waiting])
                    return
        except Busy as exc:
            log.info("Looking for unused tags waits: %s", exc)
            self._next_tidy = None
            return
        new = {i: d for i, d in waiting.items() if not d.get("told")}
        if not new:
            return
        names = ", ".join(f"{d['name']} ({d.get('kind', 'tag')})" for d in new.values())
        log.info("On no recipe any more, waiting for your OK to delete: %s", names)
        if self.alerts.event("Mealie Companion: unused tags", f"On no recipe any more: {names}. Delete them from "
                             "Mealie with: tags approve --deletes   or keep one with: tags reject <name>",
                             "tags", "review"):
            self.tag_queue.mark_told(new)
        fresh = set(new) - self._unused_told  # a message to NOTIFY_URL that failed comes again, these don't
        if fresh:
            self._unused_told |= fresh
            names = ", ".join(f"{new[i]['name']} ({new[i].get('kind', 'tag')})" for i in new if i in fresh)
            self.people.note(UNUSED, f"On no recipe any more: {names}. Delete or keep them on the Waiting page.",
                             title="unused tags", level="review")

    def _delete_tags(self, unused: list) -> None:
        deleted = []
        for item in unused:
            if self._halt():
                self._next_tidy = None
                break
            try:
                tag_cleanup.delete_unused(self.client, self.data_dir, item, by="service", now=self.now)
            except HttpError as exc:
                if exc.kind in (NETWORK, TIMEOUT, AUTH):
                    self._mealie_failed(exc)
                    raise _Abort() from None
                log.warning("Mealie refused to delete the %s %r (%s)", item.kind, item.name, exc)
                continue
            deleted.append(f"{item.name} ({item.kind})")
        if deleted:
            self.totals["tagsDeleted"] += len(deleted)
            self.state.count("tagsDeleted", len(deleted))
            self.alerts.event("Mealie Companion: unused tags deleted",
                              f"Deleted from Mealie, on no recipe any more: {', '.join(deleted)}.", "tags", "review")
            self.people.note(UNUSED, f"Deleted from Mealie, on no recipe any more: {', '.join(deleted)}.",
                             title="unused tags deleted", level="review")

    # --- AI tags ------------------------------------------------------------------------

    def _tag_one(self, recipe: dict, now: datetime) -> dict | None:
        """AI tags for one recipe. Returns the recipe as it is now (re-read after a write),
        None if the AI did not answer. Raises _TryLater to keep the recipe waiting."""
        rid, name = recipe["id"], recipe.get("name") or recipe["slug"]
        if tagging.is_tagged(recipe) or self.tag_suggestions.get(rid) or self.tag_suggestions.was_rejected(rid):
            return recipe
        settings = self._tag_settings()
        if settings is None:
            return recipe  # nothing tagged; the file problem shows in status and the log
        own = self.config.own_tags
        try:
            picks, model = tagging.make_picks(self.ai, recipe, settings, own_tags=own,
                                              auto_left=self.tag_queue.auto_left(settings.new_names_per_day, now))
        except AiUnavailable as exc:
            self._ai_failed(str(exc), now, exc)
            return None
        except AiBadReply as exc:
            log.info("AI tags for %r: %s", name, exc)
            self._no_idea(recipe, TAGS, "tags", exc)
            return recipe
        easy_notes.remember(self.data_dir, recipe, picks.times)
        if self.as_is.holds(recipe):  # since the AI was asked
            return recipe
        tagging.queue_new_names(self.tag_queue, recipe, picks, now=now)
        for n in picks.new_names:
            log.info("New %s %r wanted for %r: waiting for your OK", n["kind"], n["name"], name)
            self._note("tags", name, f"New {n['kind']} wanted for {name}: {n['name']} (OK it with: tags approve "
                                     f"{n['name']})")
            self._tell(TAGS_WAIT, recipe, f"New {n['kind']} for {name}: “{n['name']}” waits for your OK.")
        if picks.dropped:
            log.info("AI tags for %r, left out: %s", name, "; ".join(picks.dropped))
        if picks.empty:
            log.info("AI tags for %r: nothing to add", name)
            return recipe
        mode = settings.write
        if mode == "follow-cleanup":
            mode = "direct" if self.config.cleanup else "suggest"
        if self._dry("tags") or WRITES_STOPPED in self.problems:
            mode = "suggest"
        added = ", ".join(picks.categories + picks.tags + [a["name"] for a in picks.auto])
        if mode == "suggest":
            added = ", ".join([n for n in (added, *picks.ask) if n])
            tagging.save_suggestion(self.tag_suggestions, recipe, picks, model, now=self.now)
            self.totals["tagSuggestions"] += 1
            log.info("Tag suggestion waiting for %r (%s): see it with `tags show %s`", name, added, recipe["slug"])
            self._note("tags", name, f"Tag suggestion waiting for {name}: {added} (see it with: tags show {recipe['slug']})")
            self._tell(TAGS_WAIT, recipe, f"Tags for {name} wait for your OK: {added}.")
            return recipe
        if not picks.writes:
            self._ask_about_tags(recipe, picks, model)
            return recipe
        try:
            with write_lock(self.data_dir, timeout=WRITE_LOCK_WAIT):
                result = tagging.write_picks(self.client, self.store, recipe, picks, ai_tag=self.config.ai_tag,
                                             model=model, settings=settings, now=self.now)
        except Busy as exc:
            raise _TryLater(str(exc)) from None
        except EditedMeanwhile as exc:
            raise _TryLater(str(exc)) from None
        except VerifyError as exc:
            self._stop_writes(exc)
            raise _TryLater("writing stopped") from None
        except HttpError as exc:
            if exc.kind in (NETWORK, TIMEOUT, AUTH):
                self._mealie_failed(exc)
                raise _Abort() from None
            log.warning("AI tags for %r: Mealie refused the edit (%s)", name, exc)
            return recipe
        tagging.remember_auto_names(self.data_dir, settings, picks, recipe, now=now)
        self.totals["tagged"] += 1
        self.state.count("tagged")
        log.info("Tagged %r: %s (undo with: undo %s)", name, added, recipe["slug"])
        if picks.ask:
            self._ask_about_tags(result.recipe, picks, model)
        return result.recipe

    def _ask_about_tags(self, recipe: dict, picks: tagging.Picks, model: str) -> None:
        """Tags the AI may not add by itself (Nut Free): a suggestion for the recipe as it is now."""
        name, tags = recipe.get("name") or recipe["slug"], ", ".join(picks.ask)
        tagging.save_suggestion(self.tag_suggestions, recipe, tagging.Picks(ask=picks.ask), model, now=self.now)
        self.totals["tagSuggestions"] += 1
        log.info("%s for %r needs your OK: see it with `tags show %s`", tags, name, recipe["slug"])
        self._note("tags", name, f"{tags} for {name}: only with your OK (see it with: tags show {recipe['slug']})")
        self._tell(TAGS_WAIT, recipe, f"Tags for {name} wait for your OK: {tags}.")

    def _no_idea(self, recipe: dict, kind: str, what: str, exc: Exception) -> None:
        """The AI answered and nothing waits for an OK. Said when the answer was unusable, and always when someone had asked again."""
        said = None
        if self.state.was_asked_again(recipe["id"]):
            if isinstance(exc, SuggestionRejected):
                why = "; ".join(exc.problems[:2])
                text = f"The AI was asked again for {what}, but its new idea was not used, because Companion's checks found a mistake in it{f': {why}' if why else ''}."
            elif isinstance(exc, AiBadReply):
                text = f"The AI was asked again for {what}, but its answer could not be used."
            else:
                text = f"The AI was asked again for {what} and has nothing new to suggest."
            said = {kind: text}
        elif not isinstance(exc, AiBadReply):
            return
        self.state.ai_failed(recipe["id"], name=recipe.get("name") or recipe["slug"], slug=recipe["slug"],
                             updated_at=recipe["updatedAt"], reason=f"{what}: {exc}", now=self.now(), said=said)

    def _ai_failed(self, error: str, now: datetime, exc: Exception | None = None) -> None:
        if isinstance(exc, AiPaused):  # not a failed try: the recipe waits, and is asked about again after the pause
            return
        if getattr(exc, "answered", False):  # someone is there, but it does not work
            self._only_list = True
        if self.ai_down_since is None:
            self.ai_down_since = now
            log.warning("The AI is not working (%s). Recipes wait for it (AI_UNAVAILABLE=%s); "
                        "parsing goes on.", error, self.config.ai_unavailable)
            self._look_now.set()  # is anyone there? Then the looks also see when it is back
        self.ai_last_error = error
        self._ai_next_try = now + AI_RETRY_EVERY

    def _ai_answered(self, now: datetime) -> None:
        if self.ai_down_since is not None:
            log.info("The AI is answering again")
        self.ai_down_since = self._ai_next_try = self._looked = None
        self._look_away = self._only_list = False
        self._ai_is_seen(self.now())
        self._ai_trouble, self._ai_known = None, True
        if self.state.ai_alert and self.alerts.event(
                "Mealie Companion: AI is back",
                "The AI is answering again. Recipes that waited for it are being handled.", "ai"):
            self.state.set_ai_alert({})  # a failed send is tried again after the next AI answer

    def _ai_while_down(self, now: datetime) -> None:
        """Move recipes that stop waiting to catch-up (or drop them); alert once after AI_ALERT_MINUTES."""
        mode = self.config.ai_unavailable
        limit, alert_after = timedelta(hours=self.config.ai_wait_hours), timedelta(minutes=self.config.ai_alert_minutes)
        oldest = None
        if any((_parse_iso(e.get("since")) or now) > now + timedelta(minutes=1) for e in self.state.ai_waiting.values()):
            self.state.ai_wait_from(now)  # the clock was set back: else they would wait for ever
        self.state.ai_passed_over(self._passed_over, now)  # someone may have pressed "Ask again" since the look at the tags
        waiting = {rid: entry for rid, entry in self.state.ai_waiting.items() if not self._passed_over(rid)}
        for rid, entry in waiting.items():
            since = _parse_iso(entry.get("since")) or now
            if mode == "continue" or (mode == "wait-then-continue" and now - since >= limit):
                if self.config.ai_catch_up:
                    self.state.ai_to_catch_up(rid)
                    log.info("%r goes on without the AI; it gets the AI pass when the AI is back",
                             entry.get("name"))
                else:
                    self.state.named(rid)
                    self.state.eased(rid)
                    self.state.ai_finish(rid, None)
                    self.state.data["aiDone"][rid] = "skipped (AI down, AI_CATCH_UP=false)"
                    log.info("%r goes on without the AI (AI_CATCH_UP is off)", entry.get("name"))
                continue
            oldest = since if oldest is None else min(oldest, since)
        paused = ai_pause.read(self.data_dir)
        if paused and paused.state == ai_pause.PAUSED and (paused.active(self.now()) or timedelta(0) <= now - paused.until < alert_after):
            return  # no alert during a pause, and after it the AI gets time to come back
        if oldest is not None and now - oldest >= alert_after:
            said = self._programs_say(now)
            count = sum(not self._passed_over(rid) for rid in self.state.ai_waiting)
            self._ai_trouble = self._ai_trouble or Problem(
                AI_EVENT, WARNING, f"{count} recipe{'s have' if count != 1 else ' has'} waited more than "
                f"{self.config.ai_alert_minutes} minutes for the AI ({self.ai_last_error}).{said} The ingredients of "
                "new recipes are still read.", iso(now))
        if oldest is not None and now - oldest >= alert_after and not self.state.ai_alert:
            if self.alerts.event("Mealie Companion: recipes wait for the AI",
                                 f"{count} recipe(s) have waited {int((now - oldest).total_seconds() // 60)} min "
                                 f"for the AI ({self.ai_last_error}).{said} Parsing goes on; "
                                 f"AI_UNAVAILABLE={mode}. You get one more message when the AI is back.", "ai"):
                self.state.set_ai_alert({"sentAt": iso(now)})  # else tried again next cycle

    def _programs_say(self, now: datetime) -> str:
        """For the message: why the AI can't be started, and a program that was expected and did not come."""
        failed, heard = ai_pause.failed(self.data_dir), ai_pause.silent(self.data_dir, now)
        text = f" A program says that the AI can't be started{f': {failed.why}' if failed.why else ''}." if failed else ""
        if heard:
            text += f" The program that looks after the AI has not been heard from since {heard.astimezone(self.tz):%d %b, %H:%M}."
        return text

    # --- checks -----------------------------------------------------------------------

    def _call(self, fn, *args):
        """Call Mealie; a failure that is about Mealie or the token ends the cycle."""
        try:
            return fn(*args)
        except HttpError as exc:
            self._mealie_failed(exc)
            raise _Abort() from None

    def _mealie_failed(self, exc: HttpError) -> None:
        self._sync_missing.clear()  # what it said while something was wrong does not count
        if exc.kind == AUTH or (exc.kind == FORBIDDEN and exc.path == "/api/users/self"):
            self._raise(TOKEN, HARD, f"Mealie rejected the token ({exc}). Choose Connect again on the web "
                                     "page, or put a new API token in secrets.yml (MEALIE_TOKEN).")
        elif exc.kind in (REDIRECT, NOT_FOUND):
            self._raise(ADDRESS, HARD, f"MEALIE_URL does not look like Mealie's API address ({exc})")
        else:
            self._raise(UNREACHABLE, SOFT, f"Mealie is not answering normally ({exc})")

    def _check_mealie(self) -> None:
        about = self._call(self.client.about)
        self._clear(ADDRESS)
        version = str(about.get("version"))
        if version != self.mealie_version:
            log.info("Mealie %s at %s", version, self.config.mealie_url)
        self.mealie_version = version
        if version in TESTED_MEALIE_VERSIONS:
            self._clear(VERSION)
        else:
            self._raise(VERSION, WARNING, f"Mealie {version} has not been tested with Companion {__version__} "
                                          f"(tested: {', '.join(TESTED_MEALIE_VERSIONS)}). It keeps running "
                                          "while its self-test passes; check the first results.")
        self.user = self._call(self.client.current_user)
        self._clear(TOKEN)
        self._clear(UNREACHABLE)
        self._check_rights()

    def _check_requests(self, now: datetime) -> None:
        """Commands leave request files; only this process changes state.json while it runs."""
        cutoff_request = self.data_dir / CUTOFF_REQUEST_FILE
        if cutoff_request.exists():
            try:
                wanted = read_json(cutoff_request)["cutoff"]
                wanted = None if wanted is None else cutoff_time(wanted, now + timedelta(days=1))
            except (OSError, ValueError, KeyError, TypeError) as exc:
                log.error("Ignoring %s: %s", cutoff_request, exc)
            else:
                self.state.set_cutoff(wanted, reason="set-cutoff command", now=now)
                self.state.save()
                log.warning("Cutoff changed on request: recipes created after %s", wanted or "the start (all)")
            cutoff_request.unlink(missing_ok=True)
        self._save_stop()
        stopped = {"reason": self._stop_unsaved} if self._stop_unsaved else self.state.writes_stopped  # set here, or by a command; cleared by resume
        if stopped:
            self._raise(WRITES_STOPPED, HARD, self._stopped_message(stopped.get("reason", "?")))
        elif WRITES_STOPPED in self.problems:
            log.warning("Writing resumed")
            self._clear(WRITES_STOPPED)

    def _choose_cutoff(self, now: datetime) -> None:
        newest = self._call(self.client.newest_created_at)
        self.state.set_cutoff(newest, reason="first start", now=now)
        self.state.save()
        log.info("First start: only recipes created after %s will be processed%s", newest or "now (library empty)",
                 " (BACKFILL is on, so all recipes are included)" if self.config.backfill else "")

    def _run_self_test(self, now: datetime) -> None:
        try:
            problem = run_self_test(self.client, self.config.parser)
        except HttpError as exc:
            self._mealie_failed(exc)
            raise _Abort() from None
        self.self_test = {"ok": problem is None, "at": iso(now), "parser": self.config.parser,
                          "detail": problem or "passed"}
        if problem:
            self._raise(SELF_TEST, HARD, f"Self-test failed: the {self.config.parser} parser read "
                                         f"{SELF_TEST_LINE!r} wrongly: {problem}. Nothing is written until it passes.")
            self._next_self_test = now  # try again every cycle
        else:
            self._clear(SELF_TEST)
            self._next_self_test = now + timedelta(minutes=self.config.self_test_minutes)

    def _check_rights(self) -> None:
        """CREATE_FOODS needs a right in Mealie that a normal user does not have. Say so before it matters."""
        user = self.user or {}
        may = True if user.get("admin") else user.get("canOrganize")
        if may:
            self._foods_refused = False
        if self.config.makes_foods and (may is False or self._foods_refused):
            self._raise(RIGHTS, WARNING, "Companion's Mealie user may not add foods, so new food names stay in the note. "
                                         "In Mealie, turn on “User can manage group data” for that user, or turn "
                                         "CREATE_FOODS off.")
        else:
            self._clear(RIGHTS)

    # --- finding recipes --------------------------------------------------------------

    def _list_candidates(self) -> list[dict]:
        created_after = None if self.config.backfill else self.state.cutoff
        out, listed = [], {}
        for s in self._call(lambda: list(self.client.iter_recipes(created_after=created_after))):
            rid, upd = s["id"], s["updatedAt"]
            listed[rid] = upd
            if self._passed_over(rid):
                continue
            self._follow_answers(rid, upd)
            if self.state.seen_at(rid) == upd or self.state.skipped(rid, upd) or (rid, upd) in self._dry_seen:
                continue
            out.append(s)
        self._vanished = (self._vanished | self._new) - set(listed) if created_after == self._listed_after else set()
        self._listed_after = created_after
        self._listed, self._new = listed if self.config.backfill else {}, set(listed)
        self._note_versions(listed)
        self.state.keep_skips(set(listed))
        self._follow_said(listed)
        self.state.keep_ai_failed(listed, self.now())
        if self._outside and self._dry("ingredients"):
            self._save_preview(self._off_the_list)
        self._save_preview(lambda p: p.keep(listed) if self._dry("ingredients") else p.clear())
        if self._dry("ingredients") and created_after is None:  # also the ones that were put there as older
            self._save_preview(lambda p: p.keep(listed, older=True))
        self._unread = {s["id"]: s.get("name") or s["slug"] for s in out if not self._leave(s, unsure=False)}
        current = {s["id"] for s in out}
        self._observed = {k: v for k, v in self._observed.items() if k in current}
        return out

    def _off_the_list(self, previews: PreviewStore) -> None:
        """ONLY_TAG, ONLY_USERS: what the dry run found before for recipes that are not chosen. It is found again when they are done again."""
        off = {e["recipeId"]: e["updatedAt"] for e in previews.all() if self._passed_over(e["recipeId"])}
        for rid, upd in off.items():
            previews.remove(rid)
            self._dry_seen.discard((rid, upd))
            self.state.forget_seen(rid)

    def _note_versions(self, found: dict[str, str]) -> None:
        """So that the Waiting page can mark steps made for a version before."""
        try:
            wanted = {s["recipeId"] for s in self.suggestions.waiting()}
        except (OSError, ValueError, KeyError, TypeError) as exc:  # a damaged file: never a reason to stop
            log.warning("Could not read what waits (%s)", type(exc).__name__)
            return
        self.state.note_versions(wanted, found)

    def _save_preview(self, change) -> None:
        """What a dry run would do, for the web page. Never a reason to stop."""
        try:
            change(self.previews)
        except (OSError, ValueError, Busy) as exc:
            log.warning("Could not save what the dry run found: %s", exc)

    def _settled(self, summary: dict, now: datetime) -> bool:
        rid, upd = summary["id"], summary["updatedAt"]
        seen = self._observed.get(rid)
        if seen is None or seen[0] != upd:
            self._observed[rid] = (upd, now)
            seen = self._observed[rid]
        return (now - seen[1]).total_seconds() >= self.config.settle_seconds

    # --- processing one recipe --------------------------------------------------------

    def _foods_by_ai(self, summary: dict, catalog: Catalog) -> list[dict]:
        """AI_FOODS. Never a reason to stop: ``_process_one`` looks at everything again and says what is wrong."""
        if not self.settings.ai_foods or self._ai_away(self.now()):
            return []
        try:
            recipe = self.client.get_recipe(summary["id"])
            if recipe["updatedAt"] != summary["updatedAt"] or self._is_copy(recipe, True) or self._locked_for_us(recipe):
                return []
            return ai_foods.choose(self.config, self.client, recipe, catalog, self.now())
        except HttpError:
            return []
        except Exception as exc:  # a bug, or a recipe with another shape than expected
            log.warning("Could not ask the AI about the foods of %r (%s)", summary.get("name"), type(exc).__name__)
            return []

    def _process_one(self, summary: dict, catalog: Catalog, report: dict, chosen: list[dict] | None = None) -> None:
        rid, upd, name = summary["id"], summary["updatedAt"], summary.get("name") or summary["slug"]
        try:
            recipe = self.client.get_recipe(rid)
            if recipe["updatedAt"] != upd:  # changed since the list: let it settle again
                self._observed.pop(rid, None)
                return
            if tag := left_alone_by(recipe, self.config.leave_alone_tags):
                log.info("Leaving %r alone: it has the tag %r", name, tag)
                self._done(rid, upd)  # without the tag it is a newer version: then it is looked at again
                return
            if self._is_copy(recipe):
                self._done(rid, upd)
                return
            if is_marked(recipe):
                self._done(rid, upd)
                self._queue_for_ai(rid, name, upd)
                self._queue_for_measures(recipe)
                self._queue_for_titles(recipe)
                self._queue_for_author(recipe)
                self._queue_for_tidying(recipe)
                return
            if self._locked_for_us(recipe):
                self._skip(rid, name, upd, "locked by its owner; Companion's user may not edit it")
                return
            outcome = process_recipe(self.client, self.store, recipe, catalog, self.settings, chosen=chosen, now=self.now)
        except EditedMeanwhile as exc:
            log.info("%s", exc)
            self._observed.pop(rid, None)
        except VerifyError as exc:
            report["errors"] += 1
            self._stop_writes(exc)
        except HttpError as exc:
            if isinstance(exc, SaveFailed):
                self._foods_left.setdefault(rid, set()).update(exc.foods)
            if exc.kind == FORBIDDEN:
                self._skip(rid, name, upd, f"Mealie refused the edit ({exc})", summary)
            elif exc.kind == NOT_FOUND:
                self._observed.pop(rid, None)  # deleted meanwhile
                self._unread.pop(rid, None)
            elif exc.kind in (NETWORK, TIMEOUT, AUTH):
                report["errors"] += 1
                self._mealie_failed(exc)
                raise _Abort() from None
            else:
                report["errors"] += 1
                self._failed(summary, name, str(exc))
        except Exception as exc:  # a bug or an unexpected recipe: never stop the loop for it
            report["errors"] += 1
            if self._own_trouble(exc):
                log.warning("%r waits: %s", name, exc)
                return
            log.exception("Processing %r failed", name)
            self._failed(summary, name, f"{type(exc).__name__}: {exc}")
        else:
            self._failures.pop(rid, None)
            self._foods_left.pop(rid, None)
            self.state.remove_skip(rid)
            if outcome.food_error and outcome.food_error.kind == FORBIDDEN:
                self._foods_refused = True
                self._check_rights()
            if outcome.outcome == DONE:
                self._note_parse(outcome, recipe)
            if outcome.outcome == DONE and outcome.write and not outcome.write.dry_run:
                report["processed"] += 1
                self.totals["updated"] += 1
                self.totals["reviewTagged"] += int(outcome.review and bool(self.config.review_tag))
                self._done(rid, outcome.write.recipe["updatedAt"])
                suggestions_after_parse(self.data_dir, recipe, outcome.write.recipe, now=self.now)
                self._queue_for_ai(rid, name, outcome.write.recipe["updatedAt"])
                self._queue_for_measures(recipe)
                self._queue_for_titles(recipe)
                self._queue_for_author(recipe)
                self._queue_for_tidying(recipe)
            elif outcome.outcome == DONE:  # dry run: report once, remember only in memory
                report["processed"] += 1
                self._dry_seen.add((rid, upd))
                self._unread.pop(rid, None)
                self._save_preview(lambda p: p.save(entry_of(recipe, outcome, self.now(), measures_of(recipe, outcome, self.measure, catalog.units), no_percents_of(recipe, outcome, self.measure))))
                self._observed.pop(rid, None)
                self._queue_for_ai(rid, name, upd)  # a suggestion changes nothing in Mealie
                self._queue_for_titles(recipe)
                self._queue_for_author(recipe)
                self._queue_for_tidying(recipe)
            else:
                self.totals["nothingToDo"] += 1
                self._done(rid, upd)
                self._queue_for_ai(rid, name, upd)
                self._queue_for_measures(recipe)
                self._queue_for_titles(recipe)
                self._queue_for_author(recipe)
                self._queue_for_tidying(recipe)
                measures = measures_of(recipe, outcome, self.measure, catalog.units) if self._dry("ingredients") and self._dry("measurements") else []
                if measures:  # its ingredients are fine, but this would still change it
                    self._save_preview(lambda p: p.save(entry_of(recipe, outcome, self.now(), measures, no_percents_of(recipe, outcome, self.measure))))

    def _locked_for_us(self, recipe: dict) -> bool:
        return is_locked_for(self.user, recipe)

    def _done(self, rid: str, updated_at: str) -> None:
        self.state.mark_seen(rid, updated_at)
        self.state.remove_skip(rid)  # also when a person did it with ``process``
        self._observed.pop(rid, None)
        self._unread.pop(rid, None)

    def _skip(self, rid: str, name: str, upd: str, reason: str, summary: dict | None = None) -> None:
        """Home shows it. ``summary``: also send a message (not for a locked recipe: its owner wanted that)."""
        foods = self._foods_left.pop(rid, None)
        if foods:
            reason += f"; new foods made for it stay in Mealie: {', '.join(sorted(foods))}"
        if summary is not None:
            self._note("skipped", name, f"Skipped {name}: {reason}")
            self._remember(name, summary.get("slug") or "")
            self.people.note(SKIPPED, f"{name} was skipped. Companion tries again when someone edits the recipe.",
                             title="recipe skipped", recipe=name, owner=summary.get("userId") or "",
                             level=WARNING, details=f"({reason})")
        log.warning("Skipping %r: %s. It is tried again if the recipe is edited.", name, reason)
        self.state.add_skip(rid, name=name, updated_at=upd, reason=reason, now=self.now())
        self.state.count("skipped")
        self.totals["skipped"] += 1
        self._failures.pop(rid, None)
        self._observed.pop(rid, None)
        self._unread.pop(rid, None)

    def _failed(self, summary: dict, name: str, error: str) -> None:
        rid, upd = summary["id"], summary["updatedAt"]
        prev = self._failures.get(rid)
        attempts = prev[1] + 1 if prev and prev[0] == upd else 1
        self.totals["failed"] += 1
        if attempts >= self.config.attempts_per_recipe:
            self._skip(rid, name, upd, f"failed {attempts} time{'' if attempts == 1 else 's'}; last error: {error}")
            self._remember(name, summary.get("slug") or "")
            self.alerts.event("Mealie Companion: recipe skipped",
                              f"{name!r} was skipped after {attempts} failed attempt{'' if attempts == 1 else 's'} ({error}). "
                              "It is tried again if the recipe is edited.", "skipped", link=self._recipe_link([name]))
            self.people.note(SKIPPED, f"{name} was skipped after {attempts} {'try' if attempts == 1 else 'tries'}. Companion tries again when someone edits "
                             "the recipe.", title="recipe skipped", recipe=name, owner=summary.get("userId") or "",
                             level=WARNING, details=f"({error})")
        else:
            log.warning("Processing %r failed (attempt %d of %d): %s", name, attempts, self.config.attempts_per_recipe, error)
            self._failures[rid] = (upd, attempts)

    # --- notifications: review and activity lines, daily summary ---------------------

    def _note(self, event: str, recipe: str, line: str) -> None:
        if self.alerts.allowed(event):
            self._notes.append((event, recipe, line))

    def _tell(self, event: str, recipe: dict, line: str) -> None:
        """The same for people's own messages: in words for the web page, not for the commands."""
        self._remember(recipe.get("name") or recipe["slug"], recipe["slug"])
        self.people.note(event, line, recipe=recipe.get("name") or recipe["slug"], owner=recipe.get("userId") or "")

    def _remember(self, name: str, slug: str) -> None:
        """For _recipe_link: goes with every _note. Two recipes with one name: no link."""
        self._slugs[name] = slug if self._slugs.get(name, slug) == slug else ""

    def _moved(self, name: str, old: str, new: str) -> None:
        """What was noted under the old title is at the new address. Not when another recipe had that title too."""
        if self._slugs.get(name, old) == old:
            self._slugs[name] = new

    def _recipe_link(self, recipes: Iterable[str]) -> str:
        """The page in Mealie, for a message about one recipe. Only with an address that is meant for people (MEALIE_LINK or
        MEALIE_LINK_HOME): Companion's own way to Mealie often means nothing to a phone."""
        c, names, group = self.config, list(recipes), (self.user or {}).get("groupSlug") or ""
        base = (c.mealie_link_home or c.mealie_link) if c.mealie_link_use == "home" else (c.mealie_link or c.mealie_link_home)
        slug = self._slugs.get(names[0]) if len(names) == 1 else None
        return f"{base}/g/{quote(group, safe='')}/r/{quote(slug, safe='')}" if base and group and slug else ""

    def _note_parse(self, outcome, recipe: dict) -> None:
        dry = self._dry("ingredients")
        name = outcome.recipe_name
        counts = outcome.counts()
        total = sum(counts.values())
        accepted = counts.get("accepted", 0)
        self._note("processed", name, f"{'Would parse' if dry else 'Parsed'} {name}: {accepted} of {total} "
                                      "lines linked")
        if outcome.review and self.config.review_tag:
            self._note("review", name, f"{'Would tag' if dry else 'Tagged'} {name} {self.config.review_tag!r}: "
                                       f"{message_reason(outcome, dry_run=dry)}")
        if outcome.created_foods:
            self._note("foods", name, f"New foods {'that would come ' if dry else ''}from {name}: {', '.join(outcome.created_foods)}")
        look = outcome.review and self.config.review_tag
        done = f"{name}: {accepted} of {total} ingredient lines {'would be ' if dry else ''}linked."
        if outcome.review and not look:  # no review tag, so no message of its own
            done += f" {message_reason(outcome, dry_run=dry)}"
        elif dry and not look:
            done += " Dry run: nothing was changed."
        self._tell(PROCESSED, recipe, done)
        if look:
            self._tell(REVIEW, recipe, f"{name} needs a look: {message_reason(outcome, dry_run=dry)}")
        if outcome.created_foods:
            self._tell(FOODS, recipe, f"New foods {'that would come ' if dry else ''}from {name}: {', '.join(outcome.created_foods)}.")
        if not dry:
            self.state.count("parsed")
            self.state.count("review", int(outcome.review and bool(self.config.review_tag)))
            self.state.count("foods", len(outcome.created_foods))

    def _send_notes(self) -> None:
        notes, self._notes = self._notes, []
        if notes:
            self._send_grouped(notes)
        self._slugs.clear()

    def _send_grouped(self, notes: list[tuple[str, str, str]]) -> None:
        dry = " (dry run, nothing changed)" if self.config.dry_run else ""
        groups: dict[str, list[tuple[str, str]]] = {}
        for event, recipe, line in notes:
            groups.setdefault(recipe, []).append((event, line))

        def level(items) -> str:
            if any(e == "skipped" for e, _ in items):
                return WARNING
            return "review" if any(e in ("review", "suggestion", "tags") for e, _ in items) else "activity"

        if self.config.notify_grouping == "per-recipe":
            for recipe, items in groups.items():
                self.alerts.send(f"Mealie Companion: {recipe}{dry}", "\n".join(l for _, l in items), level(items),
                                 self._recipe_link([recipe]))
        else:
            items = [x for group in groups.values() for x in group]
            n = len(groups)
            self.alerts.send(f"Mealie Companion: {n} recipe{'s' if n != 1 else ''}{dry}",
                             "\n".join(l for _, l in items), level(items), self._recipe_link(groups))

    def _maybe_summary(self, now: datetime) -> None:
        """NOTIFY_SUMMARY: once a day at NOTIFY_SUMMARY_TIME (local time)."""
        if not self.config.notify_summary or not self.state.usable:
            return
        local = now.astimezone(self.tz)
        last = self.state.summary.get("lastOn")
        if last is None:  # first start: the first summary comes at the next due time
            self.state.summary_sent(first_summary_day(local, self.config.notify_summary_time), reset=False)
            return
        day = summary_day(local, self.config.notify_summary_time, last)
        if day and self.alerts.send(*self._summary_message(), "summary"):
            self.state.summary_sent(day, reset=True)

    def _summary_message(self) -> tuple[str, str]:
        c = self.state.summary.get("counts") or {}
        lines = [f"Since the last summary: {c.get('parsed', 0)} parsed, {c.get('review', 0)} tagged for review, "
                 f"{c.get('foods', 0)} new foods, {c.get('suggestions', 0)} clean-up suggestions, "
                 f"{c.get('skipped', 0)} skipped."]
        if c.get("nameSuggestions"):
            lines.append(f"Step names: suggested for {c['nameSuggestions']} recipes.")
        if c.get("easySuggestions"):
            lines.append(f"Easy to follow: versions made for {c['easySuggestions']} recipes.")
        if c.get("titleSuggestions") or c.get("titlesApplied"):
            lines.append(f"Titles: {c.get('titleSuggestions', 0)} suggested, {c.get('titlesApplied', 0)} changed "
                         "without asking.")
        if c.get("stepsApplied"):
            lines.append(f"Steps: {c['stepsApplied']} recipes got clearer steps without asking.")
        if c.get("measured"):
            lines.append(f"Measurements, step times and ingredient links: added to {c['measured']} recipes.")
        if any(c.get(k) for k in ("tagged", "tidied", "tagsDeleted")):
            lines.append(f"Tags: {c.get('tagged', 0)} recipes tagged, {c.get('tidied', 0)} tidied, "
                         f"{c.get('tagsDeleted', 0)} unused tags deleted.")
        tags = len(self.tag_queue.new_names()) + len(self.tag_queue.deletes())
        if tags:
            lines.append(f"Waiting for you: {tags} new or unused tag{'s' if tags != 1 else ''} (see: tags approve).")
        waiting = len(self.suggestions.waiting())
        if waiting:
            lines.append(f"Waiting for you: {waiting} clean-up suggestion{'s' if waiting != 1 else ''} (see: show).")
        easier = len(self.easy.waiting())
        if easier:
            lines.append(f"Waiting for you: Easy to follow versions of {easier} recipe{'s' if easier != 1 else ''} "
                         "(see: easy list).")
        synced = len(self.sync.waiting())
        if synced:
            lines.append(f"Waiting for you: {synced} change{'s' if synced != 1 else ''} between a recipe and its easy "
                         "copy (see: easy sync).")
        named = len(self.name_suggestions.waiting())
        if named:
            lines.append(f"Waiting for you: step names for {named} recipe{'s' if named != 1 else ''} (see: names show).")
        retitled = len(self.title_suggestions.waiting())
        if retitled:
            lines.append(f"Waiting for you: {retitled} new title{'s' if retitled != 1 else ''} (see: titles check).")
        ai = self._ai_status()
        paused = ai_pause.current(self.data_dir, self.now())
        if ai["stage"] == "on" and paused:
            lines.append(f"AI: paused by a program{f': {paused.why}' if paused.why else ''} ({ai['waiting']} recipes waiting).")
        elif ai["stage"] == "on" and (failed := ai_pause.failed(self.data_dir)):
            lines.append(f"AI: can't be started, says a program{f': {failed.why}' if failed.why else ''} ({ai['waiting']} recipes waiting).")
        elif ai["stage"] == "on":
            lines.append("AI: answering." if ai["answering"] else
                         f"AI: not answering since {ai['downSince']} ({ai['waiting']} recipes waiting).")
        elif ai["stage"] != "off":
            lines.append(f"AI: {ai['stage']}.")
        if stopped := background.stopped(self.data_dir):
            lines.append(f"Stopped on the web page{f' by {stopped.by}' if stopped.by else ''}: nothing is done by itself until someone presses Continue.")
        trouble = [p.message for p in self.problems.values() if p.level in (HARD, SOFT)]
        lines.append("Health: problem: " + "; ".join(trouble) if trouble else "Health: no problems.")
        if self.config.dry_run:
            lines.append("DRY_RUN is on: nothing was changed in Mealie.")
        elif self.config.dry_run_parts:
            lines.append(f"Still in a dry run: {self.config.dry_run_parts}.")
        return "Mealie Companion: daily summary", "\n".join(lines)

    # --- problems and status ----------------------------------------------------------

    @staticmethod
    def _stopped_message(reason: str) -> str:
        return (f"Writing stopped: {reason}. Check that recipe in Mealie (undo can restore it), "
                "then run “companion resume” in the container (docker exec <its name> companion resume).")

    def _raise(self, code: str, level: str, message: str) -> None:
        old = self.problems.get(code)
        if old and old.message == message:
            return
        since = old.since if old else iso(self.now())
        self.problems[code] = Problem(code, level, message, since)
        (log.error if level == HARD else log.warning)("%s", message)

    def _clear(self, code: str) -> None:
        if self.problems.pop(code, None) is not None:
            log.info("Resolved: %s", code.replace("_", " "))

    def status(self) -> dict:
        now = self.now()
        stopped = background.stopped(self.data_dir)
        status = {
            "service": "mealie-companion",
            "version": __version__,
            "startedAt": iso(self.started_at),
            "updatedAt": iso(now),
            "lastGoodCycle": iso(self.last_good) if self.last_good else None,
            "lastCycle": self.last_cycle,
            "pollSeconds": self.config.poll_seconds,
            "staleSeconds": self.config.stale_seconds,
            "mealieVersion": self.mealie_version,
            "parser": self.config.parser,
            "dryRun": self.config.dry_run,
            "dryRunParts": self.config.dry_run_parts,
            "backfill": self.config.backfill,
            "cutoff": self.state.cutoff if self.state.usable else None,
            "selfTest": self.self_test,
            "writesStopped": self.state.writes_stopped,
            "progress": self.progress.now(),
            "background": {"stopped": stopped.to_data() if stopped else None, "waits": self.progress.waits},
            "waiting": len(self._observed),
            "skipList": len(self.state.skip_list),
            "totalsSinceStart": dict(self.totals),
            "suggestionsWaiting": (len(self.suggestions.waiting()) + len(self.name_suggestions.waiting())
                                   + len(self.title_suggestions.waiting()) + len(self.easy.waiting())
                                   + len(self.sync.waiting())),
            "ai": self._ai_status(),
            "problems": problems_to_json(self.problems),
        }
        healthy, reasons = evaluate(status, now)
        status["healthy"] = healthy
        status["unhealthyReasons"] = reasons
        return status

    def _ai_status(self) -> dict:
        """For status.json and the status command. Never part of health."""
        if self.ai is None:
            return {"stage": "off"}
        if not self._ai_stage_on:
            return {"stage": "paused (DRY_RUN with AI_DURING_DRY_RUN=false)"}
        waits, later = (sum(not self._passed_over(rid) for rid in ids) for ids in (self.state.ai_waiting, self.state.ai_catch_up))
        return {
            "stage": "on",
            "answering": self.ai_down_since is None,
            "downSince": iso(self.ai_down_since) if self.ai_down_since else None,
            "lastError": self.ai_last_error if self.ai_down_since else None,
            "lastSeen": iso(self.ai_seen) if self.ai_seen else None,
            "light": self._ai_light,
            "away": self._look_away,
            "waiting": waits,
            "catchUp": later,
            "whenDown": self.config.ai_unavailable,
            "asked": way_of(self.config.ai_base_url, self.config.ai_model),
        }

    def write_status(self) -> None:
        try:
            write_status(self.data_dir / STATUS_FILE, self.status())
        except OSError as exc:
            log.error("Cannot write %s: %s", self.data_dir / STATUS_FILE, exc)
            self._data_trouble(exc)
            try:
                health.unsaved[self.data_dir / STATUS_FILE] = self.status()
            except Exception as again:
                log.error("Cannot tell Home how it is (%s: %s)", type(again).__name__, again)
        except Exception:  # a bug or a damaged file: the health check notices that the file gets old
            log.exception("Cannot write %s", self.data_dir / STATUS_FILE)


def _parse_iso(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        found = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return found if found.tzinfo else found.replace(tzinfo=timezone.utc)  # set-cutoff takes a plain date too


def container_tz():
    """The time zone in TZ (Unraid sets it, e.g. America/Chicago); UTC if unset or unknown."""
    import os
    from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
    name = (os.environ.get("TZ") or "").strip()
    if not name:
        return timezone.utc
    try:
        return ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError, OSError):
        log.warning("Unknown time zone TZ=%r; the daily summary uses UTC", name)
        return timezone.utc
