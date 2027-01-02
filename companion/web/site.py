"""What the pages need from the rest of Companion: the settings, Mealie, sign-in and setup."""

from __future__ import annotations

import hashlib
import secrets
import threading
import time
from contextlib import contextmanager
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Callable, Iterable, Iterator, Mapping

from .. import TESTED_MEALIE_VERSIONS, tag_sorting, tagging, tagsettings
from .. import access_keys, actor, ai_pause, background, backup, food_words, mealie_backup, merge, people, release, server, settings as files
from ..loop import container_tz
from ..ai import AiBadReply, AiClient, AiPaused, AiUnavailable, paused_words
from ..ai_helper import AiHelper
from ..config import Config, ConfigError, SettingsChanged, check_notify_url, finish_setup, load_saved, save_changes
from ..health import BACKUP_RIGHTS, read_status
from ..history import ACCESS_KEYS, ADMIN, BACKGROUND, PEOPLE_CHANGED, TAG_LIST_CHANGED, note_change
from ..httpclient import AUTH, FORBIDDEN, HttpError, NETWORK, NOT_FOUND, REDIRECT, TIMEOUT
from ..log import add_secrets, get_logger
from ..mealie import MealieClient, renew_sign_in, sign_in
from ..my_notify import (SIGNIN, Changed, Courier, MySettings, Note, check_address, new_topic, tidy_address, topic_of)
from ..notify import notify_policy
from ..options import BY_KEY, FOOD_STYLES, check, default
from ..people import People, PeopleDamaged, PeopleError
from ..state import STATUS_FILE, State
from ..store import Busy, SnapshotStore, read_json, utc_now, write_json
from ..tag_cleanup import plan_recipe, tidied_copy
from ..tagsettings import TagSettings, TagSettingsError
from ..waiting import list_waiting
from . import author_page, blanks_page, easy_page, food_list_page, food_names_page, history_page, import_page, links_page, merge_page, missing_page, older_page, photo_page, preview_page, real_steps, recipe_page, repair_page, same_page, tags_page, waiting_page
from .guard import CHECK_EVERY, RETRY_AFTER, FormTokens, Session, Sessions, TryLimit, new_setup_code
from .jobs import Job, JobFailed, Jobs
from .pictures import Pictures
from .remember import Remembered, SignIn, id_of, key_of

log = get_logger("web")

WEB_FILE = "web.json"  # what the page remembers about the Mealie connection; no secrets
TOKEN_NAME = "Mealie Companion"
TIMEOUT_S = 10  # a page should not hang longer on Mealie
SETUP_MINUTES = 60
SETUP_TRIES, SETUP_WAIT = 5, 15 * 60
TRY_RECIPES = 10  # "Try it": how many of the newest recipes
STILL_BUSY = "Companion is still busy with something else that was started on these pages. Try again when it is done."
STILL_WAITS = "This waits for the AI already, and goes on by itself after the pause."
LONGEST_WAIT = 12 * 3600  # seconds one job waits for the AI, all its pauses together
LOOK_AGAIN = 2  # seconds between two looks whether a job that waits can go on
TESTS, TESTS_WAIT = 5, 10 * 60  # test messages one person may send in that many seconds
ALERT_EVERY = 3600  # at most one message an hour about wrong passwords


class Refused(Exception):
    """Something for the person to read, with the HTTP status of the page."""

    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status


def _in_words(seconds: float) -> str:
    minutes = max(1, int(-(-seconds // 60)))
    if minutes < 90:
        return f"{minutes} minute{'s' if minutes != 1 else ''}"
    return f"{-(-minutes // 60)} hours"


class _JobStopped(Exception):
    """Someone pressed Stop."""


class _UntilStopped:
    """The AI for a job that saves nothing until it is done: no more questions after Stop."""

    def __init__(self, ai: AiClient | None, job: Job):
        self._ai, self._job = ai, job

    def check(self) -> None:
        if self._job.about["stop"]:
            raise _JobStopped()

    def ask(self, *args, **kwargs):
        self.check()
        return self._ai.ask(*args, **kwargs)


class Site:
    def __init__(self, data_dir: Path, *, start: Mapping[str, str] | None = None, tz=None, now=utc_now,
                 clock=time.monotonic):
        self.data_dir = Path(data_dir)
        self.tz, self.now, self.clock = tz, now, clock
        self.sessions = Sessions(clock)
        self.remembered = Remembered(self.data_dir, now)
        self._remember_lock = threading.Lock()
        self._ask_again = 0.0  # Mealie was away when a remembered person came back: not before this
        self.people = People(self.data_dir)
        self.messages = Courier(self.data_dir, now=now, tz=tz)  # everyone's own messages
        self._tests: dict[str, list[float]] = {}  # person -> when they sent a test
        self.forms = FormTokens()
        self.asked = FormTokens()  # for one question "Do this one for real?", as someone saw it
        self.keys = access_keys.AccessKeys(self.data_dir, now=now)
        self.key_limit, self.key_told = TryLimit(clock), TryLimit(clock)  # wrong keys; what the log said about them
        self.key_pace = access_keys.Pace(clock=clock)
        self.check_now = threading.Event()  # the recipe loop does not wait for its next check when this is set
        self.ai_helper = AiHelper(now, clock)  # the owner's program that starts the AI; the recipe loop does the telling
        self.progress = background.Progress()  # what the recipe loop is busy with
        self.limit = TryLimit(clock)
        self.jobs = Jobs()
        self.backup_jobs = Jobs()  # its own: a backup must not wait for the AI, nor the other way round
        self.pictures = Pictures(clock)
        self.updates = release.Updates(self.data_dir, now=now)
        self.outdated: set[tuple[str, str]] = set()  # (item, mark): the recipe changed since
        self.make_ai = lambda config: AiClient.from_config(config, now)  # tests put a fake here
        self.code_limit = TryLimit(clock)
        self.setup_code = new_setup_code()
        self.connected = threading.Event()  # set when setup has saved the connection
        self._start = dict(start or {})  # values from Docker, kept until setup saves them
        self._setups: dict[str, dict[str, Any]] = {}  # browser -> {"until", "url", "version"}
        self.key_jobs: Any = None  # what access keys run, set by the API
        self._moves: dict[str, dict[str, Any]] = {}  # session -> a connection that waits for "same or another?"
        self._lock = threading.Lock()
        self._save_lock = threading.Lock()
        self._config: Config | None = None
        self._version: Any = None
        self._next_alert = self._next_people_alert = 0.0

    # --- a newer version --------------------------------------------------------------------

    def look_for_update(self, *, by_hand: bool = False) -> bool:
        """True if GitHub was asked. Never before the setup is done, and never with UPDATE_CHECK off."""
        config = self.config()
        return bool(config and config.update_check) and self.updates.look(by_hand=by_hand)

    def update_found(self, config: Config) -> release.Found:
        return self.updates.found() if config.update_check else release.Found()

    # --- settings -------------------------------------------------------------------------

    def config(self) -> Config | None:
        """The saved settings; None before setup. A file with a mistake: the last good ones."""
        seen = files.version(self.data_dir)
        if seen == self._version or seen[0] is None:
            return self._config
        try:
            config = load_saved(self.data_dir)
        except (ConfigError, Busy, OSError):
            return self._config
        add_secrets(config.secrets())
        self._config, self._version = config, seen
        return config

    def mark(self) -> str:
        """Stands for the saved settings a form was made from, to notice a change in between."""
        return self._mark(self._version)

    @staticmethod
    def _mark(version: Any) -> str:
        return hashlib.sha256(repr(version).encode()).hexdigest()[:32]

    def save_settings(self, changes: Mapping[str, str], seen: str) -> None:
        """Save what was changed on a settings page. Raises ConfigError (every problem),
        SettingsChanged (someone else was first) or Refused."""
        add_secrets([v for k, v in changes.items() if k in BY_KEY and BY_KEY[k].secret and v])

        def save() -> Config:
            now = files.version(self.data_dir)
            if self._mark(now) != seen:
                load_saved(self.data_dir)  # a mistake in the file: say that instead
                raise SettingsChanged("The settings were changed somewhere else in the meantime.")
            return save_changes(self.data_dir, changes, expected=now)

        with self._save_lock:
            self._saved(save, explain=False)
        log.info("Settings saved on the web page%s: %s", self._by(), ", ".join(changes))

    # --- tags.yml -----------------------------------------------------------------------------

    def tags(self) -> tuple[TagSettings, str]:
        """(tags.yml, what stands for this version of it). Never makes the file. Raises Refused."""
        mark = self._tags_mark()
        try:
            return tagsettings.load(self.data_dir, create=False), mark
        except TagSettingsError as exc:
            raise Refused("There is a mistake in tags.yml, so this page can't show it. Fix it in a text editor: "
                          + "; ".join(exc.problems), 500) from None

    def _tags_mark(self) -> str:
        try:
            return hashlib.sha256((self.data_dir / tagsettings.TAGS_FILE).read_bytes()).hexdigest()[:32]
        except OSError:
            return "none"

    def save_tags(self, change: Callable[[TagSettings], TagSettings], seen: str) -> None:
        """Change tags.yml. Raises SettingsChanged (someone else was first), TagSettingsError (every
        problem), Refused, and what ``change`` raises."""
        path = self.data_dir / tagsettings.TAGS_FILE
        try:
            with self._save_lock, tagsettings.locked(self.data_dir):
                if self._tags_mark() != seen:
                    raise SettingsChanged("The tags were changed somewhere else in the meantime.")
                before = tagsettings.load(self.data_dir, create=False)
                after = tagsettings.parse(change(before).to_data(), path)
                if after != before:
                    tagsettings.save(self.data_dir, after)
                    log.info("Tags saved on the web page%s", self._by())
                    note_change(self.data_dir, TAG_LIST_CHANGED, tagsettings.describe_changes(before, after),
                                need=people.TAGS)
        except Busy:
            raise Refused("Companion is busy. Try again in a minute.", 503) from None
        except OSError as exc:
            log.error("Cannot save the tags: %s", exc)
            raise Refused("Companion can't write to its data folder. The log says why.", 500) from None

    @contextmanager
    def in_words(self) -> Iterator[None]:
        """Around work in the background: what can go wrong, as a JobFailed for the person."""
        try:
            yield
        except AiPaused:  # nothing went wrong: see through_pauses
            raise
        except AiUnavailable as exc:
            if exc.asked and not exc.answered:
                self.ai_helper.want(gone=True)
            raise JobFailed(exc.for_people) from None
        except AiBadReply as exc:
            raise JobFailed(f"The AI gave an answer Companion can't use ({exc}). Nothing was changed. "
                            "Try again.") from None
        except HttpError as exc:
            raise JobFailed(self._mealie_trouble(exc)) from None
        except TagSettingsError as exc:
            raise JobFailed("Nothing was saved: " + "; ".join(exc.problems)) from None
        except Busy:
            raise JobFailed("Companion was busy, so nothing was saved. Try again in a minute.") from None
        except waiting_page.CantDo as exc:
            raise JobFailed(str(exc)) from None

    def through_pauses(self, job: Any, config: Config, work: Callable[[Config], Any], wanted: Callable[[Config], bool], my_turn: Callable[[], bool]) -> Any:
        """Do ``work``. When a program pauses the AI (before it, or in the middle), wait until that is over and do it again, with the settings as they
        are then: ``work`` skips what is done, and reads everything else anew. ``wanted`` raises when the job must not go on; it is asked all the time.
        True from it: don't wait any more, ``work`` only has to say what was done.
        ``my_turn``: may it run now, beside the others? ``job`` is a Job or a KeyJob; only its ``waits`` is used."""
        mealie, waited = server.fresh_mark(self.data_dir), 0.0
        while True:
            if not job.waits:
                try:
                    with self.in_words():
                        return work(config)
                except AiPaused as exc:
                    job.waits = exc.why
                    log.info("A job waits until the AI is not paused any more")
            since = self.clock()
            while True:
                threading.Event().wait(LOOK_AGAIN)  # holds nothing, and a service that stops does not wait for this thread
                config = self.config() or config
                if wanted(config):
                    job.waits = ""
                    break
                if server.fresh_mark(self.data_dir) != mealie:
                    raise JobFailed("Companion was connected to another Mealie in the meantime, so this was stopped.")
                if not config.ai_on:
                    raise JobFailed("The AI was switched off in the meantime, so this was stopped.")
                if waited + self.clock() - since >= LONGEST_WAIT:
                    raise JobFailed(f"The AI was paused for {LONGEST_WAIT // 3600} hours, so this does not wait any longer. What was done until then stays. "
                                    "Start it again when the AI is back.")
                if pause := ai_pause.current(self.data_dir, self.now()):
                    job.waits = paused_words(pause)
                elif my_turn():
                    break
                else:
                    job.waits = "The AI is back, and Companion finishes something else first"
            waited += self.clock() - since
            self.ai_helper.want()
            log.info("The pause of the AI is over: a job goes on")

    def ai_pause_words(self) -> str:
        """Why the AI is paused now, "" when it is not."""
        pause = ai_pause.current(self.data_dir, self.now())
        return paused_words(pause) if pause else ""

    def _still_may(self, who: actor.Actor, need: str) -> bool:
        """For a job that waits: may the person who started it still do that? By the People page, and by what Mealie said last about admins."""
        if who.by != actor.WEB:
            return True
        try:
            person = self.people.load()["people"].get(who.user_id)
        except (PeopleDamaged, OSError):
            return False
        return person is not None and need in self.people.access(who.user_id, person.get("admin") is True)

    def _ask_ai(self, kind: str, config: Config, need: str, work: Callable[[Job, Config, AiClient, MealieClient], Any],
                on: Callable[[Config], bool] = lambda config: True, gone: Callable[[], str] = str, **about: Any) -> None:
        """Ask the AI in the background; the page shows how far it is. During a pause of the AI it waits, and after that ``work`` starts again: it keeps
        in ``job.kept`` what is not to be done twice. ``need``: the permission for this. ``on``: is it still switched on in the settings?
        ``gone``: why there is nothing to ask about any more, "" while there is."""
        if not config.ai_on:
            raise Refused("This needs the AI. Set it up under Settings, AI.", 409)
        who, parts = actor.current(), "stop" in about  # parts: after Stop it says itself what was done until then

        def run(job: Job) -> Any:
            def wanted(now: Config) -> bool:
                if job.about.get("stop") and not parts:
                    raise JobFailed("Stopped, as you asked. Nothing was changed.")
                if not self._still_may(who, need):
                    raise JobFailed("The person who started this may not do it any more, so it was stopped.")
                if not on(now):
                    raise JobFailed("This was switched off in the settings in the meantime, so it was stopped.")
                if why := gone():
                    raise JobFailed(why)
                return bool(job.about.get("stop"))

            def once(config: Config) -> Any:
                if why := gone():
                    raise JobFailed(why)
                return work(job, config, self.make_ai(config), MealieClient(config.mealie_url, config.token, leave_alone=config.leave_alone_tags))

            return self.through_pauses(job, config, once, wanted, lambda: self.jobs.go_on(job))

        self.ai_helper.want()
        if not self.jobs.start(kind, run, waits=self.ai_pause_words(), **about):
            same = self.jobs.of(kind, about.get("id"))
            raise Refused(STILL_WAITS if same and same.waits else STILL_BUSY, 409)

    def sort_tags(self, config: Config) -> None:
        """Let the AI sort the tags and categories in Mealie again, as a proposal in tags.yml. With no AI set up: only by the rules.
        An AI that is away is no reason for that: then it waits, or says so."""
        self.tags()  # a mistake in the file is said at once

        def work(job: Job, config: Config, ai: AiClient | None, client: MealieClient) -> dict:
            settings = tagsettings.load(self.data_dir, create=False)
            if why := server.confirm(self.data_dir, client):
                raise JobFailed(why)
            tags, categories, recipes = client.list_tags(), client.list_categories(), list(client.iter_recipes())
            own = config.own_tags
            try:
                asking = _UntilStopped(ai, job) if ai else None
                by_category = tag_sorting.sort_categories(asking, categories, recipes, settings)
                by_tag = tag_sorting.sort_tags(asking, tags, recipes, settings, own_tags=own)
                _UntilStopped(ai, job).check()
            except _JobStopped:
                return {"wrote": False, "stopped": True}
            try:
                wrote = tag_sorting.save_proposal(self.data_dir, settings, by_category, by_tag, by="web")
            except tag_sorting.AlreadyReviewed:
                raise JobFailed("Not saved: someone marked the sorting as right in the meantime.") from None
            return {"wrote": wrote, "stopped": False}

        if config.ai_on:
            return self._ask_ai("sort", config, people.TAGS, work, stop=False)

        def run(job: Job) -> dict:
            with self.in_words():
                return work(job, config, None, MealieClient(config.mealie_url, config.token, leave_alone=config.leave_alone_tags))

        if not self.jobs.start("sort", run, stop=False):
            raise Refused(STILL_BUSY, 409)

    def try_tag(self, config: Config, tag: Mapping[str, str], new: bool) -> None:
        """Which of the newest recipes would get this own tag? Asks exactly as for a new recipe.
        Saves nothing and changes nothing in Mealie."""
        own = config.own_tags
        if tag["mode"] == tags_page.HAND:
            raise Refused("There is nothing to try: the AI never uses a tag that is only by hand.")
        settings = tags_page.with_own(self.tags()[0], tag, new=new, reserved=own)
        key = tagsettings.name_key(tag["name"])
        tidy = config.tag_cleanup != "off" and settings.cleanup_allowed

        def has(names) -> bool:
            return any(tagsettings.name_key(n) == key for n in names)

        def work(job: Job, config: Config, ai: AiClient, client: MealieClient) -> list[dict]:
            if why := server.confirm(self.data_dir, client):
                raise JobFailed(why)
            kept = job.kept.setdefault("rows", {})  # recipe -> its row
            wanted = [r for r in list(client.iter_recipes())[-TRY_RECIPES:][::-1] if r["id"] not in kept][:TRY_RECIPES - len(kept)]
            job.total = len(kept) + len(wanted)
            for r in wanted:
                if job.about["stop"]:
                    break
                recipe = client.get_recipe(r["id"])
                row = {"name": recipe["name"], "slug": recipe["slug"], "would": False, "word": "No", "why": ""}
                if has(t.get("name") or "" for t in recipe.get("tags") or []):
                    row["word"] = "Has it already"
                else:
                    if tidy:
                        recipe = tidied_copy(recipe, plan_recipe(recipe, settings, own_tags=own))
                    try:
                        picks, _ = tagging.make_picks(ai, recipe, settings, own_tags=own)
                    except AiBadReply:
                        row["word"] = "No usable answer"
                    else:
                        row["would"] = has(picks.tags + picks.ask)
                        row["word"] = "Yes" if row["would"] else "No"
                        row["why"] = next((d.split(": ", 1)[1] for d in picks.dropped if has([d.split(": ", 1)[0]])), "")
                kept[r["id"]] = row
                job.done += 1
            return list(kept.values())

        self._ask_ai("try", config, people.TAGS, work, tag=dict(tag), new=new, stop=False)

    # --- what waits for an OK -----------------------------------------------------------------

    def decide(self, config: Config, do: str, item_id: str, seen: str, chosen: list[str] | None, *, card: str = "") -> dict:
        """Approve or reject one item, or leave its recipe as it is (and take that back). Returns what to tell the person; never raises for trouble.
        ``card``: also in a dry run, someone said yes to this question (``real_steps``)."""
        left: list[str] = []  # a new tag that stays although it went wrong
        try:
            if do == "reject":
                note = waiting_page.reject(config, item_id, seen)
            elif do == "ask":
                note = waiting_page.ask_again(config, item_id)
            else:
                client = MealieClient(config.mealie_url, config.token, leave_alone=config.leave_alone_tags)
                note = (waiting_page.leave_as_is(config, client, item_id, seen) if do == "as-is" else
                        real_steps.approve(config, client, item_id, seen, chosen, card, left) if card else
                        waiting_page.approve(config, client, item_id, seen, chosen))
        except waiting_page.CantDo as exc:
            if exc.outdated:
                self.outdated.add((item_id, seen))
            return {"text": str(exc), "lines": left, "bad": True}
        except HttpError as exc:
            return {"text": self._mealie_trouble(exc), "lines": left, "bad": True}
        log.info("On the web page%s%s: %s", self._by(), ", during the dry run" if card else "", note["text"])
        return note

    def answer_word(self, config: Config, do: str, item_id: str, seen: str, name: str, alias: bool) -> dict:
        """What a person said about a food that was not found. Returns what to tell the person."""
        client = MealieClient(config.mealie_url, config.token, leave_alone=config.leave_alone_tags)
        try:
            note = waiting_page.answer_word(config, client, item_id, seen, do, name, alias)
        except waiting_page.CantDo as exc:
            return {"text": str(exc), "lines": [], "bad": True}
        except HttpError as exc:
            return {"text": self._mealie_trouble(exc), "lines": [], "bad": True}
        log.info("On the web page%s: %s", self._by(), note["text"])
        return note

    def answer_word_in_many(self, config: Config, do: str, item_id: str, seen: str, name: str, alias: bool, many: int) -> None:
        """The same in the background, for many recipes."""
        client = MealieClient(config.mealie_url, config.token, leave_alone=config.leave_alone_tags)

        def work(job: Job) -> dict:
            job.total = many

            def step() -> None:
                job.done += 1

            def stopped() -> str:
                return "Stopped, as you asked." if job.about["stop"] else blanks_page.why_not((now := self.config()) and now.part("ingredients"))

            with self.in_words():
                note = waiting_page.answer_word(config, client, item_id, seen, do, name, alias, step, stopped)
            log.info("On the web page%s: %s", self._by(), note["text"])
            return note

        if not self.jobs.start("all", work, what=waiting_page.FOOD_WORD, stop=False, told=set()):
            raise Refused(STILL_BUSY, 409)

    def suggest_again(self, config: Config, item_id: str) -> None:
        """Ask the AI again about this recipe, in the background."""
        saved = waiting_page.saved_item(self.data_dir, item_id)
        if saved is None or item_id.partition(":")[0] not in (waiting_page.STEPS, waiting_page.NAMES, waiting_page.EASY, waiting_page.EASY_SYNC,
                                                            waiting_page.TAGS):
            raise Refused("That one is not waiting any more.", 409)

        def gone() -> str:  # someone can decide while this waits for the AI
            now = waiting_page.saved_item(self.data_dir, item_id)
            return "" if now and now.get("createdAt") == saved.get("createdAt") else "It was decided or replaced in the meantime, so the AI was not asked again."

        self._ask_ai("again", config, people.APPROVE, lambda job, config, ai, client: waiting_page.suggest_again(config, ai, client, item_id),
                     gone=gone, id=item_id, name=saved.get("name") or saved.get("slug") or "?")

    # --- Easy to follow -----------------------------------------------------------------------

    def make_easy(self, config: Config, recipe_id: str, name: str) -> None:
        self._ask_ai(easy_page.JOB, config, people.APPROVE, lambda job, config, ai, client: easy_page.one(config, ai, client, recipe_id),
                     on=lambda config: config.easy, what="one", name=name or "the recipe")

    def ask_about(self, config: Config, kind: str, recipe_id: str) -> None:
        """From the page of one recipe."""
        if kind not in recipe_page.kinds(config):
            raise Refused("Companion can't ask for that. Was it switched off in the settings?")
        self._ask_ai(recipe_page.JOB, config, people.APPROVE, lambda job, config, ai, client: recipe_page.ask(config, ai, client, kind, recipe_id),
                     on=lambda config: kind in recipe_page.kinds(config),
                     id=recipe_id, name=recipe_page.KINDS[kind][0])

    def archive(self, config: Config, recipe_id: str, inside: bool, seen: str) -> dict:
        """Into the archive, or out of it when it is ``inside``."""
        client = MealieClient(config.mealie_url, config.token, leave_alone=config.leave_alone_tags)
        try:
            note = recipe_page.move(config, client, recipe_id, inside, seen)
        except waiting_page.CantDo as exc:
            return {"text": str(exc), "lines": [], "bad": True}
        except HttpError as exc:
            return {"text": self._mealie_trouble(exc), "lines": [], "bad": True}
        log.info("On the web page%s: %s", self._by(), note["text"])
        if not inside and not config.dry_run and not self.jobs.busy():  # a look that is on its way writes its own list
            try:
                missing_page.drop(config, recipe_id)
                same_page.drop(config, recipe_id)
                repair_page.drop(config, recipe_id)
            except OSError as exc:  # the next look leaves it out too
                log.warning("Could not take an archived recipe off a list: %s", exc)
        return note

    def easy_older(self, config: Config) -> None:
        self._ask_ai(easy_page.JOB, config, people.APPROVE, lambda job, config, ai, client: easy_page.batch(config, ai, client, job),
                     on=lambda config: config.easy, what="older", stop=False)

    def stop_easy(self) -> None:
        job = self.jobs.of(easy_page.JOB)
        if job and job.running:
            job.about["stop"] = True

    # --- what Companion does by itself: Stop and Continue on Home --------------------------------

    def stop_background(self) -> dict:
        name = actor.current().name
        try:
            now, new = background.stop(self.data_dir, name, self.now())
        except (Busy, OSError) as exc:
            log.error("Cannot save that Companion is stopped: %s", exc)
            return {"text": "Companion was not stopped: it can't write to its data folder. The log says why.", "lines": [], "bad": True}
        if not new:
            return {"text": f"It was stopped already{f', by {now.by}' if now.by else ''}.", "lines": [], "bad": False}
        busy = self.progress.now()
        self._note_background("Stopped")
        return {"text": "Stopping. The recipe it is busy with is finished first." if busy else
                        "Stopped. Companion was not busy with a recipe, and starts none by itself.", "lines": [], "bad": False}

    def continue_background(self) -> dict:
        try:
            new = background.go_on(self.data_dir)
        except (Busy, OSError) as exc:
            log.error("Cannot save that Companion goes on: %s", exc)
            return {"text": "Companion is still stopped: it can't write to its data folder. The log says why.", "lines": [], "bad": True}
        if not new:
            return {"text": "It was not stopped any more.", "lines": [], "bad": False}
        self._note_background("Going on")
        self.check_now.set()
        return {"text": "Companion goes on. The next check starts in a moment.", "lines": [], "bad": False}

    def _note_background(self, what: str) -> None:
        log.info("On the web page%s: %s", self._by(), what)
        note_change(self.data_dir, BACKGROUND, [what], need=people.SEE)

    # --- older recipes ------------------------------------------------------------------------

    def _older(self, config: Config, work: Callable[[Job, MealieClient, Callable[[], bool]], Any], what: str) -> None:
        config = config.part("ingredients")
        client = MealieClient(config.mealie_url, config.token, leave_alone=config.leave_alone_tags)
        mark = older_page.settings_mark(config)

        def same() -> bool:
            return older_page.settings_mark(self.config()) == mark

        def run(job: Job) -> Any:
            with self.in_words():
                return work(job, client, same)

        if not self.jobs.start(older_page.JOB, run, what=what, stop=False):
            raise Refused(STILL_BUSY, 409)

    def look_at_older(self, config: Config) -> None:
        """The next 10: on the Dry run list, or for the question."""
        self._older(config, lambda job, client, same: older_page.look(config.part("ingredients"), client, job, same, self.now), "look")

    def do_older(self, config: Config, seen: str) -> None:
        """Yes to the question: really change those 10."""
        ask = older_page.question(self.jobs.of(older_page.JOB), config)
        if "ingredients" in config.dry_parts or not ask or ask["seen"] != seen:
            raise Refused("Nothing was changed: this is not the question you saw any more. Please look again.", 409)
        self._older(config, lambda job, client, same: older_page.change(config.part("ingredients"), client, job, ask["items"], same, self._mealie_trouble, self.now), "change")
        log.info("On the web page%s: do %d older recipes", self._by(), len(ask["items"]))

    def stop_older(self) -> None:
        job = self.jobs.of(older_page.JOB)
        if job and job.running:
            job.about["stop"] = True

    # --- what is missing ----------------------------------------------------------------------

    def look_for_missing(self, config: Config) -> None:
        client = MealieClient(config.mealie_url, config.token, leave_alone=config.leave_alone_tags)

        def run(job: Job) -> Any:
            with self.in_words():
                return missing_page.look(config, client, job, self.now)

        if not self.jobs.start(missing_page.JOB, run, stop=False):
            raise Refused(STILL_BUSY, 409)

    def fill_missing(self, config: Config, recipe_id: str, field: str, value: str, seen: str = "", *, real: bool = False) -> dict:
        if self.jobs.busy():  # a look that is on its way would write its own list over this
            return {"text": STILL_BUSY, "lines": [], "bad": True}
        try:
            note = missing_page.fill(config, MealieClient(config.mealie_url, config.token, leave_alone=config.leave_alone_tags), recipe_id, field, value, seen, real=real)
        except waiting_page.CantDo as exc:
            return {"text": str(exc), "lines": [], "bad": True}
        except HttpError as exc:
            return {"text": self._mealie_trouble(exc), "lines": [], "bad": True}
        log.info("On the web page%s%s: %s", self._by(), ", during the dry run" if config.dry_run else "", note["text"])
        return note

    # --- who wrote a recipe ---------------------------------------------------------------------

    def look_up_author(self, config: Config, recipe_id: str) -> None:
        client = MealieClient(config.mealie_url, config.token, leave_alone=config.leave_alone_tags)

        def run(job: Job) -> Any:
            with self.in_words():
                return author_page.look(config, client, recipe_id, self.now)

        if not self.jobs.start(author_page.JOB, run, id=recipe_id):
            raise Refused(STILL_BUSY, 409)

    def keep_author(self, config: Config, recipe_id: str, seen: str, on: list[str] | None = None, *, real: bool = False) -> dict:
        """``on``: not the author, but these other things the page says. ``real``: also in a dry run, someone said yes to the question."""
        client = MealieClient(config.mealie_url, config.token, leave_alone=config.leave_alone_tags)
        left: list[str] = []  # new tags that stay although it went wrong
        try:
            note = author_page.keep(config, client, recipe_id, seen, real=real) if on is None else author_page.add(config, client, recipe_id, seen, on, self.now, real=real, left=left)
        except waiting_page.CantDo as exc:
            return {"text": str(exc), "lines": left, "bad": True}
        except HttpError as exc:
            return {"text": self._mealie_trouble(exc), "lines": left, "bad": True}
        log.info("On the web page%s%s: %s", self._by(), ", during the dry run" if config.dry_run else "", note["text"])
        return note

    # --- a missing photo --------------------------------------------------------------------------

    def look_up_photo(self, config: Config, recipe_id: str) -> None:
        client = MealieClient(config.mealie_url, config.token, leave_alone=config.leave_alone_tags)

        def run(job: Job) -> Any:
            with self.in_words():
                return photo_page.look(config, client, recipe_id, self.now)

        if not self.jobs.start(photo_page.JOB, run, id=recipe_id):
            raise Refused(STILL_BUSY, 409)

    def add_photo(self, config: Config, recipe_id: str, seen: str, *, real: bool = False) -> dict:
        if self.jobs.busy():  # a look at what is missing would write its own list over this
            return {"text": STILL_BUSY, "lines": [], "bad": True}
        try:
            note = photo_page.add(config, MealieClient(config.mealie_url, config.token, leave_alone=config.leave_alone_tags), self.pictures, recipe_id, seen, real=real)
        except waiting_page.CantDo as exc:
            return {"text": str(exc), "lines": [], "bad": True}
        except HttpError as exc:
            return {"text": self._mealie_trouble(exc), "lines": [], "bad": True}
        log.info("On the web page%s%s: %s", self._by(), ", during the dry run" if config.dry_run else "", note["text"])
        return note

    def stop_missing(self) -> None:
        job = self.jobs.of(missing_page.JOB)
        if job and job.running:
            job.about["stop"] = True

    # --- foods that may be the same -----------------------------------------------------------------

    def _merge_job(self, config: Config, what: str, work: Callable[[Job, MealieClient], Any]) -> None:
        client = MealieClient(config.mealie_url, config.token, leave_alone=config.leave_alone_tags)

        def run(job: Job) -> Any:
            with self.in_words():
                try:
                    return work(job, client)
                except merge.MergeRefused as exc:
                    raise JobFailed(str(exc)) from None

        if not self.jobs.start(merge_page.JOB, run, what=what, stop=False):
            raise Refused(STILL_BUSY, 409)

    def look_for_same(self, config: Config) -> None:
        self._merge_job(config, merge_page.LOOK, lambda job, client: merge.look(config, client, job, self.now))

    def merge_same(self, config: Config, kind: str, from_id: str, to_id: str, seen: str) -> None:
        """Yes to the question about this pair. It can't be undone."""
        def stop() -> str:  # asked again right before it: someone may have switched the dry run on
            return merge.dry_or_stopped(self.config()) or server.question(self.data_dir)

        if why := stop():
            raise Refused(why, 409)
        self._merge_job(config, merge_page.MERGE, lambda job, client: merge.merge(config, client, job, kind, from_id, to_id, seen, self.now, stop))
        log.info("On the web page%s: merge a %s", self._by(), kind)

    def settle_merge(self, config: Config) -> None:
        self._merge_job(config, merge_page.MERGE, lambda job, client: merge.settle(config, client, self.now))

    # --- empty details of foods and units -----------------------------------------------------------

    def _blanks_job(self, config: Config, what: str, work: Callable[[Job, MealieClient, Callable[[], str]], Any]) -> None:
        def blocked() -> str:  # asked again before each one: someone may have switched the dry run on
            return blanks_page.why_not(self.config())

        if why := blocked():
            raise Refused(f"Nothing was changed. {why}", 409)
        client = MealieClient(config.mealie_url, config.token, leave_alone=config.leave_alone_tags)

        def run(job: Job) -> Any:
            with self.in_words():
                return work(job, client, blocked)

        if not self.jobs.start(blanks_page.JOB, run, what=what, stop=False):
            raise Refused(STILL_BUSY, 409)
        log.info("On the web page%s: %s empty details of foods and units", self._by(), "fill in" if what == blanks_page.FILL else "take back filled in")

    def fill_blanks(self, config: Config, rows: list[dict]) -> None:
        self._blanks_job(config, blanks_page.FILL, lambda job, client, blocked: blanks_page.fill(config, client, job, rows, self.now, blocked))

    def undo_blanks(self, config: Config, number: int, only: str) -> None:
        self._blanks_job(config, blanks_page.UNDO, lambda job, client, blocked: blanks_page.undo(config, client, job, number, only, blocked))

    def ask_about_blanks(self, config: Config) -> None:
        self._ask_ai(blanks_page.JOB, config, people.SETTINGS, lambda job, config, ai, client: blanks_page.ask(config, ai, client, job), what=blanks_page.ASK, stop=False)

    # --- the food list ------------------------------------------------------------------------------

    def add_food_group(self, config: Config, group: str, seen: str) -> None:
        def blocked() -> str:  # asked again before each one
            return food_list_page.why_not(self.config())

        if why := blocked():
            raise Refused(f"Nothing was changed. {why}", 409)
        config = config.part("ingredients")
        client = MealieClient(config.mealie_url, config.token, leave_alone=config.leave_alone_tags)

        def run(job: Job) -> Any:
            with self.in_words():
                return food_list_page.add_group(config, client, job, group, seen, self.now, blocked)

        if not self.jobs.start(food_list_page.JOB, run, stop=False):
            raise Refused(STILL_BUSY, 409)
        log.info("On the web page%s: foods of the group %r into Mealie", self._by(), group)

    def ask_food_names(self, config: Config, name: str) -> None:
        self._ask_ai(food_list_page.NAMES_JOB, config, people.SETTINGS, lambda job, config, ai, client: {"name": name, "names": food_words.more_names(config, name)}, id=name)

    def used_food_names(self) -> None:
        """What the AI said was looked at and saved."""
        if job := self.jobs.of(food_list_page.NAMES_JOB):
            job.about["used"] = True

    # --- names of foods -----------------------------------------------------------------------------

    def _food_names_job(self, config: Config, what: str, work: Callable[[Job, MealieClient, Callable[[], str]], Any], also: Callable[[Config], str] = lambda now: "") -> None:
        def blocked() -> str:  # asked again before each one
            now = self.config()
            return food_names_page.why_not(now) or also(now) or (food_names_page.OTHER_STYLE if what == food_names_page.RENAME and (now.food_names, now.my_food_names) != (config.food_names, config.my_food_names) else "")

        if why := blocked():
            raise Refused(f"Nothing was changed. {why}", 409)
        food_names_page.originals(config.data_dir), food_names_page.load(config.data_dir)  # damaged: say so now
        client = MealieClient(config.mealie_url, config.token, leave_alone=config.leave_alone_tags)

        def run(job: Job) -> Any:
            with self.in_words():
                return work(job, client, blocked)

        if not self.jobs.start(food_names_page.JOB, run, what=what, stop=False):
            raise Refused(STILL_BUSY, 409)
        log.info("On the web page%s: names of foods, %s", self._by(), what)

    def rename_foods(self, config: Config, rows: list[dict]) -> None:
        self._food_names_job(config, food_names_page.RENAME, lambda job, client, blocked: food_names_page.rename(config, client, job, rows, self.now, blocked))

    def _bare_blocked(self, now: Config) -> str:
        """Going on without a backup of Mealie is what the service would do, so what stops the service stops this too."""
        if background.stopped(self.data_dir):
            return "Companion is stopped. Press Continue on Home first."
        return "" if now.rename_foods else "“Rename foods by itself” is off."

    def food_names_bare(self, config: Config, mark: str | None = None) -> dict | None:
        """The question to rename without a backup of Mealie, or with ``mark`` the yes to it. For this one time: nothing about it is saved."""
        client = MealieClient(config.mealie_url, config.token, leave_alone=config.leave_alone_tags)
        if why := food_names_page.why_not(config) or self._bare_blocked(config) or server.confirm(config.data_dir, client):
            raise Refused(f"Nothing was changed. {why}", 409)
        if mealie_backup.running(self.data_dir):
            raise Refused("Nothing was changed. A backup of Mealie is being made now. Look again when it is done.", 409)
        if mealie_backup.opened_backup_there(self.data_dir, client, self.now()):
            raise Refused("Nothing was changed. There is a good backup of Mealie now: Companion renames them by itself at its next check.", 409)
        if mark is None:
            return food_names_page.question_bare(client, config, self.now())
        rows = food_names_page.rows_bare(client, config, self.now(), mark)
        self._food_names_job(config, food_names_page.RENAME, lambda job, client, blocked: food_names_page.rename(config, client, job, rows, self.now, blocked, bare=True), self._bare_blocked)
        return None

    def undo_food_names(self, config: Config, number: int, only: str) -> None:
        self._food_names_job(config, food_names_page.UNDO, lambda job, client, blocked: food_names_page.undo(config, client, job, number, only, blocked))

    def restore_food_names(self, config: Config, mark: str) -> None:
        """All that the question showed, and RENAME_FOODS goes off first: else the service would rename them again."""
        if why := food_names_page.why_not(self.config()):
            raise Refused(f"Nothing was changed. {why}", 409)
        if self.jobs.busy():
            raise Refused(STILL_BUSY, 409)
        rows, left = food_names_page.rows_back(MealieClient(config.mealie_url, config.token, leave_alone=config.leave_alone_tags), config, mark)
        if self.config().rename_foods:
            with self._save_lock:
                self._saved(lambda: save_changes(self.data_dir, {"RENAME_FOODS": "false"}))
        self._food_names_job(config, food_names_page.RESTORE, lambda job, client, blocked: food_names_page.restore(config, client, job, rows, left, blocked))

    def rename_question(self, config: Config, changes: Mapping[str, str], saved: dict[str, dict] | None = None) -> str:
        """What saving these settings does to the foods in Mealie, by itself. ``saved``: with these original names, from a backup. "" = nothing new."""
        on, style = changes.get("RENAME_FOODS", str(config.rename_foods).lower()) == "true", changes.get("FOOD_NAMES", config.food_names)
        asked = {"RENAME_FOODS", "FOOD_NAMES", "MY_FOOD_NAMES"} & set(changes)
        if not on or not asked and saved is None or style not in FOOD_STYLES or style == "as_written":
            return ""
        try:
            own = check(BY_KEY["MY_FOOD_NAMES"], changes.get("MY_FOOD_NAMES", config.my_food_names))
        except ValueError:
            return ""  # saving says what is wrong with it
        try:
            count, of, twins = food_names_page.how_many(config, MealieClient(config.mealie_url, config.token, timeout=10, retries=0), style, own, saved)
        except (HttpError, OSError) as exc:
            log.warning("Could not count the foods to rename: %s", exc)
            return "Companion can't say now how many foods in Mealie get another name: Mealie or the saved names can't be read. It can be many."
        if not (asked or count):
            return ""
        return (f"{count} of the {of} foods in Mealie {'gets' if count == 1 else 'get'} another name at the next check, and later ones too." if count else "All foods in Mealie are written like that already. Later ones are renamed too.") + (
            f" {twins} more {'has' if twins == 1 else 'have'} a twin and {'stays as it is' if twins == 1 else 'stay as they are'}." if twins else "")

    # --- recipes from files -------------------------------------------------------------------------

    def may_send_files(self, sid: str) -> bool:
        """Before a big upload is read. Never asks Mealie, because the web server waits for this: the page itself looks again."""
        try:
            config, person = self.config(), self.sessions.get(sid)
            return bool(config and person and person.mealie_url == config.mealie_url and import_page.NEED in self.access(person))
        except Exception as exc:  # a damaged file: then the page says so, and there is no room for files
            log.warning("Can't tell whether someone may send files (%s)", type(exc).__name__)
            return False

    def may_send_backup(self, sid: str) -> bool:
        """The same, for a file on the page Backup."""
        try:
            config, person = self.config(), self.sessions.get(sid)
            return bool(config and person and person.mealie_url == config.mealie_url and person.admin)
        except Exception as exc:
            log.warning("Can't tell whether someone may send a backup (%s)", type(exc).__name__)
            return False

    def import_files(self, config: Config, person: Session, seen: str) -> None:
        """Yes to the list: Mealie makes the recipes, one at a time."""
        who = person.user_id

        def blocked() -> str:  # asked again before each one: someone may have switched the dry run on, or taken the permission away
            now = self.config()
            if import_page.NEED not in self.access(person):
                return "Your permission to import files was taken away."
            return blanks_page.why_not(now) or (import_page.OTHER_MEALIE if (now.mealie_url, now.token) != (config.mealie_url, config.token) else "")

        if why := blocked():
            raise Refused(f"Nothing was sent. {why}", 409)
        ids = import_page.ready(self.data_dir, who, seen)
        client = MealieClient(config.mealie_url, config.token, leave_alone=config.leave_alone_tags)

        def run(job: Job) -> Any:
            with self.in_words():
                return import_page.send(config, client, job, ids, self.now, blocked)

        if not self.jobs.start(import_page.JOB, run, who=who, stop=False):
            raise Refused(STILL_BUSY, 409)
        log.info("On the web page%s: make %d recipes from files", self._by(), len(ids))

    def importing(self, who: str = "") -> bool:
        """Are files being sent now (of this person)?"""
        job = self.jobs.of(import_page.JOB)
        return bool(job and job.running and who in ("", job.about["who"]))

    def clean_files(self) -> None:
        import_page.clean(self.data_dir, self.now(), busy=self.importing)

    # --- source links ------------------------------------------------------------------------------

    def look_at_links(self, config: Config) -> None:
        client = MealieClient(config.mealie_url, config.token, leave_alone=config.leave_alone_tags)

        def run(job: Job) -> Any:
            with self.in_words():
                return links_page.look(config, client, job, self.now)

        if not self.jobs.start(links_page.JOB, run, stop=False):
            raise Refused(STILL_BUSY, 409)
        log.info("On the web page%s: look for source links that are gone", self._by())

    def stop_links(self) -> None:
        job = self.jobs.of(links_page.JOB)
        if job and job.running:
            job.about["stop"] = True

    # --- recipes that are possibly the same -----------------------------------------------------

    def look_for_same_recipes(self, config: Config) -> None:
        client = MealieClient(config.mealie_url, config.token, leave_alone=config.leave_alone_tags)

        def run(job: Job) -> Any:
            with self.in_words():
                return same_page.look(config, client, job, self.now)

        if not self.jobs.start(same_page.JOB, run, stop=False):
            raise Refused(STILL_BUSY, 409)

    def stop_same_recipes(self) -> None:
        job = self.jobs.of(same_page.JOB)
        if job and job.running:
            job.about["stop"] = True

    def look_for_bad_imports(self, config: Config) -> None:
        client = MealieClient(config.mealie_url, config.token, leave_alone=config.leave_alone_tags)

        def run(job: Job) -> Any:
            with self.in_words():
                return repair_page.look(config, client, job, self.now)

        if not self.jobs.start(repair_page.JOB, run, stop=False):
            raise Refused(STILL_BUSY, 409)

    def stop_bad_imports(self) -> None:
        job = self.jobs.of(repair_page.JOB)
        if job and job.running:
            job.about["stop"] = True

    # --- approving all of a kind --------------------------------------------------------------

    def waiting_of(self, config: Config, kind: str) -> tuple[list, str, str]:
        """(the items of a kind that can be approved all at once, what stands for this list, how many are left out and why)."""
        if kind not in waiting_page.all_at_once(config):
            raise Refused("Approving all of these at once is switched off. You can change that under Settings, General.", 409)
        there = [i for i in list_waiting(self.data_dir) if i.kind == kind]
        away = waiting_page.left_alone(config, MealieClient(config.mealie_url, config.token, timeout=5, retries=0)) if any(config.leave_alone_tags) else {}
        items, left_out = waiting_page.can_approve(self.data_dir, there, self.outdated, State.load(self.data_dir).versions(), away)
        return items, waiting_page.mark_all(self.data_dir, items), left_out

    def approve_all(self, config: Config, kind: str, seen: str) -> None:
        """Approve everything of one kind, in the background."""
        items, now, _ = self.waiting_of(config, kind)
        if not items or now != seen:
            raise Refused("Nothing was changed: the list is different now from what you saw. Please look again.", 409)
        marked = [(i.id, waiting_page.mark(waiting_page.saved_item(self.data_dir, i.id) or {})) for i in items]
        client = MealieClient(config.mealie_url, config.token, leave_alone=config.leave_alone_tags)

        def work(job: Job) -> dict:
            job.total = len(marked)

            def step() -> None:
                job.done += 1

            try:
                return waiting_page.approve_all(config, client, marked, step, self._mealie_trouble, lambda: bool(job.about["stop"]), self.outdated)
            except waiting_page.CantDo as exc:
                raise JobFailed(str(exc)) from None
            except HttpError as exc:
                raise JobFailed(self._mealie_trouble(exc)) from None

        if not self.jobs.start("all", work, what=kind, stop=False, told=set()):
            raise Refused(STILL_BUSY, 409)

    def stop_job(self, kind: str, about_id: str | None = None) -> None:
        """It stops before its next item or question to the AI, and at once while it waits for the AI."""
        job = self.jobs.of(kind, about_id)
        if job and job.running:
            job.about["stop"] = True

    def do_for_real(self, config: Config, recipe_id: str, seen: str, chosen: list[str] | None = None) -> dict:
        """One recipe of the dry run list, really. Returns what to tell the person."""
        client = MealieClient(config.mealie_url, config.token, leave_alone=config.leave_alone_tags)
        try:
            note = preview_page.for_real(config, client, recipe_id, seen, chosen)
        except waiting_page.CantDo as exc:
            return {"text": str(exc), "lines": [], "bad": True}
        except HttpError as exc:
            return {"text": self._mealie_trouble(exc), "lines": [], "bad": True}
        log.info("On the web page%s, during the dry run: %s", self._by(), note["text"])
        return note

    # --- undo ---------------------------------------------------------------------------------

    def undo(self, config: Config, change_id: str, force: bool) -> dict:
        """Undo one change. Returns what to tell the person. Raises history_page.NeedsForce."""
        try:
            note = history_page.undo_change(config, MealieClient(config.mealie_url, config.token, leave_alone=config.leave_alone_tags), change_id, force=force)
        except waiting_page.CantDo as exc:
            return {"text": str(exc), "lines": [], "bad": True}
        except HttpError as exc:
            return {"text": self._mealie_trouble(exc), "lines": [], "bad": True}
        log.info("On the web page%s: %s", self._by(), note["text"])
        return note

    @staticmethod
    def _by() -> str:
        """ " by Alex", for the log."""
        name = actor.current().name
        return f" by {name}" if name else ""

    # --- who may do what ------------------------------------------------------------------------

    def access(self, person: Session) -> frozenset[str]:
        """What this person may do right now; a change on the People page counts at once."""
        return self.people.access(person.user_id, person.admin)

    def change_people(self, what: str, change: Callable[[People], Any]) -> Any:
        """Change users.json. Raises PeopleError (a mistake, or someone else was first) or Refused."""
        try:
            before = self.people.load()
            result = change(self.people)
            note_change(self.data_dir, PEOPLE_CHANGED, people.describe_changes(before, self.people.load()), need=ADMIN)
        except PeopleDamaged as exc:
            log.error("%s. Nothing was saved", exc)
            raise Refused("The file users.json is damaged, so nothing was saved. The log says more.", 500) from None
        except Busy:
            raise Refused("Companion is busy. Try again in a minute.", 503) from None
        except OSError as exc:
            log.error("Cannot save users.json: %s", exc)
            raise Refused("Companion can't write to its data folder. The log says why.", 500) from None
        log.info("People: %s%s", what, self._by())
        return result

    # --- access keys ------------------------------------------------------------------------------

    def _change_keys(self, change: Callable[[], Any]) -> Any:
        """Raises KeyProblem (a mistake, or someone else was first), KeysDamaged or Refused."""
        try:
            return change()
        except Busy:
            raise Refused("Companion is busy. Try again in a minute.", 503) from None
        except OSError as exc:
            log.error("Cannot save the access keys: %s", exc)
            raise Refused("Companion can't write to its data folder. The log says why.", 500) from None

    def _keys_changed(self, line: str) -> None:
        note_change(self.data_dir, ACCESS_KEYS, [line], need=ADMIN)
        log.info("Access keys%s: %s", self._by(), line)

    def make_key(self, name: str, can: Iterable[str], outside: bool) -> tuple[str, str]:
        """(its name, the key itself: to show once)."""
        key, text = self._change_keys(lambda: self.keys.make(name, can, outside, by=actor.current().name))
        self._keys_changed(f"Made the key {key.name}: {access_keys.describe(key)}")
        return key.name, text

    def save_key(self, key_id: str, name: str, can: Iterable[str], outside: bool, seen: str) -> str:
        old, new = self._change_keys(lambda: self.keys.save(key_id, name, can, outside, seen))
        if old.mark != new.mark:
            renamed = f" (was {old.name})" if old.name != new.name else ""
            self._keys_changed(f"Changed the key {new.name}{renamed}: {access_keys.describe(new)}")
        return new.name

    def remove_key(self, key_id: str) -> str:
        """It stops working at once; a job it runs stops after the recipe it is busy with."""
        key = self._change_keys(lambda: self.keys.remove(key_id))
        self._keys_changed(f"Removed the key {key.name}")
        return key.name

    def undo_size(self) -> int:
        try:
            return SnapshotStore(self.data_dir).size()
        except OSError:
            return 0  # only for a line of text

    # --- backup ---------------------------------------------------------------------------------------

    def _whole(self, config: Config, work: Callable[[str], Any]) -> Any:
        """Something that reads or writes every file at once: what can go wrong, in words."""
        try:
            return work(self.connection(config).get("groupId") or "")
        except food_names_page.FileBad as exc:
            raise Refused(str(exc), 500) from None
        except (TagSettingsError, PeopleDamaged, ValueError) as exc:
            log.error("Backup: a file can't be read: %s", exc if isinstance(exc, (TagSettingsError, PeopleDamaged)) else type(exc).__name__)
            raise Refused("One of Companion's own files is damaged, so this can't be done. The log says which.", 500) from None
        except ConfigError as exc:
            raise Refused("Not restored: " + "; ".join(exc.problems)) from None
        except Busy:
            raise Refused("Companion is busy. Try again in a minute.", 503) from None
        except OSError as exc:
            log.error("Backup: %s", exc)
            raise Refused("Companion can't read or write its data folder. The log says why.", 500) from None

    def make_backup(self, config: Config) -> tuple[str, str]:
        """(a name for the file, what is in it)."""
        data = self._whole(config, lambda group: backup.make(self.data_dir, config, mealie_group=group, now=self.now()))
        log.info("Backup downloaded on the web page%s", self._by())
        return backup.file_name(self.now()), backup.as_file(data)

    def left_out_of_backup(self) -> str:
        """Why a backup made now would not have the original names of foods. "" = it has them, or there are none."""
        return backup.left_out(backup.originals_part(self.data_dir, ""))

    def plan_restore(self, config: Config, data: Mapping[str, Any], address_ok: Callable[[str], bool]) -> tuple[backup.Plan, str]:
        """(what restoring would do now, what stands for that)."""
        plan = self._whole(config, lambda group: backup.plan(self.data_dir, config, data, mealie_group=group, address_ok=address_ok))
        return plan, people.mark(plan.lines, plan.problems, plan.notes)

    def restore(self, config: Config, plan: backup.Plan, parts: set[str]) -> str:
        """Returns where it is kept how things were before."""
        with self._save_lock:
            before = self._whole(config, lambda group: backup.restore(self.data_dir, plan, parts, mealie_group=group, now=self.now))
        log.info("Backup restored on the web page%s: %s", self._by(), ", ".join(sorted(parts)))
        return f"{backup.FOLDER}/{before.name}"

    # --- backups of Mealie -----------------------------------------------------------------------

    def mealie_backups(self, config: Config) -> dict[str, Any]:
        """For the card on the Backup page. Times are as stored."""
        card: dict[str, Any] = {"mode": config.mealie_backup, "keep": config.mealie_backup_keep, "problem": "",
                                "count": 0, "made": [], "last": "", "size": "", "name": "", "next": "", "checking": "",
                                "running": self.backup_jobs.busy() or mealie_backup.running(self.data_dir)}
        try:
            state = {"made": []} if server.question(self.data_dir) else mealie_backup.load(self.data_dir)
        except mealie_backup.Damaged:
            return {**card, "problem": mealie_backup.DAMAGED}
        job = self.backup_jobs.of("mealie")  # it asks Mealie a few things before the file says so
        card["checking"] = (job and job.running and job.about.get("checking") or state.get("checking", "")) if card["running"] else ""  # which one
        now = self.now()
        coming = mealie_backup.next_due(state, config.mealie_backup, config.mealie_backup_time, now, self.tz or container_tz())
        if state.get("lastError"):
            card["problem"] = f"The last try did not work: {state['lastError']}."
        elif state.get("waiting") and not card["running"]:
            card["problem"] = "Mealie has not finished the last backup yet. Companion looks for it again."
        elif config.mealie_backup != "off":  # what the service noticed: no rights
            card["problem"] = next((str(p.get("message")) for p in (read_status(self.data_dir / STATUS_FILE) or {}).get("problems") or []
                                    if isinstance(p, dict) and p.get("code") == BACKUP_RIGHTS), "")
        made = sorted(reversed(state["made"]), key=lambda m: m["at"], reverse=True)  # same second: the later one first
        return {**card, "made": made, "count": sum(m["by"] == mealie_backup.SCHEDULE for m in made), "last": state.get("lastSuccess") or "", "size": state.get("lastSize") or "",
                "name": state.get("lastName") or "", "next": mealie_backup._iso(coming) if coming else ""}

    def backup_mealie_now(self, config: Config, label: str = "", *, check: bool = False) -> bool:
        """False: one is being made already. ``check``: look whether it opens, whatever the setting says."""
        client = self._client(config.mealie_url, config.token)

        def work(job: Job) -> str:
            outcome = mealie_backup.backup_now(self.data_dir, client, keep=config.mealie_backup_keep, now=self.now,
                                               tz=self.tz or container_tz(), label=label, check=check or config.mealie_backup_check)
            if outcome.result == mealie_backup.FAILED:
                raise JobFailed(outcome.message)
            return outcome.message

        if mealie_backup.running(self.data_dir):
            return False
        log.info("A backup of Mealie was asked for on the web page%s", self._by())
        return self.backup_jobs.start("mealie", work)

    def check_mealie_backup(self, config: Config, name: str) -> bool:
        """Look whether this one opens. False: a backup is being made or checked already."""
        client = self._client(config.mealie_url, config.token)

        def work(job: Job) -> str:
            outcome = mealie_backup.check_one(self.data_dir, client, name, now=self.now)
            if outcome.result == mealie_backup.FAILED:
                raise JobFailed(outcome.message)
            return outcome.message

        return not mealie_backup.running(self.data_dir) and self.backup_jobs.start("mealie", work, checking=name)

    def backup_offer(self, config: Config, at: Callable[[str], str], *, opened: bool = False) -> dict[str, Any]:
        """For a question about many recipes at once: is there a backup of Mealie from the last 24 hours? Only an offer:
        whatever it says, a person may go on without one. ``opened``: only one that was seen to open counts, for a merge, which needs it."""
        job, card = self.backup_jobs.of("mealie"), self.mealie_backups(config)
        fresh = (mealie_backup.opened_backup_there if opened else mealie_backup.fresh_backup_there)(self.data_dir, self._client(config.mealie_url, config.token), self.now())
        last = next((m["at"] for m in card["made"] if not mealie_backup.is_damaged(m)), card["last"]) if fresh else card["last"]
        problem = card["problem"]
        if job and not job.running:
            problem = job.error or problem
            self.backup_jobs.forget("mealie")
        return {"fresh": fresh, "running": card["running"], "checking": card["checking"], "problem": "" if card["running"] else problem, "last": at(last) if last else ""}

    # --- everyone's own messages ------------------------------------------------------------------

    def people_to_choose(self, config: Config) -> list[dict[str, str]] | None:
        """For ONLY_USERS: everyone in Mealie, and who was chosen but is gone there. None = Mealie did not say."""
        try:
            client = MealieClient(config.mealie_url, config.token, timeout=5, retries=0)
            found = sorted(client.list_people(), key=lambda p: p["name"].casefold())
        except HttpError as exc:
            log.warning("Could not read who is in Mealie: %s", exc)
            return None
        known, there = self.people.load()["people"], {p["id"] for p in found}
        return found + [{"id": i, "name": f"{known[i]['name'] if i in known else 'Someone'} (no longer in Mealie)"}
                        for i in config.only_users.split(", ") if i and i not in there]

    def mine(self, user_id: str, *, strict: bool = True) -> tuple[dict[str, Any], dict[str, Any]]:
        """(what this person chose, how sending goes). A damaged file: Refused, or nothing if not ``strict``."""
        try:
            return self.messages.settings.of(user_id), self.messages.state_of(user_id)
        except (OSError, ValueError) as exc:
            log.error("my-notifications.json can't be read: %s", type(exc).__name__)
            if not strict:
                return {}, {}
            raise Refused("The file with everyone's messages (my-notifications.json) is damaged, so this page can't show "
                          "yours. Please tell your household admin.", 500) from None

    def _save_mine(self, save: Callable[[MySettings], Any]) -> Any:
        try:
            return save(self.messages.settings)
        except Changed:
            raise Refused("Not saved: this was changed somewhere else in the meantime. This is how it is now. Make your "
                          "change again.", 409) from None
        except Busy:
            raise Refused("Companion is busy. Try again in a minute.", 503) from None
        except (OSError, ValueError) as exc:
            log.error("Cannot save my-notifications.json: %s", type(exc).__name__)
            raise Refused("Companion can't save this right now. The log says why.", 500) from None

    def save_mine(self, person: Session, changes: Mapping[str, Any], seen: str) -> None:
        self._save_mine(lambda s: s.save(person.user_id, changes, seen))
        if "url" in changes:  # what waited was meant for the old address
            self._save_mine(lambda _: self.messages.fresh_start(person.user_id))
        log.info("Own messages changed%s%s", self._by(), " (address)" if "url" in changes else "")

    def my_address(self, config: Config, person: Session, typed: str, seen: str) -> None:
        url = tidy_address(typed)
        try:
            check_address(url, person.admin, config.notify_servers)
        except ValueError as exc:
            raise Refused(str(exc)) from None
        try:
            self.messages.open(url)
        except ValueError:  # its own words are about NOTIFY_URL
            raise Refused("That address can't be used. Check how it is written.") from None
        self.save_mine(person, {"url": url, "on": True}, seen)

    def my_topic(self, config: Config, person: Session, seen: str) -> str:
        topic = new_topic()
        self.my_address(config, person, f"ntfys://ntfy.sh/{topic}", seen)
        return topic

    def show_topic(self, person: Session) -> str:
        topic = topic_of(self.mine(person.user_id)[0]["url"])
        if not topic:
            raise Refused("You don't use ntfy.sh.", 409)
        return topic

    def test_mine(self, config: Config, person: Session) -> str:
        """Send a test now. "" if it went out, else why not."""
        url = self.mine(person.user_id)[0]["url"]
        if not url:
            raise Refused("Set up an address first.", 409)
        with self._lock:
            times = [t for t in self._tests.get(person.user_id, []) if self.clock() - t < TESTS_WAIT]
            if len(times) >= TESTS:
                raise Refused(f"That is enough tests for now. Try again in {_in_words(TESTS_WAIT - (self.clock() - times[0]))}.", 429)
            self._tests[person.user_id] = [*times, self.clock()]
        return self.messages.test(url, person.admin, config)

    def no_messages(self, user_id: str) -> None:
        """An admin removes someone's address, or takes them off the list."""
        self._save_mine(lambda s: s.forget(user_id))
        self._save_mine(lambda _: self.messages.fresh_start(user_id))
        log.info("Someone's own messages removed%s", self._by())

    def _remember_person(self, user: Mapping[str, Any]) -> None:
        """For the People page. Signing in goes on if this can't be saved; a new person then has no access."""
        try:
            self.people.signed_in(str(user["id"]), user.get("fullName") or user["username"], user["username"],
                                  user["admin"] is True, self.now())
        except (PeopleError, Busy, OSError) as exc:
            log.error("Cannot add someone to the People page: %s", exc)

    # --- the Mealie connection --------------------------------------------------------------

    def connection(self, config: Config) -> dict:
        """web.json, if it is about this Mealie: groupId, groupSlug, userId, tokenId."""
        try:
            data = read_json(self.data_dir / WEB_FILE)
        except (OSError, ValueError):
            return {}
        return data if isinstance(data, dict) and data.get("mealieUrl") == config.mealie_url else {}

    def _remember(self, url: str, user: dict, **more: Any) -> None:
        data = {"mealieUrl": url, "groupId": user["groupId"], "groupSlug": user.get("groupSlug") or "",
                "userId": user["id"], **more}
        try:
            write_json(self.data_dir / WEB_FILE, data)
        except OSError as exc:
            log.warning("Cannot write %s: %s", WEB_FILE, exc)

    def companion_group(self, config: Config) -> str:
        """The Mealie group Companion works in. "" if unknown: its token never worked yet."""
        known = self.connection(config)
        try:
            user = self._client(config.mealie_url, config.token).current_user()
        except HttpError:
            return known.get("groupId") or ""
        same = {k: known[k] for k in ("tokenId",) if k in known and known.get("userId") == user["id"]}
        fresh = {"groupId": user["groupId"], "groupSlug": user.get("groupSlug") or "", "userId": user["id"]}
        if any(known.get(k) != v for k, v in fresh.items()):
            self._remember(config.mealie_url, user, **same)
        return user["groupId"]

    @staticmethod
    def _client(url: str, token: str) -> MealieClient:
        return MealieClient(url, token, timeout=TIMEOUT_S, retries=0)

    # --- signing in ---------------------------------------------------------------------------

    def mealie_sign_in(self, url: str, name: str, password: str, address: str) -> tuple[str, int, dict]:
        """(Mealie session token, seconds, the user) or Refused. Every password goes through here,
        so every one counts for the limit. The password is passed on once and not kept."""
        config = self._config
        tries = config.signin_tries if config else default("SIGNIN_TRIES")
        wait = 60 * (config.signin_wait_minutes if config else default("SIGNIN_WAIT_MINUTES"))
        name = name.strip()
        if not name or not password:
            raise Refused("Fill in both your name and your password.")
        if len(name) > 255 or len(password) > 1024:
            raise Refused("That name or password is too long.")
        left = self.limit.start(name, address, tries, wait)
        if left:
            self._log_failed(address, "too many tries")
            raise Refused(f"Too many wrong tries. Try again in {_in_words(left)}.", 429)
        try:
            token, seconds = sign_in(url, name, password, visitor=address, timeout=TIMEOUT_S)
        except HttpError as exc:
            if exc.kind == AUTH:
                self._log_failed(address, "wrong name or password")
                left = self.limit.waiting(name, address)
                if left:
                    self._alert(address, left)
                    raise Refused(f"Wrong name or password. Try again in {_in_words(left)}.", 429) from None
                raise Refused("Wrong name or password. Accounts with single sign-on can't sign in here yet.",
                              401) from None
            self.limit.refund(name, address)
            if exc.status == 423:
                self._log_failed(address, "account locked in Mealie")
                raise Refused("Mealie has locked this account after too many wrong passwords. Wait a day, or ask "
                              "a Mealie admin to unlock it.", 423) from None
            raise Refused(self._mealie_trouble(exc), 502) from None
        except BaseException:
            self.limit.refund(name, address)
            raise
        try:
            user = self._client(url, token).current_user()
        except HttpError as exc:
            self.limit.succeeded(name, address)
            raise Refused(self._mealie_trouble(exc), 502) from None
        self.limit.succeeded(name, address, str(user["id"]), (user.get("username") or "", user.get("email") or ""))
        return token, seconds, user

    def sign_in(self, config: Config, name: str, password: str, address: str, remember: bool = False) -> str:
        """A person signs in to the page; returns the id for their cookie."""
        token, seconds, user = self.mealie_sign_in(config.mealie_url, name, password, address)
        group = self.companion_group(config)
        # Group unknown = Companion's own token does not work. An admin of Mealie may still come
        # in, to connect it again (Mealie's admins can manage every group anyway).
        if not group and not user["admin"]:
            raise Refused("Companion has lost its connection to Mealie. A Mealie admin has to sign in first.", 503)
        if group and user["groupId"] != group:
            log.info("Sign-in refused for an account from another Mealie group, from %s", address)
            raise Refused("This account is not in the Mealie group that Companion works for.", 403)
        self._remember_person(user)
        has_access = self.people.access(str(user["id"]), user["admin"] is True)
        log.info("Signed in from %s%s", address, "" if has_access else " (no access yet)")
        who = {"user_id": str(user["id"]), "name": user.get("fullName") or user["username"],
               "admin": user["admin"] is True, "token": token, "mealie_url": config.mealie_url}
        if remember and config.remember_days:
            sid, since = secrets.token_urlsafe(32), self.now()
            try:
                self.remembered.save(SignIn(id_of(sid), key_of(sid), who["user_id"], since, token,
                                            since + timedelta(seconds=seconds), config.mealie_url), new=True)
            except (OSError, Busy) as exc:  # signed in all the same, only not for as long
                log.error("Can't remember a sign-in: %s", exc)
            else:
                return self._remembered_session(config, sid, since, seconds, seconds, who)
        return self.sessions.add(**who, seconds=seconds)

    # --- remember me ----------------------------------------------------------------------------

    def _remembered_session(self, config: Config, sid: str, since: datetime, left: float, life: float, who: dict) -> str:
        """``left``: seconds until the token ends; ``life``: how long a new one is valid."""
        end = since + timedelta(days=config.remember_days)
        return self.sessions.add(**who, seconds=(end - self.now()).total_seconds(), sid=sid, since=since, key=key_of(sid),
                                 ends_at=self.clock() + left, lasts=life)

    def _come_back(self, sid: str, config: Config) -> Session | None:
        """Someone with "Remember me", after a restart. Mealie has to say first that they are still welcome: raises
        Refused while it is away."""
        if not self.remembered.has(sid):
            return None
        with self._remember_lock:  # a page asks for several things at once
            found = self.sessions.get(sid) or self.remembered.open(sid, config.remember_days)
            if not isinstance(found, SignIn):
                return found
            left = (found.ends - self.now()).total_seconds()
            if left <= 0 or found.mealie_url != config.mealie_url:
                self.sign_out(sid)
                return None
            away = Refused("Mealie does not answer, so Companion can't check who you are. You don't have to sign in "
                           "again: try it in a minute.", 503)
            if self.clock() < self._ask_again:
                raise away
            try:
                user = self._client(found.mealie_url, found.token).current_user()
            except HttpError as exc:
                if exc.kind in (AUTH, FORBIDDEN):
                    self.sign_out(sid)
                    return None
                self._ask_again = self.clock() + 15
                raise away from None
            group = self.companion_group(config)
            if str(user["id"]) != found.person or (group and user["groupId"] != group):
                self.sign_out(sid)
                return None
            self._remembered_session(config, sid, found.since, left, left, {
                "user_id": found.person, "name": user.get("fullName") or user["username"], "admin": user["admin"] is True,
                "token": found.token, "mealie_url": found.mealie_url})
            self._renew(found.id, self.sessions.get(sid))  # what is left may be short
            return self.sessions.get(sid)

    def sign_out(self, sid: str) -> None:
        self.sessions.drop(sid)
        self._forget_kept(lambda: self.remembered.drop(id_of(sid)))

    def sign_out_everywhere(self, user_id: str) -> None:
        self.sessions.drop_user(user_id)
        self._forget_kept(lambda: self.remembered.drop_person(user_id))

    @staticmethod
    def _forget_kept(work: Callable[[], None]) -> None:
        try:
            work()
        except (OSError, Busy) as exc:
            log.error("Can't take a sign-in out of remembered.json: %s. Delete that file and restart to sign everyone out", exc)

    def renew_sign_ins(self) -> None:
        """Called every few minutes. Mealie's tokens are only valid for some days, so the remembered ones are changed
        for new ones halfway. After a restart that waits until the person comes back: only their cookie opens it."""
        config = self.config()
        if config is None:
            return
        self._forget_kept(lambda: self.remembered.clean(config.remember_days))
        for rid, s in self.sessions.kept():
            if s.mealie_url != config.mealie_url or not self.remembered.current(s.since, config.remember_days):
                self.sessions.drop_kept(rid)
                self._forget_kept(lambda: self.remembered.drop(rid))
            elif s.ends_at - self.clock() <= s.lasts / 2:
                self._renew(rid, s)

    def _renew(self, rid: str, s: Session) -> None:
        with s.lock:
            try:
                token, seconds = renew_sign_in(s.mealie_url, s.token, timeout=TIMEOUT_S)
            except HttpError as exc:
                if exc.kind in (AUTH, FORBIDDEN):
                    self.sessions.drop_kept(rid)
                    self._forget_kept(lambda: self.remembered.drop(rid))
                else:
                    log.info("A remembered sign-in is not renewed yet (%s)", exc.kind)
                return
            s.token, s.ends_at, s.lasts = token, self.clock() + seconds, seconds
            try:
                self.remembered.save(SignIn(rid, s.key, s.user_id, s.since, token,
                                            self.now() + timedelta(seconds=seconds), s.mealie_url))
            except (OSError, Busy) as exc:
                log.error("Can't save a renewed sign-in: %s", exc)

    def seconds_left(self, sid: str) -> int:
        s = self.sessions.get(sid)
        return max(0, int(s.expires - self.clock())) if s else 0

    def person(self, sid: str, config: Config) -> Session | None:
        """Who is signed in. Every few minutes Mealie is asked again: a removed user is out, and
        someone who is no longer an admin loses access. While Mealie is down they stay signed in.
        Raises Refused if they only have to wait for Mealie (see _come_back)."""
        s = self.sessions.get(sid) or (self._come_back(sid, config) if sid else None)
        if s is None:
            return None
        if s.mealie_url != config.mealie_url or (  # never send their token to another address
                s.since and not self.remembered.current(s.since, config.remember_days)):
            self.sign_out(sid)
            return None
        if self.clock() - s.checked >= CHECK_EVERY and s.lock.acquire(blocking=False):
            try:
                user = self._client(s.mealie_url, s.token).current_user()
                was = s.admin, s.name
                s.admin, s.name = user["admin"] is True, user.get("fullName") or user["username"]
                if was != (s.admin, s.name):
                    self._remember_person(user)
                s.checked = self.clock()
            except HttpError as exc:
                if exc.kind in (AUTH, FORBIDDEN):
                    self.sign_out(sid)
                    return None
                s.checked = self.clock() - CHECK_EVERY + RETRY_AFTER
            finally:
                s.lock.release()
        return s

    @staticmethod
    def _log_failed(address: str, why: str) -> None:
        # Documented in the README for fail2ban and the like: keep the words and their order. No
        # name: people sometimes type their password in that box.
        log.warning("Failed sign-in from %s: %s", address, why)

    def _alert(self, address: str, left: float) -> None:
        """Tell the owner, at most once an hour, without making the visitor wait for it."""
        config = self._config
        if config is None:
            return
        with self._lock:
            people = self.clock() >= self._next_people_alert
            if people:
                self._next_people_alert = self.clock() + ALERT_EVERY
        if people:
            self.messages.tell(config, Note(SIGNIN, "Too many wrong passwords on the web page, the last one from "
                                            f"{address}. New tries wait {_in_words(left)}.", title="wrong passwords",
                                            level="warning"))
        with self._lock:
            if not config.notify_url or self.clock() < self._next_alert:
                return
            if not notify_policy(config)("signin"):
                return
            self._next_alert = self.clock() + ALERT_EVERY

        def send():
            try:
                check_notify_url(config).send(
                    "Mealie Companion: wrong passwords",
                    f"Too many wrong passwords on the web page, the last one from {address}. "
                    f"New tries wait {_in_words(left)}.", "warning")
            except Exception as exc:  # the address of the service is never logged
                log.warning("Could not send the alert about wrong passwords: %s", type(exc).__name__)

        threading.Thread(target=send, name="web-alert", daemon=True).start()

    @staticmethod
    def _mealie_trouble(exc: HttpError) -> str:
        """In words, without the server's own text (it could repeat what was typed)."""
        if exc.kind == TIMEOUT:
            return "Mealie did not answer in time. Is it running, or very busy? Try again in a minute."
        if exc.kind == NETWORK:
            return "Companion can't reach Mealie. Is it running, and is the address right?"
        return f"Mealie gave an answer Companion did not expect ({exc.status or exc.kind}). Try again in a minute."

    # --- connecting Companion's own account (setup, and "Connect again") ------------------------

    def _new_token(self, url: str, form: Mapping[str, str], address: str) -> tuple[str, dict, dict]:
        """(API token, the user it belongs to, what to remember). From a sign-in, or a pasted token."""
        pasted = form.get("token", "").strip()
        if pasted:
            if not pasted.isascii() or not pasted.isprintable() or " " in pasted:
                raise Refused("That does not look like a Mealie token: it is one long line.")
            add_secrets([pasted])
            try:
                return pasted, self._client(url, pasted).current_user(), {}
            except HttpError as exc:
                raise Refused("Mealie does not accept this token." if exc.kind == AUTH
                              else self._mealie_trouble(exc)) from None
        session, _, _ = self.mealie_sign_in(url, form.get("name", ""), form.get("password", ""), address)
        try:
            made = self._client(url, session).create_api_token(TOKEN_NAME)
            add_secrets([made["token"]])
            return made["token"], self._client(url, made["token"]).current_user(), {"tokenId": made.get("id")}
        except HttpError as exc:
            raise Refused("Signed in, but Mealie did not give Companion a token. " + self._mealie_trouble(exc),
                          502) from None

    def connect_again(self, config: Config, form: Mapping[str, str], address: str, sid: str = "") -> str:
        """A new token, for the same Mealie or at another address; all other settings stay. Returns what
        happened: "" (the same address), "same" (the same Mealie at a new one), or "ask": it looks like another
        Mealie, nothing is saved yet, see answer_move."""
        url = config.mealie_url
        if form.get("url", "").strip() not in ("", url):
            typed: dict[str, Any] = {}
            self.setup_address(typed, form["url"])
            url = typed["url"].rstrip("/")
        token, user, more = self._new_token(url, form, address)
        present = server.identity(user)
        if not present:
            raise Refused("Companion could not read which Mealie this is. Nothing was changed.", 502)
        move = {"url": url, "token": token, "user": user, "more": more, "server": present,
                "until": self.clock() + SETUP_MINUTES * 60}
        with self._lock:
            replaced = self._moves.pop(sid, None)
        self._drop_token(replaced)
        known = self._known_server()
        if known is not None and known != present:
            with self._lock:
                self._moves[sid] = move
            return "ask"
        self._connect(config, move)
        return "same" if url != config.mealie_url else ""

    def _known_server(self) -> str | None:
        """None: nothing to compare with. "": the file is damaged, so it has to be asked."""
        try:
            known = server.read(self.data_dir)
        except server.Damaged:
            return ""
        if known:
            return known["id"]
        try:  # an installation from before the file: what the page remembers about its connection
            return server.identity(read_json(self.data_dir / WEB_FILE)) or None
        except (OSError, ValueError, AttributeError):
            return None

    def _connect(self, config: Config, move: Mapping[str, Any], *, choice: str = "", keep_user: str = "") -> None:
        """Save the new connection. ``choice``: what was said about it, if it looked like another Mealie."""
        url, token, user, more = move["url"], move["token"], move["user"], move["more"]
        old = self.connection(config)

        def save() -> None:
            with self._save_lock:
                self._saved(lambda: save_changes(self.data_dir, {"MEALIE_URL": url, "MEALIE_TOKEN": token}))
                self._remember(url, user, **more)

        if choice == server.NEW:
            with self._switching():
                save()  # first: if it fails, nothing was moved
                server.start_fresh(self.data_dir, move["server"], self.now(), keep_user=keep_user)
        else:
            save()
            server.accept(self.data_dir, move["server"], self.now())
        log.info("Connected to Mealie again as %s%s", user["username"], self._by())
        self.check_now.set()
        if url != config.mealie_url:
            return  # the old address may be gone: its token stays there
        if old.get("tokenId") and old.get("userId") == user["id"] and old["tokenId"] != more.get("tokenId"):
            try:
                self._client(config.mealie_url, token).delete_api_token(old["tokenId"])
            except HttpError as exc:
                log.info("The old token stays in Mealie (%s)", exc.kind)

    @contextmanager
    def _switching(self) -> Iterator[None]:
        """Around moving the old Mealie's files aside: nothing else is busy with them."""
        if self.jobs.busy() or self.backup_jobs.busy() or (self.key_jobs and self.key_jobs.busy()):
            raise Refused(server.BUSY, 503)
        try:
            with server.still(self.data_dir):
                yield
        except Busy:
            raise Refused(server.BUSY, 503) from None
        except OSError as exc:
            log.error("Cannot put the old Mealie's files aside: %s", exc)
            raise Refused("Companion can't write to its data folder. The log says why.", 500) from None

    def waiting_move(self, sid: str) -> dict[str, Any] | None:
        with self._lock:
            move = self._moves.get(sid)
        return move if move and move["until"] > self.clock() else None

    def _drop_token(self, move: Mapping[str, Any] | None) -> None:
        """A token made for a connection that is not used after all. A pasted one stays."""
        if move and move["more"].get("tokenId"):
            try:
                self._client(move["url"], move["token"]).delete_api_token(move["more"]["tokenId"])
            except HttpError as exc:
                log.info("The unused token stays in Mealie (%s)", exc.kind)

    def cancel_move(self, sid: str) -> None:
        with self._lock:
            move = self._moves.pop(sid, None)
        self._drop_token(move)

    def answer_move(self, config: Config, sid: str, choice: str, keep_user: str) -> None:
        """"Same or another?" for an address typed on the Connect page."""
        move = self.waiting_move(sid)
        if move is None:
            raise Refused("That took too long, so nothing was changed. Connect again.", 409)
        if choice not in (server.SAME, server.NEW):
            raise Refused("Choose one of the two.")
        self._connect(config, move, choice=choice, keep_user=keep_user)
        with self._lock:
            self._moves.pop(sid, None)

    def answer_server(self, config: Config, choice: str, seen: str, keep_user: str) -> None:
        """The same question, for an address that was changed by hand: the settings are saved already."""
        if choice not in (server.SAME, server.NEW):
            raise Refused("Choose one of the two.")
        if server.unfinished(self.data_dir) or not server.question(self.data_dir):
            raise Refused("There is nothing to answer any more. Nothing was changed.", 409)
        try:
            user = self._client(config.mealie_url, config.token).current_user()
        except HttpError as exc:
            raise Refused(f"Companion could not read which Mealie this is, so nothing was changed. "
                          f"{self._mealie_trouble(exc)}", 502) from None
        present = server.identity(user)
        if not present:
            raise Refused("Companion could not read which Mealie this is. Nothing was changed.", 502)
        if server.check(self.data_dir, user, self.now()):  # back at the known one since the page was made
            raise Refused("There is nothing to answer any more. Nothing was changed.", 409)
        if present != seen:
            raise Refused("Nothing was changed: Mealie is another one now than when this page was made. Look again.", 409)
        if choice == server.NEW:
            with self._switching():
                server.start_fresh(self.data_dir, present, self.now(), keep_user=keep_user)
        else:
            server.accept(self.data_dir, present, self.now())
        log.info("Said on the web page%s: %s", self._by(),
                 "it is the same Mealie" if choice == server.SAME else "it is another Mealie")
        self.check_now.set()

    def server_question(self, config: Config) -> dict[str, str] | None:
        """For Home and the Connect page; None when nothing is open. "to" is "" while Mealie can't be asked."""
        text = server.question(self.data_dir)
        if not text:
            return None
        if server.unfinished(self.data_dir):
            return None  # nothing to choose: the service finishes it
        try:
            user = self._client(config.mealie_url, config.token).current_user()
        except HttpError:
            present = ""
        else:
            present = server.identity(user)
            if server.check(self.data_dir, user, self.now()):
                return None
        return {"address": config.mealie_url, "to": present, "damaged": "damaged" if text == server.DAMAGED else ""}

    @staticmethod
    def _saved(save, *, explain: bool = True) -> Config:
        try:
            return save()
        except ConfigError as exc:
            if not explain:  # the caller shows each problem at its field
                raise
            raise Refused("Not saved: " + "; ".join(exc.problems)) from None
        except Busy:
            raise Refused("Companion is busy. Try again in a minute.", 503) from None
        except OSError as exc:
            log.error("Cannot save the settings: %s", exc)
            raise Refused("Companion can't write to its data folder. The log says why.", 500) from None

    # --- first start ------------------------------------------------------------------------------

    def setup(self, browser: str) -> dict | None:
        """This browser's setup, if it gave the right code less than an hour ago."""
        with self._lock:
            s = self._setups.get(browser)
            return s if s and s["until"] > self.clock() else None

    def allow_setup(self, browser: str) -> None:
        with self._lock:
            self._setups = {browser: {"until": self.clock() + SETUP_MINUTES * 60, "version": "",
                                      "url": (self._start.get("MEALIE_URL") or "").strip(), "checked": False}}

    @property
    def dry_run_first(self) -> bool:
        """What the "only show" box says at first: on, unless Docker said otherwise."""
        try:
            return check(BY_KEY["DRY_RUN"], self._start["DRY_RUN"])
        except (KeyError, ValueError):
            return True

    def setup_address(self, setup: dict, typed: str) -> None:
        typed = typed.strip()
        if typed and "://" not in typed:
            typed = "http://" + typed
        setup["url"], setup["checked"] = typed, False
        try:
            url = check(BY_KEY["MEALIE_URL"], typed)
            if not url:
                raise Refused("Fill in the address you use to open Mealie.")
            about = self._client(url, "none").about()
        except Refused:
            raise
        except HttpError as exc:
            if exc.kind == REDIRECT:
                raise Refused("This address sends Companion on to another one. Fill in the final address, for "
                              "example with https:// in front.") from None
            if exc.kind in (NETWORK, TIMEOUT):
                host = url.split("://", 1)[-1].split(":")[0].split("/")[0]
                hint = (" Inside a container, this name means the container itself: use your server's IP address."
                        if host in ("localhost", "127.0.0.1") else " Use the address with the port, as in the example.")
                raise Refused("No answer from this address." + hint) from None
            raise Refused("Something answers there, but it is not Mealie."
                          + (" Leave out everything after the port." if exc.kind == NOT_FOUND else "")) from None
        except ValueError as exc:
            text = str(exc)
            raise Refused(text.replace("MEALIE_URL", "The address") if text.startswith("MEALIE_URL")
                          else "That is not a valid address.") from None
        setup.update(url=url, version=str(about["version"]), checked=True)

    @staticmethod
    def untested(version: str) -> bool:
        return bool(version) and version not in TESTED_MEALIE_VERSIONS

    def setup_account(self, setup: dict, form: Mapping[str, str], address: str) -> None:
        """Make the token and save everything. From here on the service runs."""
        with self._save_lock:
            if self.config() is not None:
                return  # done in another tab
            token, user, more = self._new_token(setup["url"], form, address)
            self._saved(lambda: finish_setup(self.data_dir, self._start, url=setup["url"], token=token,
                                             dry_run=form.get("dry_run") == "on"))
            self._remember(setup["url"], user, **more)
        with self._lock:
            self._setups.clear()
        self._start = {}
        log.info("Setup done: connected to Mealie at %s as %s", setup["url"], user["username"])
        self.connected.set()

    # --- links ----------------------------------------------------------------------------------

    @staticmethod
    def mealie_link(config: Config, at_home: bool) -> str:
        """The Mealie address for this visitor's browser (MEALIE_LINK_USE)."""
        home = config.mealie_link_home or config.mealie_url
        use_home = config.mealie_link_use == "home" or (config.mealie_link_use == "auto" and at_home)
        return home if use_home else config.mealie_link or home

    def today_start(self) -> datetime:
        local = self.now().astimezone(self.tz)
        return local.replace(hour=0, minute=0, second=0, microsecond=0)
